#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 4 · QDII 溢价熔断**阈值敏感度扫描**（P0 折溢价修复之后必须重做）。

🔴 **为什么必须扫**：P0 修复前，折溢价用的是「前复权 close / 单位净值」⇒ 分红标的上
   系统性失真（15/44 只失真）⇒ 跨境 QDII 的 `prem_used` 也被污染 ⇒ **0.8% 熔断几乎不触发
   （实测 1 次）＝ 看起来「白送 +0.019 夏普」**。修复后真实溢价是真的（513100 中位 +0.49%、
   p90 +1.95%）⇒ **0.8% 熔断会拦掉 23.3% 的 QDII 信号** ⇒ 阈值需要重新标定。

口径：arm3 主干 ＋ MA60 ＋ LOW_SNR（= L3）＋ 不同 QDII 阈值；OOS 2019-01-01~2023-12-31；
      真实摩擦（3 万本金 / 未免五 5 元 / 100 股整手 / 5bp）。
落点：<RESULTS_ROOT>/v5/probes/qdii_threshold_sweep/（禁落 /tmp）。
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

OUT_DIR = C.V5_RESULTS_ROOT / "probes" / "qdii_threshold_sweep"
ARM = "arm3"
#: 扫描的阈值；None = **不熔断**（熔断关掉）
THRESHOLDS = (None, 0.008, 0.012, 0.015, 0.020, 0.030, 0.050)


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
    n_all = len(feat)
    feat = feat[feat["date"] < C.FORBIDDEN_FROM].copy()
    print("[sweep] 特征表 %s：%d 行 → 裁盲段后 %d 行 / %d 只 / %s→%s"
          % (C.FEATURES_CSV, n_all, len(feat), feat["code"].nunique(),
             feat["date"].min(), feat["date"].max()), flush=True)

    rows = []
    for thr in THRESHOLDS:
        name = "qdii_off" if thr is None else "thr_%s" % ("%.3f" % thr).replace(".", "p")
        pol = GatePolicy(name=name, ma60=True, low_snr=True,
                         qdii=(thr is not None), qdii_threshold=thr)
        eng, cfg = _engine(pol)
        res = run_walkforward(ARM, feat, out_dir=OUT_DIR / name, engine=eng, policy=pol)
        m = res["oos_metrics"]
        gs = m.get("gate_stats") or {}
        rows.append({
            "threshold": "OFF" if thr is None else thr,
            "layer": name,
            "cagr": m.get("cagr"), "sharpe": m.get("sharpe"), "mdd": m.get("mdd"),
            "ret_2023": m.get("ret_2023"),
            "turnover_two_side": m.get("turnover_two_side_annual"),
            "n_trades": m.get("n_trades"),
            "n_skipped_small": m.get("n_skipped_small"),
            "n_qdii_blocked": gs.get("n_qdii_blocked_total"),
            "n_rebalances_with_qdii_block": gs.get("n_rebalances_with_qdii_block"),
            "n_ma60_blocked": gs.get("n_ma60_blocked_total"),
            "n_low_snr": gs.get("n_low_snr"),
            "total_commission": (m.get("engine_metrics") or {}).get("total_commission"),
        })
        print("[sweep] thr=%-7s 夏普=%.4f 年化=%.4f MDD=%.4f 2023=%.4f 双边换手=%.2f 熔断=%s"
              % (rows[-1]["threshold"], m.get("sharpe", float("nan")),
                 m.get("cagr", float("nan")), m.get("mdd", float("nan")),
                 m.get("ret_2023", float("nan")),
                 m.get("turnover_two_side_annual", float("nan")),
                 gs.get("n_qdii_blocked_total")), flush=True)

    df = pd.DataFrame(rows)
    df.to_csv(OUT_DIR / "qdii_threshold_sweep.csv", index=False)
    (OUT_DIR / "qdii_threshold_sweep.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    best = df.sort_values("sharpe", ascending=False).iloc[0]
    print("\n[sweep] 夏普最优：threshold=%s sharpe=%.4f mdd=%.4f 2023=%.4f"
          % (best["threshold"], best["sharpe"], best["mdd"], best["ret_2023"]))
    print("[sweep] 报告：%s" % (OUT_DIR / "qdii_threshold_sweep.csv"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
