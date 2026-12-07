#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2 · 模块 A：原生特征引擎（面板 → 日频特征表）。

🔴 **口径来源**：所有常量只从 :mod:`config_v5` 取（本模块**不许**写死数字）。
🔴 **V2 零改动**：不 import `v2/`（隔离探针 B1 会断言）。

🧭 **特征口径（逐条对应契约 §2.2）**
  prem_raw      : **同日配对** close_raw_d / nav_d - 1（🔴 严禁 close_T / nav_{T-1}）
                 🔴 **P0 口径修复（2026-12-04）**：价格侧用**不复权收盘价 close_raw**（`close` 是 qfq，
                    与单位净值不同口径 ⇒ 用 qfq 会让分红/拆分品种的折溢价系统性失真）
  prem_used     : 因果滞后 —— 国内前移 1 个交易日、QDII 前移 2 个交易日（**按代码自身序列**）
  share_chg_*   : 上交所官方日频份额的 5/20 交易日变化率；**深市恒 NaN**（用户拍板）
  turnover_crowding : MA5(volume) / MA60(volume)（**无量纲**，用户拍板：不用换手率口径）
  mom_* / rsv_60 / vol_price_corr_20 / realized_vol_20 : 纯量价，滚动窗口按**交易日**计
  label_fwd_ret : mean(close[t+15..t+25]) / close[t] - 1（**退出窗口均价**，对齐 V2 LABEL_EXIT_WINDOW）
  label_rank    : 同日截面 pct rank（＝ V2 的 CSRankNorm 同口径）

🔴 **无前视**：除 label_* 外的所有特征只使用 <= t 的数据；
   标签窗口天然跨到未来 ⇒ 由 walkforward 的 embargo（25 个交易日）隔离。

用法（服务器端，env ql）：
    python manu/etf_rotation/v5/features/build_features.py
    python manu/etf_rotation/v5/features/build_features.py --codes 510300,159915
退出码：0 = 成功；1 = 致命错误（fail-closed）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402

LOG: list[str] = []

#: 输出列顺序（契约 §2.2 逐字）
FEATURE_COLUMNS: tuple[str, ...] = (
    "date", "code", "name", "bucket", "track",
    "is_qdii", "is_sz", "is_defensive",
    "open", "close", "close_raw", "volume", "amount", "nav", "shares_sse",
    "pit_eligible", "listed_trading_days", "avg_amount_20d",
    "prem_raw", "prem_used", "iopv_prem_5d", "iopv_prem_z20",
    "share_chg_5d", "share_chg_20d", "turnover_crowding",
    "mom_20", "mom_60", "mom_120", "mom_accel", "vol_price_corr_20",
    "rsv_60", "realized_vol_20", "ma60", "above_ma60",
    "label_fwd_ret", "label_rank",
)


def log(msg: str) -> None:
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    LOG.append(line)


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _to_bool(series: pd.Series) -> pd.Series:
    """把 pit_eligible 统一成 bool（CSV 里读出来可能是 "True"/"False" 字符串）。"""
    if series.dtype == bool:
        return series.fillna(False)
    if pd.api.types.is_numeric_dtype(series):
        return series.fillna(0).astype(bool)
    return series.astype(str).str.strip().str.lower().isin({"true", "1", "yes"}).astype(bool)


def _one_code(g: pd.DataFrame) -> pd.DataFrame:
    """单只 ETF 的全部特征（滚动窗口按**该代码自身序列**的交易日计）。"""
    g = g.sort_values("date").copy()
    code = str(g["code"].iloc[0])

    close = g["close"].astype(float)
    high = g["high"].astype(float)
    low = g["low"].astype(float)
    volume = g["volume"].astype(float)
    nav = g["nav"].astype(float)
    shares = g["shares_sse"].astype(float)
    # 🔴 **P0 口径修复**：折溢价的价格侧必须是**不复权收盘价**（`close` 是 qfq，与单位净值不同口径）
    close_raw = g["close_raw"].astype(float)

    # ---- 折溢价：同日配对 + 因果滞后 -------------------------------------
    lag = C.PREMIUM_LAG_QDII if C.is_qdii(code) else C.PREMIUM_LAG_DOMESTIC
    prem_raw = close_raw / nav.where(nav > 0) - 1.0
    prem_used = prem_raw.shift(lag)
    g["prem_raw"] = prem_raw
    g["prem_used"] = prem_used

    mean_w = C.PREMIUM_MEAN_WINDOW
    g["iopv_prem_5d"] = prem_used.rolling(mean_w, min_periods=mean_w).mean()
    z_w = C.PREMIUM_ZSCORE_WINDOW
    z_mean = prem_used.rolling(z_w, min_periods=z_w).mean()
    z_std = prem_used.rolling(z_w, min_periods=z_w).std(ddof=1)
    g["iopv_prem_z20"] = (prem_used - z_mean) / z_std.where(z_std > 0)

    # ---- 份额净申赎（深市恒 NaN）----------------------------------------
    is_sz = C.is_sz(code)
    for k in C.SHARE_CHG_WINDOWS:
        prev = shares.shift(k)
        chg = (shares / prev.where(prev > 0)) - 1.0
        chg = chg.replace([np.inf, -np.inf], np.nan)
        if is_sz:
            # 🔴 深市无官方日频份额 ⇒ 恒 NaN（不许填 0、不许用快照反推）
            chg = pd.Series(np.nan, index=g.index, dtype=float)
        g["share_chg_%dd" % k] = chg

    # ---- 交易拥挤度（无量纲量比）----------------------------------------
    short_w, long_w = C.TURNOVER_CROWDING_WINDOWS
    ma_short = volume.rolling(short_w, min_periods=short_w).mean()
    ma_long = volume.rolling(long_w, min_periods=long_w).mean()
    g["turnover_crowding"] = ma_short / ma_long.where(ma_long > 0)

    # ---- 动量族 ----------------------------------------------------------
    for k in C.MOM_WINDOWS:
        prev = close.shift(k)
        g["mom_%d" % k] = close / prev.where(prev > 0) - 1.0
    g["mom_accel"] = g["mom_20"] - g["mom_60"]

    # ---- 量价相关（Δclose 与 Δvolume 的 20 日滚动相关）-------------------
    d_close = close.diff()
    d_volume = volume.diff()
    corr_w = C.VOL_PRICE_CORR_WINDOW
    g["vol_price_corr_20"] = d_close.rolling(corr_w, min_periods=corr_w).corr(d_volume)

    # ---- RSV / 波动 / 趋势门控 -------------------------------------------
    rsv_w = C.RSV_WINDOW
    hi = high.rolling(rsv_w, min_periods=rsv_w).max()
    lo = low.rolling(rsv_w, min_periods=rsv_w).min()
    g["rsv_60"] = (close - lo) / (hi - lo).where((hi - lo) > 0)
    ret = close.pct_change()
    vol_w = C.REALIZED_VOL_WINDOW
    g["realized_vol_20"] = ret.rolling(vol_w, min_periods=vol_w).std(ddof=1) * np.sqrt(252.0)
    ma_w = C.MA_GATE_WINDOW
    g["ma60"] = close.rolling(ma_w, min_periods=ma_w).mean()
    g["above_ma60"] = np.where(g["ma60"].notna(), (close > g["ma60"]).astype(float), np.nan)

    # ---- 标签：退出窗口均价（对齐 V2 LABEL_EXIT_WINDOW）-------------------
    lo_k, hi_k = C.LABEL_EXIT_WINDOW
    exit_sum = None
    for k in range(lo_k, hi_k + 1):
        term = close.shift(-k)
        exit_sum = term if exit_sum is None else exit_sum + term
    n_exit = hi_k - lo_k + 1
    g["label_fwd_ret"] = exit_sum / n_exit / close.where(close > 0) - 1.0
    return g


def build_features(
    panel_path: Path | str | None = None,
    codes: list[str] | None = None,
) -> pd.DataFrame:
    """读面板 → 算特征 → 返回特征表（按 date, code 升序）。

    参数
    ----
    panel_path:
        阶段 1 宽表路径（默认 :data:`config_v5.PANEL_CSV`）。
    codes:
        只保留这些代码（调试用；默认全部）。
    """
    path = Path(panel_path or C.PANEL_CSV)
    if not path.is_file():
        raise FileNotFoundError("🔴 面板不存在：%s" % path)
    df = pd.read_csv(path, dtype={"code": str}, low_memory=False)
    log("面板：%d 行 / %d 只 / %s→%s" % (
        len(df), df["code"].nunique(), df["date"].min(), df["date"].max()))

    df["code"] = df["code"].astype(str).str.strip().str.zfill(6)
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    df = df[df["date"].notna()].copy()
    if codes:
        keep = {str(c).zfill(6) for c in codes}
        df = df[df["code"].isin(keep)].copy()
    for col in ("open", "high", "low", "close", "close_raw", "volume", "amount", "nav",
                "shares_sse", "listed_trading_days", "avg_amount_20d"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    if "pit_eligible" in df.columns:
        df["pit_eligible"] = _to_bool(df["pit_eligible"])
    for col in ("name", "bucket", "track"):
        if col not in df.columns:
            df[col] = ""
        df[col] = df[col].astype(str).fillna("").str.strip()
    if "listed_date" not in df.columns:
        df["listed_date"] = ""

    log("逐只计算特征 …")
    parts = [_one_code(g) for _, g in df.groupby("code", sort=True)]
    out = pd.concat(parts, ignore_index=True)

    # ---- 分类标记 + 截面标签 ---------------------------------------------
    out["is_qdii"] = out["code"].map(C.is_qdii).astype(bool)
    out["is_sz"] = out["code"].map(C.is_sz).astype(bool)
    out["is_defensive"] = out["track"].map(C.is_defensive).astype(bool)
    out["label_rank"] = out.groupby("date", sort=False)["label_fwd_ret"].rank(
        pct=True, method="average")

    missing = [c for c in FEATURE_COLUMNS if c not in out.columns]
    if missing:
        raise KeyError("🔴 特征列缺失：%s" % missing)
    out = out[list(FEATURE_COLUMNS)].copy()
    out = out.sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)
    log("特征表：%d 行 / %d 只 / %s→%s" % (
        len(out), out["code"].nunique(), out["date"].min(), out["date"].max()))
    return out


def _manifest(feat: pd.DataFrame, panel_path: Path, out_csv: Path) -> dict:
    null_rate = {
        col: round(float(feat[col].isna().mean()), 6)
        for col in feat.columns if col not in ("date", "code", "name", "bucket", "track")
    }
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "generator": "manu/etf_rotation/v5/features/build_features.py",
        "panel_csv": str(panel_path),
        "panel_md5": md5_of(panel_path) if panel_path.is_file() else None,
        "features_csv": str(out_csv),
        "features_md5": md5_of(out_csv) if out_csv.is_file() else None,
        "rows": int(len(feat)),
        "codes": int(feat["code"].nunique()),
        "date_min": str(feat["date"].min()),
        "date_max": str(feat["date"].max()),
        "columns": list(feat.columns),
        "null_rate": null_rate,
        "constants": {
            "premium_formula": "close_raw(unadjusted)/nav(unit)-1 同日配对（2026-12-04 P0 修复）",
            "premium_price_field": "close_raw",
            "premium_lag_domestic": C.PREMIUM_LAG_DOMESTIC,
            "premium_lag_qdii": C.PREMIUM_LAG_QDII,
            "share_chg_windows": list(C.SHARE_CHG_WINDOWS),
            "turnover_crowding_windows": list(C.TURNOVER_CROWDING_WINDOWS),
            "label_exit_window": list(C.LABEL_EXIT_WINDOW),
            "label_price_field": C.LABEL_PRICE_FIELD,
            "ma_gate_window": C.MA_GATE_WINDOW,
            "rank_neutral_fill": C.RANK_NEUTRAL_FILL,
        },
        "disclosure": [
            "折溢价为代理（**close_raw 不复权 / nav 单位净值** 同日配对），非真 IOPV（历史 IOPV 无公开源）",
            "🔴 P0 口径修复（2026-12-04）：价格侧由 qfq close 换成不复权 close_raw；"
            "动量/波动/MA60 等仍用 qfq close（未动）",
            "prem_used 已做因果滞后：国内 T-1、QDII T-2（用户 2026-12-04 拍板）",
            "深市 share_chg_* 恒 NaN（无官方日频份额），截面 Rank 由 cs_rank 填 0.5",
            "label 用 close（V2 用 $vwap；V5 面板无 vwap 字段，已在报告披露）",
            "所有特征只使用 <= t 的数据（label_* 除外，由 embargo 隔离）",
        ],
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 阶段 2 · 原生特征引擎")
    ap.add_argument("--panel", default=None, help="阶段 1 宽表路径（默认 config_v5.PANEL_CSV）")
    ap.add_argument("--out", default=None, help="输出 CSV（默认 config_v5.FEATURES_CSV）")
    ap.add_argument("--manifest", default=None,
                    help="输出 manifest（默认 config_v5.FEATURES_MANIFEST）")
    ap.add_argument("--codes", default=None, help="只算这些代码（逗号分隔，调试用）")
    args = ap.parse_args(argv)

    panel_path = Path(args.panel or C.PANEL_CSV)
    out_csv = Path(args.out or C.FEATURES_CSV)
    manifest_path = Path(args.manifest or C.FEATURES_MANIFEST)
    codes = [c.strip() for c in args.codes.split(",")] if args.codes else None

    try:
        feat = build_features(panel_path=panel_path, codes=codes)
    except Exception as exc:
        log("🔴 致命错误：%s" % exc)
        return 1

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    feat.to_csv(out_csv, index=False)
    log("特征表落盘：%s（%d 行，md5 %s）" % (out_csv, len(feat), md5_of(out_csv)[:12]))
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest = _manifest(feat, panel_path, out_csv)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    log("manifest 落盘：%s" % manifest_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
