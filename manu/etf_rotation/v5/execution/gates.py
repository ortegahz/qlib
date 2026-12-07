#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2 · 规则层门控（趋势门控 / QDII 溢价熔断 / 低信噪比避险开关）。

🔴 **口径单一真值**：所有阈值都从 config_v5 取，**本模块不写死任何口径数字**。
🔴 **防前视**：低信噪比开关的「分化度历史分位」只允许用**当前日之前**的观测；
   当日自身的分化度不参与阈值计算（否则等于拿今天的信息判今天）。

三条门控（规范 §2.2）：
  ① MA60 趋势门控：风险资产（非避险资产）新买入必须 Close_t > MA60_t。
  ② QDII 溢价熔断：跨境 ETF 信号日**因果滞后**溢价率 > 1.5% ⇒ 禁止新买入。
  ③ 低信噪比避险开关：市场宽度 < 30% **且** 截面得分分化度 < 滚动历史 25% 分位
     ⇒ 权益总仓位上限压到 20%、hold_buffer 2→4（释放仓位可给黄金/国债，否则留现金）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402


def as_bool(series: pd.Series) -> pd.Series:
    """把可能是 object/字符串的布尔列安全转成 bool（NaN ⇒ False）。"""
    if series.dtype == bool:
        return series.fillna(False)
    if series.dtype == object:
        return series.astype(str).str.strip().str.lower().isin(
            ["true", "1", "yes", "y", "t"]
        )
    return series.fillna(False).astype(bool)


def a_share_equity_mask(feat_day: pd.DataFrame) -> pd.Series:
    """A 股权益池掩码：非避险资产 且 非跨境 QDII（国债/黄金/海外宽基都不算）。"""
    is_def = (
        as_bool(feat_day["is_defensive"])
        if "is_defensive" in feat_day
        else pd.Series(False, index=feat_day.index)
    )
    is_qdii = (
        as_bool(feat_day["is_qdii"])
        if "is_qdii" in feat_day
        else pd.Series(False, index=feat_day.index)
    )
    return (~is_def) & (~is_qdii)


def _trailing_threshold(dispersion_history: pd.Series | None, date: str) -> float:
    """滚动历史分化度的 25% 分位（只用 date 之前的观测 ⇒ 防前视）。

    - 样本不足时返回 NaN ⇒ 判定「不进入低信噪比」（fail-closed：宁可不动，也不拿噪声开门）。
    - 最小样本数取 config_v5.REBALANCE_EVERY_N_DAYS（一个调仓周期），**不新增魔数**。
    """
    if dispersion_history is None or len(dispersion_history) == 0:
        return float("nan")
    hist = dispersion_history
    if isinstance(hist.index, pd.DatetimeIndex):
        cut = pd.Timestamp(date)
        hist = hist[hist.index < cut]
    else:
        hist = hist[hist.index.astype(str) < str(date)]
    hist = hist.dropna()
    if len(hist) < C.REBALANCE_EVERY_N_DAYS:
        return float("nan")
    tail = hist.iloc[-C.LOW_SNR_DISPERSION_TRAILING_DAYS:]
    return float(np.percentile(tail.to_numpy(dtype=float), C.LOW_SNR_DISPERSION_PCT * 100.0))


def market_state(
    feat: pd.DataFrame,
    date: str,
    score: pd.Series,
    dispersion_history: pd.Series | None = None,
) -> dict:
    """某一日的市场状态（宽度 / 分化度 / 是否低信噪比 / 仓位与缓冲上限）。

    参数
    ----
    feat : 特征表（含 date, code, is_defensive, is_qdii, above_ma60）
    date : 信号日（字符串）
    score : 当日截面得分（index=code）——用于分化度
    dispersion_history : 更往**更早日期**的分化度序列（index=date）；
        缺省 ⇒ 阈值 NaN ⇒ 不触发低信噪比（fail-closed）

    返回
    ----
    dict：breadth / dispersion / dispersion_threshold / low_snr / equity_cap / hold_buffer
    """
    date = str(date)
    day = feat[feat["date"].astype(str) == date]
    mask = a_share_equity_mask(day)
    pool = day[mask]
    # 🔴 breadth 的分母只取**当日 PIT 可入池**的 A 股权益只数（与选股池同口径，
    #    否则早期折会把「不可交易的新基/僵尸基」算进宽度 ⇒ 阈值失真）。
    if "pit_eligible" in pool.columns:
        pool = pool[as_bool(pool["pit_eligible"])]
    pool_size = int(len(pool))

    breadth = float("nan")
    if len(pool):
        am = pool["above_ma60"] if "above_ma60" in pool else pd.Series(dtype=object)
        if len(am):
            breadth = float(as_bool(am).mean())

    dispersion = float("nan")
    if score is not None and len(score):
        vals = pd.Series(score).astype(float).replace([np.inf, -np.inf], np.nan).dropna()
        if len(vals) > 1:
            dispersion = float(vals.std(ddof=1))
        elif len(vals) == 1:
            dispersion = 0.0

    threshold = _trailing_threshold(dispersion_history, date)
    low_snr = bool(
        (not np.isnan(breadth))
        and (not np.isnan(dispersion))
        and (not np.isnan(threshold))
        and pool_size >= C.LOW_SNR_MIN_BREADTH_SAMPLE
        and breadth < C.LOW_SNR_BREADTH_MAX
        and dispersion < threshold
    )
    return {
        "date": date,
        "pool_size": pool_size,
        "breadth": breadth,
        "dispersion": dispersion,
        "dispersion_threshold": threshold,
        "low_snr": low_snr,
        "equity_cap": C.LOW_SNR_EQUITY_CAP if low_snr else C.NORMAL_EQUITY_CAP,
        "hold_buffer": C.LOW_SNR_HOLD_BUFFER if low_snr else C.NORMAL_HOLD_BUFFER,
    }


class MarketStateTracker:
    """有状态的市场状态跟踪器：维护**历史**分化度，保证阈值只用过去信息。

    用法（模块 C 编排时）：
        tracker = MarketStateTracker(feat)
        st = tracker.update(signal_date, score_that_day)   # 先算状态，再记当日分化度
    """

    def __init__(self, feat: pd.DataFrame) -> None:
        self.feat = feat
        self.history: dict = {}
        self._series: pd.Series | None = None

    def _history_series(self) -> pd.Series:
        if self._series is None:
            self._series = pd.Series(self.history, dtype=float)
        return self._series

    def update(self, date: str, score: pd.Series) -> dict:
        """算当日状态（阈值只用更早日期），随后把**当日**分化度记入历史。"""
        st = market_state(self.feat, str(date), score, dispersion_history=self._history_series())
        disp = st.get("dispersion")
        if disp is not None and not np.isnan(disp):
            self.history[str(date)] = float(disp)
            self._series = pd.Series(self.history, dtype=float)
        return st


def ma60_allows(feat_row: pd.Series) -> bool:
    """MA60 趋势门控：风险资产新买入要求 above_ma60 == True；避险资产放行。"""
    if not C.MA_GATE_ENABLED:
        return True
    if bool(feat_row.get("is_defensive", False)):
        return True
    if "above_ma60" not in feat_row:
        return True
    val = feat_row["above_ma60"]
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return False
    return bool(as_bool(pd.Series([val])).iloc[0])


def qdii_premium_halted(feat_row: pd.Series, threshold: float | None = None) -> bool:
    """QDII 溢价熔断：信号日**因果滞后**溢价率 > 阈值 ⇒ 禁止新买入。

    🔴 必须用因果滞后后的溢价率（prem_used：国内 prem_{T-1}、QDII prem_{T-2}）：
    同日配对的 prem_raw 用了当日 NAV，而 NAV 盘后才公布 ⇒ 用它判「当日是否禁买」
    就是**前视**。feat 若没有 prem_used 列，则**不熔断**（fail-closed：宁可不拦，
    也不拿未来信息拦）。
    """
    thr = C.QDII_PREMIUM_HALT if threshold is None else float(threshold)
    if not bool(feat_row.get("is_qdii", False)):
        return False
    if "prem_used" not in feat_row:
        return False
    val = feat_row["prem_used"]
    if val is None:
        return False
    try:
        val = float(val)
    except (TypeError, ValueError):
        return False
    if np.isnan(val):
        return False
    return bool(val > thr)


__all__ = [
    "as_bool",
    "a_share_equity_mask",
    "market_state",
    "MarketStateTracker",
    "ma60_allows",
    "qdii_premium_halted",
]
