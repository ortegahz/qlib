#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V6 唯一配置源（**只放 V6 自己的东西**；其余口径一律 import V5 的 config_v5 ⇒ 逐位同源）。

🔴 **V6 ＝ 研究分支**：V5（online）/ V2 / V1 **零改动**。
🔴 落点铁律（rules.md §十六 · 双根化）：V6 数据只落 <DATASET_ROOT>/v6/，产物只落 <RESULTS_ROOT>/v6/。
🔴 **只读引用** V5：`config_v5`（口径常量）、`C5.FEATURES_CSV`（特征表）、`etf_holdings.csv`（成分表）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_V6_DIR = _HERE.parent
_V5_DIR = _V6_DIR.parent / "v5"
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C5  # noqa: E402

#: --------------------------------------------------------------------------
#: 路径（双根化；🔴 不许写 v1/v2/v3/v4/v5 的任何目录）
#: --------------------------------------------------------------------------
DATASET_ROOT = C5.DATASET_ROOT
RESULTS_ROOT = C5.RESULTS_ROOT
V6_DATASET_ROOT = DATASET_ROOT / "v6"
V6_RESULTS_ROOT = RESULTS_ROOT / "v6"
V6_FOLD_DIR = V6_RESULTS_ROOT / "fold"
V6_BLIND_DIR = V6_RESULTS_ROOT / "blind"

#: **只读**输入（V5 特征表 ＋ 成分权重表）—— 口径与 V5 同源，V6 不复制、不改写
V5_FEATURES_CSV = C5.FEATURES_CSV
ETF_HOLDINGS_CSV = Path(os.environ.get(
    "ETF_ROTATION_ETF_HOLDINGS_CSV",
    str(DATASET_ROOT / "etf" / "etf_holdings.csv")))

#: --------------------------------------------------------------------------
#: 🔴 相似度闸门 —— **单一事实源**（报告 / 披露 / 测试都从这里取）
#: --------------------------------------------------------------------------
#: 总开关（False ⇒ V6 与 V5 逐位一致，作对照臂）
SIMILARITY_GATE_ENABLED = True
#: 穿透成分重叠度硬互斥阈值（"高于" = 严格大于）
SIMILARITY_OVERLAP_THRESHOLD = 0.20
#: 滚动相关性窗口（交易日）
SIMILARITY_CORR_WINDOW = 60
#: 滚动相关性硬互斥阈值（"高于" = 严格大于）
SIMILARITY_CORR_THRESHOLD = 0.75
#: 相关性所用价格列（V5 面板的前复权收盘价；与动量同源）
SIMILARITY_PRICE_FIELD = "close"
#: 不可核验（成分查不到 **且** 相关性算不出）⇒ 新开仓 fail-closed
SIMILARITY_FAIL_CLOSED_NEW = True
#: 🔴 V6 刻意偏离 V2：留存席之间冲突 ⇒ 卖出排名较低者（用户要求「不允许持仓相似度高于阈值」）
SIMILARITY_FORCE_SELL_HELD_CONFLICT = True
#: 避险承接 / 避险停泊（V5 第 ④/⑤ 步）是否也过闸门
SIMILARITY_APPLY_TO_DEFENSIVE = True

#: 5 折标定用的候选网格（**开盲前写死**；顺序即预声明选参序）
SIMILARITY_GRID = (
    (0.20, 0.75),
    (0.20, 0.85),
    (0.30, 0.75),
    (0.30, 0.85),
    (0.40, 0.75),
    (0.40, 0.85),
)
#: 选参判据（预声明；三条同时满足才接受）
CALIB_MIN_AVG_SELECTED = 2.5
CALIB_MAX_SHARPE_DROP = 0.15
CALIB_MIN_CORR_REDUCTION = 0.05

#: --------------------------------------------------------------------------
#: 测试协议（与 V5 完全同口径）
#: --------------------------------------------------------------------------
EVAL_START = C5.EVAL_START
EVAL_END = C5.EVAL_END
FORBIDDEN_FROM = C5.FORBIDDEN_FROM
BLIND_UNSEAL_WINDOW = C5.BLIND_UNSEAL_WINDOW
BLIND_WALK_FORWARD_FOLDS = C5.BLIND_WALK_FORWARD_FOLDS
FULL_CYCLE_FOLDS = C5.FULL_CYCLE_FOLDS
FULL_CYCLE_WINDOW = C5.FULL_CYCLE_WINDOW
UNSEAL_FORBID_FROM = C5.UNSEAL_FORBID_FROM
FINAL_MODEL_ARM = C5.FINAL_MODEL_ARM
FINAL_TOP_K = C5.FINAL_TOP_K
ACCEPT_BLIND_MDD_FLOOR = C5.ACCEPT_BLIND_MDD_FLOOR
#: 2026 年子区间（用户要求「2026 年的盲测」⇒ 单独切片披露）
BLIND_2026_WINDOW = ("2026-01-01", C5.BLIND_SEGMENT_END)
#: V2 盲窗基线（**只读**；V5 阶段 5 已落盘的那份）
V2_BLIND_BASELINE_JSON = RESULTS_ROOT / "v5" / "stage5" / "v2_baseline" / "v2_blind_metrics.json"
#: V5 阶段 4 冻结件（**只读**；V6 对照臂零漂移比对用）
V5_STAGE4_REF_NAV = RESULTS_ROOT / "v5" / "probes" / "s2_parking" / "arm2__B0_cash" / "nav_oos.csv"


def ensure_dirs() -> None:
    """建目录（🔴 只许建 V6 自己的两个根）。"""
    for d in (V6_DATASET_ROOT, V6_RESULTS_ROOT, V6_FOLD_DIR, V6_BLIND_DIR):
        d.mkdir(parents=True, exist_ok=True)


def thresholds(overlap: float | None = None, corr: float | None = None) -> dict:
    """阈值快照（报告 / 冻结证据 / 披露用）。"""
    return {
        "enabled": bool(SIMILARITY_GATE_ENABLED),
        "overlap": float(SIMILARITY_OVERLAP_THRESHOLD if overlap is None else overlap),
        "corr": float(SIMILARITY_CORR_THRESHOLD if corr is None else corr),
        "corr_window": int(SIMILARITY_CORR_WINDOW),
        "price_field": SIMILARITY_PRICE_FIELD,
        "fail_closed_new": bool(SIMILARITY_FAIL_CLOSED_NEW),
        "force_sell_held_conflict": bool(SIMILARITY_FORCE_SELL_HELD_CONFLICT),
        "apply_to_defensive": bool(SIMILARITY_APPLY_TO_DEFENSIVE),
    }
