#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2 · 3 万元未免五真实撮合引擎（小资金同口径回测）。

🔴 **口径单一真值**：所有摩擦常量都从 config_v5 取，**本模块不写死口径数字**
    （佣金 5 元/0.000232、100 股整手、5bp 滑点、2500 元微调过滤、30,000 元本金）。
🔴 **防前视**：信号日 t 收盘出信号 ⇒ **t+1 开盘**成交；NAV 当日盘后才公布，
    故溢价熔断只许用**因果滞后**的 prem_used（国内 prem_{T-1}、QDII prem_{T-2}）。
🔴 **盲段隔离**：日历与信号一律裁到 `C.FORBIDDEN_FROM`（2024-01-01）之前，
    杜绝 V2 单盲段被 V5 触碰。

撮合口径（规范 §2.2 第 3 条）：
  成交日 = 信号日的下一个交易日，成交价 = 该日 open
  滑点   = 单边 5bp（买 ×1.0005 / 卖 ×0.9995）
  佣金   = 单边 max(5.0, amount × 0.000232)
  股数   = 100 股向下取整
  微调   = 单笔成交金额 < 2,500 元 ⇒ 跳过该笔
  现金   = 不计息、无杠杆、不许卖空；逐日盯市用 close
"""
from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402

try:  # 包内导入优先；直接按 sys.path 方式运行时回退
    from .gates import ma60_allows, qdii_premium_halted  # noqa: E402
except ImportError:  # pragma: no cover
    from gates import ma60_allows, qdii_premium_halted  # noqa: E402

#: 年交易日数（市场日历常识，非项目口径；与 Sharpe 年化、换手年化同用）
TRADING_DAYS_PER_YEAR = 252


@dataclass
class EngineConfig:
    """撮合引擎参数（默认值全部来自 config_v5 ⇒ 单一真值）。"""

    initial_capital: float = C.INITIAL_CAPITAL
    lot_size: int = C.LOT_SIZE
    commission_min: float = C.COMMISSION_MIN
    commission_rate: float = C.COMMISSION_RATE
    slippage_bp: float = C.SLIPPAGE_BP
    min_trade_amount: float = C.MIN_TRADE_AMOUNT
    execution_offset_days: int = C.EXECUTION_OFFSET_DAYS
    apply_gates: bool = True
    #: 🔴 阶段 2.5 归因：门控可**逐条关闭**（L0 无门控 ⇒ apply_ma60/apply_qdii 都 False）
    apply_ma60: bool = True
    apply_qdii: bool = True
    #: QDII 溢价熔断阈值（None = 用 config_v5.QDII_PREMIUM_HALT；
    #: 阶段 2 冻结件复现必须显式传 0.015，见 config_v5.QDII_PREMIUM_HALT_V1）
    qdii_premium_halt_threshold: float | None = None
    forbid_from: str = C.FORBIDDEN_FROM
    #: 🔴 引擎日历的**下界**（含）。None ＝ 不裁（阶段 2/2.5/4 现行口径，逐字不变）。
    #: **为什么需要它**：现金计息（`cash_yield_annual`）时，若日历从 2018 起算，
    #: 账户会在**窗口开始之前**就累积利息 ⇒ 与 `run_walkforward` 用 `INITIAL_CAPITAL`
    #: 补齐的「窗口起点全现金」占位行冲突 ⇒ 在窗口边界造出一个**假跳变**。
    #: 设为 OOS 窗口起点 ⇒ 账户在窗口首日以 `INITIAL_CAPITAL` 冷启动，利息只在窗口内累积。
    #: 🔴 0% 计息时该参数**不改变任何结果**（窗口前的日子本就无成交、净值恒为初始资金）。
    start_from: str | None = None
    #: 🔴 闲置现金年化收益率（**默认 0.0 ＝ 阶段 2/2.5/4 现行口径，逐字不变**）。
    #: 2026-12-04 用户拍板「闲置现金不强制买黄金/国债」后，实盘账户的零钱由券商
    #: 「零钱自动理财」打理（零佣金 / T+0）⇒ 需要一条**只给现金计息、不改任何交易口径**的
    #: 开关。**验收仍以 0.0 为准**（保守，不引入不可验证的外部收益假设）；
    #: 1.5% 档只作「实盘账户真实口径」参考。
    cash_yield_annual: float = 0.0

    @property
    def slippage(self) -> float:
        return self.slippage_bp / 10_000.0

    @property
    def turnover_annual_factor(self) -> float:
        """年化换手系数 = 252 / 调仓间隔交易日。"""
        return TRADING_DAYS_PER_YEAR / float(C.REBALANCE_EVERY_N_DAYS)

    @property
    def cash_yield_daily(self) -> float:
        """闲置现金的**日**复利利率（年化 0 ⇒ 0 ⇒ 现金账本逐字不变）。"""
        if not self.cash_yield_annual:
            return 0.0
        return (1.0 + float(self.cash_yield_annual)) ** (1.0 / TRADING_DAYS_PER_YEAR) - 1.0


@dataclass
class EngineResult:
    """回测结果。"""

    nav: pd.DataFrame
    trades: pd.DataFrame
    metrics: dict[str, Any]
    rebalances: pd.DataFrame | None = None


def _position_value(
    positions: dict[str, int],
    open_price: dict[str, float],
    last_close: dict[str, float],
) -> float:
    """持仓在**开盘价**口径下的市值（缺价时退回最近收盘价）。"""
    total = 0.0
    for code, sh in positions.items():
        px = open_price.get(code, last_close.get(code))
        if px is not None:
            total += sh * px
    return total


def _nan() -> float:
    return float("nan")


def _to_float(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(x):
        return None
    return x


def _prepare(feat: pd.DataFrame) -> dict[str, Any]:
    """把特征表整成撮合需要的索引（价格表 + 门控行）。"""
    f = feat.copy()
    f["date"] = f["date"].astype(str)
    f["code"] = f["code"].astype(str).str.zfill(6)

    open_map: dict[str, dict[str, float]] = {}
    close_map: dict[str, dict[str, float]] = {}
    gate_map: dict[tuple, dict[str, Any]] = {}
    gate_cols = [c for c in ("is_defensive", "is_qdii", "above_ma60", "prem_used") if c in f.columns]
    for code, grp in f.groupby("code", sort=False):
        g = grp.sort_values("date")
        omap: dict[str, float] = {}
        cmap: dict[str, float] = {}
        for rec in g.to_dict("records"):
            d = str(rec["date"])
            ov = _to_float(rec.get("open"))
            if ov is not None:
                omap[d] = ov
            cv = _to_float(rec.get("close"))
            if cv is not None:
                cmap[d] = cv
        open_map[code] = omap
        close_map[code] = cmap
        if gate_cols:
            for rec in g[["date"] + gate_cols].to_dict("records"):
                gate_map[(str(rec["date"]), code)] = rec
    return {
        "open_map": open_map,
        "close_map": close_map,
        "gate_map": gate_map,
        "calendar": sorted(set(f["date"])),
    }


def _metrics(
    nav: pd.DataFrame,
    trades: pd.DataFrame,
    rebalances: pd.DataFrame,
) -> dict[str, Any]:
    """指标计算（口径见契约 §5）。"""
    out: dict[str, Any] = {
        "cagr": _nan(),
        "sharpe": _nan(),
        "mdd": _nan(),
        "ret_2023": _nan(),
        "turnover_one_side_annual": _nan(),
        "turnover_two_side_annual": _nan(),
        "n_trades": 0,
        "n_skipped_small": 0,
        "n_rebalances": 0,
        "total_commission": 0.0,
        "final_nav": _nan(),
        "n_days": 0,
    }
    if nav is None or len(nav) == 0:
        return out

    navv = nav["nav"].astype(float)
    out["n_days"] = int(len(navv))
    out["final_nav"] = float(navv.iloc[-1])
    n0, n1 = float(navv.iloc[0]), float(navv.iloc[-1])
    if n0 > 0 and len(navv) > 1:
        out["cagr"] = float((n1 / n0) ** (TRADING_DAYS_PER_YEAR / len(navv)) - 1.0)
    rets = navv.pct_change().dropna()
    if len(rets) > 1 and float(rets.std(ddof=1)) > 0:
        out["sharpe"] = float(rets.mean() / rets.std(ddof=1) * math.sqrt(TRADING_DAYS_PER_YEAR))
    out["mdd"] = float((navv / navv.cummax() - 1.0).min())

    # 2023 单年：2023 最后一个交易日 / 2022 最后一个交易日
    nav_idx = nav.set_index(nav["date"].astype(str))["nav"].astype(float)
    y23 = nav_idx[nav_idx.index.str.startswith("2023")]
    y22 = nav_idx[nav_idx.index.str.startswith("2022")]
    if len(y23) and len(y22) and float(y22.iloc[-1]) > 0:
        out["ret_2023"] = float(y23.iloc[-1] / y22.iloc[-1] - 1.0)

    if rebalances is not None and len(rebalances):
        two = float(rebalances["turnover_two_side"].sum())
        out["n_rebalances"] = int(len(rebalances))
        # 🔴 `two` 已经是**区间总量**（逐次调仓 Σ|Δw| 累加）⇒ 年化 = 总量 / 区间年数。
        #    （早先版本再乘 252/20 属重复计 ⇒ 会把 5.3 报成 323，已修）
        d0 = pd.Timestamp(str(nav["date"].iloc[0]))
        d1 = pd.Timestamp(str(nav["date"].iloc[-1]))
        years = max((d1 - d0).days / 365.25, 1e-9)
        out["turnover_two_side_annual"] = float(two / years)
        out["turnover_one_side_annual"] = float(
            two * C.TURNOVER_ONE_SIDE_FACTOR / years
        )

    if trades is not None and len(trades):
        executed = trades[trades["skipped_reason"].fillna("") == ""]
        out["n_trades"] = int(len(executed))
        out["total_commission"] = float(executed["commission"].sum())
        out["n_skipped_small"] = int(
            (trades["skipped_reason"].fillna("") == "below_min_trade_amount").sum()
        )
    return out


def run_backtest(
    targets: pd.DataFrame,
    feat: pd.DataFrame,
    cfg: EngineConfig | None = None,
) -> EngineResult:
    """跑一遍真实摩擦撮合。

    参数
    ----
    targets : [signal_date, code, weight]（目标权重占净值比；**未出现的持仓视为目标 0 ⇒ 卖出**）
    feat    : 特征表（open / close / is_qdii / is_defensive / above_ma60 / prem_used）
    cfg     : 撮合参数（默认全部取自 config_v5）

    返回
    ----
    EngineResult(nav, trades, metrics, rebalances)
    """
    cfg = cfg or EngineConfig()
    prep = _prepare(feat)
    open_map: dict[str, dict[str, float]] = prep["open_map"]
    close_map: dict[str, dict[str, float]] = prep["close_map"]
    gate_map: dict[tuple, dict[str, Any]] = prep["gate_map"]

    calendar = [d for d in prep["calendar"] if d < str(cfg.forbid_from)]
    if cfg.start_from:
        calendar = [d for d in calendar if d >= str(cfg.start_from)]

    tg = targets.copy()
    tg["signal_date"] = tg["signal_date"].astype(str)
    tg["code"] = tg["code"].astype(str).str.zfill(6)
    tg = tg[tg["signal_date"] < str(cfg.forbid_from)]
    if len(tg):
        signal_targets = {
            str(d): {str(r["code"]): float(r["weight"]) for r in g.to_dict("records")}
            for d, g in tg.groupby("signal_date", sort=True)
        }
        signal_dates = sorted(signal_targets)
    else:
        signal_targets, signal_dates = {}, []

    date_index = {d: i for i, d in enumerate(calendar)}
    exec_map: dict[str, str] = {}
    for d in signal_dates:
        j = date_index.get(d, -1)
        if j < 0 or j + cfg.execution_offset_days >= len(calendar):
            continue
        exec_map[calendar[j + cfg.execution_offset_days]] = d

    cash = float(cfg.initial_capital)
    positions: dict[str, int] = {}
    last_close: dict[str, float] = {}
    nav_rows: list = []
    trade_rows: list = []
    rebal_rows: list = []
    nav_by_date: dict[str, float] = {}

    def _px(code: str, book: dict[str, dict[str, float]], d: str) -> float | None:
        return book.get(code, {}).get(d)

    for d in calendar:
        # ---------- 1) 撮合（当日 open）----------
        signal = exec_map.get(d)
        if signal is not None:
            base_nav = nav_by_date.get(signal, cash)
            open_price: dict[str, float] = {}
            for code in set(positions) | set(signal_targets.get(signal, {})):
                px = _px(code, open_map, d)
                if px is not None:
                    open_price[code] = px

            nav_pre = cash + _position_value(positions, open_price, last_close)
            w_pre = {
                c: (_position_value({c: positions[c]}, open_price, last_close) / nav_pre
                    if nav_pre > 0 else 0.0)
                for c in positions
            }

            for code in sorted(set(positions) | set(signal_targets.get(signal, {}))):
                target_w = float(signal_targets.get(signal, {}).get(code, 0.0))
                cur_sh = int(positions.get(code, 0))
                ref = open_price.get(code)
                cur_val = cur_sh * ref if ref is not None else 0.0
                target_val = base_nav * target_w
                delta = target_val - cur_val
                if abs(delta) < 1e-9:
                    continue
                side = "buy" if delta > 0 else "sell"
                row = {
                    "signal_date": signal,
                    "exec_date": d,
                    "code": code,
                    "side": side,
                    "shares": 0,
                    "price": _nan(),
                    "amount": 0.0,
                    "commission": 0.0,
                    "skipped_reason": "",
                }
                if ref is None:
                    row["skipped_reason"] = "no_exec_price"
                    trade_rows.append(row)
                    continue
                if side == "buy" and cfg.apply_gates:
                    grow = gate_map.get((signal, code))
                    if grow is not None:
                        if cfg.apply_ma60 and not ma60_allows(grow):
                            row["skipped_reason"] = "ma60_gate"
                            trade_rows.append(row)
                            continue
                        if cfg.apply_qdii and qdii_premium_halted(
                                grow, cfg.qdii_premium_halt_threshold):
                            row["skipped_reason"] = "qdii_premium_halt"
                            trade_rows.append(row)
                            continue
                price = ref * (1.0 + cfg.slippage) if side == "buy" else ref * (1.0 - cfg.slippage)
                shares = int(abs(delta) / price / cfg.lot_size) * cfg.lot_size
                if shares <= 0:
                    row["skipped_reason"] = "below_lot_size"
                    trade_rows.append(row)
                    continue
                amount = shares * price
                if amount < cfg.min_trade_amount:
                    row["price"] = price
                    row["amount"] = amount
                    row["skipped_reason"] = "below_min_trade_amount"
                    trade_rows.append(row)
                    continue
                commission = max(cfg.commission_min, amount * cfg.commission_rate)
                if side == "buy":
                    budget = cash - cfg.commission_min
                    shares = min(shares, int(max(budget, 0.0) / price / cfg.lot_size) * cfg.lot_size)
                    if shares <= 0:
                        row["skipped_reason"] = "insufficient_cash"
                        trade_rows.append(row)
                        continue
                    amount = shares * price
                    commission = max(cfg.commission_min, amount * cfg.commission_rate)
                    while shares > 0 and amount + commission > cash + 1e-9:
                        shares -= cfg.lot_size
                        if shares <= 0:
                            break
                        amount = shares * price
                        commission = max(cfg.commission_min, amount * cfg.commission_rate)
                    if shares <= 0:
                        row["skipped_reason"] = "insufficient_cash"
                        trade_rows.append(row)
                        continue
                    cash -= amount + commission
                    positions[code] = cur_sh + shares
                else:
                    cash += amount - commission
                    left = cur_sh - shares
                    if left > 0:
                        positions[code] = left
                    else:
                        positions.pop(code, None)
                row["shares"] = int(shares)
                row["price"] = float(price)
                row["amount"] = float(amount)
                row["commission"] = float(commission)
                trade_rows.append(row)

            # ---------- 1b) 换手（开盘口径的前后权重差）----------
            nav_post = cash + _position_value(positions, open_price, last_close)
            w_post = {
                c: (_position_value({c: positions[c]}, open_price, last_close) / nav_post
                    if nav_post > 0 else 0.0)
                for c in positions
            }
            keys = set(w_pre) | set(w_post)
            turn_two = float(sum(abs(w_post.get(k, 0.0) - w_pre.get(k, 0.0)) for k in keys))
            rebal_rows.append(
                {
                    "signal_date": signal,
                    "exec_date": d,
                    "turnover_two_side": turn_two,
                    "turnover_one_side": C.TURNOVER_ONE_SIDE_FACTOR * turn_two,
                    "n_positions": len(positions),
                    "cash": cash,
                    "nav_open": nav_post,
                }
            )

        # ---------- 2) 盯市（当日 close）----------
        pos_value = 0.0
        for code, sh in positions.items():
            px = _px(code, close_map, d)
            if px is None:
                px = last_close.get(code)
                if px is None:
                    continue
            else:
                last_close[code] = px
            pos_value += sh * px
        # ---------- 2b) 闲置现金计息（默认 0 ⇒ 逐字不变）----------
        #    🔴 只加在**现金账本**上，不改撮合/门控/整手/最低佣金任何一条口径。
        if cfg.cash_yield_daily:
            cash *= (1.0 + cfg.cash_yield_daily)
        nav = cash + pos_value
        nav_rows.append(
            {
                "date": d,
                "nav": float(nav),
                "cash": float(cash),
                "position_value": float(pos_value),
                "n_positions": int(len(positions)),
            }
        )
        nav_by_date[d] = float(nav)

    nav_df = pd.DataFrame(nav_rows, columns=["date", "nav", "cash", "position_value", "n_positions"])
    if signal_dates:
        first = signal_dates[0]
        nav_df = nav_df[nav_df["date"] >= first].reset_index(drop=True)
    trades_df = pd.DataFrame(
        trade_rows,
        columns=[
            "signal_date",
            "exec_date",
            "code",
            "side",
            "shares",
            "price",
            "amount",
            "commission",
            "skipped_reason",
        ],
    )
    rebal_df = pd.DataFrame(
        rebal_rows,
        columns=[
            "signal_date",
            "exec_date",
            "turnover_two_side",
            "turnover_one_side",
            "n_positions",
            "cash",
            "nav_open",
        ],
    )
    metrics = _metrics(nav_df, trades_df, rebal_df)
    return EngineResult(nav=nav_df, trades=trades_df, metrics=metrics, rebalances=rebal_df)


__all__ = ["EngineConfig", "EngineResult", "run_backtest", "TRADING_DAYS_PER_YEAR"]
