"""🔴 V4 **ETF 层面**因子面板（``F_etf``）—— 路线 A 的注入物。

【核心物理（用户文档原文）】
> 价量因子在同一个行业内部是一正一负的零和博弈，乘上 ``W`` 矩阵后互相抵消；
> 而行业估值水位、盈利预期上调、机构资金净流入在同一个板块的成分股上是**同向变化**的，
> 经过 ``E = W × S`` 加权平均后不仅不会被滤掉，反而会被**降噪放大**。

⇒ 因此 **V4 的因子也必须走同一条 ``W`` 加权路径**：先在**个股**上算因子，
再用**同一份 ``W``** 聚合成 ETF 层面的 ``F_etf`` ⇒ 板块内同向的成分股因子
会**相加**（而非抵消），而个股噪声会**被稀释**。

【聚合口径（逐条对应 V2 的 ``E = W × S``）】
``F_etf(t) = Σ_i w_i · z_i(t) / Σ_i w_i``（**已命中的权重归一** ⇒ 覆盖率不足时仍可比）
—— 与 ``v2/etf_layer.compute_alpha_panel`` **逐字同构**。

【归一化纪律（🔴 用户文档第②条）】
* **个股**层面：``val_score`` 用**自身 3 年分位**（时间序列 ⇒ 无行业断层）；
* **ETF** 层面：聚合完之后做**截面 Z**（此时各 ETF 的因子已横截面可比）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .pit import cross_section_zscore


def build_weight_map(holdings: pd.DataFrame) -> dict[str, dict[str, float]]:
    """``{ETF 代码: {成分股 qlib instrument: 权重%}}``。

    🔴 与 ``v2/etf_layer.build_weight_map`` **逐字同口径**：只留**正权重**行，
    成分股代码统一转 qlib instrument 形式（``600000.SH`` → ``SH600000``）。
    """
    import instrument_map as CON  # noqa: PLC0415

    df = holdings.copy()
    df["etf_code"] = df["etf_code"].astype(str).str.zfill(6)
    df["weight_pct"] = pd.to_numeric(df["weight_pct"], errors="coerce")
    df = df[df["weight_pct"] > 0].copy()
    if "instrument" not in df.columns:
        df["instrument"] = df["stock_code"].map(lambda c: CON._to_qlib_instrument(str(c)))
    df = df[df["instrument"].notna()]
    out: dict[str, dict[str, float]] = {}
    for code, grp in df.groupby("etf_code", sort=True):
        weights: dict[str, float] = {}
        for inst, w in zip(grp["instrument"], grp["weight_pct"]):
            weights[str(inst)] = weights.get(str(inst), 0.0) + float(w)
        out[str(code)] = weights
    return out


def aggregate_factor_panel(
    stock_panel: pd.DataFrame,
    weights: dict[str, dict[str, float]],
    *,
    factor_cols: list[str],
    zscore_cross_section: bool = True,
) -> pd.DataFrame:
    """把**个股**因子面板按 ``W`` 聚合成 **ETF 层面**面板。

    返回：长表 ``date, code, <factor>_raw, <factor>_z, coverage``。
    """
    if stock_panel.empty:
        return pd.DataFrame()
    sp = stock_panel.copy()
    sp["date"] = pd.to_datetime(sp["date"]).dt.normalize()
    sp = sp.sort_values(["date", "instrument"])

    rows: list[dict] = []
    for code, wmap in weights.items():
        if not wmap:
            continue
        insts = list(wmap.keys())
        sub = sp[sp["instrument"].isin(insts)]
        if sub.empty:
            continue
        wser = pd.Series({i: float(w) for i, w in wmap.items()})
        for col in factor_cols:
            if col not in sub.columns:
                continue
            piv = sub.pivot_table(index="date", columns="instrument", values=col,
                                  aggfunc="last")
            piv = piv.reindex(columns=[i for i in insts if i in piv.columns])
            w = wser.reindex(piv.columns).fillna(0.0)
            tot = w.sum()
            if tot <= 0:
                continue
            # ---- 🔴 **逐日**的 W 加权平均（**已命中的权重归一**）----
            num = piv.mul(w, axis=1).sum(axis=1, min_count=1)
            den = piv.notna().mul(w, axis=1).sum(axis=1)
            val = num / den.replace(0.0, np.nan)
            cov = den / tot
            for day in val.index:
                rows.append({"date": day, "code": str(code), "factor": col,
                             "factor_raw": float(val.loc[day]) if pd.notna(val.loc[day]) else np.nan,
                             "coverage": float(cov.loc[day]) if pd.notna(cov.loc[day]) else np.nan})
    if not rows:
        return pd.DataFrame()
    out = pd.DataFrame(rows)
    # ---- 🔴 **截面 Z**（同一日期内，跨 ETF）----
    if zscore_cross_section:
        out["factor_z"] = out.groupby(["date", "factor"])["factor_raw"].transform(
            lambda s: cross_section_zscore(s))
    else:
        out["factor_z"] = out["factor_raw"]
    return out


def build_crowding_penalty(
    etf_price_panel: pd.DataFrame,
    *,
    window: int = 250,
    short_window: int = 20,
    penalty_quantile: float = 0.90,
) -> pd.DataFrame:
    """**成交拥挤度惩罚**（用户文档第 3 条第 3 项）。

    🔴 **口径说明（必须披露）**：用户文档写的是「近 20 日平均**换手率**在过去 250 日的
    分位数」；**换手率需要流通份额**，而本轮可用接口（东财 ``push2his`` 的 ``f61``）
    被网络策略屏蔽（``fundf10`` 侧同样 404）⇒ **退化为同面板的「成交额分位」**
    （同一份 ``etf_prices.csv`` ⇒ 与回测面板**同源**，不引入额外口径漂移）。

    返回：长表 ``date, code, crowd_pct, crowd_penalty``。
    """
    px = etf_price_panel.copy()
    px["date"] = pd.to_datetime(px["date"]).dt.normalize()
    px["code"] = px["code"].astype(str).str.zfill(6)
    out: list[pd.DataFrame] = []
    for code, g in px.groupby("code", sort=False):
        g = g.sort_values("date")
        amt = pd.to_numeric(g["amount"], errors="coerce")
        s = pd.Series(amt.to_numpy(),
                      index=pd.DatetimeIndex(g["date"])).sort_index()
        short = s.rolling(short_window, min_periods=max(5, short_window // 2)).mean()
        roll = short.rolling(window, min_periods=max(20, window // 4))
        pct = roll.rank(pct=True)
        penalty = ((pct - penalty_quantile).clip(lower=0.0)
                   / max(1e-9, 1.0 - penalty_quantile))
        out.append(pd.DataFrame({
            "date": s.index, "code": str(code),
            "crowd_pct": pct.to_numpy(), "crowd_penalty": penalty.to_numpy(),
        }))
    if not out:
        return pd.DataFrame()
    return pd.concat(out, ignore_index=True)


def build_margin_flow(
    margin_panel: pd.DataFrame,
    etf_price_panel: pd.DataFrame,
    *,
    window: int = 20,
) -> pd.DataFrame:
    """**融资净买入占比**（用户文档第 3 条第 2 项）：近 20 日融资净买入 / 近 20 日成交额。

    🔴 **缺失即缺失**：非两融标的没有记录 ⇒ ``NaN``（**禁全局均值填充**）。
    """
    if margin_panel.empty:
        return pd.DataFrame()
    mg = margin_panel.copy()
    mg["date"] = pd.to_datetime(mg["date"], errors="coerce")
    mg["code"] = mg["code"].astype(str).str.zfill(6)
    mg["rzmre"] = pd.to_numeric(mg["rzmre"], errors="coerce")
    px = etf_price_panel.copy()
    px["date"] = pd.to_datetime(px["date"]).dt.normalize()
    px["code"] = px["code"].astype(str).str.zfill(6)
    amt = px.groupby(["code", "date"])["amount"].sum().reset_index()
    amt["amount"] = pd.to_numeric(amt["amount"], errors="coerce")

    m = mg.groupby(["code", "date"], as_index=False)["rzmre"].sum()
    j = m.merge(amt, on=["code", "date"], how="left")
    out: list[pd.DataFrame] = []
    for code, g in j.groupby("code", sort=False):
        g = g.sort_values("date")
        idx = pd.DatetimeIndex(g["date"])
        num = pd.Series(g["rzmre"].to_numpy(), index=idx).rolling(
            window, min_periods=max(3, window // 2)).sum()
        den = pd.Series(g["amount"].to_numpy(), index=idx).rolling(
            window, min_periods=max(3, window // 2)).sum()
        ratio = (num / den.replace(0.0, np.nan)).to_numpy()
        out.append(pd.DataFrame({"date": idx, "code": str(code),
                                 "margin_flow": ratio}))
    if not out:
        return pd.DataFrame()
    return pd.concat(out, ignore_index=True)
