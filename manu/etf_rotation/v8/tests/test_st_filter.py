"""ST / *ST / 退市整理期：口径与代码路径单测（**数据源缺失时的 fail-closed + 有表时的真过滤**）。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

背景：本工程**没有** ST 状态源（`config_v8.ST_STATUS_AVAILABLE is False`）⇒ 缺省不施加、只披露；
但需求书要求「剔除 T 日处于 ST / *ST / 退市整理期」+「ST 5% 涨跌停」⇒ **代码路径必须就绪**，
一旦调用方提供状态表即自动生效（形状不对 ⇒ 抛错，不静默忽略）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.backtest.engine import BacktestEngine  # noqa: E402
from v8.config_v8 import ST_LIMIT_PCT, is_limit_down, is_limit_up, limit_pct  # noqa: E402
from v8.data.mock_source import MockSource  # noqa: E402
from v8.data.universe import REASON_ST, build_universe, universe_summary  # noqa: E402

SEED = 20261210
DAYS = pd.bdate_range("2024-01-01", periods=8)
A = "SH600000"  # 主板
B = "SH600001"  # 主板


# ------------------------------------------------------------------ 涨跌停阈值
def test_limit_pct_st_override():
    assert limit_pct(A) == pytest.approx(0.10)
    assert limit_pct("SZ300001") == pytest.approx(0.20)
    assert limit_pct(A, is_st=True) == pytest.approx(ST_LIMIT_PCT)
    assert limit_pct("SZ300001", is_st=True) == pytest.approx(ST_LIMIT_PCT)


def test_is_limit_up_down_use_st_threshold():
    prev_close = 10.0
    up_open = 10.6  # +6%
    down_open = 9.4  # -6%
    assert is_limit_up(up_open, prev_close, A) is False
    assert is_limit_up(up_open, prev_close, A, is_st=True) is True
    assert is_limit_down(down_open, prev_close, A) is False
    assert is_limit_down(down_open, prev_close, A, is_st=True) is True
    # 10% 档位仍然照旧
    assert is_limit_up(11.0, prev_close, A) is True
    assert is_limit_down(9.0, prev_close, A) is True


# ------------------------------------------------------------------ 可交易池
def _src() -> MockSource:
    return MockSource(n_symbols=40, n_days=420, seed=SEED)


def test_universe_without_st_status_is_unchanged():
    src = _src()
    cal = pd.DatetimeIndex(src.calendar())
    u = build_universe(src, start=cal[0], end=cal[-1])
    assert u.attrs["st_filter_applied"] is False
    assert u.attrs["st_rows"] == 0
    assert REASON_ST not in set(u["reason"].unique())
    assert "未施加" in u.attrs["st_disclosure"]


def test_universe_applies_st_filter():
    src = _src()
    cal = pd.DatetimeIndex(src.calendar())
    base = build_universe(src, start=cal[0], end=cal[-1])
    tradable_idx = base.index[base["tradable"]][:5]
    st_status = pd.Series(True, index=tradable_idx)
    st_status.index.names = ["date", "symbol"]

    u = build_universe(src, start=cal[0], end=cal[-1], st_status=st_status)
    assert u.attrs["st_filter_applied"] is True
    assert u.attrs["st_rows"] == len(tradable_idx)
    hit = u.loc[tradable_idx]
    assert (hit["tradable"] == False).all()  # noqa: E712
    assert (hit["reason"] == REASON_ST).all()
    # 未命中的行**逐位不变**
    others = base.index.difference(tradable_idx)
    assert u.loc[others, "reason"].equals(base.loc[others, "reason"])
    summary = universe_summary(u)
    assert summary["st_filter_applied"] is True
    assert summary["reason_counts"].get(REASON_ST, 0) == len(tradable_idx)


def test_universe_st_status_bad_shape_fails_closed():
    src = _src()
    cal = pd.DatetimeIndex(src.calendar())
    with pytest.raises(ValueError):
        build_universe(src, start=cal[0], end=cal[-1], st_status=pd.DataFrame({"x": [1, 2]}))
    with pytest.raises(ValueError):
        build_universe(src, start=cal[0], end=cal[-1], st_status=pd.Series([True, False]))


# ------------------------------------------------------------------ 引擎
def _panel(prices: dict[tuple[int, str], tuple[float, float]]) -> pd.DataFrame:
    rows, keys = [], []
    for (di, sym), (open_px, close_px) in prices.items():
        rows.append(
            {
                "open": open_px,
                "high": max(open_px, close_px),
                "low": min(open_px, close_px),
                "close": close_px,
                "volume": 1000.0,
                "amount": 1000.0,
                "factor": 1.0,
                "vwap": (open_px + close_px) / 2.0,
            }
        )
        keys.append((DAYS[di], sym))
    idx = pd.MultiIndex.from_tuples(keys, names=["date", "symbol"])
    return pd.DataFrame(rows, index=idx)


def _flat_panel(n_days: int = 8, price: float = 10.0) -> pd.DataFrame:
    return _panel({(di, sym): (price, price) for di in range(n_days) for sym in (A, B)})


def _scores(day0: dict[str, float], n_days: int = 8) -> pd.DataFrame:
    data = {sym: [np.nan] * n_days for sym in (A, B)}
    for sym, value in day0.items():
        data[sym][0] = value
    return pd.DataFrame(data, index=DAYS[:n_days])


def _engine(panel, scores, **kwargs) -> BacktestEngine:
    params = {"initial_capital": 100_000.0, "h_days": 5, "top_k": 1}
    params.update(kwargs)
    return BacktestEngine(panel, scores, **params)


def test_engine_filters_st_candidates_at_signal_date():
    """信号日 ST ⇒ 该标的不进候选（`st_filtered` 计数），组合改买剩下的标的。"""
    panel = _flat_panel()
    scores = _scores({A: 0.0, B: 1.0})  # 不加 ST 时会买 B
    st_status = pd.Series({(DAYS[0], B): True}, name="is_st")
    st_status.index = pd.MultiIndex.from_tuples(list(st_status.index), names=["date", "symbol"])

    res = _engine(panel, scores, st_status=st_status).run()
    bought = set(res.trades["symbol"]) if len(res.trades) else set()
    assert B not in bought
    assert res.failures.get("st_filtered", 0) == 1
    assert res.summary["st_filter_applied"] is True


def test_engine_uses_st_limit_on_trade_date():
    """信号日不是 ST、但 T+1 开盘 +6% 且当日为 ST ⇒ 按 5% 判一字涨停 ⇒ 买入失败。"""
    prices = {(di, sym): (10.0, 10.0) for di in range(8) for sym in (A, B)}
    prices[(1, B)] = (10.6, 10.6)  # T+1 开盘 +6%
    panel = _panel(prices)
    scores = _scores({A: 0.0, B: 1.0})

    base = _engine(panel, scores).run()
    assert set(base.trades["symbol"]) == {B}  # 非 ST：+6% 不算涨停 ⇒ 买进

    st_status = pd.Series({(DAYS[1], B): True}, name="is_st")
    st_status.index = pd.MultiIndex.from_tuples(list(st_status.index), names=["date", "symbol"])
    res = _engine(panel, scores, st_status=st_status).run()
    assert len(res.trades) == 0
    assert res.failures.get("limit_up_buy", 0) == 1


def test_engine_without_st_status_keeps_disclosure():
    panel = _flat_panel()
    scores = _scores({A: 1.0, B: 0.0})
    res = _engine(panel, scores).run()
    assert res.summary["st_filter_applied"] is False
    assert "未施加" in res.summary["st_disclosure"]
