#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 3 · **输入端特征蒸馏**：只投喂 Top-8 候选 × 5 维浓缩摘要。

🔴 **V2 的病根**：TA 被投喂了**全量 Qlib 原始表** ⇒ 一张卡的信息量远超模型能消化的规模
   ⇒ TA 只能靠「听起来合理」编结论 ⇒ 输出成散文 ⇒ 规则层解析失败。
🔴 **V5 的解法**：**只给 5 个数**（每个候选 5 维）＋ 少量上下文字段 ＋ 市场状态 ＋ 政策块。

🔴 **5 维怎么定的（与规范 §2.3 的映射，必须可追溯）**
    规范原文列了 6 项（原生总分 / 上期排名变化 / mom_20、60 / MA60 安全垫 / share_chg_20d /
    iopv_prem）却写「5 维」⇒ 本实现把「**MA60 安全垫**」归为**上下文字段**
    （它是「能不能买」的判定依据，不是排序维度），5 维取：
      1. score      —— 原生总分（**已是截面 pct rank**，[0,1]）
      2. rank_delta —— 上期排名变化：0.5 + (rank_now − rank_prev)/2（∈[0,1]，保留符号）
      3. mom        —— 动量：mean(cs_rank(mom_20), cs_rank(mom_60))（两个动量窗口合成 1 维）
      4. flow       —— 资金流：cs_rank(share_chg_20d)（**深市恒 NaN ⇒ 中性 0.5**）
      5. prem       —— 折溢价：cs_rank(prem_used)（**因果滞后**：国内 T−1、QDII T−2）
    上下文字段（config_v5.TA_CONTEXT_FIELDS）：ma60_buffer / above_ma60 / is_qdii /
    is_defensive；另附 prem_used、iopv_prem_z20、name、track、bucket 便于 TA 判断。

🔴 **无前视**：蒸馏只读**信号日当天及更早**的数据（rank_delta 用的是**上一个信号日**的分数）。
   payload 里的 input_dates 落实际读到的日期，自测里做**扰动反证**。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
from execution.gates import as_bool  # noqa: E402
from features.feature_sets import cs_rank  # noqa: E402

#: 折溢价维用哪个列（**因果滞后后的** prem_used ⇒ 与规则层熔断同口径）
PREM_DIM_COLUMN = "prem_used"
#: 动量维的两个窗口
MOM_DIM_COLUMNS = ("mom_20", "mom_60")
#: 资金流维的列
FLOW_DIM_COLUMN = "share_chg_20d"


def _prev_signal_date(scores_by_date: dict, date: str) -> Optional[str]:
    """scores_by_date 里**严格早于** date 的最近一个信号日。"""
    cands = [str(d) for d in scores_by_date.keys() if str(d) < str(date)]
    if not cands:
        return None
    return max(cands)


def _cs_rank_in_day(day: pd.DataFrame, col: str) -> pd.Series:
    """在**当日可选池**上做截面 pct rank（NaN → RANK_NEUTRAL_FILL）。

    🔴 口径与 features/feature_sets.cs_rank **完全同源**（直接调用它，不另写一套）
       ⇒ 深市 share_chg_* 的中性填充 0.5 是**唯一实现点**。
    """
    if col not in day.columns:
        return pd.Series(float("nan"), index=day.index)
    r = cs_rank(day[["date", "code", col]].copy(), [col], fill=C.RANK_NEUTRAL_FILL)
    return r.set_index("code")[col]


def _f(value) -> float:
    """安全转 float（NaN / None / 不可解析 ⇒ NaN）。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return float("nan")
    return v


def build_payload(
    feat: pd.DataFrame,
    scores_by_date: dict,
    date: str,
    *,
    market_state: Optional[dict] = None,
    policy: Optional[dict] = None,
    top_k: Optional[int] = None,
) -> dict:
    """构造某一个信号日的 **TA 输入 payload**（蒸馏后的 5 维摘要）。

    参数
    ----
    feat          : 特征表（含 date/code/pit_eligible/ma60/prem_used/…）
    scores_by_date: {date_str: DataFrame[code, score, score_raw]}（arm 打分结果）
    date          : 信号日
    market_state  : 规则层市场状态（execution.gates.market_state 的返回值，可选）
    policy        : 外部政策情报（可选；**没有就给显式空占位，不许编造**）
    top_k         : 候选席位数（默认 config_v5.TA_TOP_K）

    返回
    ----
    dict（可直接 json.dumps 投喂 TA）
    """
    date = str(date)
    top_k = int(top_k or C.TA_TOP_K)

    day = feat[feat["date"].astype(str) == date].copy()
    if day.empty:
        raise ValueError("🔴 特征表里没有信号日 %s 的数据" % date)
    if "pit_eligible" in day.columns:
        day = day[as_bool(day["pit_eligible"])].copy()

    sc = scores_by_date.get(date)
    if sc is None:
        raise ValueError("🔴 没有信号日 %s 的打分结果" % date)
    sc = sc[["code", "score"]].copy()
    sc["code"] = sc["code"].astype(str)
    sc["score"] = pd.to_numeric(sc["score"], errors="coerce")

    # 🔴 用 **merge 按 code 对齐**（绝不按位置对齐 ⇒ 避免「张冠李戴且不抛异常」）
    day["code"] = day["code"].astype(str)
    day = day.merge(sc, on="code", how="inner")
    day = day[day["score"].notna()].copy()
    pool_size = int(len(day))
    day = day.sort_values("score", ascending=False, kind="mergesort").reset_index(drop=True)

    # ---- 5 维（**在可选池上**做截面 rank，再取 Top-8）----
    prev_date = _prev_signal_date(scores_by_date, date)
    rank_delta = pd.Series(0.0, index=day.index)
    if prev_date is not None:
        prev = scores_by_date.get(prev_date)
        if prev is not None and "score" in prev.columns:
            pm = prev[["code", "score"]].copy()
            pm["code"] = pm["code"].astype(str)
            pm["score"] = pd.to_numeric(pm["score"], errors="coerce")
            prev_rank = pm.set_index("code")["score"]
            cur_rank = day.set_index("code")["score"]
            both = cur_rank.index.intersection(prev_rank.index)
            if len(both):
                delta = (cur_rank.loc[both] - prev_rank.loc[both]).astype(float)
                pos = day.set_index("code").index.get_indexer(both)
                rank_delta.iloc[pos] = delta.to_numpy()
    dim_rank_delta = 0.5 + rank_delta / 2.0

    r_mom20 = _cs_rank_in_day(day, MOM_DIM_COLUMNS[0])
    r_mom60 = _cs_rank_in_day(day, MOM_DIM_COLUMNS[1])
    dim_mom = (r_mom20 + r_mom60) / 2.0
    dim_flow = _cs_rank_in_day(day, FLOW_DIM_COLUMN)
    dim_prem = _cs_rank_in_day(day, PREM_DIM_COLUMN)

    top = day.head(top_k).copy()
    cand_rows = []
    for idx, r in top.iterrows():
        code = str(r["code"])
        ma60_f = _f(r.get("ma60", np.nan))
        close_f = _f(r.get("close", np.nan))
        buffer = (close_f / ma60_f - 1.0) if (ma60_f > 0 and np.isfinite(close_f)) else float("nan")
        cand_rows.append({
            "code": code,
            "name": str(r.get("name", "")),
            "track": str(r.get("track", "")),
            "bucket": str(r.get("bucket", "")),
            "dims": {
                "score": float(r["score"]),
                "rank_delta": float(dim_rank_delta.loc[idx]),
                "mom": float(dim_mom.get(code, float("nan"))),
                "flow": float(dim_flow.get(code, float("nan"))),
                "prem": float(dim_prem.get(code, float("nan"))),
            },
            "context": {
                "ma60_buffer": float(buffer),
                "above_ma60": bool(as_bool(pd.Series([r.get("above_ma60", False)])).iloc[0]),
                "is_qdii": bool(as_bool(pd.Series([r.get("is_qdii", False)])).iloc[0]),
                "is_defensive": bool(as_bool(pd.Series([r.get("is_defensive", False)])).iloc[0]),
                "prem_used": _f(r.get("prem_used", np.nan)),
                "iopv_prem_z20": _f(r.get("iopv_prem_z20", np.nan)),
            },
        })

    if market_state:
        ms = {
            "breadth": market_state.get("breadth"),
            "dispersion": market_state.get("dispersion"),
            "dispersion_threshold": market_state.get("dispersion_threshold"),
            "low_snr": bool(market_state.get("low_snr", False)),
            "equity_cap_hint": market_state.get("equity_cap"),
            "hold_buffer": market_state.get("hold_buffer"),
            "pool_size": market_state.get("pool_size", pool_size),
        }
    else:
        ms = {
            "breadth": None, "dispersion": None, "dispersion_threshold": None,
            "low_snr": False, "equity_cap_hint": float(C.NORMAL_EQUITY_CAP),
            "hold_buffer": int(C.NORMAL_HOLD_BUFFER), "pool_size": pool_size,
        }

    pol = policy if policy else {
        "source": "none",
        "items": [],
        "note": "本轮无外部政策情报源；TA 不得编造任何政策内容。",
    }

    input_dates = [date] + ([prev_date] if prev_date else [])
    return {
        "schema_version": C.TA_SCHEMA_VERSION,
        "asof_date": date,
        "max_input_date": max(input_dates),
        "input_dates": sorted(input_dates),
        "top_k": top_k,
        "dims": list(C.TA_FEATURE_DIMS),
        "context_fields": list(C.TA_CONTEXT_FIELDS),
        # 🔴 命名刻意与 market_state.pool_size 区分：这里是「当日**有分数**的可选池只数」，
        #    而 market_state.pool_size 是门控 breadth 的分母（**只算 A 股权益**）⇒ 两者口径不同。
        "n_scored_pool": pool_size,
        "n_candidates": len(cand_rows),
        "market_state": ms,
        "policy_intel": pol,
        "candidates": cand_rows,
        "instructions": (
            "只依据以上 JSON 判断；只输出一个 JSON 对象（字段：asof_date / market_regime / "
            "equity_cap / defensive_allocation / veto_list / rationale）；equity_cap 是精确数字；"
            "veto_list 每条含 code / reason_type / summary。"
        ),
    }
