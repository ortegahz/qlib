#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2 · 模块 B 自测（撮合口径逐条核对）。

在**服务器**上跑（host 无 pandas）：
    python manu/etf_rotation/v5/execution/_selftest.py
产物落 <RESULTS_ROOT>/v5/stage2/_selftest_backtest/（🔴 禁落 /tmp）。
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

from fill import run_backtest  # noqa: E402
from gates import MarketStateTracker  # noqa: E402

PANEL = C.DATASET_ROOT / "v5" / "etf_native_panel.csv"
OUT_DIR = C.STAGE2_RESULTS_DIR / "_selftest_backtest"


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rep = {}

    feat = pd.read_csv(PANEL, dtype={"code": str})
    feat["date"] = feat["date"].astype(str)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    # 🔴 阶段 1 面板**没有**门控列（那是模块 A 的产物）⇒ 这里按 config 派生
    feat["is_qdii"] = [C.is_qdii(c) for c in feat["code"]]
    feat["is_defensive"] = [C.is_defensive(t) for t in feat["track"].fillna("")]
    feat = feat.sort_values(["code", "date"]).reset_index(drop=True)
    ma60 = feat.groupby("code", sort=False)["close"].transform(
        lambda s: s.rolling(C.MA_GATE_WINDOW, min_periods=C.MA_GATE_WINDOW).mean()
    )
    feat["ma60"] = ma60
    feat["above_ma60"] = (feat["close"] > ma60).where(ma60.notna())
    print("[selftest] 面板 %d 行 / %d 只（派生 is_qdii/is_defensive/above_ma60）"
          % (len(feat), feat["code"].nunique()))

    # ---------- 1) 合成 targets：3 只沪市宽基等权，每 20 交易日调一次 ----------
    picks = ["510300", "510500", "512880"]
    sub = feat[(feat["code"].isin(picks)) & (feat["date"] >= "2019-01-01")
               & (feat["date"] <= "2023-12-31")]
    dates = sorted(set(sub["date"]))
    sig_dates = dates[:: C.REBALANCE_EVERY_N_DAYS]
    rows = []
    for d in sig_dates:
        for c in picks:
            rows.append({"signal_date": d, "code": c, "weight": 1.0 / len(picks)})
    targets = pd.DataFrame(rows)
    print("[selftest] 合成信号日 %d 个（%s → %s）" % (len(sig_dates), sig_dates[0], sig_dates[-1]))

    res = run_backtest(targets, feat)
    nav, trades, reb = res.nav, res.trades, res.rebalances

    # ---------- 2) 净值恒等式 ----------
    ident = (nav["nav"] - (nav["cash"] + nav["position_value"])).abs().max()
    rep["nav_identity_max_abs_err"] = float(ident)
    rep["nav_first"] = float(nav["nav"].iloc[0])
    rep["nav_last"] = float(nav["nav"].iloc[-1])
    rep["n_days"] = int(len(nav))
    print("[selftest] nav 恒等式最大误差 = %.3e" % ident)
    print(nav.head(3).to_string(index=False))
    print(nav.tail(3).to_string(index=False))

    # ---------- 3) 摩擦逐笔核对（1 买 + 1 卖）----------
    ex = trades[trades["skipped_reason"].fillna("") == ""]
    buys = ex[ex["side"] == "buy"]
    sells = ex[ex["side"] == "sell"]
    show = []
    for label, df in (("买", buys), ("卖", sells)):
        if len(df):
            r = df.iloc[0]
            manual_comm = max(C.COMMISSION_MIN, float(r["amount"]) * C.COMMISSION_RATE)
            show.append({
                "kind": label,
                "signal_date": r["signal_date"],
                "exec_date": r["exec_date"],
                "code": r["code"],
                "shares": int(r["shares"]),
                "price": float(r["price"]),
                "amount": float(r["amount"]),
                "commission": float(r["commission"]),
                "commission_manual": manual_comm,
                "commission_err": abs(float(r["commission"]) - manual_comm),
                "shares_multiple_of_lot": int(r["shares"]) % C.LOT_SIZE == 0,
                "amount_lt_2500": float(r["amount"]) < C.MIN_TRADE_AMOUNT,
            })
    rep["friction_samples"] = show
    print("[selftest] 摩擦样例：")
    print(json.dumps(show, ensure_ascii=False, indent=1))

    # 滑点方向核对：买价 > 当日 open，卖价 < 当日 open
    px = feat.set_index(["date", "code"])["open"].to_dict()
    slip_ok = True
    for r in ex.to_dict("records"):
        ref = px.get((r["exec_date"], r["code"]))
        if ref is None or (isinstance(ref, float) and np.isnan(ref)):
            continue
        if r["side"] == "buy" and not (float(r["price"]) > float(ref)):
            slip_ok = False
        if r["side"] == "sell" and not (float(r["price"]) < float(ref)):
            slip_ok = False
    rep["slippage_direction_ok"] = bool(slip_ok)
    print("[selftest] 滑点方向核对 = %s" % slip_ok)

    # ---------- 4) 2500 元微调跳过 ----------
    small = trades[trades["skipped_reason"].fillna("") == "below_min_trade_amount"]
    rep["n_skipped_small"] = int(len(small))
    rep["skipped_small_all_below_2500"] = bool(
        (small["amount"] < C.MIN_TRADE_AMOUNT).all() if len(small) else True
    )
    print("[selftest] 因 <2500 元被跳过 %d 笔；全部 <2500 元 = %s"
          % (len(small), rep["skipped_small_all_below_2500"]))
    if len(small):
        print(small[["signal_date", "exec_date", "code", "side", "amount", "skipped_reason"]]
              .head(5).to_string(index=False))

    # ---------- 5) 指标自洽（独立手算）----------
    navv = nav["nav"].astype(float)
    rets = navv.pct_change().dropna()
    cagr_m = float((navv.iloc[-1] / navv.iloc[0]) ** (252.0 / len(navv)) - 1.0)
    sharpe_m = float(rets.mean() / rets.std(ddof=1) * np.sqrt(252.0))
    mdd_m = float((navv / navv.cummax() - 1.0).min())
    idx = nav.set_index("date")["nav"].astype(float)
    y23, y22 = idx[idx.index.str.startswith("2023")], idx[idx.index.str.startswith("2022")]
    r23_m = float(y23.iloc[-1] / y22.iloc[-1] - 1.0)
    two = float(reb["turnover_two_side"].sum())
    t1_m = two * C.TURNOVER_ONE_SIDE_FACTOR * (252.0 / C.REBALANCE_EVERY_N_DAYS)
    t2_m = two * (252.0 / C.REBALANCE_EVERY_N_DAYS)
    rep["metric_crosscheck"] = {
        "cagr": [res.metrics["cagr"], cagr_m, abs(res.metrics["cagr"] - cagr_m)],
        "sharpe": [res.metrics["sharpe"], sharpe_m, abs(res.metrics["sharpe"] - sharpe_m)],
        "mdd": [res.metrics["mdd"], mdd_m, abs(res.metrics["mdd"] - mdd_m)],
        "ret_2023": [res.metrics["ret_2023"], r23_m, abs(res.metrics["ret_2023"] - r23_m)],
        "turnover_one_side_annual": [res.metrics["turnover_one_side_annual"], t1_m,
                                     abs(res.metrics["turnover_one_side_annual"] - t1_m)],
        "turnover_two_side_annual": [res.metrics["turnover_two_side_annual"], t2_m,
                                     abs(res.metrics["turnover_two_side_annual"] - t2_m)],
    }
    rep["metrics"] = {k: (float(v) if isinstance(v, (int, float, np.floating)) else v)
                      for k, v in res.metrics.items()}
    print("[selftest] 指标自洽（引擎 vs 手算）：")
    print(json.dumps(rep["metric_crosscheck"], ensure_ascii=False, indent=1))

    # ---------- 6) market_state：宽度/分化度/低信噪比 ----------
    tracker = MarketStateTracker(feat)
    lows, states = 0, []
    for d in sig_dates:
        day = feat[feat["date"] == d]
        sc = pd.Series(np.linspace(0.0, 1.0, len(day)), index=day["code"].values)
        st = tracker.update(d, sc)
        states.append(st)
        lows += int(st["low_snr"])
    bs = [s["breadth"] for s in states if not np.isnan(s["breadth"])]
    rep["market_state"] = {
        "n_signal_days": len(states),
        "n_low_snr": lows,
        "breadth_min": float(min(bs)) if bs else None,
        "breadth_median": float(np.median(bs)) if bs else None,
        "breadth_max": float(max(bs)) if bs else None,
        "n_with_threshold": int(sum(1 for s in states if not np.isnan(s["dispersion_threshold"]))),
        "equity_caps_seen": sorted({s["equity_cap"] for s in states}),
        "hold_buffers_seen": sorted({s["hold_buffer"] for s in states}),
    }
    print("[selftest] market_state：")
    print(json.dumps(rep["market_state"], ensure_ascii=False, indent=1))

    # ---------- 7) 盲段隔离 ----------
    rep["max_date_used"] = str(nav["date"].max())
    rep["forbid_from"] = str(C.FORBIDDEN_FROM)
    rep["no_blind_segment"] = bool(str(nav["date"].max()) < str(C.FORBIDDEN_FROM))
    print("[selftest] 用到的最晚日期 = %s（禁线 %s）⇒ 未碰盲段 = %s"
          % (rep["max_date_used"], rep["forbid_from"], rep["no_blind_segment"]))

    # ---------- 8) 门控真触发（MA60 / QDII 溢价熔断 / 避险资产豁免）----------
    def _probe(code: str, date: str, prem_override=None):
        f2 = feat.copy()
        if prem_override is not None:
            f2["prem_used"] = np.where(f2["code"] == code, prem_override, 0.0)
        tg = pd.DataFrame([{"signal_date": date, "code": code, "weight": 0.5}])
        r = run_backtest(tg, f2)
        t = r.trades
        if len(t) == 0:
            return {"reason": "(无交易行)"}
        row = t.iloc[0]
        return {
            "side": str(row["side"]),
            "shares": int(row["shares"]),
            "amount": float(row["amount"]),
            "reason": str(row["skipped_reason"]),
        }

    # above_ma60 是 object dtype（含 NaN）⇒ 用 == True / == False 做 NaN 安全比较
    win = (feat["date"] >= "2019-01-01") & (feat["date"] <= "2023-12-31")
    probes = {}

    q = feat[(feat["code"] == "513100") & (feat["above_ma60"] == True) & win]  # noqa: E712
    if len(q):
        d0 = str(q.sort_values("date").iloc[0]["date"])
        probes["qdii_premium_halt"] = {
            "code": "513100", "date": d0,
            "result": _probe("513100", d0, prem_override=0.03),
        }

    e = feat[(feat["code"] == "512880") & (feat["above_ma60"] == False) & win]  # noqa: E712
    if len(e):
        d1 = str(e.sort_values("date").iloc[0]["date"])
        probes["ma60_gate"] = {"code": "512880", "date": d1, "result": _probe("512880", d1)}

    g = feat[(feat["code"] == "518880") & (feat["above_ma60"] == False) & win]  # noqa: E712
    if len(g):
        d2 = str(g.sort_values("date").iloc[0]["date"])
        probes["defensive_exempt"] = {
            "code": "518880", "date": d2, "result": _probe("518880", d2),
        }

    rep["gate_probes"] = probes
    print("[selftest] 门控探针：")
    print(json.dumps(probes, ensure_ascii=False, indent=1))

    out = OUT_DIR / "selftest_report.json"
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    nav.to_csv(OUT_DIR / "selftest_nav.csv", index=False)
    trades.to_csv(OUT_DIR / "selftest_trades.csv", index=False)
    print("[selftest] 报告落盘：%s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
