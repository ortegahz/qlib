"""v8 PIT 可交易池（逐日）+ 不可交易原因码。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6`。

口径（单一事实源 = `v8/config_v8.py`）：
  * 上市满 **60 个交易日**（用 `instruments` 的 `start_date` + 交易日历计数，**上市当日算第 1 个交易日**）
  * 停牌 = **行存在但 OHLC 全 NaN**（`config_v8.SUSPENSION_REPRESENTATION == "nan_ohlc_row"`；
    实测 1/213~1/566）⇒ 停牌行按不可交易处理（`config_v8.NAN_OHLC_ROWS_TREATED_AS_UNTRADABLE`）
  * **缺行**只出现在**未上市 / 已退市**区间（上市区间内缺行实测 = 0）；`suspended_missing_row` 因此
    只保留为「上市区间内缺行」的兜底码（实测不触发），未上市 / 已退市的缺行由前面的原因码命中
  * 🔴 ST / *ST / 退市整理期：本工程**无状态源** ⇒ 缺省**不施加**（`ST_FILTER_APPLIED = False` + 显式披露）；
    但**代码路径已就绪**：调用方传入 `st_status` 表即可按 `REASON_ST` 剔除（fail-closed：形状不对直接抛错）

原因码判定优先级（同一 (date, symbol) 可能同时命中多个条件，先命中先记）::

    not_listed_yet > delisted > listed_lt_60d > suspended_missing_row > nan_ohlc > st

即：结构性事实（未上市 / 已退市）优先于「上市太新」的政策性剔除，再优先于数据质量缺陷
（停牌缺行 / NaN-OHLC）。
"""

from __future__ import annotations

from typing import Sequence

import numpy as np
import pandas as pd

from ..config_v8 import MIN_LISTED_DAYS, ST_STATUS_AVAILABLE
from .provider import DataSource

# ------------------------------------------------------------------ 原因码
REASON_NOT_LISTED_YET = "not_listed_yet"
REASON_DELISTED = "delisted"
REASON_LISTED_LT_60D = "listed_lt_60d"
REASON_SUSPENDED = "suspended_missing_row"
REASON_NAN_OHLC = "nan_ohlc"
REASON_ST = "st"

REASON_CODES: tuple[str, ...] = (
    REASON_NOT_LISTED_YET,
    REASON_DELISTED,
    REASON_LISTED_LT_60D,
    REASON_SUSPENDED,
    REASON_NAN_OHLC,
    REASON_ST,
)

#: 🔴 本轮**未施加** ST 过滤（无「个股 → ST 状态」数据源）
ST_FILTER_APPLIED: bool = False
ST_DISCLOSURE: str = (
    "🔴 ST / *ST / 退市整理期状态表缺失（config_v8.ST_STATUS_AVAILABLE is False）⇒ "
    "本轮**未施加** ST 5% 涨跌停、也**未剔除** ST 标的；可交易池里可能含 ST 股，"
    "该口径差必须在任何对外结论里显式披露。"
)

_OHLC = ("open", "high", "low", "close")


def _st_mask(idx: pd.MultiIndex, st_status) -> np.ndarray:
    """把调用方给的 ST 状态表对齐到 `idx`（True = 该 (date, symbol) 处于 ST / *ST / 退市整理期）。

    接受：`DataFrame`（含 `is_st` 列，索引 MultiIndex(date, symbol)）/ `Series`（同上）/ `Mapping[(date, symbol)] → bool`。
    🔴 状态表**由调用方提供**（本工程无 ST 状态源）；给错形状 ⇒ 直接抛错（fail-closed，不静默忽略）。
    """
    if isinstance(st_status, pd.DataFrame):
        if "is_st" not in st_status.columns:
            raise ValueError("st_status DataFrame 必须含 is_st 列")
        series = st_status["is_st"]
    elif isinstance(st_status, pd.Series):
        series = st_status
    else:
        series = pd.Series(dict(st_status))
    if not isinstance(series.index, pd.MultiIndex):
        raise ValueError("st_status 索引必须是 MultiIndex(date, symbol)")
    series = series.astype(bool)
    hits = series[series]
    if len(hits) == 0:
        return np.zeros(len(idx), dtype=bool)
    key_index = pd.MultiIndex.from_arrays(
        [
            pd.DatetimeIndex(hits.index.get_level_values(0)),
            hits.index.get_level_values(1).astype(str),
        ],
        names=["date", "symbol"],
    )
    return np.asarray(idx.isin(key_index), dtype=bool)


def build_universe(
    source: DataSource,
    symbols: Sequence[str] | None = None,
    start=None,
    end=None,
    min_listed_days: int | None = None,
    st_status=None,
) -> pd.DataFrame:
    """逐日 PIT 可交易池。

    参数
    ----
    source : 任意 `DataSource`（`MockSource` / `QlibSource`）
    symbols : 标的清单；缺省 = `source.instruments()` 里的全部标的
    start / end : 窗口；缺省 = 数据源日历首尾
    min_listed_days : 上市满多少个交易日才可交易；缺省 `config_v8.MIN_LISTED_DAYS`（60）
    st_status : 可选的 **ST / *ST / 退市整理期** 状态表（调用方提供）
        `DataFrame`（含 `is_st` 列）/ `Series` / `Mapping[(date, symbol)] → bool`，索引 MultiIndex(date, symbol)。
        缺省 `None` ⇒ **不施加** ST 过滤（并保留 `ST_DISCLOSURE` 披露）。

    返回
    ----
    `DataFrame`，index = MultiIndex(date, symbol)，columns = `["tradable", "reason"]`：
      * `tradable`：bool（True = 当日可交易）
      * `reason`：不可交易原因码（`REASON_CODES` 之一）；可交易时为空字符串
    """
    if min_listed_days is None:
        min_listed_days = MIN_LISTED_DAYS

    cal_all = pd.DatetimeIndex(source.calendar())
    if len(cal_all) == 0:
        raise ValueError("数据源日历为空")
    inst = source.instruments()
    if symbols is None:
        symbols = sorted(inst["symbol"].astype(str).tolist())
    symbols = sorted({str(s) for s in symbols})
    if not symbols:
        raise ValueError("标的无可交易")

    inst = inst.copy()
    inst["symbol"] = inst["symbol"].astype(str)
    inst = inst[inst["symbol"].isin(symbols)].set_index("symbol")

    start = pd.Timestamp(start) if start is not None else cal_all[0]
    end = pd.Timestamp(end) if end is not None else cal_all[-1]
    cal = cal_all[(cal_all >= start) & (cal_all <= end)]
    if len(cal) == 0:
        raise ValueError(f"窗口 [{start.date()}, {end.date()}] 内没有交易日")

    idx = pd.MultiIndex.from_product([cal, symbols], names=["date", "symbol"])
    raw = source.fetch(symbols, start, end)
    if raw is None:
        raw = pd.DataFrame(columns=list(_OHLC))

    has_row = idx.isin(raw.index)
    nan_ohlc = np.zeros(len(idx), dtype=bool)
    if len(raw):
        ohlc_cols = [c for c in _OHLC if c in raw.columns]
        if ohlc_cols:
            bad = raw[ohlc_cols].isna().any(axis=1)
            nan_ohlc = idx.isin(raw.index[bad])

    syms = idx.get_level_values("symbol")
    dates = idx.get_level_values("date")
    sd = inst["start_date"].reindex(syms) if "start_date" in inst.columns else pd.Series(pd.NaT, index=syms)
    ed = inst["end_date"].reindex(syms) if "end_date" in inst.columns else pd.Series(pd.NaT, index=syms)
    sd_v = pd.DatetimeIndex(sd).values
    ed_v = pd.DatetimeIndex(ed).values

    cal_vals = cal_all.values
    td_start = np.searchsorted(cal_vals, sd_v, side="right")
    td_end = np.searchsorted(cal_vals, ed_v, side="right")
    td_date = np.searchsorted(cal_vals, dates.values, side="right")
    days_since_listing = td_date - td_start + 1  # 上市当日 = 第 1 个交易日

    reason = np.full(len(idx), "", dtype=object)
    not_listed = days_since_listing <= 0
    delisted = (~not_listed) & (td_date > td_end)
    too_young = (~not_listed) & (~delisted) & (days_since_listing < int(min_listed_days))
    suspended = (~not_listed) & (~delisted) & (~too_young) & (~has_row)
    nan_rows = (~not_listed) & (~delisted) & (~too_young) & (~suspended) & nan_ohlc

    reason[not_listed] = REASON_NOT_LISTED_YET
    reason[delisted] = REASON_DELISTED
    reason[too_young] = REASON_LISTED_LT_60D
    reason[suspended] = REASON_SUSPENDED
    reason[nan_rows] = REASON_NAN_OHLC

    st_applied = False
    st_disclosure = ST_DISCLOSURE
    st_rows = 0
    if st_status is not None:
        st_hit = _st_mask(idx, st_status) & (reason == "")
        st_rows = int(st_hit.sum())
        reason[st_hit] = REASON_ST
        st_applied = True
        st_disclosure = (
            "✅ 已施加 ST / *ST / 退市整理期过滤（来源：调用方传入的 st_status 表）"
            f"⇒ 命中 {st_rows} 行判不可交易（原因码 `{REASON_ST}`）。"
        )

    out = pd.DataFrame({"tradable": reason == "", "reason": reason}, index=idx)
    out.attrs["st_filter_applied"] = bool(st_applied)
    out.attrs["st_disclosure"] = st_disclosure
    out.attrs["st_rows"] = st_rows
    out.attrs["min_listed_days"] = int(min_listed_days)
    out.attrs["symbols_without_instruments"] = int(len(inst.index) < len(symbols))
    return out


def universe_summary(universe: pd.DataFrame) -> dict:
    """可交易池摘要（可交易比例 + 各原因码计数 + ST 披露）。"""
    untradable = universe.loc[~universe["tradable"], "reason"]
    counts = {code: int((untradable == code).sum()) for code in REASON_CODES}
    return {
        "n_rows": int(len(universe)),
        "n_dates": int(universe.index.get_level_values("date").nunique()),
        "n_symbols": int(universe.index.get_level_values("symbol").nunique()),
        "n_tradable": int(universe["tradable"].sum()),
        "tradable_ratio": float(universe["tradable"].mean()) if len(universe) else 0.0,
        "reason_counts": counts,
        "min_listed_days": int(universe.attrs.get("min_listed_days", MIN_LISTED_DAYS)),
        "st_filter_applied": bool(universe.attrs.get("st_filter_applied", ST_FILTER_APPLIED)),
        "st_status_available": bool(ST_STATUS_AVAILABLE),
        "st_disclosure": universe.attrs.get("st_disclosure", ST_DISCLOSURE),
        "symbols_without_instruments": int(universe.attrs.get("symbols_without_instruments", 0)),
    }
