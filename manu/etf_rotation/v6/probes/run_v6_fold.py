#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V6 · 五折 OOS（2019-01-01~2023-12-31）＋ 阈值标定 runner。

用法（服务器，ql env）：
    /home/huangzhe/anaconda3/envs/ql/bin/python manu/etf_rotation/v6/probes/run_v6_fold.py

🔴 产物只落 <RESULTS_ROOT>/v6/fold/。
🔴 只读：V5 特征表 features_daily.csv、成分表 etf_holdings.csv、V5 阶段 4 冻结件（对照比对）。
🔴 单盲段：2024-01-01 起一律裁掉（与 V5 阶段 2/4 同口径）。
🔴 标定纪律：阈值选参只用本 5 折；结果全网格并排披露（不许只报赢家）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V6_DIR = _HERE.parents[1]
_V5_DIR = _V6_DIR.parent / "v5"
for _p in (str(_V6_DIR), str(_V5_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config_v5 as C5  # noqa: E402
import config_v6 as C6  # noqa: E402
from arms.unseal import final_policy, make_engine  # noqa: E402
from v6_select import SimilarityPolicy  # noqa: E402
from v6_similarity import SimilarityProvider  # noqa: E402
from v6_walkforward import run_walkforward_v6  # noqa: E402


def _fmt(v, nd=4):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    return "nan" if x != x else ("%.*f" % (nd, x))


def _nav_diff(a, b) -> dict:
    """两条净值序列逐日比对（只读）。"""
    if a is None or b is None or len(a) == 0 or len(b) == 0:
        return {"available": False, "reason": "净值为空"}
    x = a.copy()
    y = b.copy()
    x["date"] = x["date"].astype(str)
    y["date"] = y["date"].astype(str)
    m = x[["date", "nav"]].merge(y[["date", "nav"]], on="date", how="inner",
                                 suffixes=("_ref", "_new"))
    if m.empty:
        return {"available": False, "reason": "无重叠日期"}
    d = (pd.to_numeric(m["nav_ref"], errors="coerce")
         - pd.to_numeric(m["nav_new"], errors="coerce")).abs()
    return {"available": True, "n_overlap_days": int(len(m)),
            "ref_first": str(m["date"].iloc[0]), "ref_last": str(m["date"].iloc[-1]),
            "max_abs_nav_diff": float(d.max()), "mean_abs_nav_diff": float(d.mean()),
            "identical": bool(float(d.max()) < 1e-6)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V6 五折 OOS + 阈值标定")
    ap.add_argument("--features", default=None)
    ap.add_argument("--holdings", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--top-k", type=int, default=None)
    ap.add_argument("--skip-grid", action="store_true", help="只跑 control + 默认阈值（调试用）")
    args = ap.parse_args(argv)

    fpath = Path(args.features) if args.features else C6.V5_FEATURES_CSV
    if not fpath.is_file():
        raise FileNotFoundError("🔴 特征表不存在：%s" % fpath)
    out_dir = Path(args.out_dir) if args.out_dir else C6.V6_FOLD_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    feat = pd.read_csv(fpath, dtype={"code": str})
    feat["date"] = feat["date"].astype(str)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    n_all = len(feat)
    feat = feat[feat["date"] < C5.FORBIDDEN_FROM].copy()
    print("[v6fold] 特征表 %s：全量 %d 行 → 裁掉单盲段(>=%s) 后 %d 行 / %d 只 / %s→%s"
          % (fpath, n_all, C5.FORBIDDEN_FROM, len(feat), feat["code"].nunique(),
             feat["date"].min(), feat["date"].max()), flush=True)

    prov = SimilarityProvider(feat, holdings_path=args.holdings)
    cov = prov.coverage(sorted(feat["code"].unique()))
    print("[v6fold] 成分覆盖：%d/%d 只；缺 %s；快照日期 %s"
          % (cov["n_with_holdings"], cov["n_codes"], cov["missing"],
             cov["holdings_meta"].get("fetch_dates")), flush=True)

    arm = C6.FINAL_MODEL_ARM
    pol = final_policy("final_locked", C5.FINAL_CASH_PARKING)
    engine, cfg = make_engine(pol)
    top_k = int(args.top_k or C6.FINAL_TOP_K)

    specs = [("control", None)]
    grid = list(C6.SIMILARITY_GRID) if not args.skip_grid else [C6.SIMILARITY_GRID[0]]
    for ov, co in grid:
        tag = "v6_ov%02d_co%02d" % (int(round(ov * 100)), int(round(co * 100)))
        specs.append((tag, SimilarityPolicy(name=tag, enabled=True,
                                            overlap_threshold=ov, corr_threshold=co)))
    if not args.skip_grid:
        ov, co = C6.SIMILARITY_GRID[0]
        specs.append(("v6_ov%02d_co%02d_noforce" % (int(round(ov * 100)), int(round(co * 100))),
                      SimilarityPolicy(name="noforce", enabled=True, overlap_threshold=ov,
                                       corr_threshold=co, force_sell_held_conflict=False)))

    rows = []
    results = {}
    for tag, sp in specs:
        print("[v6fold] === 跑 %s ===" % tag, flush=True)
        res = run_walkforward_v6(arm, feat, out_dir=out_dir / tag, engine=engine,
                                 top_k=top_k, policy=pol,
                                 sim_provider=(prov if sp is not None else None),
                                 sim_policy=sp)
        results[tag] = res
        m = res["oos_metrics"]
        gs = m.get("gate_stats") or {}
        ss = m.get("sim_stats") or {}
        rows.append({
            "tag": tag, "arm": arm, "top_k": top_k,
            "sim_enabled": bool(sp is not None and sp.enabled),
            "overlap_threshold": (sp.overlap_threshold if sp is not None else None),
            "corr_threshold": (sp.corr_threshold if sp is not None else None),
            "force_sell_held_conflict": (sp.force_sell_held_conflict if sp is not None else None),
            "cagr": m.get("cagr"), "sharpe": m.get("sharpe"), "mdd": m.get("mdd"),
            "ret_2023": m.get("ret_2023"),
            "turnover_two_side_annual": m.get("turnover_two_side_annual"),
            "n_trades": m.get("n_trades"), "n_skipped_small": m.get("n_skipped_small"),
            "n_days": m.get("n_days"), "n_folds": m.get("n_folds"),
            "avg_selected": gs.get("avg_selected"),
            "n_low_snr": gs.get("n_low_snr"),
            "n_qdii_blocked_total": gs.get("n_qdii_blocked_total"),
            "mean_idle_cash_weight": gs.get("mean_idle_cash_weight"),
            "total_commission": (m.get("engine_metrics") or {}).get("total_commission"),
            "final_nav": (m.get("engine_metrics") or {}).get("final_nav"),
            "sim_blocked_total": ss.get("sim_blocked_total"),
            "sim_unverifiable_blocked_total": ss.get("sim_unverifiable_blocked_total"),
            "sim_defensive_blocked_total": ss.get("sim_defensive_blocked_total"),
            "sim_held_conflict_sold_total": ss.get("sim_held_conflict_sold_total"),
            "total_conflict_pairs_in_targets": ss.get("total_conflict_pairs_in_targets"),
            "n_rebalances_with_conflict_pairs": ss.get("n_rebalances_with_conflict_pairs"),
            "mean_selected_max_corr": ss.get("mean_selected_max_corr"),
            "max_selected_max_corr": ss.get("max_selected_max_corr"),
            "mean_selected_max_overlap": ss.get("mean_selected_max_overlap"),
            "max_selected_max_overlap": ss.get("max_selected_max_overlap"),
            "out_dir": str(out_dir / tag),
        })
        print("[v6fold] %-22s 夏普=%s 年化=%s MDD=%s 2023=%s 双边换手=%s 成交=%s 席=%s 拦=%s 冲突对=%s"
              % (tag, _fmt(m.get("sharpe")), _fmt(m.get("cagr")), _fmt(m.get("mdd")),
                 _fmt(m.get("ret_2023")), _fmt(m.get("turnover_two_side_annual"), 2),
                 m.get("n_trades"), _fmt(gs.get("avg_selected"), 2),
                 ss.get("sim_blocked_total"), ss.get("total_conflict_pairs_in_targets")),
              flush=True)

    df = pd.DataFrame(rows)
    df.to_csv(out_dir / "fold_summary.csv", index=False)

    ctrl_vs_v5 = {"available": False, "reason": "未找到 V5 阶段 4 冻结件"}
    ref = C6.V5_STAGE4_REF_NAV
    if ref.is_file() and "control" in results:
        ref_nav = pd.read_csv(ref, dtype={"date": str})
        ctrl_vs_v5 = _nav_diff(ref_nav, results["control"]["nav_oos"])
        ctrl_vs_v5["ref_file"] = str(ref)

    ctrl = df[df["tag"] == "control"].iloc[0] if (df["tag"] == "control").any() else None
    chosen = None
    decisions = []
    if ctrl is not None:
        c_sh = float(ctrl["sharpe"])
        c_corr = ctrl.get("mean_selected_max_corr")
        for ov, co in grid:
            tag = "v6_ov%02d_co%02d" % (int(round(ov * 100)), int(round(co * 100)))
            r = df[df["tag"] == tag]
            if not len(r):
                continue
            r = r.iloc[0]
            seat_ok = (r["avg_selected"] is not None
                       and float(r["avg_selected"]) >= C6.CALIB_MIN_AVG_SELECTED)
            sh_ok = float(r["sharpe"]) >= (c_sh - C6.CALIB_MAX_SHARPE_DROP)
            corr_red = None
            if r.get("mean_selected_max_corr") is not None and c_corr is not None \
                    and not (isinstance(c_corr, float) and c_corr != c_corr):
                corr_red = float(c_corr) - float(r["mean_selected_max_corr"])
            conf_zero = (r.get("total_conflict_pairs_in_targets") or 0) == 0
            div_ok = bool(conf_zero or (corr_red is not None
                                        and corr_red >= C6.CALIB_MIN_CORR_REDUCTION))
            decisions.append({"tag": tag, "overlap": ov, "corr": co,
                              "avg_selected": r["avg_selected"], "sharpe": r["sharpe"],
                              "seat_ok": bool(seat_ok), "sharpe_ok": bool(sh_ok),
                              "corr_reduction": corr_red,
                              "conflict_pairs": r.get("total_conflict_pairs_in_targets"),
                              "div_ok": bool(div_ok),
                              "accept": bool(seat_ok and sh_ok and div_ok)})
            if chosen is None and seat_ok and sh_ok and div_ok:
                chosen = {"tag": tag, "overlap": ov, "corr": co}

    summary = {
        "features_csv": str(fpath), "holdings_csv": str(C6.ETF_HOLDINGS_CSV),
        "coverage": cov,
        "engine_config": {
            "initial_capital": cfg.initial_capital, "lot_size": cfg.lot_size,
            "commission_min": cfg.commission_min, "commission_rate": cfg.commission_rate,
            "slippage_bp": cfg.slippage_bp, "min_trade_amount": cfg.min_trade_amount,
            "forbid_from": cfg.forbid_from, "cash_yield_annual": cfg.cash_yield_annual,
            "start_from": cfg.start_from},
        "policy": pol.__dict__, "arm": arm, "top_k": top_k,
        "grid": [list(g) for g in grid],
        "calib_rule": {"min_avg_selected": C6.CALIB_MIN_AVG_SELECTED,
                       "max_sharpe_drop": C6.CALIB_MAX_SHARPE_DROP,
                       "min_corr_reduction": C6.CALIB_MIN_CORR_REDUCTION},
        "rows": rows, "decisions": decisions, "chosen": chosen,
        "control_vs_v5_stage4": ctrl_vs_v5,
    }
    (out_dir / "fold_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    L = []
    L.append("# V6 五折 OOS（2019-01-01~2023-12-31）＋ 阈值标定")
    L.append("")
    L.append("- 特征表：%s（裁掉 >= %s）" % (fpath, C5.FORBIDDEN_FROM))
    L.append("- 成分表：%s（快照日期 %s；覆盖 %d/%d 只；缺 %s）"
             % (C6.ETF_HOLDINGS_CSV, cov["holdings_meta"].get("fetch_dates"),
                cov["n_with_holdings"], cov["n_codes"], cov["missing"]))
    L.append("- 锁定配置：%s + S2（无 MA60 / LOW_SNR / QDII %.1f%% / parking / cash_parking=off）"
             % (arm, C5.QDII_PREMIUM_HALT * 100))
    L.append("- 摩擦：3 万本金 / 未免五 5 元 / 100 股整手 / 5bp 滑点 / 现金 0% 计息")
    L.append("")
    L.append("## 1. 各臂结果（全网格并排，不许只报赢家）")
    L.append("")
    L.append("| tag | overlap | corr | force_sell | 年化 | 夏普 | MDD | 2023 | 双边换手 | 成交 | 平均席位 | 拦下 | 不可核验拦下 | 留存冲突卖出 | 目标内冲突对 | 平均最大相关 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r["tag"], _fmt(r["overlap_threshold"], 2), _fmt(r["corr_threshold"], 2),
            r["force_sell_held_conflict"], _fmt(r["cagr"]), _fmt(r["sharpe"]), _fmt(r["mdd"]),
            _fmt(r["ret_2023"]), _fmt(r["turnover_two_side_annual"], 2), r["n_trades"],
            _fmt(r["avg_selected"], 2), r["sim_blocked_total"],
            r["sim_unverifiable_blocked_total"], r["sim_held_conflict_sold_total"],
            r["total_conflict_pairs_in_targets"], _fmt(r["mean_selected_max_corr"], 4)))
    L.append("")
    L.append("## 2. 预声明选参（只用 5 折；判据：席位 >= %.1f 且 夏普 >= 对照 - %.2f 且（冲突对=0 或 平均最大相关下降 >= %.2f））"
             % (C6.CALIB_MIN_AVG_SELECTED, C6.CALIB_MAX_SHARPE_DROP, C6.CALIB_MIN_CORR_REDUCTION))
    L.append("")
    for d in decisions:
        L.append("- %s（overlap %.2f / corr %.2f）：席位 %s、夏普 %s、相关下降 %s、冲突对 %s ⇒ %s"
                 % (d["tag"], d["overlap"], d["corr"], _fmt(d["avg_selected"], 2),
                    _fmt(d["sharpe"]), _fmt(d["corr_reduction"], 4), d["conflict_pairs"],
                    "接受" if d["accept"] else "不接受"))
    L.append("")
    L.append("**选定阈值：%s**" % (json.dumps(chosen, ensure_ascii=False) if chosen
                                  else "无（全部不接受 ⇒ 需人工裁决）"))
    L.append("")
    L.append("## 3. 对照臂零漂移（V6 闸门关 vs V5 阶段 4 冻结件，只读比对）")
    L.append("")
    if ctrl_vs_v5.get("available"):
        L.append("- 重叠 %s 天（%s ~ %s），最大绝对差 %s ⇒ %s"
                 % (ctrl_vs_v5["n_overlap_days"], ctrl_vs_v5["ref_first"],
                    ctrl_vs_v5["ref_last"], _fmt(ctrl_vs_v5["max_abs_nav_diff"], 12),
                    "逐位一致" if ctrl_vs_v5["identical"] else "🔴 存在差异，须人工复核"))
    else:
        L.append("- 不可用：%s" % ctrl_vs_v5.get("reason"))
    L.append("")
    L.append("## 4. 披露")
    L.append("")
    L.append("- 成分表为 %s 单日快照（非 PIT）⇒ 历史区间属成分静态近似。"
             % (cov["holdings_meta"].get("fetch_dates") or "未知"))
    L.append("- 成分缺失的标的（%s）只用 corr 腿（口径不对称）。" % cov["missing"])
    L.append("- 相似度口径：overlap = Σmin(w)/min(Σw)；corr = 信号日及之前 %d 个交易日日收益相关（min_periods=%d）。"
             % (C6.SIMILARITY_CORR_WINDOW, max(2, C6.SIMILARITY_CORR_WINDOW // 2)))
    L.append("- 🔴 分散化不是免费：V2 时代实测闸门让年化 -2.29pp（refill 生产口径）。本表已并排给出代价。")
    L.append("")
    (out_dir / "fold_report.md").write_text("\n".join(L), encoding="utf-8")
    print("\n[v6fold] 报告：%s" % (out_dir / "fold_report.md"), flush=True)
    print("[v6fold] 选定阈值：%s" % (json.dumps(chosen, ensure_ascii=False) if chosen else "无"),
          flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
