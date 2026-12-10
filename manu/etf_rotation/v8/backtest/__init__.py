"""v8 回测层（Phase 3）：事件驱动撮合 + 组合构建 + 绩效口径。

🔴 隔离纪律：本包**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

三层结构
--------
* `portfolio.py`：组合构建 —— `topk` / `hold_buffer` / `optimized` 三种模式
  （行业上限 + 换手惩罚；无行业映射 ⇒ strict fail-closed / degraded 三处披露）。
* `engine.py`：撮合引擎 —— T 日收盘出信号、**T+1 开盘成交**；T+1 锁仓、100 股取整、
  一字涨跌停拦截、停牌不可成交、费税逐笔落账、现金留现金不计息。
* `metrics.py`：绩效 —— **费前 / 费后**两套口径（年化 / 夏普 / 回撤 / 卡玛）+
  年化双边换手 + **Fee Drag**。
"""

from __future__ import annotations

from .engine import (
    BacktestEngine,
    BacktestResult,
    Lot,
    Position,
    T1LockViolationError,
    assert_sellable,
    fee_breakdown,
    sellable_shares,
)
from .metrics import (
    annual_return,
    calmar_ratio,
    daily_returns,
    drawdown_series,
    fee_drag,
    max_drawdown,
    performance_report,
    sharpe_ratio,
    total_return,
    volatility,
)
from .portfolio import (
    IndustryMapMissingError,
    TargetPortfolio,
    build_target_weights,
    plan_target_shares,
)

__all__ = [
    "BacktestEngine",
    "BacktestResult",
    "IndustryMapMissingError",
    "Lot",
    "Position",
    "T1LockViolationError",
    "TargetPortfolio",
    "annual_return",
    "assert_sellable",
    "build_target_weights",
    "calmar_ratio",
    "daily_returns",
    "drawdown_series",
    "fee_breakdown",
    "fee_drag",
    "max_drawdown",
    "performance_report",
    "plan_target_shares",
    "sellable_shares",
    "sharpe_ratio",
    "total_return",
    "volatility",
]
