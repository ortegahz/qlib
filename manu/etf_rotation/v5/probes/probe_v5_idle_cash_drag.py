#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2.5 辅助探针 · **闲置现金拖累**的量化归因（arm3 真实摩擦口径）。

🔴 **要回答的问题**（用户 2026-12-04 提问）：
   1) arm3 的 MA60 拦截 / LOW_SNR 压仓释放出的仓位，**实际躺在 0% 闲置现金**里吗？躺多久？
   2) 如果把这份现金**停泊到国债 / 黄金**，夏普到底能提升多少？
      （🔴 关键分辨：闲置现金对**收益**的拖累 = 闲置比例 × 组合收益率，
        **不是**闲置比例本身；而停泊到**黄金**会**同时抬高波动** ⇒ 夏普未必改善。）
   3) 100 股整手截断留下的零钱到底有多少？
   4) 未免五最低佣金的年化拖累是多少（用户脚本估 0.63%/yr ⇒ 核对）？

口径：
   * 净值链 = `<RESULTS_ROOT>/v5/stage2/arm3/nav_oos.csv`（OOS 连续链，1214 个交易日）。
   * 避险资产日收益 = `<DATASET_ROOT>/v5/etf_native_panel.csv` 的 close 序列（按 close 对齐）。
   * 反事实：把**每日闲置比例**的现金改投避险资产 ⇒ 重算 CAGR / 夏普 / MDD / 2023。
     （**上界估计**：忽略停泊本身的调仓摩擦与整手约束。）

落点：`<RESULTS_ROOT>/v5/probes/idle_cash_drag/`（🔴 禁落 /tmp）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402

OUT_DIR = C.V5_RESULTS_ROOT / "probes" / "idle_cash_drag"
ARM = "arm3"
STAGE2_DIR = C.STAGE2_RESULTS_DIR
#: 避险候选（用户点名的两只）＋ 备选
DEFENSIVES = ("511260", "511090", "518880")
ANNUAL_DAYS = 252


def _metrics(nav: pd.Series) -> dict:
    """与引擎同口径的指标（CAGR / 夏普 / MDD / 2023）。"""
    nav = nav.astype("float64")
    n = len(nav)
    years = n / ANNUAL_DAYS
    cagr = float((nav.iloc[-1] / nav.iloc[0]) ** (1.0 / years) - 1.0) if years > 0 else 0.0
    r = nav.pct_change().dropna()
    vol = float(r.std(ddof=1)) if len(r) > 1 else 0.0
    sharpe = float(r.mean() / vol * np.sqrt(ANNUAL_DAYS)) if vol > 0 else 0.0
    dd = nav / nav.cummax() - 1.0
    mdd = float(dd.min())
    # yingyu: tong kou jing -- 2023 dan nian = nav[2023 mo ri]/nav[2022 mo ri] - 1 (same as engine)
    idx = nav.index
    y23 = nav[[str(i).startswith("2023") for i in idx]]
    y22 = nav[[str(i).startswith("2022") for i in idx]]
    if len(y23) and len(y22) and float(y22.iloc[-1]) > 0:
        ret23 = float(y23.iloc[-1] / y22.iloc[-1] - 1.0)
    else:
        ret23 = float("nan")
    return {"cagr": cagr, "sharpe": sharpe, "mdd": mdd, "ret_2023": ret23,
            "n_days": n, "years": years, "final_nav": float(nav.iloc[-1])}


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    nav_df = pd.read_csv(STAGE2_DIR / ARM / "nav_oos.csv")
    nav_df["date"] = nav_df["date"].astype(str)
    nav_df = nav_df.sort_values("date").reset_index(drop=True)
    nav = nav_df.set_index("date")["nav"].astype("float64")
    cash = nav_df.set_index("date")["cash"].astype("float64")
    cash_frac = (cash / nav).clip(0.0, 1.0)

    rep: dict = {"arm": ARM, "oos_window": [C.EVAL_START, C.EVAL_END]}

    # ---------- ① 闲置现金的体量与分布 ----------
    rep["idle_cash"] = {
        "avg_cash_frac": float(cash_frac.mean()),
        "median_cash_frac": float(cash_frac.median()),
        "p90_cash_frac": float(cash_frac.quantile(0.90)),
        "days_cash_gt_50pct": int((cash_frac > 0.50).sum()),
        "days_cash_gt_80pct": int((cash_frac > 0.80).sum()),
        "days_cash_gt_95pct": int((cash_frac > 0.95).sum()),
        "days_cash_100pct": int((cash_frac >= 0.999999).sum()),
        "total_days": int(len(cash_frac)),
        "avg_positions": float(nav_df["n_positions"].mean()),
    }

    # ---------- ② 佣金与整手零钱（从成交台账）----------
    tr = pd.read_csv(STAGE2_DIR / ARM / "trades_oos.csv")
    tr = tr[tr["skipped_reason"].isna() | (tr["skipped_reason"] == "")]
    comm_total = float(tr["commission"].sum())
    years = len(nav) / ANNUAL_DAYS
    rep["friction"] = {
        "n_fills": int(len(tr)),
        "commission_total_yuan": comm_total,
        "commission_annual_drag_pct": comm_total / years / C.INITIAL_CAPITAL * 100.0,
        "note_skipped_rows": "skipped rows are NOT in the trade ledger",
    }

    # ---------- ③ 避险资产的实际收益/波动（同一窗口）----------
    panel = pd.read_csv(C.PANEL_CSV, low_memory=False)
    panel["date"] = panel["date"].astype(str)
    panel["code"] = panel["code"].astype(str).str.zfill(6)
    panel = panel[panel["code"].isin(DEFENSIVES)]
    px = panel.pivot_table(index="date", columns="code", values="close")
    px = px.reindex(nav.index).ffill()
    def_ret = {}
    for code in px.columns:
        s = px[code].astype("float64").dropna()
        if len(s) < 60:
            continue
        r = s.pct_change().dropna()
        def_ret[str(code)] = {
            "cagr": float((s.iloc[-1] / s.iloc[0]) ** (1.0 / years) - 1.0),
            "vol_annual": float(r.std(ddof=1) * np.sqrt(ANNUAL_DAYS)),
            "first": str(s.index[0]), "last": str(s.index[-1]), "n": int(len(s)),
        }
    rep["defensive_assets"] = def_ret

    # ---------- ④ 反事实：闲置现金改投避险资产 ----------
    base = _metrics(nav)
    rep["baseline"] = base
    r_port = nav.pct_change().fillna(0.0)
    c_prev = cash_frac.shift(1).fillna(0.0)
    cf = {}
    for code in list(def_ret):
        s = px[code].astype("float64")
        r_def = s.pct_change().fillna(0.0)
        # 只在「有闲置现金」的日子把闲置部分换成避险资产收益
        r_new = (1.0 - c_prev) * r_port + c_prev * r_def
        nav_new = C.INITIAL_CAPITAL * (1.0 + r_new).cumprod()
        m = _metrics(nav_new)
        cf[str(code)] = {
            "cagr": m["cagr"], "sharpe": m["sharpe"], "mdd": m["mdd"],
            "ret_2023": m["ret_2023"],
            "sharpe_delta_vs_base": m["sharpe"] - base["sharpe"],
            "cagr_delta_vs_base": m["cagr"] - base["cagr"],
        }
    rep["counterfactual_park"] = cf

    # ---------- ⑤ 夏普要达标需要多少年化（用户脚本的独立复核）----------
    vol_rf0 = base["cagr"] / base["sharpe"] if base["sharpe"] else float("nan")
    vol_rf15 = (base["cagr"] - 0.015) / base["sharpe"] if base["sharpe"] else float("nan")
    rep["sharpe_gap"] = {
        "implied_vol_rf0": vol_rf0,
        "implied_vol_rf15": vol_rf15,
        "need_cagr_for_sharpe_090_rf0": 0.90 * vol_rf0,
        "need_cagr_for_sharpe_090_rf15": 0.015 + 0.90 * vol_rf15,
        "need_cagr_for_sharpe_075_rf0": 0.75 * vol_rf0,
        "need_cagr_for_sharpe_075_rf15": 0.015 + 0.75 * vol_rf15,
        "gap_to_090_rf0": 0.90 * vol_rf0 - base["cagr"],
        "gap_to_090_rf15": 0.015 + 0.90 * vol_rf15 - base["cagr"],
    }

    out = OUT_DIR / "idle_cash_drag_report.json"
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    print("[probe] 报告落盘：%s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
