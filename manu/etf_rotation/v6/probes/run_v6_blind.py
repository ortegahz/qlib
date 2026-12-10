#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V6 · One-Shot 开盲（2024-01-01~2026-11-03，含 2026）runner。

用法（服务器，ql env）：
    /home/huangzhe/anaconda3/envs/ql/bin/python manu/etf_rotation/v6/probes/run_v6_blind.py --blind-ack

🔴 盲段闸门：不带 --blind-ack ⇒ rc=2 且零产物（不建目录、不写任何文件）。
🔴 产物只落 <RESULTS_ROOT>/v6/blind/。
🔴 开盲前先落 _pre_unseal_frozen.json（阈值/常量 + 源码/数据 md5 + 5 折选定阈值）⇒ 单次开盲、零事后调参的可审计证据。
🔴 阈值必须与 5 折标定结果一致（读 fold_summary.json 的 chosen 与 config_v6 比对，不一致 ⇒ rc=3 拒绝开盲）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

_HERE = Path(__file__).resolve()
_V6_DIR = _HERE.parents[1]
_V5_DIR = _V6_DIR.parent / "v5"
for _p in (str(_V6_DIR), str(_V5_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config_v5 as C5  # noqa: E402
import config_v6 as C6  # noqa: E402
from arms.unseal import defensive_exposure, final_policy  # noqa: E402
from v6_select import SimilarityPolicy  # noqa: E402
from v6_similarity import SimilarityProvider  # noqa: E402
from v6_unseal import run_unseal_v6, slice_report  # noqa: E402

#: 冻结指纹覆盖的源码（开盲后一个都不许改）
FROZEN_SOURCES = (
    ("v6", "config_v6.py"),
    ("v6", "v6_similarity.py"),
    ("v6", "v6_select.py"),
    ("v6", "v6_walkforward.py"),
    ("v6", "v6_unseal.py"),
    ("v6", "probes/run_v6_fold.py"),
    ("v6", "probes/run_v6_blind.py"),
    ("v5", "config_v5.py"),
    ("v5", "arms/walkforward.py"),
    ("v5", "arms/score.py"),
    ("v5", "arms/parking.py"),
    ("v5", "arms/unseal.py"),
    ("v5", "execution/fill.py"),
    ("v5", "execution/gates.py"),
    ("v5", "features/build_features.py"),
    ("v5", "features/feature_sets.py"),
)


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fmt(v, nd=4):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    return "nan" if x != x else ("%.*f" % (nd, x))


def _nav_diff(a, b) -> dict:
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


def build_frozen(feat_path: Path, holdings_path: Path, fold_summary: dict | None) -> dict:
    md5 = {}
    for branch, rel in FROZEN_SOURCES:
        p = (_V6_DIR if branch == "v6" else _V5_DIR) / rel
        md5["src:%s/%s" % (branch, rel)] = md5_of(p) if p.is_file() else "MISSING"
    md5["data:features_daily.csv"] = md5_of(feat_path) if feat_path.is_file() else "MISSING"
    md5["data:etf_holdings.csv"] = md5_of(holdings_path) if holdings_path.is_file() else "MISSING"
    return {
        "frozen_at": datetime.now().isoformat(timespec="seconds"),
        "v6_thresholds": C6.thresholds(),
        "calib_chosen_from_fold": (fold_summary or {}).get("chosen"),
        "final_model_arm": C5.FINAL_MODEL_ARM,
        "final_gate_policy": C5.FINAL_GATE_POLICY,
        "final_gate_ma60": C5.FINAL_GATE_MA60,
        "final_gate_low_snr": C5.FINAL_GATE_LOW_SNR,
        "final_gate_qdii": C5.FINAL_GATE_QDII,
        "final_gate_parking": C5.FINAL_GATE_PARKING,
        "final_cash_parking": C5.FINAL_CASH_PARKING,
        "final_top_k": C5.FINAL_TOP_K,
        "qdii_premium_halt": C5.QDII_PREMIUM_HALT,
        "low_snr_equity_cap": C5.LOW_SNR_EQUITY_CAP,
        "normal_equity_cap": C5.NORMAL_EQUITY_CAP,
        "rebalance_every_n_days": C5.REBALANCE_EVERY_N_DAYS,
        "label_horizon_days": C5.LABEL_HORIZON_DAYS,
        "effective_embargo_days": C5.EFFECTIVE_EMBARGO_DAYS,
        "initial_capital": C5.INITIAL_CAPITAL,
        "lot_size": C5.LOT_SIZE,
        "commission_min": C5.COMMISSION_MIN,
        "commission_rate": C5.COMMISSION_RATE,
        "slippage_bp": C5.SLIPPAGE_BP,
        "min_trade_amount": C5.MIN_TRADE_AMOUNT,
        "blind_unseal_window": list(C5.BLIND_UNSEAL_WINDOW),
        "blind_2026_window": list(C6.BLIND_2026_WINDOW),
        "full_cycle_window": list(C5.FULL_CYCLE_WINDOW),
        "unseal_forbid_from": C5.UNSEAL_FORBID_FROM,
        "blind_folds": [list(f) for f in C5.BLIND_WALK_FORWARD_FOLDS],
        "full_cycle_folds": [list(f) for f in C5.FULL_CYCLE_FOLDS],
        "accept_blind_mdd_floor": C5.ACCEPT_BLIND_MDD_FLOOR,
        "cash_yield_annual": 0.0,
        "md5": md5,
    }


def load_v2_blind() -> dict:
    p = C6.V2_BLIND_BASELINE_JSON
    if not p.is_file():
        return {"available": False, "reason": "V2 盲窗基线文件不存在：%s" % p}
    try:
        doc = json.loads(p.read_text())
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": "V2 盲窗基线读取失败：%r" % (exc,)}
    return {"available": True, "source": str(p),
            "caliber": doc.get("caliber", "unknown"), "note": doc.get("note", ""),
            "metrics": doc.get("metrics", {})}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V6 · One-Shot 开盲 runner")
    ap.add_argument("--blind-ack", action="store_true",
                    help="显式承认触碰盲测段（不带 ⇒ rc=2 零产物）")
    ap.add_argument("--features", default=None)
    ap.add_argument("--holdings", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--fold-dir", default=None, help="5 折产物目录（读 chosen + 回归基准）")
    ap.add_argument("--top-k", type=int, default=None)
    ap.add_argument("--allow-threshold-mismatch", action="store_true")
    args = ap.parse_args(argv)

    if not args.blind_ack:
        sys.stderr.write(
            "🔴 V6 开盲会触碰盲测段（%s ~ %s）⇒ 拒绝执行（零产物）。\n"
            "   确需开盲请显式加 --blind-ack（One-Shot：只许一次）。\n"
            % (C5.BLIND_SEGMENT_START, C5.BLIND_SEGMENT_END))
        return 2

    fpath = Path(args.features) if args.features else C6.V5_FEATURES_CSV
    if not fpath.is_file():
        raise FileNotFoundError("🔴 特征表不存在：%s" % fpath)
    hpath = Path(args.holdings) if args.holdings else C6.ETF_HOLDINGS_CSV
    out_dir = Path(args.out_dir) if args.out_dir else C6.V6_BLIND_DIR
    fold_dir = Path(args.fold_dir) if args.fold_dir else C6.V6_FOLD_DIR
    top_k = int(args.top_k or C6.FINAL_TOP_K)

    # ---------- 阈值一致性闸门（开盲前必须与 5 折标定一致）----------
    fold_summary = None
    fs = fold_dir / "fold_summary.json"
    if fs.is_file():
        fold_summary = json.loads(fs.read_text())
        chosen = (fold_summary or {}).get("chosen")
        if chosen:
            same = (abs(float(chosen["overlap"]) - C6.SIMILARITY_OVERLAP_THRESHOLD) < 1e-9
                    and abs(float(chosen["corr"]) - C6.SIMILARITY_CORR_THRESHOLD) < 1e-9)
            if not same and not args.allow_threshold_mismatch:
                sys.stderr.write(
                    "🔴 开盲拒绝：5 折标定选定阈值 %s 与 config_v6（overlap=%.4f / corr=%.4f）不一致。\n"
                    "   ⇒ 先把选定阈值写回 config_v6（单一事实源）再开盲。\n"
                    % (json.dumps(chosen, ensure_ascii=False),
                       C6.SIMILARITY_OVERLAP_THRESHOLD, C6.SIMILARITY_CORR_THRESHOLD))
                return 3

    out_dir.mkdir(parents=True, exist_ok=True)
    frozen = build_frozen(fpath, hpath, fold_summary)
    (out_dir / "_pre_unseal_frozen.json").write_text(
        json.dumps(frozen, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("[v6blind] 已落开盲前冻结证据：%s" % (out_dir / "_pre_unseal_frozen.json"), flush=True)

    feat = pd.read_csv(fpath, dtype={"code": str})
    feat["date"] = feat["date"].astype(str)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    print("[v6blind] 特征表：%d 行 / %d 只 / %s→%s"
          % (len(feat), feat["code"].nunique(), feat["date"].min(), feat["date"].max()), flush=True)

    prov = SimilarityProvider(feat, holdings_path=hpath)
    cov = prov.coverage(sorted(feat["code"].unique()))
    print("[v6blind] 成分覆盖：%d/%d；缺 %s" % (cov["n_with_holdings"], cov["n_codes"],
                                              cov["missing"]), flush=True)

    arm = C6.FINAL_MODEL_ARM
    pol = final_policy("final_locked", C5.FINAL_CASH_PARKING)
    sp_locked = SimilarityPolicy(name="v6_locked", enabled=True,
                                 overlap_threshold=C6.SIMILARITY_OVERLAP_THRESHOLD,
                                 corr_threshold=C6.SIMILARITY_CORR_THRESHOLD,
                                 force_sell_held_conflict=C6.SIMILARITY_FORCE_SELL_HELD_CONFLICT)
    modes = (
        ("v6_locked", sp_locked, "V6 %s + S2 + 相似度闸门（overlap %.2f / corr60 %.2f / force_sell=%s）【验收口径】"
         % (arm, C6.SIMILARITY_OVERLAP_THRESHOLD, C6.SIMILARITY_CORR_THRESHOLD,
            C6.SIMILARITY_FORCE_SELL_HELD_CONFLICT)),
        ("control", None, "V5 同 harness 对照（闸门关）【对照】"),
    )

    blind_rows, full_rows = [], []
    artifacts = []

    def _record(res, tag):
        m = res["oos_metrics"]
        print("[v6blind] %-12s 夏普=%s 年化=%s MDD=%s 双边换手=%s 成交=%s"
              % (tag, _fmt(m.get("sharpe")), _fmt(m.get("cagr")), _fmt(m.get("mdd")),
                 _fmt(m.get("turnover_two_side_annual"), 2), m.get("n_trades")), flush=True)

    # ================= A. 盲窗全新起算（主口径）=================
    for tag, sp, label in modes:
        od = out_dir / "blind" / ("%s__%s" % (arm, tag))
        res = run_unseal_v6(arm, feat, folds=C5.BLIND_WALK_FORWARD_FOLDS,
                            oos_window=C5.BLIND_UNSEAL_WINDOW, out_dir=od, policy=pol,
                            top_k=top_k, forbid_from=C5.UNSEAL_FORBID_FROM,
                            cash_yield_annual=0.0,
                            sim_provider=(prov if sp is not None else None), sim_policy=sp)
        _record(res, "BLIND " + tag)
        sl = slice_report(res, [C5.BLIND_UNSEAL_WINDOW, C6.BLIND_2026_WINDOW])
        blind_rows.append({
            "label": label, "tag": tag, "arm": arm, "caliber": "real_friction",
            "sim_policy": (sp.as_dict() if sp is not None else None),
            "metrics": sl["%s~%s" % C5.BLIND_UNSEAL_WINDOW],
            "metrics_2026": sl["%s~%s" % C6.BLIND_2026_WINDOW],
            "gate_stats": (res["oos_metrics"].get("gate_stats") or {}),
            "sim_stats": (res["oos_metrics"].get("sim_stats") or {}),
            "defensive_exposure": defensive_exposure(res, feat),
            "engine_config": res.get("engine_config"),
            "policy": pol.__dict__,
            "out_dir": str(od),
        })
        artifacts += [str(od / "nav_oos.csv"), str(od / "oos_metrics.json")]

    # ================= B. 全周期八折（2019-01-01 ~ 2026-11-03）=================
    regression = {}
    for tag, sp, label in modes:
        od = out_dir / "fullcycle" / ("%s__%s" % (arm, tag))
        res = run_unseal_v6(arm, feat, folds=C5.FULL_CYCLE_FOLDS,
                            oos_window=C5.FULL_CYCLE_WINDOW, out_dir=od, policy=pol,
                            top_k=top_k, forbid_from=C5.UNSEAL_FORBID_FROM,
                            cash_yield_annual=0.0,
                            sim_provider=(prov if sp is not None else None), sim_policy=sp)
        _record(res, "FULL  " + tag)
        sl = slice_report(res, [C5.FULL_CYCLE_WINDOW, C5.BLIND_UNSEAL_WINDOW,
                                C6.BLIND_2026_WINDOW, ("2019-01-01", "2023-12-31")])
        full_rows.append({
            "label": label, "tag": tag, "arm": arm, "caliber": "real_friction",
            "sim_policy": (sp.as_dict() if sp is not None else None),
            "metrics": sl["%s~%s" % C5.FULL_CYCLE_WINDOW],
            "slices": sl,
            "gate_stats": (res["oos_metrics"].get("gate_stats") or {}),
            "sim_stats": (res["oos_metrics"].get("sim_stats") or {}),
            "defensive_exposure": defensive_exposure(res, feat),
            "engine_config": res.get("engine_config"),
            "out_dir": str(od),
        })
        artifacts += [str(od / "nav_oos.csv"), str(od / "oos_metrics.json")]
        #: 回归铁证：全周期在 2019–2023 段必须与 V6 自己的 5 折冻结件逐日一致
        ref_tag = ("v6_ov%02d_co%02d" % (int(round(C6.SIMILARITY_OVERLAP_THRESHOLD * 100)),
                                         int(round(C6.SIMILARITY_CORR_THRESHOLD * 100)))
                   if sp is not None else "control")
        ref_nav_path = fold_dir / ref_tag / "nav_oos.csv"
        if ref_nav_path.is_file():
            ref_nav = pd.read_csv(ref_nav_path, dtype={"date": str})
            seg = res["nav_oos"].copy()
            seg["date"] = seg["date"].astype(str)
            seg = seg[seg["date"] <= "2023-12-31"]
            regression[tag] = _nav_diff(ref_nav, seg)
            regression[tag]["ref_file"] = str(ref_nav_path)
        else:
            regression[tag] = {"available": False, "reason": "5 折冻结件不存在：%s" % ref_nav_path}

    # ================= C. V2 盲窗对照（只读）=================
    v2_blind = load_v2_blind()

    # ================= D. 验收判定 =================
    verdict = []
    main_row = blind_rows[0]
    mm = main_row["metrics"]
    ctrl_row = blind_rows[1] if len(blind_rows) > 1 else None
    for tag, rg in regression.items():
        if rg.get("available"):
            verdict.append("回归铁证（%s）：全周期 2019–2023 段 vs 5 折冻结件 %d 天，最大绝对差 %s ⇒ %s"
                           % (tag, rg["n_overlap_days"], _fmt(rg["max_abs_nav_diff"], 10),
                              "完全一致" if rg["identical"] else "🔴 存在差异，须人工复核"))
        else:
            verdict.append("⚠️ 回归比对不可用（%s）：%s" % (tag, rg.get("reason", "")))
    verdict.append("锁定配置：%s + S2（无 MA60 / LOW_SNR / QDII %.1f%%）+ 闲置现金留现金（0%% 计息）"
                   % (arm, C5.QDII_PREMIUM_HALT * 100))
    verdict.append("V6 相似度闸门：overlap > %.2f 或 corr%d > %.2f ⇒ 不许同时持有；"
                   "不可核验 ⇒ fail-closed；留存冲突 ⇒ %s"
                   % (C6.SIMILARITY_OVERLAP_THRESHOLD, C6.SIMILARITY_CORR_WINDOW,
                      C6.SIMILARITY_CORR_THRESHOLD,
                      "卖出排名较低者" if C6.SIMILARITY_FORCE_SELL_HELD_CONFLICT else "不被动清仓"))
    mdd_ok = (mm.get("mdd") is not None and float(mm["mdd"]) >= C5.ACCEPT_BLIND_MDD_FLOOR)
    verdict.append("盲窗最大回撤 %s %s 硬红线 %s ⇒ %s"
                   % (_fmt(mm.get("mdd")), ">=" if mdd_ok else "<",
                      _fmt(C5.ACCEPT_BLIND_MDD_FLOOR), "PASS" if mdd_ok else "FAIL"))
    if ctrl_row is not None:
        cm = ctrl_row["metrics"]
        verdict.append("盲窗 V6 vs V5 对照：夏普 %s vs %s｜MDD %s vs %s｜年化 %s vs %s｜双边换手 %s vs %s"
                       % (_fmt(mm.get("sharpe")), _fmt(cm.get("sharpe")),
                          _fmt(mm.get("mdd")), _fmt(cm.get("mdd")),
                          _fmt(mm.get("cagr")), _fmt(cm.get("cagr")),
                          _fmt(mm.get("turnover_two_side_annual"), 2),
                          _fmt(cm.get("turnover_two_side_annual"), 2)))
        ss = main_row.get("sim_stats") or {}
        verdict.append("分散化：V6 目标内冲突对 %s 次（%s 次调仓出现）；平均最大相关 %s；拦下 %s 次；留存冲突卖出 %s 次"
                       % (ss.get("total_conflict_pairs_in_targets"),
                          ss.get("n_rebalances_with_conflict_pairs"),
                          _fmt(ss.get("mean_selected_max_corr")),
                          ss.get("sim_blocked_total"), ss.get("sim_held_conflict_sold_total")))
    m26 = main_row.get("metrics_2026") or {}
    verdict.append("2026 子区间（%s ~ %s）：年化 %s｜夏普 %s｜MDD %s｜总收益 %s"
                   % (C6.BLIND_2026_WINDOW[0], C6.BLIND_2026_WINDOW[1],
                      _fmt(m26.get("cagr")), _fmt(m26.get("sharpe")), _fmt(m26.get("mdd")),
                      _fmt(m26.get("total_return"))))
    if v2_blind.get("available"):
        vm = v2_blind.get("metrics") or {}
        sh_ok = float(mm.get("sharpe", float("nan"))) > float(vm.get("sharpe", float("nan")))
        mdd_better = float(mm.get("mdd", float("nan"))) > float(vm.get("mdd", float("nan")))
        verdict.append("盲窗夏普 V6 %s vs V2 %s ⇒ %s"
                       % (_fmt(mm.get("sharpe")), _fmt(vm.get("sharpe")),
                          "PASS（V6 更高）" if sh_ok else "FAIL（V6 未超过 V2）"))
        verdict.append("盲窗最大回撤 V6 %s vs V2 %s ⇒ %s"
                       % (_fmt(mm.get("mdd")), _fmt(vm.get("mdd")),
                          "PASS（V6 更浅）" if mdd_better else "FAIL（V6 未更浅）"))
        verdict.append("总判定（V5 同款三项硬指标）：%s"
                       % ("PASS" if (sh_ok and mdd_better and mdd_ok) else "未全部通过，须人工复核"))
    else:
        verdict.append("🔴 V2 盲窗业绩不可得（%s）⇒ 本轮不判定 V6 vs V2 胜负，只报绝对指标与 V5 对照。"
                       % v2_blind.get("reason"))

    summary = {
        "frozen": frozen, "coverage": cov,
        "blind_rows": blind_rows, "full_rows": full_rows,
        "regression_vs_v6_fold": regression, "v2_blind": v2_blind,
        "verdict_lines": verdict, "artifacts": artifacts,
        "fold_summary_used": (str(fs) if fold_summary is not None else None),
    }
    (out_dir / "blind_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    flat = []
    for kind, rows in (("blind", blind_rows), ("fullcycle", full_rows)):
        for r in rows:
            m = r["metrics"]
            flat.append({"scope": kind, "tag": r["tag"], "label": r["label"], "arm": r.get("arm"),
                         "cagr": m.get("cagr"), "sharpe": m.get("sharpe"), "mdd": m.get("mdd"),
                         "ann_vol": m.get("ann_vol"), "total_return": m.get("total_return"),
                         "turnover_two_side_annual": m.get("turnover_two_side_annual"),
                         "total_commission": m.get("total_commission"),
                         "n_trades": m.get("n_trades"), "n_days": m.get("n_days"),
                         "final_nav": m.get("final_nav"),
                         "yearly": json.dumps(m.get("yearly") or {}, ensure_ascii=False)})
    pd.DataFrame(flat).to_csv(out_dir / "blind_summary.csv", index=False)

    L = []
    L.append("# V6 One-Shot 盲测报告（%s ~ %s）" % C5.BLIND_UNSEAL_WINDOW)
    L.append("")
    L.append("- 冻结证据：%s" % (out_dir / "_pre_unseal_frozen.json"))
    L.append("- 阈值：overlap %.2f / corr%d %.2f / force_sell=%s / fail_closed=%s"
             % (C6.SIMILARITY_OVERLAP_THRESHOLD, C6.SIMILARITY_CORR_WINDOW,
                C6.SIMILARITY_CORR_THRESHOLD, C6.SIMILARITY_FORCE_SELL_HELD_CONFLICT,
                C6.SIMILARITY_FAIL_CLOSED_NEW))
    L.append("- 成分覆盖 %d/%d（缺 %s；快照 %s，非 PIT）"
             % (cov["n_with_holdings"], cov["n_codes"], cov["missing"],
                cov["holdings_meta"].get("fetch_dates")))
    L.append("")
    L.append("## 1. 盲窗（全新起算，主口径）")
    L.append("")
    L.append("| tag | 年化 | 夏普 | MDD | 波动 | 双边换手 | 成交 | 期末净值 | 分年 |")
    L.append("|---|---|---|---|---|---|---|---|---|")
    for r in blind_rows:
        m = r["metrics"]
        L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r["tag"], _fmt(m.get("cagr")), _fmt(m.get("sharpe")), _fmt(m.get("mdd")),
            _fmt(m.get("ann_vol")), _fmt(m.get("turnover_two_side_annual"), 2),
            m.get("n_trades"), _fmt(m.get("final_nav"), 2),
            json.dumps(m.get("yearly") or {}, ensure_ascii=False)))
    L.append("")
    L.append("## 2. 2026 子区间（%s ~ %s）" % C6.BLIND_2026_WINDOW)
    L.append("")
    L.append("| tag | 年化 | 夏普 | MDD | 总收益 | 交易日 |")
    L.append("|---|---|---|---|---|---|")
    for r in blind_rows:
        m = r.get("metrics_2026") or {}
        L.append("| %s | %s | %s | %s | %s | %s |" % (
            r["tag"], _fmt(m.get("cagr")), _fmt(m.get("sharpe")), _fmt(m.get("mdd")),
            _fmt(m.get("total_return")), m.get("n_days")))
    L.append("")
    L.append("## 3. 全周期八折（2019-01-01 ~ 2026-11-03）")
    L.append("")
    L.append("| tag | 年化 | 夏普 | MDD | 双边换手 | 成交 | 期末净值 |")
    L.append("|---|---|---|---|---|---|---|")
    for r in full_rows:
        m = r["metrics"]
        L.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            r["tag"], _fmt(m.get("cagr")), _fmt(m.get("sharpe")), _fmt(m.get("mdd")),
            _fmt(m.get("turnover_two_side_annual"), 2), m.get("n_trades"),
            _fmt(m.get("final_nav"), 2)))
    L.append("")
    L.append("## 4. 判定")
    L.append("")
    for v in verdict:
        L.append("- %s" % v)
    L.append("")
    L.append("## 5. 披露")
    L.append("")
    L.append("- 分散化不是免费：并排给出 V6 vs V5 对照的净值代价。")
    L.append("- 成分表为单日快照（非 PIT）；成分缺失标的只用 corr 腿。")
    L.append("- V2 盲窗基线为只读引用（口径与 V5 不可直接比大小，见 V5 阶段 5 披露）。")
    L.append("")
    (out_dir / "blind_report.md").write_text("\n".join(L), encoding="utf-8")
    print("\n[v6blind] 报告：%s" % (out_dir / "blind_report.md"), flush=True)
    for v in verdict:
        print("[v6blind] " + v, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
