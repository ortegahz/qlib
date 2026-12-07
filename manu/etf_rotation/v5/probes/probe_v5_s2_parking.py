#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 4 · 结构性现金再配置 —— 在 **P0 修复后的新最优门控配置 S2** 上重跑。

🔴 **为什么必须重跑**：P0 折溢价口径修复后，门控归因**完全反转**（MA60 从「必须留」变成
   「既伤收益又伤回撤」）⇒ 新的最优配置是 **S2 = 去掉 MA60 ＋ LOW_SNR ＋ QDII ＋ 停泊**。
   之前在脏数据（L3 口径）上跑的现金再配置结论**已作废**，必须在新最优配置上重做。

口径：arm3 主干；OOS 2019-01-01~2023-12-31；真实摩擦（3 万 / 未免五 5 元 / 100 股整手 / 5bp）。
四臂：B0 结构性现金 0% 收益（基线）｜B1 → 黄金 518880｜B2 → 国债 511260｜B3 → 黄金或国债。
落点：<RESULTS_ROOT>/v5/probes/s2_parking/（禁落 /tmp）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
from arms.walkforward import GatePolicy, run_walkforward  # noqa: E402
from execution.fill import EngineConfig, run_backtest  # noqa: E402

OUT_DIR = C.V5_RESULTS_ROOT / "probes" / "s2_parking"
ARM = "arm3"
#: 🔴 2026-12-04 追加：干净数据下 arm2 在 L3 门控下**反超** arm3 ⇒ 必须在**新最优门控 S2** 下重做模型对比
ARMS = ("arm3", "arm2", "arm1", "arm0")
MODES = (("B0_cash", "off"), ("B1_gold", "gold"), ("B2_bond", "bond"), ("B3_gold_or_bond", "gold_or_bond"))


def _engine(policy: GatePolicy):
    cfg = EngineConfig(
        apply_gates=True,
        apply_ma60=policy.ma60,
        apply_qdii=policy.qdii,
        qdii_premium_halt_threshold=policy.qdii_threshold,
    )
    return lambda t, f: run_backtest(t, f, cfg), cfg


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    feat = pd.read_csv(C.FEATURES_CSV, dtype={"code": str})
    feat["date"] = feat["date"].astype(str)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    feat = feat[feat["date"] < C.FORBIDDEN_FROM].copy()
    print("[s2park] 特征表：%d 行 / %d 只 / %s→%s"
          % (len(feat), feat["code"].nunique(), feat["date"].min(), feat["date"].max()), flush=True)

    rows = []
    for arm in ARMS:
        for label, mode in MODES:
            tag = "%s__%s" % (arm, label)
            pol = GatePolicy(name=tag, ma60=False, low_snr=True, qdii=True,
                             parking=True, cash_parking=mode)
            eng, cfg = _engine(pol)
            res = run_walkforward(arm, feat, out_dir=OUT_DIR / tag, engine=eng, policy=pol)
            m = res["oos_metrics"]
            gs = m.get("gate_stats") or {}
            rows.append({
                "model_arm": arm, "arm": tag, "cash_parking": mode,
                "cagr": m.get("cagr"), "sharpe": m.get("sharpe"), "mdd": m.get("mdd"),
                "ret_2023": m.get("ret_2023"),
                "turnover_two_side": m.get("turnover_two_side_annual"),
                "n_trades": m.get("n_trades"), "n_skipped_small": m.get("n_skipped_small"),
                "n_qdii_blocked": gs.get("n_qdii_blocked_total"),
                "n_low_snr": gs.get("n_low_snr"),
                "mean_structural_cash_weight": gs.get("mean_structural_cash_weight"),
                "total_structural_parked_weight": gs.get("total_structural_parked_weight"),
                "n_rebalances_with_structural_parking": gs.get("n_rebalances_with_structural_parking"),
                "total_commission": (m.get("engine_metrics") or {}).get("total_commission"),
                "final_nav": (m.get("engine_metrics") or {}).get("final_nav"),
            })
            print("[s2park] %-24s cash=%-13s 夏普=%.4f 年化=%.4f MDD=%.4f 2023=%.4f 双边换手=%.2f 成交=%s 停泊=%s"
                  % (tag, mode, m.get("sharpe", float("nan")), m.get("cagr", float("nan")),
                     m.get("mdd", float("nan")), m.get("ret_2023", float("nan")),
                     m.get("turnover_two_side_annual", float("nan")), m.get("n_trades"),
                     gs.get("total_structural_parked_weight")), flush=True)

    df = pd.DataFrame(rows)
    df.to_csv(OUT_DIR / "s2_parking_summary.csv", index=False)
    (OUT_DIR / "s2_parking_summary.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("\n[s2park] 报告：%s" % (OUT_DIR / "s2_parking_summary.csv"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
