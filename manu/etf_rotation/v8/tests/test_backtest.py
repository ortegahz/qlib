"""v8 Phase 3 单测：撮合引擎（T+1 / 取整 / 涨跌停 / 停牌 / 费税）+ 组合构建 + 绩效口径。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

运行（服务器）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest \
        manu/etf_rotation/v8/tests/test_backtest.py -q
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from v8.backtest.engine import (  # noqa: E402
    BacktestEngine,
    T1LockViolationError,
    fee_breakdown,
)
from v8.backtest.metrics import performance_report  # noqa: E402
from v8.backtest.portfolio import (  # noqa: E402
    IndustryMapMissingError,
    build_target_weights,
    plan_target_shares,
)
from v8.config_v8 import (  # noqa: E402
    STAMP_DUTY_RATE,
    buy_cost,
    sell_cost,
)

DAYS = pd.bdate_range("2024-01-01", periods=8)
A = "SH600000"
B = "SH600001"
SYMS = (A, B)


def _panel(prices: dict[tuple[int, str], tuple[float, float]]) -> pd.DataFrame:
    """按 `{(第几个交易日, symbol): (open, close)}` 造面板；未给出的 (day, sym) ⇒ **缺行**。"""
    rows = []
    keys = []
    for (di, sym), (open_px, close_px) in prices.items():
        rows.append(
            {
                "open": open_px,
                "high": max(open_px, close_px) if np.isfinite(open_px + close_px) else np.nan,
                "low": min(open_px, close_px) if np.isfinite(open_px + close_px) else np.nan,
                "close": close_px,
                "volume": 1000.0,
                "amount": 1000.0,
                "factor": 1.0,
                "vwap": (open_px + close_px) / 2.0 if np.isfinite(open_px + close_px) else np.nan,
            }
        )
        keys.append((DAYS[di], sym))
    idx = pd.MultiIndex.from_tuples(keys, names=["date", "symbol"])
    return pd.DataFrame(rows, index=idx)


def _flat_panel(price: float = 30.07, n_days: int = 8) -> pd.DataFrame:
    return _panel({(di, sym): (price, price) for di in range(n_days) for sym in SYMS})


def _scores(per_day: dict[int, dict[str, float]], n_days: int = 8) -> pd.DataFrame:
    data = {sym: [np.nan] * n_days for sym in SYMS}
    for di, row in per_day.items():
        for sym, value in row.items():
            data[sym][di] = value
    return pd.DataFrame(data, index=DAYS[:n_days])


def _engine(panel, scores, **kwargs) -> BacktestEngine:
    params = {
        "initial_capital": 100_000.0,
        "h_days": 5,
        "top_k": 1,
    }
    params.update(kwargs)
    return BacktestEngine(panel, scores, **params)


# ------------------------------------------------------------ 组合构建：取整
def test_plan_target_shares_rounds_down_to_lot_and_leaves_cash():
    """100 股取整 + 零头留现金：0.5 × 100000 = 50000，30.07 元/股 ⇒ 1662 股 → 向下取整 1600 股。"""
    plan = plan_target_shares(
        pd.Series({A: 0.5}),
        pd.Series({A: 30.07}),
        100_000.0,
    )
    assert plan.at[A, "shares"] == 1600
    assert plan.at[A, "target_value"] == pytest.approx(50_000.0)
    spent = 1600 * 30.07
    assert spent < plan.at[A, "target_value"]
    assert plan.at[A, "target_value"] - spent > 0.0


def test_engine_buy_is_lot_rounded_and_leaves_cash():
    """引擎侧：目标 3325 股 → 实际买 3300 股（100 股一手），零头留现金。"""
    panel = _flat_panel(30.07)
    scores = _scores({0: {A: 1.0, B: 0.0}})
    eng = _engine(panel, scores)
    result = eng.run()
    buys = result.trades[result.trades["side"] == "buy"]
    assert len(buys) == 1
    assert int(buys.iloc[0]["shares"]) == 3300
    assert int(buys.iloc[0]["shares"]) % 100 == 0
    assert float(result.cash.iloc[-1]) > 0.0
    assert result.summary["cash_end"] > 0.0


# ------------------------------------------------------------ 撮合时点
def test_signal_at_T_executes_at_next_day_open():
    """T 日收盘出信号 ⇒ **T+1 开盘**成交（不是 T 日，也不是收盘价）。"""
    panel = _panel(
        {
            (0, A): (10.0, 10.0),
            (1, A): (10.5, 10.5),
            (2, A): (12.0, 12.0),
            (0, B): (10.0, 10.0),
            (1, B): (10.0, 10.0),
            (2, B): (10.0, 10.0),
        }
    )
    scores = _scores({0: {A: 1.0, B: 0.0}}, n_days=3)
    eng = _engine(panel, scores, h_days=5, top_k=1)
    result = eng.run()
    assert len(result.trades) == 1
    trade = result.trades.iloc[0]
    assert trade["date"] == DAYS[1]
    assert float(trade["price"]) == pytest.approx(10.5)
    assert DAYS[0] in result.rebalance_targets


# ------------------------------------------------------------ T+1 锁仓
def test_t1_lock_violation_raises():
    """T 日买入的股份当日卖出 ⇒ **抛错**（T1LockViolationError）；下一交易日可卖。"""
    panel = _flat_panel(10.0)
    scores = _scores({0: {A: 1.0, B: 0.0}})
    eng = _engine(panel, scores)
    eng.run()
    pos = eng.positions[A]
    bought = pos.bought_date
    assert bought == DAYS[1]
    with pytest.raises(T1LockViolationError):
        eng.sell(A, bought)
    # 下一交易日 ⇒ 可卖（不抛错）
    record = eng.sell(A, DAYS[2])
    assert record is not None
    assert record["side"] == "sell"


# ------------------------------------------------------------ 涨跌停 / 停牌
def test_limit_up_blocks_buy():
    """T+1 一字涨停 ⇒ 买不进（记 limit_up_buy，当轮**不补其它标的**）。"""
    panel = _panel(
        {
            (0, A): (10.0, 10.0),
            (1, A): (11.0, 11.0),  # 主板 +10% ⇒ 一字涨停
            (0, B): (10.0, 10.0),
            (1, B): (10.0, 10.0),
        }
    )
    scores = _scores({0: {A: 1.0, B: 0.5}}, n_days=2)
    eng = _engine(panel, scores, h_days=5, top_k=1)
    result = eng.run()
    assert result.failures.get("limit_up_buy", 0) == 1
    assert len(result.trades) == 0
    assert float(result.cash.iloc[-1]) == pytest.approx(100_000.0)


def test_limit_down_blocks_sell():
    """T+1 一字跌停 ⇒ 卖不出（记 limit_down_sell，持仓保留）。"""
    panel = _panel(
        {
            (0, A): (10.0, 10.0),
            (1, A): (10.0, 10.0),
            (2, A): (9.0, 9.0),  # 主板 -10% ⇒ 一字跌停
            (0, B): (10.0, 10.0),
            (1, B): (10.0, 10.0),
            (2, B): (10.0, 10.0),
        }
    )
    scores = _scores({0: {A: 1.0, B: 0.0}, 1: {B: 1.0}}, n_days=3)
    eng = _engine(panel, scores, h_days=1, top_k=1)
    result = eng.run()
    assert result.failures.get("limit_down_sell", 0) == 1
    assert A in eng.positions
    sells = result.trades[result.trades["side"] == "sell"]
    assert len(sells) == 0


def test_suspended_row_is_not_tradable():
    """停牌行（OHLC 全 NaN）⇒ 买不进 / 卖不出。"""
    panel = _panel(
        {
            (0, A): (10.0, 10.0),
            (1, A): (np.nan, np.nan),  # 停牌
            (0, B): (10.0, 10.0),
            (1, B): (10.0, 10.0),
        }
    )
    scores = _scores({0: {A: 1.0, B: 0.5}}, n_days=2)
    eng = _engine(panel, scores, h_days=5, top_k=1)
    result = eng.run()
    assert result.failures.get("suspended_buy", 0) == 1
    assert len(result.trades) == 0


def test_suspended_row_blocks_sell():
    """持仓遇到停牌 ⇒ 卖不出（记 suspended_sell）。"""
    panel = _panel(
        {
            (0, A): (10.0, 10.0),
            (1, A): (10.0, 10.0),
            (2, A): (np.nan, np.nan),  # 停牌
            (0, B): (10.0, 10.0),
            (1, B): (10.0, 10.0),
            (2, B): (10.0, 10.0),
        }
    )
    scores = _scores({0: {A: 1.0, B: 0.0}, 1: {B: 1.0}}, n_days=3)
    eng = _engine(panel, scores, h_days=1, top_k=1)
    result = eng.run()
    assert result.failures.get("suspended_sell", 0) == 1
    assert A in eng.positions


# ------------------------------------------------------------ 费税
def test_min_commission_five_yuan_applies():
    """小额成交 ⇒ 佣金取**最低 5 元**（不是费率值）。"""
    panel = _flat_panel(1.0, n_days=3)
    scores = _scores({0: {A: 1.0, B: 0.0}}, n_days=3)
    eng = _engine(panel, scores, initial_capital=200.0, h_days=5, top_k=1)
    result = eng.run()
    buys = result.trades[result.trades["side"] == "buy"]
    assert len(buys) == 1
    assert float(buys.iloc[0]["amount"]) == pytest.approx(100.0)
    assert float(buys.iloc[0]["commission"]) == pytest.approx(5.0)


def test_stamp_duty_only_charged_on_sell():
    """印花税**仅卖出**收取。"""
    panel = _flat_panel(10.0, n_days=4)
    scores = _scores({0: {A: 1.0, B: 0.0}, 1: {B: 1.0}}, n_days=4)
    eng = _engine(panel, scores, h_days=1, top_k=1)
    result = eng.run()
    buys = result.trades[result.trades["side"] == "buy"]
    sells = result.trades[result.trades["side"] == "sell"]
    assert len(buys) >= 1 and len(sells) >= 1
    assert (buys["stamp_duty"] == 0.0).all()
    assert np.allclose(
        sells["stamp_duty"].to_numpy(dtype=float),
        sells["amount"].to_numpy(dtype=float) * STAMP_DUTY_RATE,
    )


def test_fee_breakdown_matches_config_costs():
    """费税分项合计与 `config_v8.buy_cost / sell_cost` **逐笔一致**。"""
    for amount in (10.0, 1000.0, 123456.78):
        buy = fee_breakdown(amount, "buy")
        sell = fee_breakdown(amount, "sell")
        assert buy["total"] == pytest.approx(buy_cost(amount))
        assert sell["total"] == pytest.approx(sell_cost(amount))
        assert buy["stamp_duty"] == 0.0
        assert sell["stamp_duty"] > 0.0


# ------------------------------------------------------------ Hold Buffer
def _ranked_scores(n: int = 60) -> pd.Series:
    return pd.Series({f"S{i:03d}": float(n - i) for i in range(n)})


def test_hold_buffer_keeps_rank_26_to_45_and_drops_beyond():
    """排名 26~45 的持仓**不卖**；跌出 45（名次 > 45）才卖。"""
    scores = _ranked_scores(60)
    holdings = pd.Series({"S029": 0.05, "S049": 0.05})
    portfolio = build_target_weights(
        scores,
        holdings=holdings,
        mode="hold_buffer",
        top_k=25,
        hold_buffer_rank=45,
    )
    assert "S029" in portfolio.weights.index  # 名次 30 ≤ 45 ⇒ 继续持有
    assert "S049" not in portfolio.weights.index  # 名次 50 > 45 ⇒ 卖出
    assert len(portfolio.weights) == 25
    assert portfolio.attrs["n_held_kept"] == 1
    assert "S049" in portfolio.attrs["held_dropped"]
    # 名次跌到 50 ⇒ 一定被剔
    dropped = build_target_weights(
        scores,
        holdings=pd.Series({"S049": 0.05}),
        mode="hold_buffer",
        top_k=25,
        hold_buffer_rank=45,
    )
    assert "S049" not in dropped.weights.index


# ------------------------------------------------------------ Exp-3 optimized
def test_optimized_strict_fail_closed_without_industry_map():
    """无行业映射 + strict ⇒ **抛错**（fail-closed，不静默降级）。"""
    scores = _ranked_scores(30)
    with pytest.raises(IndustryMapMissingError):
        build_target_weights(scores, mode="optimized", top_k=10, strict=True)


def test_optimized_degraded_discloses_in_three_places(caplog):
    """无行业映射 + degraded ⇒ attrs / warnings.warn / logger.warning **三处披露**。"""
    scores = _ranked_scores(30)
    with caplog.at_level(logging.WARNING), pytest.warns(UserWarning):
        portfolio = build_target_weights(scores, mode="optimized", top_k=10, strict=False)
    assert portfolio.attrs["degraded"] is True
    assert portfolio.attrs["industry_constraint_applied"] is False
    assert "行业" in portfolio.attrs["degradation_reason"]
    assert any(rec.levelno == logging.WARNING and "行业" in rec.getMessage() for rec in caplog.records)


def test_optimized_respects_industry_cap():
    """给了行业映射 ⇒ 单行业暴露 ≤ 20%。"""
    scores = _ranked_scores(30)
    industry_map = {f"S{i:03d}": f"IND{i % 4}" for i in range(30)}
    portfolio = build_target_weights(
        scores,
        mode="optimized",
        top_k=20,
        industry_map=industry_map,
        industry_max_weight=0.20,
    )
    assert portfolio.attrs["industry_constraint_applied"] is True
    assert portfolio.attrs["max_industry_exposure"] <= 0.20 + 1e-9
    for expo in portfolio.attrs["industry_exposure"].values():
        assert expo <= 0.20 + 1e-9


# ------------------------------------------------------------ 会计恒等 / 零泄漏
def test_nav_accounting_identity():
    """每个交易日：现金 + Σ 持仓市值 = NAV（误差 ≤ 1e-6）。"""
    panel = _panel({(di, sym): (10.0 * (1.01**di), 10.0 * (1.01**di)) for di in range(8) for sym in SYMS})
    scores = _scores({0: {A: 1.0, B: 0.5}, 1: {B: 1.0}})
    eng = _engine(panel, scores, h_days=1, top_k=2)
    result = eng.run()
    market = result.positions.groupby("date")["market_value"].sum()
    for date, nav in result.nav.items():
        expect = float(result.cash.loc[date]) + float(market.get(date, 0.0))
        assert expect == pytest.approx(float(nav), abs=1e-6)


def test_future_data_does_not_change_signal_day_target():
    """零泄漏：污染 T+1 **之后**的数据 ⇒ T 日的信号与目标组合**逐字节不变**。"""
    panel = _panel({(di, sym): (10.0, 10.0) for di in range(8) for sym in SYMS})
    poisoned = panel.copy()
    mask = poisoned.index.get_level_values("date") > DAYS[1]
    poisoned.loc[mask, ["open", "close"]] = 999.0
    scores = _scores({0: {A: 1.0, B: 0.5}})

    clean_result = _engine(panel, scores).run()
    dirty_result = _engine(poisoned, scores).run()

    clean_target = clean_result.rebalance_targets[DAYS[0]]
    dirty_target = dirty_result.rebalance_targets[DAYS[0]]
    pd.testing.assert_series_equal(clean_target, dirty_target)

    clean_t1 = clean_result.trades[clean_result.trades["date"] == DAYS[1]].reset_index(drop=True)
    dirty_t1 = dirty_result.trades[dirty_result.trades["date"] == DAYS[1]].reset_index(drop=True)
    assert list(clean_t1["symbol"]) == list(dirty_t1["symbol"])
    assert list(clean_t1["shares"]) == list(dirty_t1["shares"])
    assert np.allclose(
        clean_t1["price"].to_numpy(dtype=float),
        dirty_t1["price"].to_numpy(dtype=float),
    )


# ------------------------------------------------------------ 绩效口径
def test_metrics_report_fee_pre_vs_fee_post():
    """费前 / 费后两套口径 + Fee Drag（费前总收益 > 费后总收益）。"""
    panel = _panel({(di, sym): (10.0 * (1.01**di), 10.0 * (1.01**di)) for di in range(8) for sym in SYMS})
    scores = _scores({0: {A: 1.0, B: 0.5}, 1: {B: 1.0}})
    eng = _engine(panel, scores, h_days=1, top_k=2)
    result = eng.run()
    report = performance_report(
        result.nav,
        nav_gross=result.nav_gross,
        trades=result.trades,
        initial_capital=100_000.0,
        fees=result.fees,
        turnover=result.turnover,
    )
    assert report["fee_pre"]["total_return"] > report["fee_post"]["total_return"]
    assert report["fee_drag"]["fee_drag_ratio"] > 0.0
    assert report["fee_drag"]["gross_profit"] > 0.0
    assert report["fee_post"]["max_drawdown"] <= 0.0
    assert report["turnover"]["annualized_two_sided"] > 0.0
    assert report["n_days"] == 8
    assert np.isfinite(report["fee_post"]["annual_return"])
    assert np.isfinite(report["fee_post"]["sharpe"])
