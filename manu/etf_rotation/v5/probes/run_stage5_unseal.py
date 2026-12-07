#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 5 · 终局锁定 ＋ 2024–2026 单次开盲（One-Shot Unsealing）runner。

用法（服务器，ql env）：
    python manu/etf_rotation/v5/probes/run_stage5_unseal.py --blind-ack \
        [--v2-blind-metrics <json>]

🔴 **盲段闸门**：不带 `--blind-ack` ⇒ **rc=2 且零产物**（不建目录、不写任何文件）。
🔴 **产物只落** `config_v5.STAGE5_RESULTS_DIR`（＝ <RESULTS_ROOT>/v5/stage5/）。
🔴 **开盲前**先落 `_pre_unseal_frozen.json`（锁定常量 + 源码/数据 md5 + 时间戳）
   ⇒ 这是「单次开盲、零事后调参」的可审计证据。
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
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
from arms.unseal import (defensive_exposure, final_policy, run_unseal,  # noqa: E402
                         slice_report)
from report.render_stage5 import render  # noqa: E402

#: 冻结指纹要覆盖的源码（**开盲后一个都不许改**）
FROZEN_SOURCES = (
    "config_v5.py",
    "arms/walkforward.py",
    "arms/score.py",
    "arms/parking.py",
    "arms/unseal.py",
    "execution/fill.py",
    "execution/gates.py",
    "features/build_features.py",
    "features/feature_sets.py",
)
#: 冻结指纹要覆盖的数据（**开盲后一个都不许改**）
FROZEN_DATA = (
    ("features_daily.csv", C.FEATURES_CSV),
    ("etf_native_panel.csv", C.PANEL_CSV),
    ("etf_raw_close.csv", C.RAW_CLOSE_CSV),
)


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_frozen() -> dict:
    """开盲前冻结证据（常量 + 源码/数据 md5）。"""
    md5: dict = {}
    for rel in FROZEN_SOURCES:
        p = _V5_DIR / rel
        if p.is_file():
            md5["src:" + rel] = md5_of(p)
        else:
            md5["src:" + rel] = "MISSING"
    for name, p in FROZEN_DATA:
        md5["data:" + name] = md5_of(p) if Path(p).is_file() else "MISSING"
    return {
        "frozen_at": datetime.now().isoformat(timespec="seconds"),
        "final_model_arm": C.FINAL_MODEL_ARM,
        "final_gate_policy": C.FINAL_GATE_POLICY,
        "final_gate_ma60": C.FINAL_GATE_MA60,
        "final_gate_low_snr": C.FINAL_GATE_LOW_SNR,
        "final_gate_qdii": C.FINAL_GATE_QDII,
        "final_gate_parking": C.FINAL_GATE_PARKING,
        "final_cash_parking": C.FINAL_CASH_PARKING,
        "final_cash_parking_alt": C.FINAL_CASH_PARKING_ALT,
        "final_top_k": C.FINAL_TOP_K,
        "blind_unseal_window": list(C.BLIND_UNSEAL_WINDOW),
        "full_cycle_window": list(C.FULL_CYCLE_WINDOW),
        "unseal_forbid_from": C.UNSEAL_FORBID_FROM,
        "blind_folds": [list(f) for f in C.BLIND_WALK_FORWARD_FOLDS],
        "full_cycle_folds": [list(f) for f in C.FULL_CYCLE_FOLDS],
        "qdii_premium_halt": C.QDII_PREMIUM_HALT,
        "low_snr_equity_cap": C.LOW_SNR_EQUITY_CAP,
        "normal_equity_cap": C.NORMAL_EQUITY_CAP,
        "rebalance_every_n_days": C.REBALANCE_EVERY_N_DAYS,
        "label_horizon_days": C.LABEL_HORIZON_DAYS,
        "effective_embargo_days": C.EFFECTIVE_EMBARGO_DAYS,
        "initial_capital": C.INITIAL_CAPITAL,
        "lot_size": C.LOT_SIZE,
        "commission_min": C.COMMISSION_MIN,
        "commission_rate": C.COMMISSION_RATE,
        "slippage_bp": C.SLIPPAGE_BP,
        "min_trade_amount": C.MIN_TRADE_AMOUNT,
        "park_gold_code": C.PARK_GOLD_CODE,
        "park_bond_code": C.PARK_BOND_CODE,
        "arm_feature_set": list(C.ARM_FEATURE_SETS[C.FINAL_MODEL_ARM]),
        "ridge_alpha_grid": [1e2, 1e3, 1e4],
        "accept_blind_mdd_floor": C.ACCEPT_BLIND_MDD_FLOOR,
        "md5": md5,
    }


def _fmt(v, nd=4):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    return "nan" if x != x else ("%.*f" % (nd, x))


def build_verdict(blind_rows: list, v2_blind: dict, regression: dict) -> list[str]:
    """验收判定（🔴 纯函数：只吃已落盘的指标 ⇒ `--render-only` 可复算）。"""
    verdict: list[str] = []
    if regression.get("available"):
        verdict.append("回归铁证（开盲未改口径）：全周期净值在 2019–2023 段与阶段 4 冻结产物"
                        "逐日比对 %d 天，最大绝对差 `%s` ⇒ **%s**"
                        % (regression["n_overlap_days"], _fmt(regression["max_abs_nav_diff"], 8),
                           "完全一致" if regression["identical"] else "🔴 存在差异，须人工复核"))
    else:
        verdict.append("⚠️ 回归比对不可用：%s" % regression.get("reason", ""))
    main_row = blind_rows[0]
    mm = main_row["metrics"]
    verdict.append("锁定配置：`%s`（强 L2 Ridge）＋ `%s` 门控（无 MA60 / LOW_SNR / QDII %.1f%%）"
                    "＋ **闲置现金保留现金（`cash_parking=%s`，不强制买黄金/国债）**"
                    % (C.FINAL_MODEL_ARM, C.FINAL_GATE_POLICY, C.QDII_PREMIUM_HALT * 100,
                       C.FINAL_CASH_PARKING))
    verdict.append("验收口径的闲置现金收益率 = `%.1f%%`（保守档）；实盘账户「零钱自动理财」"
                    "参考档 = `%.1f%%`（零佣金 / T+0）⇒ 见 `locked_acct` 行。"
                    % (C.CASH_YIELD_ANNUAL_CONSERVATIVE * 100,
                       C.CASH_YIELD_ANNUAL_ACCOUNT * 100))
    dexp = main_row.get("defensive_exposure") or {}
    verdict.append("🔴 避险资产**主动**持仓诊断（盲窗，锁定配置）：%s/%s 次调仓出现避险仓位，"
                    "平均权重 `%s`、最大 `%s`；其中黄金平均 `%s`、国债平均 `%s`"
                    "⇒ 避险仓位来自 **LOW_SNR 降仓后的主动承接 / 模型把避险资产排进前 3**，"
                    "**不是**闲置现金停泊（停泊已锁 `off`）。"
                    % (dexp.get("n_with_defensive"), dexp.get("n_rebalances"),
                       _fmt(dexp.get("mean_defensive_weight")),
                       _fmt(dexp.get("max_defensive_weight")),
                       _fmt(dexp.get("mean_gold_weight")),
                       _fmt(dexp.get("mean_bond_weight"))))
    mdd_ok = (mm.get("mdd") is not None and float(mm["mdd"]) >= C.ACCEPT_BLIND_MDD_FLOOR)
    verdict.append("盲窗最大回撤 `%s` %s 硬红线 `%s` ⇒ **%s**"
                    % (_fmt(mm.get("mdd")), ">=" if mdd_ok else "<",
                       _fmt(C.ACCEPT_BLIND_MDD_FLOOR),
                       "PASS" if mdd_ok else "FAIL"))
    if v2_blind.get("available"):
        vm = v2_blind.get("metrics") or {}
        sh_ok = float(mm.get("sharpe", float("nan"))) > float(vm.get("sharpe", float("nan")))
        mdd_better = float(mm.get("mdd", float("nan"))) > float(vm.get("mdd", float("nan")))
        verdict.append("盲窗夏普 V5 `%s` vs V2 `%s` ⇒ **%s**"
                        % (_fmt(mm.get("sharpe")), _fmt(vm.get("sharpe")),
                           "PASS（V5 更高）" if sh_ok else "FAIL（V5 未超过 V2）"))
        verdict.append("盲窗最大回撤 V5 `%s` vs V2 `%s` ⇒ **%s**"
                        % (_fmt(mm.get("mdd")), _fmt(vm.get("mdd")),
                           "PASS（V5 更浅）" if mdd_better else "FAIL（V5 未更浅）"))
        overall = bool(sh_ok and mdd_better and mdd_ok)
        verdict.append("**总判定：%s**" % (
            "V5 研发成功，准予进入实盘准备阶段" if overall
            else "未达验收硬指标，需人工复核"))
    else:
        verdict.append("🔴 V2 盲窗业绩**不可得** ⇒ 本轮**不判定** V5 vs V2 胜负，"
                        "只报 V5 盲窗绝对指标（回撤红线仍已判定）。")
    return verdict


#: 阶段 4 冻结产物（干净数据 + S2 门控 + **现金停泊 off**）——**开盲不改口径的回归基准**
STAGE4_REF_DIR = C.V5_RESULTS_ROOT / "probes" / "s2_parking" / "arm2__B0_cash"


def regression_vs_stage4(res_full_gold: dict) -> dict:
    """🔴 回归铁证：全周期净值在 **2019-01-01~2023-12-31** 段必须与阶段 4 冻结产物**逐日一致**。

    阶段 4 的 `arm2__B0_cash` 用的正是终局锁定配置（arm2 + S2 + 现金停泊 off，top_k=3）；
    全周期八折里前五折的切分与阶段 2 **逐字相同**（日历前缀不变 ⇒ 调仓锚点不变），
    引擎在 2024 之前的行为也与 `forbid_from=2024-01-01` 完全一致
    ⇒ 2019–2023 段的净值**必须逐日相等**。任何差异都意味着开盲过程改动了口径。
    """
    out = {"available": False, "reason": ""}
    ref = STAGE4_REF_DIR / "nav_oos.csv"
    nav = res_full_gold.get("nav_oos")
    if not ref.is_file():
        out["reason"] = "阶段 4 冻结产物不存在：%s" % ref
        return out
    if nav is None or len(nav) == 0:
        out["reason"] = "全周期净值为空"
        return out
    a = pd.read_csv(ref, dtype={"date": str})
    a["date"] = a["date"].astype(str)
    b = nav.copy()
    b["date"] = b["date"].astype(str)
    b = b[b["date"] <= "2023-12-31"]
    m = a.merge(b[["date", "nav"]], on="date", how="inner", suffixes=("_ref", "_new"))
    if m.empty:
        out["reason"] = "无重叠日期"
        return out
    d = (pd.to_numeric(m["nav_ref"], errors="coerce")
         - pd.to_numeric(m["nav_new"], errors="coerce")).abs()
    out.update({
        "available": True,
        "ref_file": str(ref),
        "n_overlap_days": int(len(m)),
        "ref_first": str(m["date"].iloc[0]), "ref_last": str(m["date"].iloc[-1]),
        "max_abs_nav_diff": float(d.max()),
        "mean_abs_nav_diff": float(d.mean()),
        "identical": bool(float(d.max()) < 1e-6),
    })
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 阶段 5 · 单次开盲 runner")
    ap.add_argument("--blind-ack", action="store_true",
                    help="显式承认触碰 V2 盲测段（不带 ⇒ rc=2 零产物）")
    ap.add_argument("--features", default=None)
    ap.add_argument("--top-k", type=int, default=None)
    ap.add_argument("--v2-blind-metrics", default=None,
                    help="V2 盲窗业绩 JSON（只读对照；缺省 ⇒ 报告标 UNAVAILABLE）")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--skip-v2-caliber", action="store_true")
    ap.add_argument("--render-only", action="store_true",
                    help="🔴 不重跑任何回测：只读已落盘的 stage5_summary.json，"
                         "换入 --v2-blind-metrics 后复算判定并重渲染报告")
    args = ap.parse_args(argv)

    # ---------- 🔴 盲段闸门：必须先判定，且零产物 ----------
    if not args.blind_ack:
        sys.stderr.write(
            "🔴 阶段 5 会触碰 V2 盲测段（%s ~ %s）⇒ 拒绝执行（零产物）。\n"
            "   如确需开盲，请显式加 --blind-ack（该动作**消耗** V2 的单盲段，只许做一次）。\n"
            % (C.BLIND_SEGMENT_START, C.BLIND_SEGMENT_END))
        return 2

    out_dir = Path(args.out_dir) if args.out_dir else C.STAGE5_RESULTS_DIR
    top_k = int(args.top_k or C.FINAL_TOP_K)

    # ---------- 🔴 --render-only：One-Shot 纪律（回测只跑一次，报告可重渲染）----------
    if args.render_only:
        sj = out_dir / "stage5_summary.json"
        if not sj.is_file():
            raise FileNotFoundError("🔴 --render-only 需要已落盘的 %s" % sj)
        summary = json.loads(sj.read_text())
        v2_blind = {"available": False, "reason": "未提供 --v2-blind-metrics"}
        if args.v2_blind_metrics and Path(args.v2_blind_metrics).is_file():
            doc = json.loads(Path(args.v2_blind_metrics).read_text())
            v2_blind = {
                "available": True,
                "source": doc.get("source", str(args.v2_blind_metrics)),
                "caliber": doc.get("caliber", "unknown"),
                "note": doc.get("note", ""),
                "metrics": doc.get("metrics", {}),
            }
        summary["v2_blind"] = v2_blind
        summary["verdict_lines"] = build_verdict(
            summary["blind_rows"], v2_blind, summary.get("regression_vs_stage4") or {})
        sj.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str),
                      encoding="utf-8")
        path = render(summary, out_dir)
        print("[stage5] --render-only：报告已重渲染：%s" % path, flush=True)
        for line in summary["verdict_lines"]:
            print("[stage5] " + line, flush=True)
        return 0

    fpath = Path(args.features) if args.features else C.FEATURES_CSV
    if not fpath.is_file():
        raise FileNotFoundError("🔴 特征表不存在：%s" % fpath)

    out_dir.mkdir(parents=True, exist_ok=True)
    # ---------- 🔴 开盲前冻结证据（必须早于任何一次 run）----------
    frozen = build_frozen()
    (out_dir / "_pre_unseal_frozen.json").write_text(
        json.dumps(frozen, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("[stage5] 已落开盲前冻结证据：%s" % (out_dir / "_pre_unseal_frozen.json"), flush=True)

    feat = pd.read_csv(fpath, dtype={"code": str})
    feat["date"] = feat["date"].astype(str)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    print("[stage5] 特征表：%d 行 / %d 只 / %s→%s"
          % (len(feat), feat["code"].nunique(), feat["date"].min(), feat["date"].max()),
          flush=True)

    arm = C.FINAL_MODEL_ARM
    #: 🔴 待跑配置清单（`role` 决定它是否参与验收判定）：
    #:   * `locked`      ＝ 终局锁定（arm2 + S2 + **现金停泊 off** + 现金 0% 计息）⇒ **验收口径**
    #:   * `locked_acct` ＝ 同一锁定配置，但闲置现金按实盘账户「零钱自动理财」1.5% 计息
    #:                     ⇒ **只作实盘账户真实口径参考，不作验收依据**
    #:   * `rejected`    ＝ 用户 2026-12-04 明确**不采用**的黄金/国债强制停泊 ⇒ 只留档对照
    modes = (
        ("locked", C.FINAL_CASH_PARKING, C.CASH_YIELD_ANNUAL_CONSERVATIVE, "locked",
         "V5 %s + S2 + 现金（闲置现金 0%% 计息）**【终局锁定 · 验收口径】**" % arm),
        ("locked_nocashrot", C.FINAL_CASH_PARKING, C.CASH_YIELD_ANNUAL_CONSERVATIVE, "sensitivity",
         "V5 %s + S2 + 现金（LOW_SNR 释放仓位**也留现金**，完全不碰黄金/国债）**【敏感性】**" % arm),
        ("locked_acct", C.FINAL_CASH_PARKING, C.CASH_YIELD_ANNUAL_ACCOUNT, "locked_acct",
         "V5 %s + S2 + 现金（闲置现金 %.1f%% 计息＝实盘零钱自动理财）**【参考】**"
         % (arm, C.CASH_YIELD_ANNUAL_ACCOUNT * 100)),
        ("rej_gold", "gold", 0.0, "rejected",
         "V5 %s + S2 + 强制停泊黄金 518880 **【用户已否决 · 仅留档】**" % arm),
        ("rej_bond", "bond", 0.0, "rejected",
         "V5 %s + S2 + 强制停泊国债 511260 **【用户已否决 · 仅留档】**" % arm),
    )
    blind_rows, full_rows, cross_rows = [], [], []
    artifacts: list[str] = []
    regression: dict = {}

    def _record(label, res, tag):
        m = res["oos_metrics"]
        gs = m.get("gate_stats") or {}
        print("[stage5] %-34s 夏普=%s 年化=%s MDD=%s 双边换手=%s 成交=%s"
              % (tag, _fmt(m.get("sharpe")), _fmt(m.get("cagr")),
                 _fmt(m.get("mdd")), _fmt(m.get("turnover_two_side_annual"), 2),
                 m.get("n_trades")), flush=True)
        return gs

    # ================= A. 盲窗全新起算（主口径）=================
    for tag, mode, yld, role, label in modes:
        nocash = (tag == "locked_nocashrot")
        pol = final_policy("final_%s" % tag, mode,
                           low_snr_keep_cash=nocash, parking=(not nocash))
        od = out_dir / "blind" / ("%s__%s" % (arm, tag))
        res = run_unseal(arm, feat, folds=C.BLIND_WALK_FORWARD_FOLDS,
                         oos_window=C.BLIND_UNSEAL_WINDOW, out_dir=od, policy=pol,
                         top_k=top_k, forbid_from=C.UNSEAL_FORBID_FROM,
                         cash_yield_annual=yld)
        gs = _record(tag, res, "BLIND  %s+%s" % (arm, tag))
        sl = slice_report(res, [C.BLIND_UNSEAL_WINDOW])
        blind_rows.append({
            "label": label, "tag": tag, "role": role,
            "arm": arm, "cash_parking": mode, "caliber": "real_friction",
            "cash_yield_annual": yld,
            "metrics": sl["%s~%s" % C.BLIND_UNSEAL_WINDOW],
            "gate_stats": gs,
            "defensive_exposure": defensive_exposure(res, feat),
            "engine_config": res.get("engine_config"),
            "policy": pol.__dict__,
            "fit_info_by_fold": [f["metrics"].get("fit_info") for f in res["folds"]],
            "out_dir": str(od),
        })
        artifacts.append(str(od / "nav_oos.csv"))
        artifacts.append(str(od / "oos_metrics.json"))

    # ================= B. 全周期八折连续（2019-01-01 ~ 2026-11-03）=================
    for tag, mode, yld, role, label in modes:
        nocash = (tag == "locked_nocashrot")
        pol = final_policy("final_%s" % tag, mode,
                           low_snr_keep_cash=nocash, parking=(not nocash))
        od = out_dir / "fullcycle" / ("%s__%s" % (arm, tag))
        res = run_unseal(arm, feat, folds=C.FULL_CYCLE_FOLDS,
                         oos_window=C.FULL_CYCLE_WINDOW, out_dir=od, policy=pol,
                         top_k=top_k, forbid_from=C.UNSEAL_FORBID_FROM,
                         cash_yield_annual=yld)
        gs = _record(tag, res, "FULL   %s+%s" % (arm, tag))
        sl = slice_report(res, [C.FULL_CYCLE_WINDOW, C.BLIND_UNSEAL_WINDOW,
                                ("2019-01-01", "2023-12-31")])
        full_rows.append({
            "label": label, "tag": tag, "role": role,
            "arm": arm, "cash_parking": mode, "caliber": "real_friction",
            "cash_yield_annual": yld,
            "metrics": sl["%s~%s" % C.FULL_CYCLE_WINDOW],
            "gate_stats": gs,
            "defensive_exposure": defensive_exposure(res, feat),
            "slices": sl,
            "engine_config": res.get("engine_config"),
            "out_dir": str(od),
        })
        cross_rows.append({
            "label": "全周期切片→盲窗 · %s" % tag, "tag": tag, "role": role,
            "metrics": sl["%s~%s" % C.BLIND_UNSEAL_WINDOW],
        })
        artifacts.append(str(od / "nav_oos.csv"))
        artifacts.append(str(od / "oos_metrics.json"))
        if tag == "locked":
            regression = regression_vs_stage4(res)

    # ================= C. V2 同口径对照（连续权重 1.5bp，仅参考）=================
    if not args.skip_v2_caliber:
        pol = final_policy("final_locked", C.FINAL_CASH_PARKING)
        od = out_dir / "fullcycle_v2caliber" / ("%s__locked" % arm)
        res = run_unseal(arm, feat, folds=C.FULL_CYCLE_FOLDS,
                         oos_window=C.FULL_CYCLE_WINDOW, out_dir=od, policy=pol,
                         top_k=top_k, v2_caliber=True, forbid_from=C.UNSEAL_FORBID_FROM)
        _record("locked", res, "V2CAL  %s+locked" % arm)
        sl = slice_report(res, [C.FULL_CYCLE_WINDOW, C.BLIND_UNSEAL_WINDOW])
        full_rows.append({
            "label": "V5 %s + S2 + 现金（**V2 同口径**：连续权重/1.5bp/无整手/无佣金）**【参考】**" % arm,
            "tag": "v2caliber", "role": "reference",
            "arm": arm, "cash_parking": C.FINAL_CASH_PARKING, "caliber": "v2_comparable",
            "metrics": sl["%s~%s" % C.FULL_CYCLE_WINDOW],
            "gate_stats": (res["oos_metrics"].get("gate_stats") or {}),
            "defensive_exposure": defensive_exposure(res, feat),
            "slices": sl,
            "engine_config": res.get("engine_config"),
            "out_dir": str(od),
        })
        artifacts.append(str(od / "nav_oos.csv"))

    # ================= D. V2 盲窗对照（只读外部产物）=================
    v2_blind = {"available": False, "reason": "未提供 --v2-blind-metrics"}
    if args.v2_blind_metrics:
        p = Path(args.v2_blind_metrics)
        if p.is_file():
            doc = json.loads(p.read_text())
            v2_blind = {
                "available": True,
                "source": doc.get("source", str(p)),
                "caliber": doc.get("caliber", "unknown"),
                "note": doc.get("note", ""),
                "metrics": doc.get("metrics", {}),
            }
        else:
            v2_blind = {"available": False, "reason": "文件不存在：%s" % p}

    # ================= E. 验收判定 =================
    verdict = build_verdict(blind_rows, v2_blind, regression)

    summary = {
        "frozen": frozen,
        "regression_vs_stage4": regression,
        "blind_rows": blind_rows,
        "full_rows": full_rows,
        "crosscheck_rows": cross_rows,
        "v2_blind": v2_blind,
        "verdict_lines": verdict,
        "artifacts": artifacts,
    }
    (out_dir / "stage5_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    flat = []
    for kind, rows in (("blind", blind_rows), ("fullcycle", full_rows)):
        for r in rows:
            m = r["metrics"]
            flat.append({
                "scope": kind, "label": r["label"], "arm": r.get("arm"),
                "tag": r.get("tag"), "role": r.get("role"),
                "cash_parking": r.get("cash_parking"), "caliber": r.get("caliber"),
                "cash_yield_annual": r.get("cash_yield_annual"),
                "cagr": m.get("cagr"), "sharpe": m.get("sharpe"), "mdd": m.get("mdd"),
                "ann_vol": m.get("ann_vol"), "total_return": m.get("total_return"),
                "turnover_two_side_annual": m.get("turnover_two_side_annual"),
                "total_commission": m.get("total_commission"),
                "n_trades": m.get("n_trades"), "n_skipped_small": m.get("n_skipped_small"),
                "n_days": m.get("n_days"), "final_nav": m.get("final_nav"),
                "yearly": json.dumps(m.get("yearly") or {}, ensure_ascii=False),
            })
    pd.DataFrame(flat).to_csv(out_dir / "stage5_summary.csv", index=False)
    path = render(summary, out_dir)
    print("\n[stage5] 报告：%s" % path, flush=True)
    for line in verdict:
        print("[stage5] " + line, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
