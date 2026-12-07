#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2.5 · arm3 门控逐层归因 ＋ 避险停泊 ＋ V2 同口径对照。

用法（服务器，ql env）：
    python manu/etf_rotation/v5/arms/attribution.py

🔴 **只改执行层**：模型主干 = arm3（max_depth=2 极浅 LightGBM，特征集 = arm1 的 8 个），
   树结构 / 特征集 / 信号日**一律不动**（用户 2026-12-04 拍板）。
🔴 **盲段**：只跑 2019-01-01~2023-12-31（config_v5.FORBIDDEN_FROM 之前）。
🔴 **产物**：<RESULTS_ROOT>/v5/stage25/（禁落 /tmp）。

逐层叠加（STAGE25_GATE_LAYERS）：
    L0 none                    无门控
    L1 ma60                    + MA60 趋势门控（只拦新买入）
    L2 ma60_low_snr            + 低信噪比避险开关
    L3 ma60_low_snr_qdii       + QDII 溢价熔断（0.8%）
    L4 ma60_low_snr_qdii_park  + 避险停泊（权益缺口 → 趋势向上的国债/黄金）
补充实验：
    S1 sell_below_ma60_park    L4 + **持仓也受 MA60 约束**（跌破即卖 ⇒ 卖出所得停泊避险）
    V2CALIB                    L4 在 **V2 同口径**（连续权重 + 单边 1.5bp、无整手、无佣金）下的对照
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import config_v5 as C  # noqa: E402
from arms.walkforward import GatePolicy, run_walkforward  # noqa: E402
from execution.fill import EngineConfig, run_backtest  # noqa: E402
from report.render_stage25 import render  # noqa: E402

#: 阶段 2.5 的输出根（禁落 /tmp）
STAGE25_DIR = C.V5_RESULTS_ROOT / "stage25"


def _layers() -> list:
    """按 config_v5.STAGE25_GATE_LAYERS 的层序逐层叠加门控。"""
    table = {
        "none": {"ma60": False, "low_snr": False, "qdii": False},
        "ma60": {"ma60": True, "low_snr": False, "qdii": False},
        "ma60_low_snr": {"ma60": True, "low_snr": True, "qdii": False},
        "ma60_low_snr_qdii": {"ma60": True, "low_snr": True, "qdii": True},
        "ma60_low_snr_qdii_park": {"ma60": True, "low_snr": True, "qdii": True,
                                  "parking": True},
    }
    out = []
    for name in C.STAGE25_GATE_LAYERS:
        if name not in table:
            raise ValueError("🔴 未登记的门控层：%s" % name)
        out.append(GatePolicy(name=name, **table[name]))
    return out


def _engine_for(policy, v2_caliber: bool = False):
    """按门控策略 ＋ 摩擦口径造撮合引擎。"""
    if v2_caliber:
        cfg = EngineConfig(
            lot_size=max(1, int(C.V2_COMPARABLE_LOT_SIZE)),
            commission_min=0.0 if not C.V2_COMPARABLE_COMMISSION else C.COMMISSION_MIN,
            commission_rate=0.0 if not C.V2_COMPARABLE_COMMISSION else C.COMMISSION_RATE,
            slippage_bp=float(C.V2_COMPARABLE_SLIPPAGE_BP),
            min_trade_amount=0.0,
            apply_gates=True,
            apply_ma60=policy.ma60,
            apply_qdii=policy.qdii,
            qdii_premium_halt_threshold=policy.qdii_threshold,
        )
    else:
        cfg = EngineConfig(
            apply_gates=True,
            apply_ma60=policy.ma60,
            apply_qdii=policy.qdii,
            qdii_premium_halt_threshold=policy.qdii_threshold,
        )
    return lambda t, f: run_backtest(t, f, cfg), cfg


def _capital_flow(res: dict) -> dict:
    """资金去向：目标层（权益/避险/闲置现金/门控缺口）＋ 引擎层（真实现金占比）。"""
    audit = res.get("selection_audit") or {}
    gdf = pd.DataFrame(list(audit.values())) if audit else pd.DataFrame()
    nav = res.get("nav_oos")
    out = {
        "n_rebalances": int(len(gdf)),
        "mean_equity_weight": float(gdf["equity_weight"].mean()) if len(gdf) else float("nan"),
        "mean_defensive_weight": float(gdf["defensive_weight"].mean()) if len(gdf) else float("nan"),
        "mean_idle_cash_weight": float(gdf["idle_cash_weight"].mean()) if len(gdf) else float("nan"),
        "mean_gate_freed_weight": float(gdf["gate_freed_weight"].mean()) if len(gdf) else float("nan"),
        "total_parked_weight": float(gdf["parked_weight"].sum()) if len(gdf) else 0.0,
        "n_rebalances_with_parking": int((gdf["parked_weight"] > 0).sum()) if len(gdf) else 0,
        "n_rebalances_all_cash": int((gdf["equity_weight"] <= 1e-9).sum()) if len(gdf) else 0,
    }
    if nav is not None and len(nav):
        n = pd.to_numeric(nav["nav"], errors="coerce")
        c = pd.to_numeric(nav["cash"], errors="coerce")
        ratio = (c / n).replace([np.inf, -np.inf], np.nan).dropna()
        out["engine_mean_cash_ratio"] = float(ratio.mean()) if len(ratio) else float("nan")
        held = nav[pd.to_numeric(nav["n_positions"], errors="coerce") > 0]
        if len(held):
            rr = (pd.to_numeric(held["cash"], errors="coerce")
                  / pd.to_numeric(held["nav"], errors="coerce"))
            rr = rr.replace([np.inf, -np.inf], np.nan).dropna()
            out["engine_mean_cash_ratio_held"] = float(rr.mean()) if len(rr) else float("nan")
    return out


def _premium_proxy_quality(feat: pd.DataFrame) -> pd.DataFrame:
    """折溢价代理的**数据质量体检**：close/nav 的中位数比。

    🔴 若 nav 取的是**累计净值**而非单位净值 ⇒ close/nav 恒等于 1/(1+累计分红) 附近，
       「折溢价」测的根本不是溢价。|median(close/nav) − 1| > 2% ⇒ 该标的折溢价口径**失真**。
    """
    f = feat.copy()
    f["close"] = pd.to_numeric(f["close"], errors="coerce")
    f["nav"] = pd.to_numeric(f["nav"], errors="coerce")
    f = f[f["nav"] > 0]
    parts = []
    for code, g in f.groupby("code", sort=False):
        ratio = (g["close"] / g["nav"]).replace([np.inf, -np.inf], np.nan).dropna()
        if not len(ratio):
            continue
        parts.append({"code": code, "n": int(len(ratio)),
                      "median_close_over_nav": float(ratio.median())})
    out = pd.DataFrame(parts)
    out["abs_dev"] = (out["median_close_over_nav"] - 1.0).abs()
    out["premium_proxy_ok"] = out["abs_dev"] <= 0.02
    return out.sort_values("abs_dev", ascending=False).reset_index(drop=True)


def _friction_recompute(metrics: dict) -> dict:
    """独立复算用户给的摩擦拖累脚本（只用实测数重算，不引用其结论）。"""
    n_days = int(metrics.get("n_days", 0) or 0)
    years = n_days / 252.0 if n_days else float("nan")
    fills = int(metrics.get("n_trades", 0) or 0)
    min_comm_total = fills * C.COMMISSION_MIN
    cagr = float(metrics.get("cagr", float("nan")))
    sharpe = float(metrics.get("sharpe", float("nan")))
    if not sharpe or sharpe != sharpe:
        return {"years": years, "n_fills": fills, "min_commission_total_yuan": min_comm_total}
    return {
        "years": years,
        "n_fills": fills,
        "min_commission_total_yuan": min_comm_total,
        "commission_drag_annual_pct": (min_comm_total / years) / C.INITIAL_CAPITAL * 100.0,
        "implied_vol_rf0_pct": cagr / sharpe * 100.0,
        "required_cagr_for_sharpe_090_rf0_pct": 0.90 * cagr / sharpe * 100.0,
        "gap_cagr_pct": (0.90 * cagr / sharpe - cagr) * 100.0,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 阶段 2.5 门控归因")
    ap.add_argument("--features", default=None)
    ap.add_argument("--arm", default="arm3", help="主干模型臂（用户拍板 arm3）")
    ap.add_argument("--top-k", type=int, default=None)
    ap.add_argument("--out-dir", default=None)
    args = ap.parse_args(argv)

    fpath = Path(args.features) if args.features else C.FEATURES_CSV
    if not fpath.is_file():
        raise FileNotFoundError("🔴 特征表不存在：%s" % fpath)
    out_dir = Path(args.out_dir) if args.out_dir else STAGE25_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    feat = pd.read_csv(fpath, dtype={"code": str})
    feat["date"] = feat["date"].astype(str)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    n_all = len(feat)
    feat = feat[feat["date"] < C.FORBIDDEN_FROM].copy()
    print("[stage25] 特征表 %s：全量 %d 行 → 裁掉单盲段(>=%s) 后 %d 行 / %d 只 / %s→%s"
          % (fpath, n_all, C.FORBIDDEN_FROM, len(feat), feat["code"].nunique(),
             feat["date"].min(), feat["date"].max()), flush=True)

    pq = _premium_proxy_quality(feat)
    pq.to_csv(out_dir / "premium_proxy_quality.csv", index=False)
    n_bad = int((~pq["premium_proxy_ok"]).sum())
    print("[stage25] 折溢价代理体检：%d/%d 只标的 close/nav 中位数偏离 1 超过 2%%"
          % (n_bad, len(pq)), flush=True)

    rows = []
    audits = []

    def _record(label, caliber, res, engine_cfg):
        m = res["oos_metrics"]
        gs = m.get("gate_stats") or {}
        cf = _capital_flow(res)
        rows.append({
            "layer": label,
            "caliber": caliber,
            "cagr": m.get("cagr"),
            "sharpe": m.get("sharpe"),
            "mdd": m.get("mdd"),
            "ret_2023": m.get("ret_2023"),
            "turnover_one_side_annual": m.get("turnover_one_side_annual"),
            "turnover_two_side_annual": m.get("turnover_two_side_annual"),
            "n_trades": m.get("n_trades"),
            "n_skipped_small": m.get("n_skipped_small"),
            "n_days": m.get("n_days"),
            "n_low_snr": gs.get("n_low_snr"),
            "n_ma60_blocked": gs.get("n_ma60_blocked_total"),
            "n_qdii_blocked": gs.get("n_qdii_blocked_total"),
            "n_ma60_forced_sell": gs.get("n_ma60_forced_sell_total"),
            "mean_equity_weight": cf.get("mean_equity_weight"),
            "mean_defensive_weight": cf.get("mean_defensive_weight"),
            "mean_idle_cash_weight": cf.get("mean_idle_cash_weight"),
            "mean_gate_freed_weight": cf.get("mean_gate_freed_weight"),
            "total_parked_weight": cf.get("total_parked_weight"),
            "n_rebalances_with_parking": cf.get("n_rebalances_with_parking"),
            "n_rebalances_all_cash": cf.get("n_rebalances_all_cash"),
            "engine_mean_cash_ratio": cf.get("engine_mean_cash_ratio"),
            "engine_mean_cash_ratio_held": cf.get("engine_mean_cash_ratio_held"),
            "total_commission": (m.get("engine_metrics") or {}).get("total_commission"),
            "final_nav": (m.get("engine_metrics") or {}).get("final_nav"),
            "slippage_bp": engine_cfg.slippage_bp,
            "lot_size": engine_cfg.lot_size,
            "commission_min": engine_cfg.commission_min,
            "min_trade_amount": engine_cfg.min_trade_amount,
        })
        audit = res.get("selection_audit") or {}
        if audit:
            adf = pd.DataFrame(list(audit.values()))
            adf.insert(0, "layer", label)
            audits.append(adf)
        print("[stage25] %-26s %-14s 夏普=%.4f 年化=%.4f MDD=%.4f 2023=%.4f 双边换手=%.2f"
              % (label, caliber, m.get("sharpe", float("nan")), m.get("cagr", float("nan")),
                 m.get("mdd", float("nan")), m.get("ret_2023", float("nan")),
                 m.get("turnover_two_side_annual", float("nan"))), flush=True)

    policies = _layers()
    results = {}
    for pol in policies:
        print("[stage25] === 跑 %s ===" % pol.name, flush=True)
        eng, cfg = _engine_for(pol)
        res = run_walkforward(args.arm, feat, out_dir=out_dir / pol.name,
                              engine=eng, top_k=args.top_k, policy=pol)
        results[pol.name] = res
        _record(pol.name, "real_friction", res, cfg)

    s1 = GatePolicy(name="s1_sell_below_ma60_park", ma60=True, low_snr=True, qdii=True,
                    parking=True, sell_below_ma60=True)
    print("[stage25] === 跑 %s ===" % s1.name, flush=True)
    eng, cfg = _engine_for(s1)
    res = run_walkforward(args.arm, feat, out_dir=out_dir / s1.name, engine=eng,
                          top_k=args.top_k, policy=s1)
    results[s1.name] = res
    _record(s1.name, "real_friction", res, cfg)

    # ---- 补充实验 S2：**去掉 MA60**（留 LOW_SNR + QDII + 停泊）——
    #    「哪道门控在真赚钱」的留一法检验（用户：量化每道门控到底贡献多少）
    s2 = GatePolicy(name="s2_no_ma60", ma60=False, low_snr=True, qdii=True, parking=True)
    print("[stage25] === 跑 %s ===" % s2.name, flush=True)
    eng, cfg = _engine_for(s2)
    res = run_walkforward(args.arm, feat, out_dir=out_dir / s2.name, engine=eng,
                          top_k=args.top_k, policy=s2)
    results[s2.name] = res
    _record(s2.name, "real_friction", res, cfg)

    l4 = policies[-1]
    print("[stage25] === 跑 V2 同口径对照（基于 %s）===" % l4.name, flush=True)
    eng, cfg = _engine_for(l4, v2_caliber=True)
    res = run_walkforward(args.arm, feat, out_dir=out_dir / "v2_caliber", engine=eng,
                          top_k=args.top_k, policy=l4)
    results["v2_caliber"] = res
    _record("v2_caliber", "v2_comparable", res, cfg)

    df = pd.DataFrame(rows)
    df.to_csv(out_dir / "stage25_summary.csv", index=False)
    if audits:
        pd.concat(audits, ignore_index=True).to_csv(out_dir / "stage25_gate_audit.csv", index=False)

    l4_row = df[df["layer"] == l4.name].iloc[0].to_dict()
    fr = _friction_recompute(l4_row)
    with (out_dir / "friction_recompute.json").open("w") as fh:
        json.dump(fr, fh, ensure_ascii=False, indent=2)
    print("[stage25] 摩擦拖累独立复算：%s" % json.dumps(fr, ensure_ascii=False), flush=True)

    path = render(out_dir / "stage25_summary.csv", out_dir)
    print("[stage25] 报告：%s" % path, flush=True)

    print("[stage25] 完成，产物目录：%s" % out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
