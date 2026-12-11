"""v8 Phase 3 事件驱动撮合引擎：T 日收盘出信号 → **T+1 开盘成交**。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

撮合口径（逐条对应需求）
------------------------
* **调仓节奏**：每 `H_DAYS` 个交易日一次，锚点 = 面板首个交易日（`rebalance_offset` 可配）；
  信号在 `T` 日**收盘后**产生，成交在**下一交易日 `T+1` 的开盘价**。
* **T+1 锁仓**（A 股 T+1 制度）：`T` 日买入的股份最早 `T+1` 日才允许卖出。
  持仓按**买入批次（lot）**记账 ⇒ `assert_sellable` 显式校验，**违反即抛**
  `T1LockViolationError`（不许静默放过）。
* **100 股取整**：买入按 `LOT_SIZE` 向下取整（零头留现金）；卖出**支持零股一次性清仓**
  （部分减持仍按手取整）。
* **一字涨跌停拦截**：`T+1` 开盘 `is_limit_up` ⇒ **买入失败**（资金留现金，
  **当轮不再顺延补其它标的**）；`is_limit_down` ⇒ **卖出失败**（被迫继续持有，
  记录次数与占用资金）。涨跌停判定用**同一价格空间**的后复权 `open(T+1)` 与 `close(T)`
  （禁止用 `$change`）。
* **停牌 / 不可交易**：`T+1` 无行、或 OHLC 全 NaN ⇒ 不可成交（买不进 / 卖不出，记录原因）。
* **ST / *ST / 退市整理期**（可选）：传入 `st_status` 表后 ⇒ ① 信号日处于 ST 的标的**不进候选**
  （`st_filtered` 计数）；② `T+1` 涨跌停阈值改用 **5%**（`config_v8.limit_pct(symbol, is_st=True)`）。
  🔴 缺省 `st_status=None` ⇒ **不施加**（本工程无状态源，`summary.st_disclosure` 显式披露）。
* **费税**：买入 = 佣金（最低 5 元）+ 过户费 + 滑点；卖出 = 佣金（最低 5 元）+ 印花税
  + 过户费 + 滑点 ⇒ **逐笔落账**（分项可对账，合计与 `config_v8.buy_cost/sell_cost` 一致）。
* **现金**：闲置现金**留现金、不计息**（口径写进 `BacktestResult.summary`）；现金不足时
  按目标权重顺序**部分成交**并记录。
* **NAV**：收盘价盯市 ⇒ `NAV = 现金 + Σ 持仓市值`；**费前 NAV** = 费后 NAV + 累计费用
  （费用即从现金里扣掉 ⇒ 该恒等式精确成立）。
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import Mapping

import numpy as np
import pandas as pd

from ..config_v8 import (
    COMMISSION_MIN,
    COMMISSION_RATE,
    H_DAYS,
    HOLD_BUFFER_RANK,
    INITIAL_CAPITAL,
    LOT_SIZE,
    SLIPPAGE_RATE,
    STAMP_DUTY_RATE,
    TOP_K,
    TRANSFER_FEE_RATE,
    is_limit_down_ex,
    is_limit_up_ex,
    round_down_lots,
)
from .portfolio import TargetPortfolio, build_target_weights, plan_target_shares


def _st_keys_from(st_status) -> set[tuple[pd.Timestamp, str]] | None:
    """把调用方给的 ST 状态表压成 `{(date, symbol)}` 集合（只留 `is_st=True` 的行）。

    接受 `DataFrame`（含 `is_st` 列）/ `Series` / `Mapping[(date, symbol)] → bool`，索引必须是 MultiIndex(date, symbol)。
    形状不对 ⇒ **抛错**（fail-closed，不静默忽略）；`None` ⇒ 返回 `None`（= 不施加 ST 过滤）。
    """
    if st_status is None:
        return None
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
    hits = series.astype(bool)
    return {(pd.Timestamp(d), str(s)) for d, s in hits[hits].index}

__all__ = [
    "BacktestEngine",
    "BacktestResult",
    "Lot",
    "Position",
    "T1LockViolationError",
    "assert_sellable",
    "fee_breakdown",
    "sellable_shares",
]

LOGGER = logging.getLogger(__name__)

#: 现金计息口径：**闲置现金不计息**（写进结果摘要，避免被误读成「漏算利息」）。
CASH_INTEREST_RATE: float = 0.0


class T1LockViolationError(ValueError):
    """违反 A 股 T+1 锁仓（T 日买入的股份当日卖出）⇒ 立即抛错，不静默放过。"""


@dataclass
class Lot:
    """一笔买入批次（T+1 锁仓按批次判定）。"""

    shares: int
    bought_date: pd.Timestamp


@dataclass
class Position:
    """持仓（按买入批次记账）。"""

    symbol: str
    lots: list[Lot] = field(default_factory=list)

    @property
    def shares(self) -> int:
        return int(sum(lot.shares for lot in self.lots))

    @property
    def bought_date(self) -> pd.Timestamp:
        """最早一笔买入日（T+1 锁仓的判定基准）。"""
        if not self.lots:
            raise ValueError(f"{self.symbol} 无买入批次")
        return min(pd.Timestamp(lot.bought_date) for lot in self.lots)


def fee_breakdown(amount: float, side: str) -> dict[str, float]:
    """费税分项（元）：佣金（最低 5 元）/ 过户费 / 印花税（**仅卖出**）/ 滑点。

    合计与 `config_v8.buy_cost(amount)` / `config_v8.sell_cost(amount)` **逐项一致**
    （单测断言）。
    """
    if side not in ("buy", "sell"):
        raise ValueError(f"side 必须是 'buy' 或 'sell'，实际 {side!r}")
    amount = float(amount)
    if amount < 0:
        raise ValueError(f"amount 不能为负，实际 {amount!r}")
    commission = max(COMMISSION_MIN, amount * COMMISSION_RATE)
    transfer_fee = amount * TRANSFER_FEE_RATE
    stamp_duty = amount * STAMP_DUTY_RATE if side == "sell" else 0.0
    slippage = amount * SLIPPAGE_RATE
    return {
        "commission": float(commission),
        "transfer_fee": float(transfer_fee),
        "stamp_duty": float(stamp_duty),
        "slippage": float(slippage),
        "total": float(commission + transfer_fee + stamp_duty + slippage),
    }


def sellable_shares(position: Position, trade_date) -> int:
    """在 `trade_date` 当天**可卖**的股数（T 日买入的批次当日不可卖）。"""
    date = pd.Timestamp(trade_date)
    return int(sum(lot.shares for lot in position.lots if pd.Timestamp(lot.bought_date) < date))


def assert_sellable(position: Position, trade_date, shares: int | None = None) -> None:
    """T+1 锁仓校验：**违反即抛错**。

    参数
    ----
    position : Position
    trade_date : 交易日
    shares : int | None
        想卖的股数；`None` = 想**全部**卖出。
    """
    date = pd.Timestamp(trade_date)
    sellable = sellable_shares(position, date)
    want = position.shares if shares is None else int(shares)
    if want > sellable:
        raise T1LockViolationError(
            f"{position.symbol}：想卖 {want} 股，但 {date.date()} 当天只有 {sellable} 股可卖"
            "（A 股 T+1：当日买入的股份最早下一交易日才允许卖出）"
        )


@dataclass
class PendingOrder:
    """T 日收盘产生、待 T+1 开盘执行的调仓单。"""

    signal_date: pd.Timestamp
    weights: pd.Series
    capital: float
    portfolio: TargetPortfolio
    #: 信号日的收盘价（兜底用：T+1 价格不可知时仍能算出目标股数 ⇒ 成交尝试不被静默跳过）
    prices: dict[str, float] = field(default_factory=dict)


@dataclass
class BacktestResult:
    """回测产物（逐日 NAV / 持仓明细 / 逐笔成交 / 失败统计 / 费用 / 换手）。"""

    nav: pd.Series
    nav_gross: pd.Series
    cash: pd.Series
    positions: pd.DataFrame
    trades: pd.DataFrame
    rebalance_targets: dict
    #: 每个调仓日的目标组合对象（`.attrs` 内含**降级披露**，供三组消融留痕）
    rebalance_portfolios: dict
    failures: dict
    fees: dict
    turnover: dict
    summary: dict


class BacktestEngine:
    """事件驱动撮合引擎（逐交易日推进）。

    参数
    ----
    panel : DataFrame
        MultiIndex(date, symbol) 的行情面板，至少含 `open` / `close` 两列
        （后复权价格空间）。停牌 = **行存在但 OHLC 全 NaN**；缺行 = 未上市 / 已退市。
    scores : DataFrame
        index = date、columns = symbol 的截面预测分；某日缺行 ⇒ 该日**不出信号**。
    initial_capital : float
        初始资金（默认 `config_v8.INITIAL_CAPITAL` = 1e6）。
    h_days : int
        调仓周期（交易日，默认 `config_v8.H_DAYS` = 5）。
    rebalance_offset : int
        调仓锚点偏移（默认 0 = 面板首个交易日出信号）。
    mode : str
        组合模式：`topk` / `hold_buffer` / `optimized`。
    """

    def __init__(
        self,
        panel: pd.DataFrame,
        scores: pd.DataFrame,
        *,
        initial_capital: float = INITIAL_CAPITAL,
        h_days: int = H_DAYS,
        rebalance_offset: int = 0,
        mode: str = "topk",
        top_k: int = TOP_K,
        hold_buffer_rank: int | None = None,
        industry_map: Mapping[str, str] | None = None,
        strict_industry: bool = True,
        turnover_penalty: float | None = None,
        diversification_gamma: float | None = None,
        st_status=None,
    ) -> None:
        if not isinstance(panel, pd.DataFrame) or not isinstance(panel.index, pd.MultiIndex):
            raise TypeError("panel 必须是 MultiIndex(date, symbol) 的 DataFrame")
        if panel.index.names != ["date", "symbol"]:
            raise ValueError(f"panel 索引名必须是 ['date','symbol']，实际 {list(panel.index.names)}")
        for col in ("open", "close"):
            if col not in panel.columns:
                raise ValueError(f"panel 缺少必需列 {col!r}")
        if int(h_days) <= 0:
            raise ValueError(f"h_days 必须 > 0，实际 {h_days!r}")
        if int(rebalance_offset) < 0:
            raise ValueError(f"rebalance_offset 必须 >= 0，实际 {rebalance_offset!r}")
        if float(initial_capital) <= 0:
            raise ValueError(f"initial_capital 必须 > 0，实际 {initial_capital!r}")

        self.panel = panel.sort_index()
        self.scores = scores
        self.initial_capital = float(initial_capital)
        self.h_days = int(h_days)
        self.rebalance_offset = int(rebalance_offset)
        self.mode = mode
        self.top_k = int(top_k)
        self.hold_buffer_rank = hold_buffer_rank
        self.industry_map = industry_map
        self.strict_industry = bool(strict_industry)
        self.turnover_penalty = turnover_penalty
        self.diversification_gamma = diversification_gamma
        self._st_keys: set[tuple[pd.Timestamp, str]] | None = _st_keys_from(st_status)

        self._days: dict[pd.Timestamp, pd.DataFrame] = {}
        for date, sub in self.panel.groupby(level="date"):
            self._days[pd.Timestamp(date)] = sub.droplevel("date")
        self._calendar: list[pd.Timestamp] = sorted(self._days)
        if not self._calendar:
            raise ValueError("panel 为空：没有可回测的交易日")
        self._prev_date: dict[pd.Timestamp, pd.Timestamp] = {}
        for i in range(1, len(self._calendar)):
            self._prev_date[self._calendar[i]] = self._calendar[i - 1]

        self.positions: dict[str, Position] = {}
        self.cash: float = self.initial_capital
        self._trades: list[dict] = []
        self._failures: Counter = Counter()
        self._fee_totals: dict[str, float] = {
            "commission": 0.0,
            "transfer_fee": 0.0,
            "stamp_duty": 0.0,
            "slippage": 0.0,
            "total": 0.0,
        }
        self._last_price: dict[str, float] = {}

    # ------------------------------------------------------------ 面板访问
    def _industry_map_at(self, date):
        """取**信号日**的行业映射（支持 PIT 面板）。

        🔴 2026-12-10：外部行业数据补齐后，行业**随日期变化** ⇒ 静态映射会把「今天的行业」
        套到历史调仓日（前视）。`industry_map` 允许传 `pd.Series(MultiIndex(date, symbol))`，
        这里按信号日切片；当日无该日期的切片 ⇒ 返回 None（由 strict 模式 fail-closed）。
        """
        im = self.industry_map
        if im is None:
            return None
        if isinstance(im, pd.Series) and isinstance(im.index, pd.MultiIndex):
            try:
                sub = im.xs(pd.Timestamp(date), level="date")
            except KeyError:
                return None
            return {str(k): (None if pd.isna(v) else str(v)) for k, v in sub.items()}
        return im

    def _row(self, date, symbol: str) -> pd.Series | None:
        day = self._days.get(pd.Timestamp(date))
        if day is None or symbol not in day.index:
            return None
        return day.loc[symbol]

    def _prev_close(self, date, symbol: str) -> float:
        prev = self._prev_date.get(pd.Timestamp(date))
        if prev is None:
            return float("nan")
        row = self._row(prev, symbol)
        if row is None:
            return float("nan")
        return float(row["close"])

    @staticmethod
    def _factor_of(row: pd.Series | None) -> float | None:
        """取**当日**复权因子（用于把后复权价换算回未复权价 ⇒ 制度口径涨跌停价）。"""
        if row is None or "factor" not in row.index:
            return None
        f = row["factor"]
        if f is None or (isinstance(f, float) and not np.isfinite(f)) or pd.isna(f):
            return None
        f = float(f)
        return f if f > 0 else None

    @staticmethod
    def _is_tradable(row: pd.Series | None) -> bool:
        """可成交判定：行存在 且 open/close 均为有限正数（NaN-OHLC 行 = 停牌，不可成交）。"""
        if row is None:
            return False
        for col in ("open", "close"):
            try:
                value = float(row[col])
            except (KeyError, TypeError, ValueError):
                return False
            if not np.isfinite(value) or value <= 0:
                return False
        return True

    def _scores_at(self, date) -> pd.Series | None:
        if self.scores is None or len(self.scores) == 0:
            return None
        try:
            if pd.Timestamp(date) not in self.scores.index:
                return None
            row = self.scores.loc[pd.Timestamp(date)]
        except KeyError:
            return None
        if isinstance(row, pd.DataFrame):
            row = row.iloc[0]
        row = pd.Series(row, dtype=float).dropna()
        if self._st_keys:
            drop = [sym for sym in row.index if self._is_st(date, sym)]
            if drop:
                self._failures["st_filtered"] += len(drop)
                row = row.drop(drop)
        if row.empty:
            return None
        return row

    def _is_st(self, date, symbol: str) -> bool:
        """该 (date, symbol) 是否处于 ST / *ST / 退市整理期（无状态表 ⇒ 恒 False）。"""
        if not self._st_keys:
            return False
        return (pd.Timestamp(date), str(symbol)) in self._st_keys

    def _current_weights(self, nav: float, marks: dict[str, float]) -> pd.Series:
        if nav <= 0:
            return pd.Series(dtype=float)
        rows = {}
        for sym, pos in self.positions.items():
            price = marks.get(sym, self._last_price.get(sym, 0.0))
            rows[sym] = pos.shares * price / nav
        return pd.Series(rows, dtype=float)

    # ------------------------------------------------------------ 撮合原语
    def _affordable_shares(self, price: float, cash: float) -> int:
        """按现金上限能买下的最大股数（按手取整，含费税）。"""
        if cash <= 0 or price <= 0:
            return 0
        rate = COMMISSION_RATE + TRANSFER_FEE_RATE + SLIPPAGE_RATE
        est = (cash - COMMISSION_MIN) / (price * (1.0 + rate))
        shares = int(round_down_lots(max(0.0, est)))
        while shares > 0:
            amount = shares * price
            if amount + fee_breakdown(amount, "buy")["total"] <= cash + 1e-9:
                return shares
            shares -= LOT_SIZE
        return 0

    def sell(self, symbol: str, date, shares: int | None = None) -> dict | None:
        """卖出（公开原语，便于单测直接打 T+1 锁仓等边界）。

        返回成交记录 dict；**不可成交**（停牌 / 一字跌停）时返回 None 并记失败计数。
        🔴 违反 T+1 锁仓 ⇒ **抛 `T1LockViolationError`**。
        """
        date = pd.Timestamp(date)
        pos = self.positions.get(symbol)
        if pos is None:
            return None
        want = pos.shares if shares is None else int(shares)
        assert_sellable(pos, date, want)
        sellable = sellable_shares(pos, date)
        qty = min(want, sellable)
        if qty <= 0:
            self._failures["t1_locked"] += 1
            return None
        if qty < pos.shares:
            qty = round_down_lots(qty)
            if qty <= 0:
                self._failures["t1_locked"] += 1
                return None

        row = self._row(date, symbol)
        if not self._is_tradable(row):
            self._failures["suspended_sell"] += 1
            return None
        price = float(row["open"])
        prev_close = self._prev_close(date, symbol)
        if not np.isfinite(prev_close):
            self._failures["limit_prev_close_missing"] += 1
        elif is_limit_down_ex(
            price,
            prev_close,
            symbol,
            is_st=self._is_st(date, symbol),
            factor=self._factor_of(row),
        ):
            self._failures["limit_down_sell"] += 1
            return None

        amount = qty * price
        fees = fee_breakdown(amount, "sell")
        self.cash += amount - fees["total"]
        for key, value in fees.items():
            self._fee_totals[key] += value
        self._last_price[symbol] = price

        remaining = qty
        for lot in pos.lots:
            if remaining <= 0:
                break
            take = min(lot.shares, remaining)
            lot.shares -= take
            remaining -= take
        pos.lots = [lot for lot in pos.lots if lot.shares > 0]
        if pos.shares == 0:
            self.positions.pop(symbol, None)

        record = {
            "date": date,
            "symbol": symbol,
            "side": "sell",
            "shares": int(qty),
            "price": float(price),
            "amount": float(amount),
            **fees,
            "cash_after": float(self.cash),
        }
        self._trades.append(record)
        return record

    def buy(self, symbol: str, date, shares: int) -> dict | None:
        """买入（公开原语）：一字涨停 ⇒ 失败（**当轮不补其它标的**）；现金不足 ⇒ 部分成交。"""
        date = pd.Timestamp(date)
        shares = int(shares)
        if shares <= 0:
            return None
        row = self._row(date, symbol)
        if not self._is_tradable(row):
            self._failures["suspended_buy"] += 1
            return None
        price = float(row["open"])
        prev_close = self._prev_close(date, symbol)
        if not np.isfinite(prev_close):
            self._failures["limit_prev_close_missing"] += 1
        elif is_limit_up_ex(
            price,
            prev_close,
            symbol,
            is_st=self._is_st(date, symbol),
            factor=self._factor_of(row),
        ):
            self._failures["limit_up_buy"] += 1
            return None

        amount = shares * price
        fees = fee_breakdown(amount, "buy")
        total = amount + fees["total"]
        if total > self.cash + 1e-9:
            self._failures["cash_insufficient"] += 1
            shares = self._affordable_shares(price, self.cash)
            if shares <= 0:
                self._failures["cash_exhausted"] += 1
                return None
            amount = shares * price
            fees = fee_breakdown(amount, "buy")
            total = amount + fees["total"]

        self.cash -= total
        for key, value in fees.items():
            self._fee_totals[key] += value
        self._last_price[symbol] = price
        pos = self.positions.get(symbol)
        if pos is None:
            self.positions[symbol] = Position(symbol=symbol, lots=[Lot(shares=int(shares), bought_date=date)])
        else:
            pos.lots.append(Lot(shares=int(shares), bought_date=date))

        record = {
            "date": date,
            "symbol": symbol,
            "side": "buy",
            "shares": int(shares),
            "price": float(price),
            "amount": float(amount),
            **fees,
            "cash_after": float(self.cash),
        }
        self._trades.append(record)
        return record

    # ------------------------------------------------------------ 主循环
    def _target_shares(self, date, order: PendingOrder) -> dict[str, int]:
        """T+1 开盘价下的目标股数（买入按手取整 ⇒ 零头留现金）。"""
        prices = {}
        for sym in order.weights.index:
            row = self._row(date, sym)
            if self._is_tradable(row):
                prices[sym] = float(row["open"])
            else:
                # 价格不可知（停牌 / 缺行）⇒ 用**信号日收盘价**兜底算目标股数，
                # 这样 buy() 仍会被调用并记录「不可成交」原因，而不是静默跳过这一标的。
                prices[sym] = float(order.prices.get(sym, float("nan")))
        plan = plan_target_shares(order.weights, pd.Series(prices, dtype=float), order.capital)
        return {str(sym): int(plan.at[sym, "shares"]) for sym in plan.index}

    def _execute(self, date, order: PendingOrder) -> None:
        target = self._target_shares(date, order)
        for sym in list(self.positions):
            pos = self.positions[sym]
            tgt = int(target.get(sym, 0))
            if tgt >= pos.shares:
                continue
            want = pos.shares - tgt
            sellable = sellable_shares(pos, date)
            if sellable < want:
                # 本引擎内不会出现（T+1 锁仓由引擎保证 sell 先于 buy），
                # 出现即说明外部改了持仓 ⇒ 只卖可卖部分并留痕，不静默吞掉。
                self._failures["t1_locked"] += 1
                want = sellable
            if want > 0:
                self.sell(sym, date, want)
        order_by_weight = sorted(
            target.items(),
            key=lambda kv: (-float(order.weights.get(kv[0], 0.0)), kv[0]),
        )
        for sym, tgt in order_by_weight:
            pos = self.positions.get(sym)
            cur = pos.shares if pos is not None else 0
            if tgt <= cur:
                continue
            self.buy(sym, date, tgt - cur)

    def _mark_price(self, date, symbol: str) -> float:
        row = self._row(date, symbol)
        if row is not None:
            try:
                value = float(row["close"])
            except (KeyError, TypeError, ValueError):
                value = float("nan")
            if np.isfinite(value) and value > 0:
                return value
        last = self._last_price.get(symbol)
        if last is None:
            return 0.0
        self._failures["stale_mark"] += 1
        return float(last)

    def run(self) -> BacktestResult:
        """跑完整个面板，返回 `BacktestResult`。"""
        self._trades: list[dict] = []
        self._failures = Counter()
        self._fee_totals = {
            "commission": 0.0,
            "transfer_fee": 0.0,
            "stamp_duty": 0.0,
            "slippage": 0.0,
            "total": 0.0,
        }
        self.positions = {}
        self.cash = self.initial_capital
        self._last_price = {}

        nav_rows: list[tuple[pd.Timestamp, float]] = []
        cash_rows: list[tuple[pd.Timestamp, float]] = []
        fee_rows: list[tuple[pd.Timestamp, float]] = []
        pos_rows: list[dict] = []
        targets: dict[pd.Timestamp, pd.Series] = {}
        portfolios: dict[pd.Timestamp, TargetPortfolio] = {}
        n_rebalances = 0
        pending: PendingOrder | None = None

        for i, date in enumerate(self._calendar):
            if pending is not None:
                self._execute(date, pending)
                pending = None

            market_value = 0.0
            marks: dict[str, float] = {}
            for sym, pos in sorted(self.positions.items()):
                price = self._mark_price(date, sym)
                marks[sym] = price
                value = pos.shares * price
                market_value += value
                pos_rows.append(
                    {
                        "date": date,
                        "symbol": sym,
                        "shares": int(pos.shares),
                        "close": float(price),
                        "market_value": float(value),
                        "bought_date": pos.bought_date,
                    }
                )
            nav = self.cash + market_value
            nav_rows.append((date, float(nav)))
            cash_rows.append((date, float(self.cash)))
            fee_rows.append((date, float(self._fee_totals["total"])))

            is_signal_day = (i - self.rebalance_offset) % self.h_days == 0
            if not is_signal_day:
                continue
            if i + 1 >= len(self._calendar):
                self._failures["signal_without_next_day"] += 1
                continue
            scores = self._scores_at(date)
            if scores is None or scores.empty:
                self._failures["no_score"] += 1
                continue
            current = self._current_weights(nav, marks)
            portfolio = build_target_weights(
                scores,
                holdings=current,
                mode=self.mode,
                top_k=self.top_k,
                hold_buffer_rank=(
                    self.hold_buffer_rank if self.hold_buffer_rank is not None else HOLD_BUFFER_RANK
                ),
                industry_map=self._industry_map_at(date),
                strict=self.strict_industry,
                **({"turnover_penalty": self.turnover_penalty} if self.turnover_penalty is not None else {}),
                **(
                    {"diversification_gamma": self.diversification_gamma}
                    if self.diversification_gamma is not None
                    else {}
                ),
            )
            targets[date] = portfolio.weights
            portfolios[date] = portfolio
            signal_prices = {}
            for sym in portfolio.weights.index:
                row = self._row(date, sym)
                if self._is_tradable(row):
                    signal_prices[sym] = float(row["close"])
                else:
                    signal_prices[sym] = float(self._last_price.get(sym, float("nan")))
            pending = PendingOrder(
                signal_date=date,
                weights=portfolio.weights,
                capital=float(nav),
                portfolio=portfolio,
                prices=signal_prices,
            )
            n_rebalances += 1

        nav_s = pd.Series(dict(nav_rows), dtype=float).sort_index()
        nav_s.index.name = "date"
        cash_s = pd.Series(dict(cash_rows), dtype=float).sort_index()
        cash_s.index.name = "date"
        fees_cum_s = pd.Series(dict(fee_rows), dtype=float).sort_index()
        fees_cum_s.index.name = "date"
        nav_gross = nav_s + fees_cum_s
        nav_gross.index.name = "date"

        trades = pd.DataFrame(self._trades)
        if len(trades):
            trades = trades.sort_values(["date", "side", "symbol"], kind="mergesort").reset_index(drop=True)
        else:
            trades = pd.DataFrame(
                columns=[
                    "date",
                    "symbol",
                    "side",
                    "shares",
                    "price",
                    "amount",
                    "commission",
                    "transfer_fee",
                    "stamp_duty",
                    "slippage",
                    "total",
                    "cash_after",
                ]
            )

        positions_df = pd.DataFrame(
            pos_rows,
            columns=["date", "symbol", "shares", "close", "market_value", "bought_date"],
        )
        if len(positions_df):
            positions_df = positions_df.sort_values(["date", "symbol"], kind="mergesort").reset_index(drop=True)

        buy_amount = float(trades.loc[trades["side"] == "buy", "amount"].sum()) if len(trades) else 0.0
        sell_amount = float(trades.loc[trades["side"] == "sell", "amount"].sum()) if len(trades) else 0.0
        two_sided = buy_amount + sell_amount
        n_days = int(len(nav_s))
        years = n_days / 252.0 if n_days else 0.0
        avg_nav = float(nav_s.mean()) if n_days else float("nan")
        avg_ok = bool(np.isfinite(avg_nav) and avg_nav > 0.0)
        turnover = {
            "buy_amount": buy_amount,
            "sell_amount": sell_amount,
            "two_sided_amount": two_sided,
            "two_sided_ratio": two_sided / self.initial_capital if self.initial_capital else float("nan"),
            "annualized_two_sided": (two_sided / self.initial_capital) / years if years > 0 else float("nan"),
            "n_rebalances": int(n_rebalances),
            "one_way_annualized": ((two_sided / self.initial_capital) / 2.0) / years if years > 0 else float("nan"),
            "avg_nav": avg_nav,
            "two_sided_ratio_avg_nav": (two_sided / avg_nav) if avg_ok else float("nan"),
            "annualized_two_sided_avg_nav": ((two_sided / avg_nav) / years) if (avg_ok and years > 0) else float("nan"),
            "one_way_annualized_avg_nav": (((two_sided / avg_nav) / 2.0) / years) if (avg_ok and years > 0) else float("nan"),
            "turnover_denominator_disclosure": (
                "two_sided_ratio / annualized_two_sided / one_way_annualized 以**初始资金**为分母；"
                "*_avg_nav 三个键以**区间平均净值**为分母（净值增长时更贴近真实换手率，报告以 *_avg_nav 为准）"
            ),
        }

        idle_ratio = (cash_s / nav_s.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan).dropna()
        fees = dict(self._fee_totals)
        summary = {
            "n_days": n_days,
            "n_trades": int(len(trades)),
            "n_rebalances": int(n_rebalances),
            "initial_capital": float(self.initial_capital),
            "final_nav": float(nav_s.iloc[-1]) if n_days else float("nan"),
            "final_nav_gross": float(nav_gross.iloc[-1]) if n_days else float("nan"),
            "cash_end": float(self.cash),
            "idle_cash_ratio_mean": float(idle_ratio.mean()) if len(idle_ratio) else float("nan"),
            "idle_cash_ratio_max": float(idle_ratio.max()) if len(idle_ratio) else float("nan"),
            "total_fees": float(fees["total"]),
            "cash_interest_rate": CASH_INTEREST_RATE,
            "cash_interest_disclosure": "闲置现金留现金、不计息（本回测不含现金利息收益）",
            "nav_mark": "close",
            "st_filter_applied": bool(self._st_keys),
            "st_disclosure": (
                "✅ 已按调用方传入的 st_status 施加 ST 过滤（信号日剔除，`st_filtered` 计数）"
                "与 ST 5% 涨跌停（成交日判定）"
                if self._st_keys
                else "🔴 ST / *ST 状态源缺失（config_v8.ST_STATUS_AVAILABLE is False）"
                "⇒ 本回测**未施加** ST 5% 涨跌停，也未剔除 ST 标的"
            ),
            "rebalance_rule": (
                f"每 {self.h_days} 个交易日调仓一次（锚点=面板首个交易日，"
                f"offset={self.rebalance_offset}）；T 日收盘出信号、T+1 开盘成交"
            ),
            "mode": self.mode,
        }
        return BacktestResult(
            nav=nav_s,
            nav_gross=nav_gross,
            cash=cash_s,
            positions=positions_df,
            trades=trades,
            rebalance_targets=targets,
            rebalance_portfolios=portfolios,
            failures=dict(self._failures),
            fees=fees,
            turnover=turnover,
            summary=summary,
        )
