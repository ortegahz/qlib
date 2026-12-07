#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2 · 五折滚动前推编排（契约 §4.2）。

🔴 **折定义逐字取自 `config_v5.WALK_FORWARD_FOLDS`**（与 V2 冻结基线同窗口 2019-01-01~2023-12-31）。
🔴 **embargo 硬约束**：训练末样本日由「标签窗口末端 ≤ OOS 起始日的前一交易日」倒推
   ⇒ 标签窗口**绝不跨界**（`C.EFFECTIVE_EMBARGO_DAYS = 25`）。
🔴 **单盲段**：2024-01-01 起的数据**一律不许用**（与阶段 1 同口径）。
🔴 **门控口径**
  * 趋势门控：风险资产（**非避险**）**新买入**必须 `above_ma60 == True`（持有不加约束）。
  * QDII 溢价熔断：QDII **新买入**须 `prem_used <= C.QDII_PREMIUM_HALT`。
    🔴 用 **prem_used**（因果滞后后的溢价率；QDII ＝ prem_{T-2}）而**不是** prem_raw ——
    prem_raw 需要当日 NAV，而 QDII 的 NAV 在信号时刻尚未披露 ⇒ 用它就是前视。
  * 低信噪比：`market_state` 给出的 `equity_cap`（普通 0.80 / LOW_SNR 0.20）与
    `hold_buffer`（普通 2 / LOW_SNR 4）；LOW_SNR 释放的仓位可配避险资产（黄金/国债，
    须自身 above_ma60），否则留现金。
"""
from __future__ import annotations

import json
import inspect
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402

from arms.score import score_arm  # noqa: E402


@dataclass
class FoldSpec:
    """一折的切分（**训练末日已被 embargo 倒推裁剪**）。"""

    fold_id: int
    train_start: str
    train_end_nominal: str
    train_end_effective: str
    label_window_end: str
    oos_start: str
    oos_end: str
    oos_start_actual: str = ""     # 折内**第一个真实交易日**（名义起点可能是休市日）
    oos_end_actual: str = ""       # 折内**最后一个真实交易日**

    def as_dict(self) -> dict:
        return asdict(self)


def trading_calendar(feat: pd.DataFrame) -> list[str]:
    """全局交易日历（**剔除单盲段** ⇒ 2024-01-01 起不许进任何折）。"""
    dates = sorted({str(d) for d in feat["date"].unique()})
    cal = [d for d in dates if d < C.FORBIDDEN_FROM]
    if not cal:
        raise ValueError("🔴 交易日历为空")
    return cal


def build_fold_specs(calendar: list[str]) -> list[FoldSpec]:
    """按 `C.WALK_FORWARD_FOLDS` 生成折切分（训练末日由 embargo 倒推）。"""
    idx = {d: i for i, d in enumerate(calendar)}
    specs: list[FoldSpec] = []
    for fid, train_end_nominal, oos_start, oos_end in C.WALK_FORWARD_FOLDS:
        # 🔴 折边界是**日历日**（V2 口径），可能落在休市日 ⇒ 取窗内首/末真实交易日
        oos_days = [d for d in calendar if oos_start <= d <= oos_end]
        if not oos_days:
            raise ValueError("🔴 折 %d 的 OOS 窗在交易日历里没有交易日：%s ~ %s"
                             % (fid, oos_start, oos_end))
        oos_i = idx[oos_days[0]]
        train_dates = [d for d in calendar if d <= train_end_nominal]
        usable: list[str] = []
        for d in train_dates:
            di = idx[d]
            if di + C.LABEL_HORIZON_DAYS <= oos_i - 1:      # 标签窗口末端 ≤ OOS 前一交易日
                usable.append(d)
        if not usable:
            raise ValueError("🔴 折 %d 没有可用训练样本（embargo 裁剪后为空）" % fid)
        train_end_eff = usable[-1]
        label_end = calendar[idx[train_end_eff] + C.LABEL_HORIZON_DAYS]
        specs.append(FoldSpec(
            fold_id=fid,
            train_start=calendar[0],
            train_end_nominal=train_end_nominal,
            train_end_effective=train_end_eff,
            label_window_end=label_end,
            oos_start=oos_start,
            oos_end=oos_end,
            oos_start_actual=oos_days[0],
            oos_end_actual=oos_days[-1],
        ))
    return specs


def rebalance_dates(calendar: list[str]) -> list[str]:
    """调仓日：全局交易日历上**每 20 个交易日**（锚点＝日历首日）。"""
    return calendar[:: C.REBALANCE_EVERY_N_DAYS]


def _default_gate_fn() -> Callable:
    """默认用模块 B 的 `market_state`（不可用 ⇒ fail-closed）。"""
    from execution.gates import market_state  # type: ignore
    return market_state


def _gate_accepts_history(gate_fn: Callable) -> bool:
    """门控函数是否接受第 4 个参数（分化度历史）——模块 B 的 market_state 接受。"""
    try:
        params = inspect.signature(gate_fn).parameters
    except Exception:
        return False
    positional = [p for p in params.values()
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    if any(p.kind == p.VAR_POSITIONAL for p in params.values()):
        return True
    return len(positional) >= 4


def daily_dispersion(scores: pd.DataFrame) -> pd.Series:
    """逐日截面得分分化度（标准差，ddof=1，与模块 B 的 market_state 同口径）。

    🔴 **必须按「日」而不是「调仓日」**：门控阈值取滚动 252 个观测的 25% 分位，
       若只喂调仓日（一年 12 个）⇒ 永远凑不满样本 ⇒ 低信噪比开关永不触发（静默失效）。
    🔴 **必须用原始量纲分（score_raw）而不是截面 rank 分**：rank 分的截面标准差几乎是常数
       （实测 0.2921±0.0001）⇒ 拿它算 σ(Score_t) 没有信息量，开关等于掷硬币。
    """
    out: dict = {}
    col = "score_raw" if "score_raw" in scores.columns else "score"
    for d, g in scores.groupby("date", sort=False):
        v = pd.to_numeric(g[col], errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
        out[str(d)] = float(v.std(ddof=1)) if len(v) > 1 else (0.0 if len(v) == 1 else float("nan"))
    return pd.Series(out, dtype="float64")


def _default_engine() -> Callable:
    """默认用模块 B 的 `run_backtest`（不可用 ⇒ fail-closed）。"""
    from execution.fill import run_backtest  # type: ignore
    return run_backtest


def _score_maps(scores: pd.DataFrame) -> dict:
    """按 date 预切分数表（**一次性 groupby** ⇒ 避免逐日全表过滤，真实 7.5 万行面板必需）。"""
    out: dict = {}
    for d, g in scores.groupby("date", sort=False):
        out[str(d)] = pd.Series(g["score"].to_numpy(), index=g["code"].to_numpy(), dtype="float64")
    return out


def _score_raw_maps(scores: pd.DataFrame) -> dict:
    """按 date 预切**原始量纲分**（门控算 σ(Score_t) 用；无该列时返回空 dict）。"""
    out: dict = {}
    if "score_raw" not in scores.columns:
        return out
    for d, g in scores.groupby("date", sort=False):
        out[str(d)] = pd.Series(
            pd.to_numeric(g["score_raw"], errors="coerce").to_numpy(),
            index=g["code"].to_numpy(), dtype="float64")
    return out


def _day_index(feat: pd.DataFrame) -> dict:
    """按 date 预切特征表（同上，避免 O(日期数 × 全表) 的重复扫描）。"""
    return {str(d): g for d, g in feat.groupby("date", sort=False)}


def _eligible_candidates(day: pd.DataFrame, sc: pd.Series) -> pd.DataFrame:
    """当日可选池：**必须有数据 ＋ pit_eligible ＋ 有分数**。"""
    cand = day[day["pit_eligible"] == True].copy()  # noqa: E712  （PIT 掩码）
    cand = cand.drop(columns=["score"], errors="ignore")
    cand = cand[cand["code"].isin(sc.index)]
    cand["score"] = cand["code"].map(sc)
    cand = cand[cand["score"].notna()]
    return cand.sort_values("score", ascending=False)


@dataclass(frozen=True)
class GatePolicy:
    """门控策略（阶段 2.5 逐层归因用：每道门控都能单独开/关）。

    🔴 **只改执行层**：树结构、特征集、信号日一律不动（用户 2026-12-04 拍板）。

    ma60             : 风险资产新买入必须站上 MA60（关 ⇒ 拦 0 次）
    low_snr          : 低信噪比避险开关（关 ⇒ 权益上限恒 0.80、hold_buffer 恒 2）
    qdii             : QDII 溢价熔断（关 ⇒ 不熔断）
    parking          : 避险停泊（权益缺口停泊到「自身 above_ma60」的国债/黄金）
    sell_below_ma60  : **持仓**也受 MA60 约束（跌破即卖）；默认 False ＝ 现行口径「持有不加约束」
    qdii_threshold   : QDII 熔断阈值（None = config_v5.QDII_PREMIUM_HALT）
    cash_parking     : **结构性现金再配置**（阶段 4 实验 1）：把「权益上限之外的永久留存现金」
                       投到避险标的（gold / bond / gold_or_bond）。**不是**门控释放仓位的停泊
                       （实测门控释放权重恒 0.000 ⇒ 门控型停泊无效）⇒ 默认 "off" 不改变现行口径。
    low_snr_keep_cash: 🔴 **2026-12-04 用户拍板后追加的敏感性开关**：LOW_SNR 降仓释放的仓位
                       **不**轮动到避险资产，**一律留现金**（"市场没机会就留现金"的极端口径）。
                       默认 False ＝ 现行已验证口径（释放仓位按得分承接 above_ma60 的避险资产）。
    """

    name: str = "default"
    ma60: bool = True
    low_snr: bool = True
    qdii: bool = True
    parking: bool = False
    sell_below_ma60: bool = False
    qdii_threshold: Optional[float] = None
    cash_parking: str = "off"   # 结构性现金再配置：off / gold / bond / gold_or_bond
    low_snr_keep_cash: bool = False


def select_targets(
    feat: pd.DataFrame,
    scores: pd.DataFrame,
    rebal_dates: list[str],
    holdings: dict,
    gate_fn: Callable,
    top_k: int,
    day_index: Optional[dict] = None,
    score_maps: Optional[dict] = None,
    disp_hist: Optional[pd.Series] = None,
    policy: Optional["GatePolicy"] = None,
) -> tuple[pd.DataFrame, dict]:
    """逐调仓日生成目标权重（**等权 + 门控 + 迟滞缓冲**）。

    返回
    ----
    targets : [signal_date, code, weight]
    state   : 每日市场状态与选股过程（供审计）
    """
    policy = policy or GatePolicy()
    rows: list[dict] = []
    audit: dict = {}
    cur = dict(holdings)
    day_index = day_index if day_index is not None else _day_index(feat)
    score_maps = score_maps if score_maps is not None else _score_maps(scores)
    use_hist = _gate_accepts_history(gate_fn)
    # 🔴 门控算 σ(Score_t) 要用**原始量纲分**（rank 分的截面标准差几乎是常数 ⇒ 没信息量）
    raw_maps = _score_raw_maps(scores)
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
            # 🔴 L0/L1：低信噪比开关关闭 ⇒ 权益上限与迟滞缓冲一律回常态
            cap = C.NORMAL_EQUITY_CAP
            hb = C.NORMAL_HOLD_BUFFER
            low_snr = False

        cand = _eligible_candidates(day, sc)
        if cand.empty:
            continue
        ordered = list(cand["code"])
        rank = {c: i for i, c in enumerate(ordered)}
        keep_zone = set(ordered[: top_k + hb])

        # ① 迟滞缓冲：已持有且仍在 top_k+hold_buffer 内 ⇒ 继续持有（降换手）
        retained = [c for c in cur if c in rank and c in keep_zone]
        retained.sort(key=lambda c: rank[c])
        if len(retained) > top_k:
            retained = retained[:top_k]
        # 🔴 强制卖出（仅 sell_below_ma60 开启时）：**跌破 MA60 的持仓也卖出**
        #    —— 现行口径是「持有不加约束」（只拦新买入）⇒ 熊市里老仓不会减 ⇒ 这是
        #    「熊市半空仓」假设的真实对照组。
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

        # ② 新买入：按排名补位，且必须过门控
        selected = list(retained)
        ma60_blocked = 0
        qdii_blocked = 0
        for c in ordered:
            if len(selected) >= top_k:
                break
            if c in selected:
                continue
            row = cand[cand["code"] == c].iloc[0]
            if policy.ma60 and bool(state.get("ma_gate_enabled", C.MA_GATE_ENABLED)):
                # 风险资产（非避险）新买入必须站上 MA60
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
            selected.append(c)

        # ③ 权重：权益上限内等权（席位不足时剩下的留现金）
        #    🔴 记下**本日行起点**（结构性现金停泊要按「当日目标权重合计」重算本日的行）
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

        # ④ LOW_SNR 释放的仓位 → 避险资产（黄金/国债，须自身 above_ma60），否则留现金
        defensive_weight = 0.0
        if (policy.low_snr and low_snr and cap < C.NORMAL_EQUITY_CAP
                and not policy.low_snr_keep_cash):
            freed = C.NORMAL_EQUITY_CAP - cap
            dfe = cand[cand["is_defensive"] == True]  # noqa: E712
            dfe = dfe[dfe["above_ma60"] == True]      # noqa: E712
            dfe = dfe.sort_values("score", ascending=False).head(2)
            # 🔴 已在席位里的代码不重复计入（否则同一 (date, code) 出现两行权重）
            dfe = dfe[~dfe["code"].isin(cur)]
            if len(dfe):
                wd = freed / len(dfe)
                for _, r in dfe.iterrows():
                    rows.append({"signal_date": d, "code": r["code"], "weight": wd})
                    cur[r["code"]] = wd
                defensive_weight += freed

        # ⑤ **避险停泊**（policy.parking）：权益因门控/限仓而**没投满**的那部分权重
        #    ⇒ 停泊到「自身 above_ma60」的避险资产（国债/黄金，按 score 降序取前 2）；
        #    没有合格标的 ⇒ 留现金（不许放宽 above_ma60 条件、不许凭空造仓）。
        #    🔴 只算「权益缺口」＝ NORMAL_EQUITY_CAP − 权益权重 − 已停泊避险权重，
        #    **不含**策略设计上本来就留的现金缓冲（1 − NORMAL_EQUITY_CAP）。
        parked_weight = 0.0
        if policy.parking:
            freed = C.NORMAL_EQUITY_CAP - equity_weight - defensive_weight
            if freed > 1e-9:
                dfe = cand[cand["is_defensive"] == True]  # noqa: E712
                dfe = dfe[dfe["above_ma60"] == True]      # noqa: E712
                dfe = dfe[~dfe["code"].isin(cur)]
                dfe = dfe.sort_values("score", ascending=False).head(2)
                if len(dfe):
                    wd = freed / len(dfe)
                    for _, r in dfe.iterrows():
                        rows.append({"signal_date": d, "code": r["code"], "weight": wd})
                        cur[r["code"]] = wd
                    defensive_weight += freed
                    parked_weight = freed

        # ⑥ **结构性现金再配置**（阶段 4 实验 1；policy.cash_parking，默认 "off" ⇒ 不改变现行口径）
        #    🔴 结构性现金 ＝ 1 − 当日目标权重合计（＝ 权益上限之外的**永久**留存部分）；
        #       **不是**门控释放的仓位（实测门控释放权重恒 0.000 ⇒ 门控型停泊完全无效）。
        #    停泊标的必须 ① 避险资产 ② 当日过 PIT 入池 ③ **自身** above_ma60 ⇒ 否则留现金。
        structural_cash_weight = 0.0
        structural_parked_weight = 0.0
        structural_parked_code = ""
        structural_cash_left = max(0.0, 1.0 - equity_weight - defensive_weight)
        park_above_ma60 = False
        park_lot_cost_yuan = float("nan")
        park_reference_cash_yuan = float("nan")
        park_lot_affordable = False
        if policy.cash_parking and policy.cash_parking != "off":
            # 🔴 延迟导入 ⇒ 避免 parking ↔ walkforward 循环导入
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
            # U0001f534 审计是【单行 DataFrame】（当天只有一行）⇒ 必须按【行】取，不能按【列】取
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
        # U0001f534 闲置现金 ＝ 1 − 已投出权重 − **结构性停泊权重**（停泊权重已投出，不该再算成闲置）
        idle_cash_weight = max(0.0, 1.0 - total_weight - structural_parked_weight)
        gate_freed_weight = max(0.0, C.NORMAL_EQUITY_CAP - total_weight)

        audit[d] = {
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
    return pd.DataFrame(rows, columns=["signal_date", "code", "weight"]), audit


def _turnover_from_targets(targets: pd.DataFrame) -> tuple[float, float]:
    """由**目标权重**算换手总量：单边 = 0.5×Σ|Δw|；双边 = Σ|Δw|（跨调仓日逐段累加）。

    ⚠️ 仅作**诊断**用；正式指标用 :func:_turnover_from_trades（按**真实成交额**），
    因为目标权重会被「100 股整手 / 2500 元跳过 / 现金不足」实际改变。
    """
    if targets.empty:
        return 0.0, 0.0
    ts = sorted(targets["signal_date"].unique())
    prev: dict = {}
    one = two = 0.0
    for d in ts:
        cur = targets[targets["signal_date"] == d].set_index("code")["weight"].to_dict()
        codes = set(prev) | set(cur)
        delta = sum(abs(cur.get(c, 0.0) - prev.get(c, 0.0)) for c in codes)
        two += delta
        one += C.TURNOVER_ONE_SIDE_FACTOR * delta
        prev = cur
    return one, two


def _turnover_from_trades(trades: pd.DataFrame | None,
                          nav: pd.DataFrame | None) -> tuple[float, float]:
    """由**真实成交**算换手总量（对齐 V2「Σ|Δw| = 总成交额/净值」口径）。

    双边总量 = Σ|成交金额| / 平均净值；单边总量 = 0.5 × 双边总量。
    只统计**已成交**（skipped_reason 为空）的行 ⇒ 整手/2500 元跳过/现金不足都不计入。
    """
    if trades is None or len(trades) == 0 or nav is None or len(nav) == 0:
        return 0.0, 0.0
    ex = trades[trades["skipped_reason"].fillna("") == ""]
    if len(ex) == 0:
        return 0.0, 0.0
    traded = float(pd.to_numeric(ex["amount"], errors="coerce").abs().sum())
    avg_nav = float(pd.to_numeric(nav["nav"], errors="coerce").mean())
    if not np.isfinite(avg_nav) or avg_nav <= 0:
        return 0.0, 0.0
    two = traded / avg_nav
    return C.TURNOVER_ONE_SIDE_FACTOR * two, two


def _metrics_from_nav(nav: pd.DataFrame, turnover_one: float, turnover_two: float,
                      n_trades: int, n_skipped: int) -> dict:
    """契约 §5 的指标口径（**只吃日净值序列**）。"""
    nav = nav.sort_values("date").reset_index(drop=True)
    s = nav["nav"].astype("float64")
    n_days = len(s)
    if n_days < 2:
        return {"cagr": float("nan"), "sharpe": float("nan"), "mdd": float("nan"),
                "ret_2023": float("nan"), "n_days": n_days,
                "turnover_one_side_annual": turnover_one,
                "turnover_two_side_annual": turnover_two,
                "n_trades": int(n_trades), "n_skipped_small": int(n_skipped)}
    cagr = float((s.iloc[-1] / s.iloc[0]) ** (252.0 / n_days) - 1.0)
    r = s.pct_change().dropna()
    sharpe = float(r.mean() / r.std(ddof=1) * np.sqrt(252.0)) if r.std(ddof=1) > 0 else float("nan")
    mdd = float((s / s.cummax() - 1.0).min())
    # 2023 单年：2022 末净值 → 2023 末净值
    d = nav["date"].astype(str)
    base = s[(d < "2023-01-01")]
    end23 = s[(d <= "2023-12-31")]
    if len(base) and len(end23):
        ret_2023 = float(end23.iloc[-1] / base.iloc[-1] - 1.0)
    else:
        ret_2023 = float("nan")
    years = max((pd.Timestamp(nav["date"].astype(str).iloc[-1]) -
                 pd.Timestamp(nav["date"].astype(str).iloc[0])).days / 365.25, 1e-9)
    return {
        "cagr": cagr,
        "sharpe": sharpe,
        "mdd": mdd,
        "ret_2023": ret_2023,
        "n_days": int(n_days),
        # 🔴 传入的是**区间总量** ⇒ 年化 = 总量 / 区间年数（不再乘 252/20，否则重复计）
        "turnover_one_side_annual": float(turnover_one / years),
        "turnover_two_side_annual": float(turnover_two / years),
        "n_trades": int(n_trades),
        "n_skipped_small": int(n_skipped),
    }


def run_walkforward(
    arm: str,
    feat: pd.DataFrame,
    out_dir: Optional[Path] = None,
    engine: Optional[Callable] = None,
    gate_fn: Optional[Callable] = None,
    top_k: Optional[int] = None,
    policy: Optional[GatePolicy] = None,
) -> dict:
    """跑一臂的五折滚动前推（**OOS 拼接 + 逐折产物**）。

    参数
    ----
    arm     : arm0 / arm1 / arm2 / arm3
    feat    : 特征表（契约 §2.2）
    out_dir : 产物目录（默认 `C.STAGE2_RESULTS_DIR / arm<X>`）
    engine  : 撮合引擎（默认模块 B 的 run_backtest；自测时可注入桩）
    gate_fn : 市场状态函数（默认模块 B 的 market_state）
    top_k   : 席位数（默认 `C.TOP_K`）
    policy  : 门控策略（默认 = 全部门控开、无避险停泊 ⇒ 与阶段 2 现行口径一致）
    """
    if engine is None:
        engine = _default_engine()
    if gate_fn is None:
        gate_fn = _default_gate_fn()
    top_k = int(top_k or C.TOP_K)
    policy = policy or GatePolicy()

    feat = feat.copy()
    feat["date"] = feat["date"].astype(str)
    # 🔴 单盲段硬闸：2024-01-01 起一律不用
    forbidden = feat[feat["date"] >= C.FORBIDDEN_FROM]
    if len(forbidden):
        raise ValueError("🔴 特征表含单盲段数据（%d 行，>= %s）⇒ 拒绝运行"
                         % (len(forbidden), C.FORBIDDEN_FROM))
    cal = trading_calendar(feat)
    specs = build_fold_specs(cal)
    rebal = rebalance_dates(cal)
    day_index = _day_index(feat)

    out_root = Path(out_dir) if out_dir else (C.STAGE2_RESULTS_DIR / arm)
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
        targets, audit = select_targets(feat, scores, oos_rebal, holdings, gate_fn, top_k,
                                        day_index=day_index, score_maps=score_maps,
                                        disp_hist=disp_hist, policy=policy)
        # 持仓跨折延续（实盘口径：不在折边界强行清仓）
        if not targets.empty:
            last_d = targets["signal_date"].max()
            holdings = targets[targets["signal_date"] == last_d].set_index("code")["weight"].to_dict()
        res = engine(targets, feat)
        nav = getattr(res, "nav", None)
        trades = getattr(res, "trades", None)
        eng_metrics = dict(getattr(res, "metrics", {}) or {})
        # 🔴 折内净值**必须裁到本折 OOS 窗**（引擎会一路盯市到特征表末尾）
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

    # ---- OOS：**全窗口连续撮合**（持仓跨折延续，不在折边界清仓）----
    # 🔴 为什么不用「逐折净值拼接」：每折引擎都从 3 万现金重启 ⇒ 直接拼**净值水平**
    #    会在折边界出现「跳回 3 万」的假跳变（Sharpe/MDD 全错）。
    all_targets = pd.concat([f["targets"] for f in folds], ignore_index=True)
    all_targets = all_targets.sort_values(["signal_date", "code"]).reset_index(drop=True)
    oos_res = engine(all_targets, feat)
    nav_all = getattr(oos_res, "nav", None)
    trades_all = getattr(oos_res, "trades", None)
    rebalances_all = getattr(oos_res, "rebalances", None)
    eng_all = dict(getattr(oos_res, "metrics", {}) or {})
    # 🔴 从 OOS 窗首日补齐「全现金」占位行（引擎净值从首个成交日才开始）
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

    # ---- 门控生效统计（报告要用的「门控是否真起作用」证据）----
    gate_rows = []
    for f in folds:
        for d, a in (f.get("audit") or {}).items():
            gate_rows.append({"fold": f["spec"]["fold_id"], "signal_date": d, **a})
    if gate_rows:
        gdf = pd.DataFrame(gate_rows)
        # 🔴 pool_size 可能整列为空（门控实现不返回该字段时）⇒ NaN 不能直接 int()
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
            # 🔴 **资金去向**（用户 2026-12-04 要求量化「被拦仓位去哪了」）
            "mean_equity_weight": float(gdf["equity_weight"].mean()),
            "mean_defensive_weight": float(gdf["defensive_weight"].mean()),
            "mean_idle_cash_weight": float(gdf["idle_cash_weight"].mean()),
            "mean_gate_freed_weight": float(gdf["gate_freed_weight"].mean()),
            "total_parked_weight": float(gdf["parked_weight"].sum()),
            # 🔴 结构性现金再配置（阶段 4 实验 1）
            "mean_structural_cash_weight": float(gdf["structural_cash_weight"].mean()),
            "total_structural_parked_weight": float(gdf["structural_parked_weight"].sum()),
            "n_rebalances_with_structural_parking": int((gdf["structural_parked_weight"] > 0).sum()),
        }
        gdf.to_csv(out_root / "gate_audit.csv", index=False)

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
        "specs": [s.as_dict() for s in specs],
        "folds": [{"spec": f["spec"], "metrics": f["metrics"], "dir": f["dir"]} for f in folds],
        "selection_audit": {d: a for f in folds for d, a in (f.get("audit") or {}).items()},
        "oos_metrics": oos_metrics,
        "nav_oos": nav_all,
        "trades_oos": trades_all,
        "rebalances_oos": rebalances_all,
        "out_dir": str(out_root),
    }

