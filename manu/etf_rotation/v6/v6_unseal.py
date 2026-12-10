#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V6 开盲编排 ＝ V5 arms.unseal.run_unseal 的逐行复制，只把 run_walkforward 换成 V6 版。

🔴 窗口覆盖（unsealed()）、撮合引擎（make_engine）、终局门控（final_policy）、
   切片指标（window_metrics / slice_report）、避险敞口诊断（defensive_exposure）
   全部复用 V5 实现 ⇒ V6 与 V5 的唯一差异就是相似度闸门。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional, Sequence

import pandas as pd

_HERE = Path(__file__).resolve()
_V6_DIR = _HERE.parent
_V5_DIR = _V6_DIR.parent / "v5"
for _p in (str(_V6_DIR), str(_V5_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config_v5 as C  # noqa: E402
from arms.unseal import (  # noqa: E402
    defensive_exposure,
    final_policy,
    make_engine,
    slice_report,
    unsealed,
    window_metrics,
)
from v6_select import SimilarityPolicy  # noqa: E402
from v6_walkforward import run_walkforward_v6  # noqa: E402


def run_unseal_v6(arm: str, feat: pd.DataFrame, *, folds: Sequence[tuple],
                  oos_window: Sequence[str], out_dir: Path, policy,
                  top_k: Optional[int] = None, v2_caliber: bool = False,
                  forbid_from: Optional[str] = None,
                  cash_yield_annual: float = 0.0,
                  sim_provider=None,
                  sim_policy: Optional[SimilarityPolicy] = None) -> dict:
    """跑一次开盲口径的滚动前推（V6 版）。"""
    ff = str(forbid_from if forbid_from is not None else C.UNSEAL_FORBID_FROM)
    feat = feat.copy()
    feat["date"] = feat["date"].astype(str)
    feat = feat[feat["date"] < ff].reset_index(drop=True)
    engine, cfg = make_engine(policy, v2_caliber=v2_caliber, forbid_from=forbid_from,
                              cash_yield_annual=cash_yield_annual,
                              start_from=str(oos_window[0]))
    with unsealed(ff, folds, oos_window):
        res = run_walkforward_v6(arm, feat, out_dir=Path(out_dir), engine=engine,
                                 top_k=top_k, policy=policy,
                                 sim_provider=sim_provider, sim_policy=sim_policy)
    res["engine_config"] = {
        "initial_capital": cfg.initial_capital, "lot_size": cfg.lot_size,
        "commission_min": cfg.commission_min, "commission_rate": cfg.commission_rate,
        "slippage_bp": cfg.slippage_bp, "min_trade_amount": cfg.min_trade_amount,
        "execution_offset_days": cfg.execution_offset_days,
        "forbid_from": cfg.forbid_from,
        "caliber": "v2_comparable" if v2_caliber else "real_friction",
        "cash_yield_annual": cfg.cash_yield_annual,
        "start_from": cfg.start_from,
    }
    return res


__all__ = ["run_unseal_v6", "final_policy", "make_engine", "unsealed",
           "window_metrics", "slice_report", "defensive_exposure"]
