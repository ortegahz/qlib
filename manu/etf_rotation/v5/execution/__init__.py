"""V5 阶段 2 · 撮合与门控包（execution = 撮合成交 + 规则层门控）。

🔴 **命名隔离**：本包名**不许**叫 `backtest`、模块名**不许**叫 `engine` ——
   那两个名字是 **V1 冻结件**的模块名，V5 复用会让隔离探针 B1 判红（同名即无法自证隔离）。

口径唯一真值：manu/etf_rotation/v5/config_v5.py
"""
from .fill import EngineConfig, EngineResult, run_backtest  # noqa: F401
from .gates import (  # noqa: F401
    MarketStateTracker,
    a_share_equity_mask,
    as_bool,
    ma60_allows,
    market_state,
    qdii_premium_halted,
)

__all__ = [
    "EngineConfig",
    "EngineResult",
    "run_backtest",
    "MarketStateTracker",
    "market_state",
    "ma60_allows",
    "qdii_premium_halted",
    "a_share_equity_mask",
    "as_bool",
]
