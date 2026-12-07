#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 3 · **规则层合并**：TA 的一票否决与仓位上限如何落到目标权重上。

🔴 **权限边界（不可越权）**
    * TA **只能收紧**仓位上限：final_cap = min(规则层 equity_cap, TA equity_cap)
      （TA 说 0.80 而规则层因 LOW_SNR 只给 0.20 ⇒ **规则层赢**）。
    * TA **不能放松**规则层的风险控制（越权 = 放大风险）。
    * TA 否决 ⇒ 该代码**不许**出现在最终目标权重里（**一票否决 100% 落地**）。
    * 被否决释放出来的权重 ⇒ **留现金**（停泊是规则层的事，TA 不越权）。
    * TA 输出**降级**（不合规）⇒ 目标权重**一字不改**（＝纯量化规则层的确定性兜底）。
      🔴 降级时**不许**用 NORMAL_EQUITY_CAP 去覆盖规则层的 LOW_SNR 压仓（那是放松风险）。

🔴 **`equity_cap` 只管「权益」部分（重要口径）**
    规则层在 LOW_SNR 时会把释放的仓位**停泊到国债/黄金** ⇒ 目标权重的**总和**可以
    **大于** equity_cap（例如 equity_cap=0.20 但总权重 0.80：0.20 权益 ＋ 0.60 避险）。
    ⇒ 合并时必须区分「权益行」与「避险行」：**只缩放权益行**，避险行不动。
    缺省（equity_codes=None）⇒ 把所有行都当权益（保守口径）。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
from ta.schema import TaDecision  # noqa: E402


@dataclass
class MergeResult:
    """一次合并的结果（**全部可审计**）。"""

    targets: pd.DataFrame
    applied: bool = False
    degraded: bool = False
    degrade_reason: str = ""
    rules_cap: float = 0.0
    ta_cap: float = 0.0
    final_cap: float = 0.0
    vetoed_codes: list = field(default_factory=list)
    freed_weight: float = 0.0
    equity_weight_before: float = 0.0
    equity_weight_after: float = 0.0
    total_weight_before: float = 0.0
    total_weight_after: float = 0.0
    notes: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "applied": bool(self.applied),
            "degraded": bool(self.degraded),
            "degrade_reason": self.degrade_reason,
            "rules_cap": float(self.rules_cap),
            "ta_cap": float(self.ta_cap),
            "final_cap": float(self.final_cap),
            "vetoed_codes": list(self.vetoed_codes),
            "freed_weight": float(self.freed_weight),
            "equity_weight_before": float(self.equity_weight_before),
            "equity_weight_after": float(self.equity_weight_after),
            "total_weight_before": float(self.total_weight_before),
            "total_weight_after": float(self.total_weight_after),
            "notes": list(self.notes),
        }


def merge_ta_into_targets(
    targets: pd.DataFrame,
    decision: TaDecision,
    *,
    rules_cap: float,
    signal_date: Optional[str] = None,
    equity_codes: Optional[set] = None,
) -> MergeResult:
    """把一次 TA 决策合并进该信号日的目标权重。

    参数
    ----
    targets     : DataFrame[signal_date, code, weight]（**某一个信号日**）
    decision    : ta.schema.validate_ta_json 的返回值
    rules_cap   : 规则层给的 equity_cap（**权益仓位上限**，不是总权重）
    signal_date : 校验用（默认取 targets 的唯一 signal_date）
    equity_codes: 「权益」代码集合（不含避险资产）；缺省 = 全部行都算权益（保守）

    返回
    ----
    :class:`MergeResult`（含合并后的 targets 与全部审计字段）
    """
    tgt = targets.copy()
    if tgt.empty:
        tgt = pd.DataFrame(columns=["signal_date", "code", "weight"])
    if signal_date is None and len(tgt):
        signal_date = str(tgt["signal_date"].iloc[0])

    rules_cap = float(rules_cap)
    res = MergeResult(targets=tgt, rules_cap=rules_cap)

    # ---- 降级 ⇒ 目标权重**一字不改**（确定性规则兜底）----
    if decision is None or decision.degraded:
        res.degraded = True
        res.degrade_reason = (decision.degrade_reason if decision else "无 TA 决策")
        res.notes.append("TA 输出降级 ⇒ 目标权重保持纯量化规则层结果（确定性兜底）")
        res.final_cap = rules_cap
        # 🔴 降级分支也**必须区分权益/避险**（否则「总权重 vs equity_cap」会误报）
        if len(tgt):
            tcode = tgt["code"].astype(str)
            if equity_codes is None:
                eqm = pd.Series(True, index=tgt.index)
            else:
                eqm = tcode.isin({str(c) for c in equity_codes})
            res.equity_weight_before = float(tgt.loc[eqm, "weight"].sum())
            res.total_weight_before = float(tgt["weight"].sum())
        res.equity_weight_after = res.equity_weight_before
        res.total_weight_after = res.total_weight_before
        return res

    ta_cap = float(decision.equity_cap)
    res.ta_cap = ta_cap
    # 🔴 TA 只能收紧，不能放松
    final_cap = min(rules_cap, ta_cap)
    res.final_cap = final_cap
    if ta_cap > rules_cap + 1e-12:
        res.notes.append("TA equity_cap=%.4f 高于规则层 %.4f ⇒ 取更严的 %.4f（TA 不可放松风险控制）"
                        % (ta_cap, rules_cap, final_cap))

    out = tgt.copy()
    code_col = out["code"].astype(str)
    # ---- 一票否决：被否决的代码**不许**留在目标权重里 ----
    veto_set = {str(c) for c in (decision.veto_codes or [])}
    if veto_set and len(out):
        hit = sorted(set(code_col[code_col.isin(veto_set)]))
        if hit:
            res.freed_weight = float(out.loc[code_col.isin(veto_set), "weight"].sum())
            out = out[~code_col.isin(veto_set)].copy()
            code_col = out["code"].astype(str)
        res.vetoed_codes = hit
        if len(hit) < len(veto_set):
            miss = sorted(veto_set - set(hit))
            res.notes.append("TA 否决的代码 %s 本轮本就不在目标权重里（无需剔除）" % ",".join(miss))

    # ---- 仓位上限：**只缩放权益行**（避险停泊的权重不受 equity_cap 约束）----
    if len(out):
        if equity_codes is None:
            eq_mask = pd.Series(True, index=out.index)
        else:
            eq_mask = code_col.isin({str(c) for c in equity_codes})
        eq_weight = float(out.loc[eq_mask, "weight"].sum())
        res.equity_weight_before = eq_weight
        res.total_weight_before = float(out["weight"].sum())
        if eq_weight > final_cap + 1e-9:
            scale = final_cap / eq_weight if eq_weight > 0 else 0.0
            out.loc[eq_mask, "weight"] = out.loc[eq_mask, "weight"].astype(float) * scale
            res.notes.append("权益权重 %.4f 超过 final_cap %.4f ⇒ 等比缩放 ×%.4f" % (eq_weight, final_cap, scale))
        res.equity_weight_after = float(out.loc[eq_mask, "weight"].sum())
        res.total_weight_after = float(out["weight"].sum())

    res.targets = out.reset_index(drop=True)
    res.applied = True

    # ---- 自证断言（**不许靠推理断言**，必须实跑）----
    if res.vetoed_codes:
        left = set(res.targets["code"].astype(str)) & set(res.vetoed_codes)
        assert not left, "🔴 一票否决未落地：%s 仍在目标权重里" % sorted(left)
    if len(res.targets):
        assert res.equity_weight_after <= final_cap + 1e-9, (
            "🔴 合并后权益权重 %.6f 超过 final_cap %.6f" % (res.equity_weight_after, final_cap))
        assert res.equity_weight_after <= float(C.TA_EQUITY_CAP_MAX) + 1e-9, "🔴 合并后权益权重超过 TA 硬上限"
    return res
