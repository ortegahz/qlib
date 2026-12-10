#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V6 选股/持仓构造 ＝ **V5 `select_targets` 的逐行复制 ＋ 相似度闸门钩子**。

🔴 **为什么复制而不是改 V5**：V5 是 online 现役版 ⇒ **一个字节都不许改**。
🔴 **零漂移自证**：`sim_policy=None`（或 `enabled=False`）时，本函数的目标权重与审计字典
   **与 V5 `select_targets` 逐位一致**（`v6/tests` 有对拍守卫 ＋ 变异反证）。

🔴 **闸门规则**（详见 `manu/docs/V6_DESIGN_SPEC.md` §3.3）
  1. 贪心**降序**（沿用 V5 的 score 降序补位循环）；
  2. **refill**：被拦下的候选不空席，继续往下取下一名不冲突者；
  3. **只约束新买入**：与「已入选（留存席 ＋ 本轮已接受新席）」冲突 ⇒ 不买；
  4. **正在卖出的持仓不拦路**：不在 keep_zone 的持仓本轮卖出 ⇒ 不进拦路虎集合；
  5. **留存席之间冲突**（滚动相似度上升所致）⇒ `force_sell_held_conflict=True` 时**卖出排名较低者**
     （V6 刻意偏离 V2 的「持仓不被动清仓」：用户要求「不允许持仓相似度高于阈值」）；
  6. 避险承接 / 避险停泊（V5 第 ④/⑤ 步）**同样过闸门**（只在 V5 已选出的候选集内过滤，**不扩大**候选集）；
  7. **不可核验 ⇒ fail-closed**（成分查不到 **且** 相关性算不出 ⇒ 新开仓不放行）。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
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
from arms.walkforward import (  # noqa: E402
    GatePolicy,
    _day_index,
    _eligible_candidates,
    _gate_accepts_history,
    _score_maps,
    _score_raw_maps,
)


@dataclass(frozen=True)
class SimilarityPolicy:
    """V6 相似度闸门策略（阈值默认值**只**来自 `config_v6` 单一事实源）。"""

    name: str = "v6_default"
    enabled: bool = True
    overlap_threshold: float = C6.SIMILARITY_OVERLAP_THRESHOLD
    corr_threshold: float = C6.SIMILARITY_CORR_THRESHOLD
    fail_closed_new: bool = C6.SIMILARITY_FAIL_CLOSED_NEW
    force_sell_held_conflict: bool = C6.SIMILARITY_FORCE_SELL_HELD_CONFLICT
    apply_to_defensive: bool = C6.SIMILARITY_APPLY_TO_DEFENSIVE

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "enabled": bool(self.enabled),
            "overlap_threshold": float(self.overlap_threshold),
            "corr_threshold": float(self.corr_threshold),
            "fail_closed_new": bool(self.fail_closed_new),
            "force_sell_held_conflict": bool(self.force_sell_held_conflict),
            "apply_to_defensive": bool(self.apply_to_defensive),
        }


def select_targets_v6(
    feat: pd.DataFrame,
    scores: pd.DataFrame,
    rebal_dates: list,
    holdings: dict,
    gate_fn: Callable,
    top_k: int,
    day_index: Optional[dict] = None,
    score_maps: Optional[dict] = None,
    disp_hist: Optional[pd.Series] = None,
    policy: Optional[GatePolicy] = None,
    sim_provider=None,
    sim_policy: Optional[SimilarityPolicy] = None,
) -> tuple[pd.DataFrame, dict]:
    """逐调仓日生成目标权重（**等权 + 门控 + 迟滞缓冲 + V6 相似度闸门**）。"""
    policy = policy or GatePolicy()
    rows: list[dict] = []
    audit: dict = {}
    cur = dict(holdings)
    day_index = day_index if day_index is not None else _day_index(feat)
    score_maps = score_maps if score_maps is not None else _score_maps(scores)
    use_hist = _gate_accepts_history(gate_fn)
    raw_maps = _score_raw_maps(scores)

    sim_on = bool(sim_provider is not None and sim_policy is not None and sim_policy.enabled)
    if sim_policy is not None and bool(sim_policy.enabled) and sim_provider is None:
        raise ValueError("🔴 相似度闸门已启用但没有 SimilarityProvider ⇒ 拒绝运行（fail-closed，"
                         "不许静默降级成「无闸门」）")
    ov_thr = float(sim_policy.overlap_threshold) if sim_policy is not None else float(C6.SIMILARITY_OVERLAP_THRESHOLD)
    co_thr = float(sim_policy.corr_threshold) if sim_policy is not None else float(C6.SIMILARITY_CORR_THRESHOLD)
    fail_closed = bool(sim_policy.fail_closed_new) if sim_policy is not None else bool(C6.SIMILARITY_FAIL_CLOSED_NEW)
    force_sell = bool(sim_policy.force_sell_held_conflict) if sim_policy is not None else bool(C6.SIMILARITY_FORCE_SELL_HELD_CONFLICT)
    gate_defensive = bool(sim_policy.apply_to_defensive) if sim_policy is not None else bool(C6.SIMILARITY_APPLY_TO_DEFENSIVE)

    for d in rebal_dates:
        day = day_index.get(d)
        if day is None:
            continue
        if day.empty:
            continue
        sc = score_maps.get(d)
        if sc is None or sc.empty:
            continue
        sc_gate = raw_maps.get(d)
        if sc_gate is None or sc_gate.empty:
            sc_gate = sc
        if use_hist and disp_hist is not None:
            hist = disp_hist[disp_hist.index.astype(str) < str(d)]
            state = gate_fn(feat, d, sc_gate, hist)
        else:
            state = gate_fn(feat, d, sc_gate)
        if policy.low_snr:
            cap = float(state.get("equity_cap", C.NORMAL_EQUITY_CAP))
            hb = int(state.get("hold_buffer", C.NORMAL_HOLD_BUFFER))
            low_snr = bool(state.get("low_snr", False))
        else:
            cap = C.NORMAL_EQUITY_CAP
            hb = C.NORMAL_HOLD_BUFFER
            low_snr = False

        cand = _eligible_candidates(day, sc)
        if cand.empty:
            continue
        ordered = list(cand["code"])
        rank = {c: i for i, c in enumerate(ordered)}
        keep_zone = set(ordered[: top_k + hb])

        #: V6：本日两两判据索引（**只算一次**；未开闸门 ⇒ 不算 ⇒ 与 V5 逐位一致）
        pidx: dict = {}
        if sim_on:
            pidx = sim_provider.pair_index(d, ordered, overlap_thresh=ov_thr, corr_thresh=co_thr)

        # ① 迟滞缓冲：已持有且仍在 top_k+hold_buffer 内 ⇒ 继续持有（降换手）
        retained = [c for c in cur if c in rank and c in keep_zone]
        retained.sort(key=lambda c: rank[c])
        if len(retained) > top_k:
            retained = retained[:top_k]
        ma60_forced_sell = 0
        if policy.sell_below_ma60:
            keep = []
            for c in retained:
                row = cand[cand["code"] == c].iloc[0]
                if (not bool(row.get("is_defensive", False))
                        and not bool(row.get("above_ma60", False))):
                    ma60_forced_sell += 1
                    continue
                keep.append(c)
            retained = keep

        #: ①-b V6：留存席之间冲突 ⇒ 卖出排名较低者（`retained` 已按排名升序）
        sim_held_sold: list[dict] = []
        if sim_on and force_sell and len(retained) > 1:
            keep2: list[str] = []
            for c in retained:
                hit = None
                for k in keep2:
                    p = pidx.get((str(c).zfill(6), str(k).zfill(6)))
                    if p is not None and p.get("conflict"):
                        hit = (k, p)
                        break
                if hit is not None:
                    other, p = hit
                    sim_held_sold.append({
                        "code": str(c).zfill(6), "conflict_with": str(other).zfill(6),
                        "weight_overlap": p.get("weight_overlap"), "corr": p.get("corr"),
                        "reason": p.get("conflict_reason"),
                        "action": "sell_lower_ranked_held",
                    })
                    continue
                keep2.append(c)
            retained = keep2

        # ② 新买入：按排名补位，且必须过门控（＋ V6 相似度闸门）
        selected = list(retained)
        ma60_blocked = 0
        qdii_blocked = 0
        sim_blocked = 0
        sim_unverifiable_blocked = 0
        sim_blocked_detail: list[dict] = []
        for c in ordered:
            if len(selected) >= top_k:
                break
            if c in selected:
                continue
            row = cand[cand["code"] == c].iloc[0]
            if policy.ma60 and bool(state.get("ma_gate_enabled", C.MA_GATE_ENABLED)):
                if not bool(row.get("is_defensive", False)) and not bool(row.get("above_ma60", False)):
                    ma60_blocked += 1
                    continue
            if policy.qdii and bool(row.get("is_qdii", False)):
                prem = row.get("prem_used", np.nan)
                thr = (policy.qdii_threshold if policy.qdii_threshold is not None
                       else C.QDII_PREMIUM_HALT)
                if pd.notna(prem) and float(prem) > thr:
                    qdii_blocked += 1
                    continue
            if sim_on:
                cc = str(c).zfill(6)
                hit = None
                unver = None
                for k in selected:
                    kk = str(k).zfill(6)
                    p = pidx.get((cc, kk))
                    if p is None:
                        continue
                    if p.get("conflict"):
                        hit = (kk, p)
                        break
                    if p.get("unverifiable") and fail_closed and unver is None:
                        unver = (kk, p)
                if hit is not None:
                    other, p = hit
                    sim_blocked += 1
                    sim_blocked_detail.append({
                        "code": cc, "conflict_with": other,
                        "weight_overlap": p.get("weight_overlap"), "corr": p.get("corr"),
                        "reason": p.get("conflict_reason"), "kind": "conflict",
                    })
                    continue
                if unver is not None:
                    other, p = unver
                    sim_unverifiable_blocked += 1
                    sim_blocked_detail.append({
                        "code": cc, "conflict_with": other,
                        "weight_overlap": None, "corr": None,
                        "reason": "成分权重与相关性都查不到 ⇒ 不可核验 ⇒ fail-closed",
                        "kind": "unverifiable",
                    })
                    continue
            selected.append(c)

        # ③ 权重：权益上限内等权（席位不足时剩下的留现金）
        day_row_start = len(rows)
        n = len(selected)
        equity_weight = 0.0
        if n:
            w = cap / n
            for c in selected:
                rows.append({"signal_date": d, "code": c, "weight": w})
            cur = {c: w for c in selected}
            equity_weight = cap
        else:
            cur = {}

        #: V6：避险候选过滤（**只在 V5 已选出的集合内过滤，不扩大候选集**）
        sim_defensive_blocked = 0

        def _filter_defensive(dfe: pd.DataFrame) -> pd.DataFrame:
            nonlocal sim_defensive_blocked
            if not (sim_on and gate_defensive) or dfe.empty:
                return dfe
            keep_rows = []
            keep_codes: list = []
            for _, r in dfe.iterrows():
                cc = str(r["code"]).zfill(6)
                blockers = [str(k).zfill(6) for k in cur] + list(keep_codes)
                bad = None
                for kk in blockers:
                    p = pidx.get((cc, kk))
                    if p is None:
                        continue
                    if p.get("conflict") or (p.get("unverifiable") and fail_closed):
                        bad = (kk, p)
                        break
                if bad is not None:
                    sim_defensive_blocked += 1
                    sim_blocked_detail.append({
                        "code": cc, "conflict_with": bad[0],
                        "weight_overlap": bad[1].get("weight_overlap"), "corr": bad[1].get("corr"),
                        "reason": bad[1].get("conflict_reason") or "不可核验 ⇒ fail-closed",
                        "kind": "defensive",
                    })
                    continue
                keep_rows.append(r)
                keep_codes.append(cc)
            return pd.DataFrame(keep_rows) if keep_rows else dfe.iloc[0:0]

        # ④ LOW_SNR 释放的仓位 → 避险资产（黄金/国债，须自身 above_ma60），否则留现金
        defensive_weight = 0.0
        if (policy.low_snr and low_snr and cap < C.NORMAL_EQUITY_CAP
                and not policy.low_snr_keep_cash):
            freed = C.NORMAL_EQUITY_CAP - cap
            dfe = cand[cand["is_defensive"] == True]  # noqa: E712
            dfe = dfe[dfe["above_ma60"] == True]      # noqa: E712
            dfe = dfe.sort_values("score", ascending=False).head(2)
            dfe = dfe[~dfe["code"].isin(cur)]
            dfe = _filter_defensive(dfe)
            if len(dfe):
                wd = freed / len(dfe)
                for _, r in dfe.iterrows():
                    rows.append({"signal_date": d, "code": r["code"], "weight": wd})
                    cur[r["code"]] = wd
                defensive_weight += freed

        # ⑤ 避险停泊（policy.parking）：权益缺口 → 「自身 above_ma60」的避险资产，否则留现金
        parked_weight = 0.0
        if policy.parking:
            freed = C.NORMAL_EQUITY_CAP - equity_weight - defensive_weight
            if freed > 1e-9:
                dfe = cand[cand["is_defensive"] == True]  # noqa: E712
                dfe = dfe[dfe["above_ma60"] == True]      # noqa: E712
                dfe = dfe[~dfe["code"].isin(cur)]
                dfe = dfe.sort_values("score", ascending=False).head(2)
                dfe = _filter_defensive(dfe)
                if len(dfe):
                    wd = freed / len(dfe)
                    for _, r in dfe.iterrows():
                        rows.append({"signal_date": d, "code": r["code"], "weight": wd})
                        cur[r["code"]] = wd
                    defensive_weight += freed
                    parked_weight = freed

        # ⑥ 结构性现金再配置（policy.cash_parking，默认 "off" ⇒ 不改变现行口径）
        structural_cash_weight = 0.0
        structural_parked_weight = 0.0
        structural_parked_code = ""
        structural_cash_left = max(0.0, 1.0 - equity_weight - defensive_weight)
        park_above_ma60 = False
        park_lot_cost_yuan = float("nan")
        park_reference_cash_yuan = float("nan")
        park_lot_affordable = False
        if policy.cash_parking and policy.cash_parking != "off":
            from arms.parking import apply_structural_cash_parking, park_codes_for
            day_rows = pd.DataFrame(rows[day_row_start:],
                                    columns=["signal_date", "code", "weight"])
            day_rows, park_audit = apply_structural_cash_parking(
                day_rows, feat, park_codes_for(policy.cash_parking),
                require_above_ma60=C.PARK_REQUIRE_ABOVE_MA60, signal_date=d)
            rows[day_row_start:] = [
                {"signal_date": str(r["signal_date"]), "code": str(r["code"]),
                 "weight": float(r["weight"])}
                for r in day_rows[["signal_date", "code", "weight"]].to_dict("records")
            ]
            arow = park_audit.iloc[0] if len(park_audit) else None
            if arow is not None:
                structural_cash_weight = float(arow["structural_cash_weight"])
                structural_parked_weight = float(arow["structural_parked_weight"])
                structural_parked_code = str(arow["structural_parked_code"])
                structural_cash_left = float(arow["cash_left_weight"])
                park_above_ma60 = bool(arow["park_target_above_ma60"])
                park_lot_cost_yuan = float(arow["park_lot_cost_yuan"])
                park_reference_cash_yuan = float(arow["park_reference_cash_yuan"])
                park_lot_affordable = bool(arow["park_lot_affordable_reference"])
            if structural_parked_weight > 0:
                cur = {r["code"]: float(r["weight"]) for r in rows[day_row_start:]}

        total_weight = equity_weight + defensive_weight
        idle_cash_weight = max(0.0, 1.0 - total_weight - structural_parked_weight)
        gate_freed_weight = max(0.0, C.NORMAL_EQUITY_CAP - total_weight)

        a: dict = {
            "n_candidates": int(len(cand)),
            "selected": list(selected),
            "retained": list(retained),
            "equity_cap": cap,
            "hold_buffer": hb,
            "low_snr": low_snr,
            "ma60_blocked": int(ma60_blocked),
            "qdii_blocked": int(qdii_blocked),
            "ma60_forced_sell": int(ma60_forced_sell),
            "equity_weight": float(equity_weight),
            "defensive_weight": float(defensive_weight),
            "parked_weight": float(parked_weight),
            "structural_cash_weight": float(structural_cash_weight),
            "structural_parked_weight": float(structural_parked_weight),
            "structural_parked_code": structural_parked_code,
            "structural_cash_left": float(structural_cash_left),
            "park_above_ma60": bool(park_above_ma60),
            "park_lot_cost_yuan": float(park_lot_cost_yuan),
            "park_reference_cash_yuan": float(park_reference_cash_yuan),
            "park_lot_affordable": bool(park_lot_affordable),
            "idle_cash_weight": float(idle_cash_weight),
            "gate_freed_weight": float(gate_freed_weight),
            "breadth": state.get("breadth"),
            "pool_size": state.get("pool_size"),
            "dispersion": state.get("dispersion"),
            "dispersion_threshold": state.get("dispersion_threshold"),
        }
        if sim_on:
            #: 本日**目标持仓**两两统计（分散化指标；报告用）
            codes_now = [str(k).zfill(6) for k in cur]
            max_corr = None
            max_ov = None
            n_conf = 0
            n_unver = 0
            for i, x in enumerate(codes_now):
                for y in codes_now[i + 1:]:
                    p = pidx.get((x, y))
                    if p is None:
                        continue
                    if p.get("conflict"):
                        n_conf += 1
                    if p.get("unverifiable"):
                        n_unver += 1
                    cv = p.get("corr")
                    if cv is not None and (max_corr is None or float(cv) > max_corr):
                        max_corr = float(cv)
                    ovv = p.get("weight_overlap")
                    if ovv is not None and (max_ov is None or float(ovv) > max_ov):
                        max_ov = float(ovv)
            a.update({
                "sim_enabled": True,
                "sim_overlap_threshold": ov_thr,
                "sim_corr_threshold": co_thr,
                "sim_blocked": int(sim_blocked),
                "sim_unverifiable_blocked": int(sim_unverifiable_blocked),
                "sim_defensive_blocked": int(sim_defensive_blocked),
                "sim_held_conflict_sold": int(len(sim_held_sold)),
                "sim_blocked_detail": sim_blocked_detail,
                "sim_held_conflict_detail": sim_held_sold,
                "sim_selected_max_corr": max_corr,
                "sim_selected_max_overlap": max_ov,
                "sim_selected_n_conflict_pairs": int(n_conf),
                "sim_selected_n_unverifiable_pairs": int(n_unver),
                "sim_target_codes": codes_now,
            })
        audit[d] = a
    return pd.DataFrame(rows, columns=["signal_date", "code", "weight"]), audit


__all__ = ["SimilarityPolicy", "select_targets_v6"]
