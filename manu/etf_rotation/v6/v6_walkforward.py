#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V6 五折/多折滚动前推编排 ＝ **V5 `run_walkforward` 的逐行复制 ＋ V6 选股 + 相似度统计**。

🔴 V5 零改动；`sim_policy=None` ⇒ 与 V5 `run_walkforward` **逐位一致**（对拍守卫在 v6/tests）。
🔴 产物只落 `<RESULTS_ROOT>/v6/**`（调用方传 out_dir；默认 `config_v6.V6_FOLD_DIR / <arm>`）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V6_DIR = _HERE.parent
_V5_DIR = _V6_DIR.parent / "v5"
for _p in (str(_V6_DIR), str(_V5_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config_v5 as C  # noqa: E402
import config_v6 as C6  # noqa: E402
from arms.score import score_arm  # noqa: E402
from arms.walkforward import (  # noqa: E402
    GatePolicy,
    _day_index,
    _metrics_from_nav,
    _score_maps,
    _turnover_from_trades,
    build_fold_specs,
    daily_dispersion,
    rebalance_dates,
    trading_calendar,
)
from v6_select import SimilarityPolicy, select_targets_v6  # noqa: E402


def _sim_stats(gdf: pd.DataFrame) -> dict:
    """由 gate_audit 聚合相似度闸门统计（报告披露用）。"""
    if gdf is None or len(gdf) == 0 or "sim_enabled" not in gdf.columns:
        return {}
    on = gdf[gdf["sim_enabled"].fillna(False).astype(bool)]
    if len(on) == 0:
        return {}

    def _num(col):
        return pd.to_numeric(on[col], errors="coerce") if col in on.columns else pd.Series(dtype=float)

    blocked = _num("sim_blocked").fillna(0.0)
    unver = _num("sim_unverifiable_blocked").fillna(0.0)
    dfe = _num("sim_defensive_blocked").fillna(0.0)
    sold = _num("sim_held_conflict_sold").fillna(0.0)
    conf = _num("sim_selected_n_conflict_pairs").fillna(0.0)
    unver_pairs = _num("sim_selected_n_unverifiable_pairs").fillna(0.0)
    max_corr = _num("sim_selected_max_corr")
    max_ov = _num("sim_selected_max_overlap")
    return {
        "n_rebalances_with_gate": int(len(on)),
        "sim_blocked_total": int(blocked.sum()),
        "sim_unverifiable_blocked_total": int(unver.sum()),
        "sim_defensive_blocked_total": int(dfe.sum()),
        "sim_held_conflict_sold_total": int(sold.sum()),
        "n_rebalances_with_sim_block": int((blocked > 0).sum()),
        "n_rebalances_with_held_conflict_sold": int((sold > 0).sum()),
        "total_conflict_pairs_in_targets": int(conf.sum()),
        "n_rebalances_with_conflict_pairs": int((conf > 0).sum()),
        "total_unverifiable_pairs_in_targets": int(unver_pairs.sum()),
        "mean_selected_max_corr": float(max_corr.mean()) if max_corr.notna().any() else None,
        "max_selected_max_corr": float(max_corr.max()) if max_corr.notna().any() else None,
        "mean_selected_max_overlap": float(max_ov.mean()) if max_ov.notna().any() else None,
        "max_selected_max_overlap": float(max_ov.max()) if max_ov.notna().any() else None,
    }


def run_walkforward_v6(
    arm: str,
    feat: pd.DataFrame,
    out_dir: Optional[Path] = None,
    engine: Optional[Callable] = None,
    gate_fn: Optional[Callable] = None,
    top_k: Optional[int] = None,
    policy: Optional[GatePolicy] = None,
    sim_provider=None,
    sim_policy: Optional[SimilarityPolicy] = None,
) -> dict:
    """跑一臂的滚动前推（**OOS 拼接 + 逐折产物**）；窗口常量**运行期**从 config_v5 取
    （⇒ 与 V5 的 `unsealed()` 开盲上下文兼容）。"""
    if engine is None:
        from execution.fill import run_backtest  # type: ignore
        engine = run_backtest
    if gate_fn is None:
        from execution.gates import market_state  # type: ignore
        gate_fn = market_state
    top_k = int(top_k or C.TOP_K)
    policy = policy or GatePolicy()

    feat = feat.copy()
    feat["date"] = feat["date"].astype(str)
    forbidden = feat[feat["date"] >= C.FORBIDDEN_FROM]
    if len(forbidden):
        raise ValueError("🔴 特征表含单盲段数据（%d 行，>= %s）⇒ 拒绝运行"
                         % (len(forbidden), C.FORBIDDEN_FROM))
    cal = trading_calendar(feat)
    specs = build_fold_specs(cal)
    rebal = rebalance_dates(cal)
    day_index = _day_index(feat)

    out_root = Path(out_dir) if out_dir else (C6.V6_FOLD_DIR / arm)
    out_root.mkdir(parents=True, exist_ok=True)

    folds: list[dict] = []
    holdings: dict = {}
    for spec in specs:
        train_df = feat[(feat["date"] >= spec.train_start) &
                        (feat["date"] <= spec.train_end_effective)]
        oos_df = feat[(feat["date"] >= spec.oos_start) & (feat["date"] <= spec.oos_end)]
        if oos_df.empty:
            raise ValueError("🔴 折 %d 的 OOS 段无数据" % spec.fold_id)
        need_train = arm in ("arm2", "arm3")
        scores = score_arm(arm, feat, train_df if need_train else None)
        score_maps = _score_maps(scores)
        disp_hist = daily_dispersion(scores)
        oos_rebal = [d for d in rebal if spec.oos_start <= d <= spec.oos_end]
        targets, audit = select_targets_v6(feat, scores, oos_rebal, holdings, gate_fn, top_k,
                                          day_index=day_index, score_maps=score_maps,
                                          disp_hist=disp_hist, policy=policy,
                                          sim_provider=sim_provider, sim_policy=sim_policy)
        if not targets.empty:
            last_d = targets["signal_date"].max()
            holdings = targets[targets["signal_date"] == last_d].set_index("code")["weight"].to_dict()
        res = engine(targets, feat)
        nav = getattr(res, "nav", None)
        trades = getattr(res, "trades", None)
        eng_metrics = dict(getattr(res, "metrics", {}) or {})
        if nav is not None and len(nav):
            d = nav["date"].astype(str)
            nav = nav[(d >= spec.oos_start_actual) & (d <= spec.oos_end_actual)].reset_index(drop=True)
        one, two = _turnover_from_trades(trades, nav)
        m = _metrics_from_nav(nav, one, two,
                              int(eng_metrics.get("n_trades", 0)),
                              int(eng_metrics.get("n_skipped_small", 0)))
        m["engine_metrics"] = eng_metrics
        m["fit_info"] = scores.attrs.get("fit_info", {})
        fold_dir = out_root / ("fold%d" % spec.fold_id)
        fold_dir.mkdir(parents=True, exist_ok=True)
        targets.to_csv(fold_dir / "targets.csv", index=False)
        nav.to_csv(fold_dir / "nav.csv", index=False)
        if trades is not None:
            trades.to_csv(fold_dir / "trades.csv", index=False)
        with (fold_dir / "metrics.json").open("w") as fh:
            json.dump({"fold": spec.as_dict(), "metrics": m,
                       "selection_audit": audit},
                      fh, ensure_ascii=False, indent=2, default=str)
        folds.append({"spec": spec.as_dict(), "metrics": m,
                      "nav": nav, "targets": targets, "trades": trades,
                      "audit": audit,
                      "dir": str(fold_dir)})

    # ---- OOS：全窗口连续撮合（持仓跨折延续，不在折边界清仓）----
    all_targets = pd.concat([f["targets"] for f in folds], ignore_index=True)
    all_targets = all_targets.sort_values(["signal_date", "code"]).reset_index(drop=True)
    oos_res = engine(all_targets, feat)
    nav_all = getattr(oos_res, "nav", None)
    trades_all = getattr(oos_res, "trades", None)
    rebalances_all = getattr(oos_res, "rebalances", None)
    eng_all = dict(getattr(oos_res, "metrics", {}) or {})
    oos_first = specs[0].oos_start_actual
    if nav_all is not None and len(nav_all):
        d = nav_all["date"].astype(str)
        nav_all = nav_all[d <= specs[-1].oos_end_actual].reset_index(drop=True)
        pad_days = [x for x in cal if oos_first <= x < str(nav_all["date"].iloc[0])]
        if pad_days:
            pad = pd.DataFrame({
                "date": pad_days,
                "nav": C.INITIAL_CAPITAL,
                "cash": C.INITIAL_CAPITAL,
                "position_value": 0.0,
                "n_positions": 0,
            })
            nav_all = pd.concat([pad, nav_all], ignore_index=True)
    one, two = _turnover_from_trades(trades_all, nav_all)
    n_trades = int(eng_all.get("n_trades", 0))
    n_skipped = int(eng_all.get("n_skipped_small", 0))
    oos_metrics = _metrics_from_nav(nav_all, one, two, n_trades, n_skipped)
    oos_metrics["n_folds"] = len(folds)
    oos_metrics["oos_window"] = list(C.WALK_FORWARD_OOS_WINDOW)
    oos_metrics["engine_metrics"] = eng_all

    # ---- 门控生效统计（与 V5 同口径 ＋ V6 相似度统计）----
    gate_rows = []
    for f in folds:
        for d, a in (f.get("audit") or {}).items():
            gate_rows.append({"fold": f["spec"]["fold_id"], "signal_date": d, **a})
    if gate_rows:
        gdf = pd.DataFrame(gate_rows)
        _pool = pd.to_numeric(gdf["pool_size"], errors="coerce")
        _pool_ok = bool(_pool.notna().any())
        oos_metrics["gate_stats"] = {
            "n_rebalances": int(len(gdf)),
            "n_low_snr": int(gdf["low_snr"].astype(bool).sum()),
            "n_ma60_blocked_total": int(gdf["ma60_blocked"].sum()),
            "n_qdii_blocked_total": int(gdf["qdii_blocked"].sum()),
            "n_rebalances_with_ma60_block": int((gdf["ma60_blocked"] > 0).sum()),
            "n_rebalances_with_qdii_block": int((gdf["qdii_blocked"] > 0).sum()),
            "n_ma60_forced_sell_total": int(gdf.get("ma60_forced_sell", pd.Series(dtype=int)).sum()),
            "avg_candidates": float(gdf["n_candidates"].mean()),
            "avg_selected": float(gdf["selected"].map(len).mean()),
            "min_pool_size": int(_pool.min()) if _pool_ok else None,
            "median_pool_size": float(_pool.median()) if _pool_ok else None,
            "mean_equity_weight": float(gdf["equity_weight"].mean()),
            "mean_defensive_weight": float(gdf["defensive_weight"].mean()),
            "mean_idle_cash_weight": float(gdf["idle_cash_weight"].mean()),
            "mean_gate_freed_weight": float(gdf["gate_freed_weight"].mean()),
            "total_parked_weight": float(gdf["parked_weight"].sum()),
            "mean_structural_cash_weight": float(gdf["structural_cash_weight"].mean()),
            "total_structural_parked_weight": float(gdf["structural_parked_weight"].sum()),
            "n_rebalances_with_structural_parking": int((gdf["structural_parked_weight"] > 0).sum()),
        }
        sim_stats = _sim_stats(gdf)
        if sim_stats:
            oos_metrics["sim_stats"] = sim_stats
        gdf.to_csv(out_root / "gate_audit.csv", index=False)
        if "sim_blocked_detail" in gdf.columns:
            det = []
            for _, r in gdf.iterrows():
                for item in (r.get("sim_blocked_detail") or []):
                    if isinstance(item, dict):
                        det.append({"fold": r.get("fold"), "signal_date": r.get("signal_date"), **item})
                for item in (r.get("sim_held_conflict_detail") or []):
                    if isinstance(item, dict):
                        det.append({"fold": r.get("fold"), "signal_date": r.get("signal_date"),
                                    "kind": "held_conflict_sold", **item})
            if det:
                pd.DataFrame(det).to_csv(out_root / "sim_audit.csv", index=False)

    out_root.mkdir(parents=True, exist_ok=True)
    nav_all.to_csv(out_root / "nav_oos.csv", index=False)
    if trades_all is not None:
        trades_all.to_csv(out_root / "trades_oos.csv", index=False)
    with (out_root / "oos_metrics.json").open("w") as fh:
        json.dump(oos_metrics, fh, ensure_ascii=False, indent=2, default=str)
    return {
        "arm": arm,
        "top_k": top_k,
        "policy": policy.__dict__,
        "sim_policy": (sim_policy.as_dict() if sim_policy is not None else None),
        "specs": [s.as_dict() for s in specs],
        "folds": [{"spec": f["spec"], "metrics": f["metrics"], "dir": f["dir"]} for f in folds],
        "selection_audit": {d: a for f in folds for d, a in (f.get("audit") or {}).items()},
        "oos_metrics": oos_metrics,
        "nav_oos": nav_all,
        "trades_oos": trades_all,
        "rebalances_oos": rebalances_all,
        "out_dir": str(out_root),
    }


__all__ = ["run_walkforward_v6"]
