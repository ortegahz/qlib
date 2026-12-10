"""v8 Phase 3 绩效指标：**费前 / 费后**两套口径 + 年化双边换手 + **Fee Drag**。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

口径
----
* **费前（fee_pre）** = 假设**不发生**任何交易费用（佣金 / 过户费 / 印花税 / 滑点）的 NAV 序列；
* **费后（fee_post）** = 实际扣费后的 NAV 序列（引擎口径：费用从现金里扣 ⇒
  `NAV_费前 = NAV_费后 + 累计费用`，恒等式精确成立）；
* 两套口径都报：**总收益 / 年化收益 / 年化波动 / 夏普 / 最大回撤 / 卡玛**；
* **年化双边换手率** = 双边成交额 / 初始资金 / 年数（另给**单边**口径）；
* **Fee Drag** = 总费用 ÷ **费前总盈利**（费前盈利 ≤ 0 ⇒ NaN，不编造），
  并给出费前 / 费后的**收益差**（百分点口径）。

🔴 披露口径
----------
* 无风险利率 = **0**（不假设任何无风险收益）；
* 年化按 **252 个 A 股交易日**；
* 交易日 < 2 ⇒ 年化类指标返回 **NaN**（不可年化就不年化）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

__all__ = [
    "TRADING_DAYS_PER_YEAR",
    "annual_return",
    "calmar_ratio",
    "daily_returns",
    "drawdown_series",
    "fee_drag",
    "max_drawdown",
    "performance_report",
    "sharpe_ratio",
    "total_return",
    "volatility",
]

#: 年交易日数（A 股）
TRADING_DAYS_PER_YEAR: int = 252


def _nav_series(nav) -> pd.Series:
    s = nav.astype(float) if isinstance(nav, pd.Series) else pd.Series(list(nav), dtype=float)
    s = s.dropna().sort_index()
    s.name = "nav"
    return s


def daily_returns(nav) -> pd.Series:
    """逐日收益率（末日为 NaN）。"""
    s = _nav_series(nav)
    if len(s) < 2:
        return pd.Series(dtype=float, name="ret")
    return s.pct_change().iloc[1:]


def drawdown_series(nav) -> pd.Series:
    """逐日回撤（≤ 0）。"""
    s = _nav_series(nav)
    if s.empty:
        return pd.Series(dtype=float, name="drawdown")
    peak = s.cummax()
    return (s / peak - 1.0).rename("drawdown")


def total_return(nav) -> float:
    s = _nav_series(nav)
    if len(s) < 2 or float(s.iloc[0]) == 0:
        return float("nan")
    return float(s.iloc[-1] / s.iloc[0] - 1.0)


def annual_return(nav, periods_per_year: int = TRADING_DAYS_PER_YEAR) -> float:
    """几何年化收益（交易日 < 2 ⇒ NaN）。"""
    s = _nav_series(nav)
    n = len(s)
    if n < 2 or float(s.iloc[0]) <= 0:
        return float("nan")
    years = n / float(periods_per_year)
    if years <= 0:
        return float("nan")
    return float((float(s.iloc[-1]) / float(s.iloc[0])) ** (1.0 / years) - 1.0)


def volatility(nav, periods_per_year: int = TRADING_DAYS_PER_YEAR) -> float:
    """年化波动率（日收益样本标准差 ddof=1 × sqrt(252)）。"""
    ret = daily_returns(nav)
    if len(ret) < 2:
        return float("nan")
    return float(ret.std(ddof=1) * np.sqrt(periods_per_year))


def sharpe_ratio(
    nav,
    periods_per_year: int = TRADING_DAYS_PER_YEAR,
    risk_free_rate: float = 0.0,
) -> float:
    """夏普（无风险利率默认 0 ⇒ 日超额收益 = 日收益 − rf/252）。"""
    ret = daily_returns(nav)
    if len(ret) < 2:
        return float("nan")
    excess = ret - float(risk_free_rate) / float(periods_per_year)
    sd = float(excess.std(ddof=1))
    if not np.isfinite(sd) or sd == 0.0:
        return float("nan")
    return float(excess.mean() / sd * np.sqrt(periods_per_year))


def max_drawdown(nav) -> float:
    """最大回撤（负数）。"""
    dd = drawdown_series(nav)
    if dd.empty:
        return float("nan")
    return float(dd.min())


def calmar_ratio(annual_ret: float, max_dd: float) -> float:
    """卡玛 = 年化收益 / |最大回撤|（回撤为 0 ⇒ NaN）。"""
    if not np.isfinite(annual_ret) or not np.isfinite(max_dd) or max_dd == 0.0:
        return float("nan")
    return float(annual_ret / abs(max_dd))


def fee_drag(nav, nav_gross, fees_total: float, initial_capital: float | None = None) -> dict:
    """Fee Drag：总费用对**费前总盈利**的侵蚀比例。

    返回
    ----
    dict：`fees_total` / `gross_profit` / `net_profit` / `fee_drag_ratio` /
    `fee_drag_return_gap`（费前总收益 − 费后总收益）。
    """
    post = _nav_series(nav)
    gross = _nav_series(nav_gross) if nav_gross is not None else post
    if initial_capital is None:
        initial_capital = float(gross.iloc[0]) if len(gross) else float("nan")
    gross_profit = float(gross.iloc[-1] - initial_capital) if len(gross) else float("nan")
    net_profit = float(post.iloc[-1] - initial_capital) if len(post) else float("nan")
    ratio = float(fees_total) / gross_profit if np.isfinite(gross_profit) and gross_profit > 0 else float("nan")
    gap = float("nan")
    if len(gross) and len(post) and np.isfinite(initial_capital) and initial_capital != 0:
        gap = float(gross.iloc[-1] / initial_capital - post.iloc[-1] / initial_capital)
    return {
        "fees_total": float(fees_total),
        "gross_profit": gross_profit,
        "net_profit": net_profit,
        "fee_drag_ratio": ratio,
        "fee_drag_return_gap": gap,
    }


def performance_report(
    nav,
    *,
    nav_gross=None,
    trades=None,
    initial_capital: float | None = None,
    fees: dict | None = None,
    turnover: dict | None = None,
    periods_per_year: int = TRADING_DAYS_PER_YEAR,
    risk_free_rate: float = 0.0,
) -> dict:
    """回测绩效报告（费前 / 费后两套口径 + 换手 + Fee Drag + 披露）。

    参数
    ----
    nav : Series
        **费后** NAV 序列（收盘价盯市）。
    nav_gross : Series | None
        **费前** NAV 序列；缺省 ⇒ 与 `nav` 相同（则 Fee Drag = 0）。
    trades : DataFrame | None
        逐笔成交（用于统计成交笔数；缺省不影响指标）。
    initial_capital : float | None
        初始资金；缺省 = `nav` 首值。
    fees : dict | None
        费用分项（`config_v8` 口径：commission / transfer_fee / stamp_duty / slippage / total）。
    turnover : dict | None
        换手统计（引擎产出的 `turnover` dict）。
    periods_per_year : int
        年交易日数（默认 252）。
    risk_free_rate : float
        无风险利率（默认 0）。
    """
    post = _nav_series(nav)
    gross = _nav_series(nav_gross) if nav_gross is not None else post
    if initial_capital is None:
        initial_capital = float(post.iloc[0]) if len(post) else float("nan")
    fees = dict(fees or {})
    fees_total = float(fees.get("total", 0.0))

    def _block(series: pd.Series) -> dict:
        ann = annual_return(series, periods_per_year)
        mdd = max_drawdown(series)
        return {
            "total_return": total_return(series),
            "annual_return": ann,
            "volatility": volatility(series, periods_per_year),
            "sharpe": sharpe_ratio(series, periods_per_year, risk_free_rate),
            "max_drawdown": mdd,
            "calmar": calmar_ratio(ann, mdd),
            "final_nav": float(series.iloc[-1]) if len(series) else float("nan"),
        }

    turn = dict(turnover or {})
    if turn:
        turn = {
            **turn,
            "annualized_two_sided": float(turn.get("annualized_two_sided", float("nan"))),
            "one_way_annualized": float(turn.get("one_way_annualized", float("nan"))),
            "annualized_two_sided_avg_nav": float(turn.get("annualized_two_sided_avg_nav", float("nan"))),
            "one_way_annualized_avg_nav": float(turn.get("one_way_annualized_avg_nav", float("nan"))),
        }
    else:
        turn = {
            "buy_amount": float("nan"),
            "sell_amount": float("nan"),
            "two_sided_amount": float("nan"),
            "two_sided_ratio": float("nan"),
            "annualized_two_sided": float("nan"),
            "one_way_annualized": float("nan"),
            "avg_nav": float("nan"),
            "two_sided_ratio_avg_nav": float("nan"),
            "annualized_two_sided_avg_nav": float("nan"),
            "one_way_annualized_avg_nav": float("nan"),
            "n_rebalances": 0,
        }

    n_trades = int(len(trades)) if trades is not None else 0
    return {
        "n_days": int(len(post)),
        "initial_capital": float(initial_capital),
        "fee_pre": _block(gross),
        "fee_post": _block(post),
        "turnover": turn,
        "fees": {
            "commission": float(fees.get("commission", 0.0)),
            "transfer_fee": float(fees.get("transfer_fee", 0.0)),
            "stamp_duty": float(fees.get("stamp_duty", 0.0)),
            "slippage": float(fees.get("slippage", 0.0)),
            "total": fees_total,
        },
        "fee_drag": fee_drag(post, gross, fees_total, initial_capital),
        "n_trades": n_trades,
        "disclosures": {
            "risk_free_rate": float(risk_free_rate),
            "periods_per_year": int(periods_per_year),
            "annualization": "几何年化（按 252 个 A 股交易日）",
            "fee_pre_definition": "假设不发生任何交易费用的 NAV（= 费后 NAV + 累计费用）",
            "fee_post_definition": "实际扣费后的 NAV（佣金 / 过户费 / 印花税 / 滑点）",
            "cash_interest": "闲置现金留现金、不计息",
        },
    }
