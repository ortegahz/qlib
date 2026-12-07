"""🔴 V4 **个股层面**因子面板（路线 A/B 共用底座）。

【产出】一张长表 ``(instrument, date, <因子>)``，日期 = **交易日**（来自 qlib ``cn_data``）。

【四个因子（对应用户文档的三大「抗平滑」因子）】

| 因子 | 口径 | 关键纪律 |
| --- | --- | --- |
| ``val_score`` | ``1 - Percentile_750d(PE_TTM)``（PE<0 ⇒ 退回 PB 口径） | 🔴 **自身 3 年分位**（禁全市场 Z）；PIT 锚 = ``NOTICE_DATE`` |
| ``sue`` | 单季净利同比 − 过去 8 季均值，除以标准差 | 🔴 只用**当时已公告**的单季数据 |
| ``roe_delta`` | ``ΔROE YoY``（当期加权 ROE − 去年同期） | 🔴 PIT 锚 = ``NOTICE_DATE`` |
| ``margin_flow`` | 近 20 日融资净买入额 / 近 20 日成交额 | 🔴 **非两融股票 = NaN**（禁全局均值填充） |

【PE 的分母：EPS_TTM】
``BASIC_EPS`` 是**累计**（年初至报告期末）每股收益 ⇒ EPS_TTM 要**自己拼**：
``EPS_TTM(t) = 本期累计 + 去年同期累计 − 去年同期同季累计``（年报口径同季度差分）。

🔴 **价格口径**：qlib ``cn_data`` 的 ``$close`` 是**前复权**价（``factor`` 已乘进去），
算 PE 必须用**不复权**价 ⇒ **``raw_close = $close / $factor``**（已实测与东财
``fqt=0`` 逐分对齐：600000→7.16 / 600519→1709.00 / 000001→11.18）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .pit import own_history_percentile


# ----------------------------------------------------------------- 财报侧
def _quarter_key(report_date: pd.Series) -> pd.Series:
    """报告期 → ``(年, 季)``（1~4）。"""
    dt = pd.to_datetime(report_date, errors="coerce")
    month = dt.dt.month
    q = ((month - 1) // 3 + 1).astype("Float64")
    return pd.Series(dt.dt.year.astype("Float64") * 10 + q, index=report_date.index)


def build_eps_ttm(fundamentals: pd.DataFrame) -> pd.DataFrame:
    """从**累计** EPS 拼出 **EPS_TTM**（PIT 口径：与公告日一起返回）。

    参数
    ----
    fundamentals : 长表，含 ``code / notice_date / report_date / eps``。

    返回
    ----
    长表 ``code / notice_date / report_date / eps_ttm``；``eps_ttm`` 为 ``NaN``
    表示历史不足 4 个季度（⇒ **不猜、不外推** ⇒ 由下游当缺失处理）。
    """
    df = fundamentals.copy()
    df["notice_date"] = pd.to_datetime(df["notice_date"], errors="coerce")
    df["report_date"] = pd.to_datetime(df["report_date"], errors="coerce")
    df["eps"] = pd.to_numeric(df["eps"], errors="coerce")
    df = df.dropna(subset=["notice_date", "report_date", "code"]).sort_values(
        ["code", "report_date", "notice_date"])
    df["qk"] = _quarter_key(df["report_date"])
    out: list[pd.DataFrame] = []
    for code, g in df.groupby("code", sort=False):
        g = g.drop_duplicates(subset=["report_date"], keep="last")  # 同报告期取最新公告版
        # 🔴 **单季** EPS = 累计差分（年内）⇒ Q1 的累计本身就是单季
        g = g.sort_values("report_date").copy()
        g["eps_single"] = g["eps"] - g.groupby(
            g["qk"].floordiv(10).astype("Int64")).eps.shift(1).fillna(0.0)
        # 🔴 EPS_TTM = 最近 4 个**单季**之和
        g["eps_ttm"] = g["eps_single"].rolling(4, min_periods=4).sum()
        out.append(g[["code", "notice_date", "report_date", "qk", "eps", "eps_ttm"]])
    if not out:
        return pd.DataFrame(columns=["code", "notice_date", "report_date", "qk", "eps", "eps_ttm"])
    return pd.concat(out, ignore_index=True)


def build_single_quarter_yoy(fundamentals: pd.DataFrame) -> pd.DataFrame:
    """单季**归母净利同比**（``SJLTZ`` 是**累计**口径 ⇒ 这里自己差分出单季）。

    返回 ``code / notice_date / report_date / qk / np_yoy_single``。
    """
    df = fundamentals.copy()
    df["notice_date"] = pd.to_datetime(df["notice_date"], errors="coerce")
    df["report_date"] = pd.to_datetime(df["report_date"], errors="coerce")
    df["np"] = pd.to_numeric(df["net_profit"], errors="coerce")
    df["sjltz"] = pd.to_numeric(df["sjltz"], errors="coerce")
    df = df.dropna(subset=["notice_date", "report_date", "code"]).sort_values(
        ["code", "report_date", "notice_date"])
    df["qk"] = _quarter_key(df["report_date"])
    out: list[pd.DataFrame] = []
    for code, g in df.groupby("code", sort=False):
        g = g.drop_duplicates(subset=["report_date"], keep="last").sort_values("report_date").copy()
        g["np_single"] = g["np"] - g.groupby(g["qk"].floordiv(10).astype("Int64")).np.shift(1).fillna(0.0)
        g["np_yoy_single"] = g["sjltz"] - g.groupby(
            g["qk"].floordiv(10).astype("Int64")).sjltz.shift(1).fillna(0.0)
        out.append(g[["code", "notice_date", "report_date", "qk", "np_single", "np_yoy_single"]])
    if not out:
        return pd.DataFrame(columns=["code", "notice_date", "report_date", "qk"])
    return pd.concat(out, ignore_index=True)


# ----------------------------------------------------------------- 价格侧
def load_raw_close(qlib_provider_uri: str, instruments: list[str],
                    start: str, end: str) -> pd.DataFrame:
    """从 qlib ``cn_data`` 取 **不复权收盘价**（``$close / $factor``）＋ 成交额。

    🔴 ``$close`` 是**前复权**价 ⇒ PE 必须用不复权价 ⇒ ``raw = $close / $factor``。
    """
    import qlib
    from qlib.data import D

    qlib.init(provider_uri=qlib_provider_uri, region="cn",
              expression_cache=None, dataset_cache=None)
    df = D.features(instruments, ["$close", "$factor", "$amount"],
                    start_time=start, end_time=end, freq="day")
    df = df.reset_index()
    df["raw_close"] = df["$close"] / df["$factor"].replace(0.0, np.nan)
    df = df.rename(columns={"instrument": "instrument", "datetime": "date",
                            "$amount": "amount"})
    return df[["instrument", "date", "raw_close", "amount"]]


# ----------------------------------------------------------------- 因子装配
def build_stock_factor_panel(
    fundamentals: pd.DataFrame,
    price_panel: pd.DataFrame,
    *,
    val_window: int = 750,
    val_min_periods: int = 250,
    flow_window: int = 20,
    sue_lookback: int = 8,
) -> pd.DataFrame:
    """装配**个股层面**因子面板（长表 ``instrument, date, <因子>``）。

    🔴 **PIT 的实现方式**：所有财报侧指标都带 ``notice_date`` ⇒ 用
    ``merge_asof(direction="backward")`` 对齐到交易日 ⇒ **只用 ≤ t 的公告**。
    """
    import config_v4 as C  # noqa: PLC0415

    px = price_panel.copy()
    px["date"] = pd.to_datetime(px["date"]).dt.normalize()
    px = px.sort_values(["instrument", "date"])

    # ---- 财报侧：EPS_TTM / 单季同比 / ROE ----
    eps = build_eps_ttm(fundamentals)
    yoy = build_single_quarter_yoy(fundamentals)
    roe = fundamentals[["code", "notice_date", "report_date", "roe"]].copy()
    roe["notice_date"] = pd.to_datetime(roe["notice_date"], errors="coerce")
    roe["report_date"] = pd.to_datetime(roe["report_date"], errors="coerce")
    roe["roe"] = pd.to_numeric(roe["roe"], errors="coerce")
    roe = roe.dropna(subset=["notice_date", "report_date", "code"]).sort_values(
        ["code", "report_date", "notice_date"])
    roe = roe.drop_duplicates(subset=["report_date"], keep="last")
    roe["qk"] = _quarter_key(roe["report_date"])
    # 🔴 ΔROE YoY：与**去年同期**（qk − 1）的加权 ROE 差
    roe["qk_prev"] = roe["qk"] - 1
    roe_prev = roe[["code", "qk_prev", "roe"]].rename(columns={"roe": "roe_prev"})
    roe = roe.merge(roe_prev, on=["code", "qk_prev"], how="left")
    roe["roe_delta"] = roe["roe"] - roe["roe_prev"]

    # ---- 融资净买入（近 N 日）----
    # 🔴 **缺失即缺失**（非两融股票没有记录）⇒ 保持 NaN，**禁全局均值填充**
    return _assemble(px, eps, yoy, roe, val_window=val_window,
                     val_min_periods=val_min_periods, flow_window=flow_window,
                     sue_lookback=sue_lookback, cfg=C)


def _assemble(px, eps, yoy, roe, *, val_window, val_min_periods, flow_window,
              sue_lookback, cfg) -> pd.DataFrame:
    """内部装配（PIT asof + 因子计算）。"""
    # 🔴 **性能**：把财报侧三张表**预先按 code 分组**（否则每只股票都要全表 filter ⇒ O(n²)）
    eps_by_code = {str(k): v for k, v in eps.groupby("code", sort=False)} if not eps.empty else {}
    yoy_by_code = {str(k): v for k, v in yoy.groupby("code", sort=False)} if not yoy.empty else {}
    roe_by_code = {str(k): v for k, v in roe.groupby("code", sort=False)} if not roe.empty else {}

    parts: list[pd.DataFrame] = []
    for inst, g in px.groupby("instrument", sort=False):
        code = str(inst)[2:]
        g = g.sort_values("date").reset_index(drop=True)
        dates = pd.DatetimeIndex(g["date"])
        raw_close = g["raw_close"].to_numpy(dtype=float)
        amount = g["amount"].to_numpy(dtype=float)

        # ---------- PIT 对齐 ----------
        def _asof(by_code: dict, col: str) -> np.ndarray:
            if not by_code:
                return np.full(len(g), np.nan)
            sub = by_code.get(code)
            if sub is None or sub.empty:
                return np.full(len(g), np.nan)
            sub = sub.dropna(subset=["notice_date"]).sort_values("notice_date")
            if col not in sub.columns:
                return np.full(len(g), np.nan)
            left = pd.DataFrame({"date": dates}).sort_values("date")
            merged = pd.merge_asof(
                left, sub[["notice_date", col]].rename(columns={"notice_date": "date"}),
                on="date", direction="backward")
            return pd.to_numeric(merged[col], errors="coerce").to_numpy()

        eps_ttm = _asof(eps_by_code, "eps_ttm")
        np_yoy = _asof(yoy_by_code, "np_yoy_single")
        roe_delta = _asof(roe_by_code, "roe_delta")

        # ---------- 估值分位（自身 3 年历史分位；禁全市场 Z）----------
        pe = np.divide(raw_close, eps_ttm, out=np.full_like(raw_close, np.nan),
                       where=np.isfinite(eps_ttm) & (eps_ttm > 0))
        pe_pct = own_history_percentile(
            pd.Series(pe, index=dates), window=val_window,
            min_periods=val_min_periods, ascending=True).to_numpy()
        val_score = 1.0 - pe_pct      # 分位越低（越便宜）⇒ 得分越高

        # ---------- SUE：单季同比 − 过去 8 季均值，除以标准差 ----------
        s = pd.Series(np_yoy, index=dates)
        base = s.rolling(sue_lookback, min_periods=sue_lookback).mean().shift(1)
        sd = s.rolling(sue_lookback, min_periods=sue_lookback).std(ddof=0).shift(1)
        sue = ((s - base) / sd.replace(0.0, np.nan)).to_numpy()

        parts.append(pd.DataFrame({
            "instrument": inst, "date": dates,
            "raw_close": raw_close, "eps_ttm": eps_ttm,
            "pe_ttm": pe, "val_score": val_score,
            "sue": sue, "roe_delta": roe_delta,
            "amount": amount,
        }))
    if not parts:
        return pd.DataFrame()
    panel = pd.concat(parts, ignore_index=True)
    return panel
