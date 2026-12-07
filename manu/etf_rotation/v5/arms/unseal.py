#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 5 · 终局锁定 ＋ 2024–2026 单次开盲（One-Shot Unsealing）。

🔴 **设计原则：零逻辑分叉**
   本模块**不重写**任何选股/门控/撮合逻辑。它只在**运行期**把 `config_v5` 的三个
   「窗口型」常量（`FORBIDDEN_FROM` / `WALK_FORWARD_FOLDS` / `WALK_FORWARD_OOS_WINDOW`）
   临时换成开盲口径，然后**原样调用** `arms.walkforward.run_walkforward`。
   ⇒ 盲段跑出来的结果与 2019–2023 段**逐行同源**，可证明「开盲后零事后调参」。

🔴 **为什么不改 walkforward.py**：`run_walkforward` 的盲段硬闸（拒绝 >= FORBIDDEN_FROM 的
   特征表）与 `tests/test_v5_stage2_guard.py` 的 fail-closed 断言是**阶段 2 的护栏**，
   必须保留；开盲是**显式授权的一次性动作**，因此走独立入口 + 显式 ack。

🔴 **不改 config_v5.py 的窗口常量**：隔离探针 C1 断言 `EVAL_START/EVAL_END/FORBIDDEN_FROM`
   仍是 2019–2023 口径 ⇒ 开盲口径只存在于**本模块的运行期上下文**里。
"""
from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
from arms.walkforward import GatePolicy, run_walkforward  # noqa: E402
from execution.fill import EngineConfig, run_backtest  # noqa: E402

#: 交易日/年（与 execution.fill.TRADING_DAYS_PER_YEAR 同口径）
TRADING_DAYS_PER_YEAR = 252


# --------------------------------------------------------------------------
#: 运行期窗口覆盖（🔴 唯一允许「临时改口径」的地方，且必须成对恢复）
# --------------------------------------------------------------------------
@contextlib.contextmanager
def unsealed(forbid_from: str, folds: Sequence[tuple], oos_window: Sequence[str]):
    """临时把 config_v5 的窗口型常量换成开盲口径（退出时**必定**恢复原值）。

    🔴 只覆盖三个**纯窗口**常量；特征/模型/门控/撮合口径**一个都不碰**。
    """
    orig = (C.FORBIDDEN_FROM, C.WALK_FORWARD_FOLDS, C.WALK_FORWARD_OOS_WINDOW)
    C.FORBIDDEN_FROM = str(forbid_from)
    C.WALK_FORWARD_FOLDS = tuple(folds)
    C.WALK_FORWARD_OOS_WINDOW = tuple(oos_window)
    try:
        yield
    finally:
        C.FORBIDDEN_FROM, C.WALK_FORWARD_FOLDS, C.WALK_FORWARD_OOS_WINDOW = orig
        assert C.FORBIDDEN_FROM == orig[0], "🔴 开盲口径未恢复 ⇒ 后续运行会被污染"


def make_engine(policy: GatePolicy, *, v2_caliber: bool = False,
                forbid_from: Optional[str] = None,
                cash_yield_annual: float = 0.0,
                start_from: Optional[str] = None) -> tuple[Callable, EngineConfig]:
    """按门控策略 ＋ 摩擦口径造撮合引擎（口径常量**只**从 config_v5 取）。

    v2_caliber=True ⇒ V2 同口径对照（连续权重 / 1.5bp / 无整手 / 无佣金），
    **只作参考曲线**，不参与验收判定。
    cash_yield_annual ⇒ 闲置现金年化收益率（默认 0 ＝ 验收口径）。
    """
    kw = dict(
        apply_gates=True,
        apply_ma60=policy.ma60,
        apply_qdii=policy.qdii,
        qdii_premium_halt_threshold=policy.qdii_threshold,
        forbid_from=str(forbid_from if forbid_from is not None else C.FORBIDDEN_FROM),
        cash_yield_annual=float(cash_yield_annual),
        start_from=(str(start_from) if start_from else None),
    )
    if v2_caliber:
        cfg = EngineConfig(
            lot_size=max(1, int(C.V2_COMPARABLE_LOT_SIZE)),
            commission_min=0.0 if not C.V2_COMPARABLE_COMMISSION else C.COMMISSION_MIN,
            commission_rate=0.0 if not C.V2_COMPARABLE_COMMISSION else C.COMMISSION_RATE,
            slippage_bp=float(C.V2_COMPARABLE_SLIPPAGE_BP),
            min_trade_amount=0.0,
            **kw,
        )
    else:
        cfg = EngineConfig(**kw)
    return (lambda t, f: run_backtest(t, f, cfg)), cfg


def final_policy(name: str, cash_parking: str,
                 low_snr_keep_cash: bool | None = None,
                 parking: bool | None = None) -> GatePolicy:
    """终局锁定的门控策略（**只从 config_v5 的 FINAL_* 常量取**，不许写死）。

    low_snr_keep_cash=None ⇒ 用 `C.FINAL_GATE_LOW_SNR_KEEP_CASH`（终局锁定值）。
    parking=None ⇒ 用 `C.FINAL_GATE_PARKING`。
    🔴 **注意**：只关 `low_snr_keep_cash` 不够 —— `select_targets` 的第 ⑤ 步
       （`policy.parking`：权益缺口的避险停泊）会把第 ④ 步省下的仓位**原样补回**避险资产，
       导致两条臂结果完全相同（实测 2026-12-04）。故「完全留现金」必须**两个都关**。
    """
    return GatePolicy(
        name=name,
        ma60=C.FINAL_GATE_MA60,
        low_snr=C.FINAL_GATE_LOW_SNR,
        qdii=C.FINAL_GATE_QDII,
        parking=(C.FINAL_GATE_PARKING if parking is None else bool(parking)),
        cash_parking=cash_parking,
        low_snr_keep_cash=(C.FINAL_GATE_LOW_SNR_KEEP_CASH
                           if low_snr_keep_cash is None else bool(low_snr_keep_cash)),
    )


# --------------------------------------------------------------------------
#: 窗口切片指标（盲窗 / 全周期 / 分年）
# --------------------------------------------------------------------------
def window_metrics(nav: pd.DataFrame, trades: pd.DataFrame | None,
                   start: str, end: str) -> dict:
    """把一条连续净值序列**切片**到 [start, end] 后重算指标。

    🔴 口径与 `arms.walkforward._metrics_from_nav` 逐字一致（CAGR 用 252/n_days、
       Sharpe 用 ddof=1 × sqrt(252)、MDD 用 cummax），只是**多加了分年收益**。
    🔴 换手用**真实成交额 / 平均净值**（与 walkforward 的 `_turnover_from_trades` 同口径），
       成交按 **exec_date** 落窗（不是 signal_date）。
    """
    out: dict = {
        "window": [str(start), str(end)],
        "n_days": 0, "cagr": float("nan"), "sharpe": float("nan"), "mdd": float("nan"),
        "total_return": float("nan"), "ann_vol": float("nan"),
        "turnover_two_side_annual": float("nan"), "turnover_one_side_annual": float("nan"),
        "n_trades": 0, "n_skipped_small": 0, "total_commission": float("nan"),
        "final_nav": float("nan"), "yearly": {},
    }
    if nav is None or len(nav) == 0:
        return out
    n = nav.copy()
    n["date"] = n["date"].astype(str)
    n = n[(n["date"] >= str(start)) & (n["date"] <= str(end))].sort_values("date")
    if len(n) < 2:
        return out
    s = pd.to_numeric(n["nav"], errors="coerce").astype("float64").reset_index(drop=True)
    out["n_days"] = int(len(s))
    out["final_nav"] = float(s.iloc[-1])
    out["total_return"] = float(s.iloc[-1] / s.iloc[0] - 1.0)
    out["cagr"] = float((s.iloc[-1] / s.iloc[0]) ** (TRADING_DAYS_PER_YEAR / len(s)) - 1.0)
    r = s.pct_change().dropna()
    if len(r) > 1 and float(r.std(ddof=1)) > 0:
        out["sharpe"] = float(r.mean() / r.std(ddof=1) * np.sqrt(TRADING_DAYS_PER_YEAR))
        out["ann_vol"] = float(r.std(ddof=1) * np.sqrt(TRADING_DAYS_PER_YEAR))
    out["mdd"] = float((s / s.cummax() - 1.0).min())

    # 分年收益（用上一年最后一个交易日的净值作基数；窗口首年用窗口首日）
    d = n["date"].astype(str).reset_index(drop=True)
    years = sorted({x[:4] for x in d})
    for y in years:
        idx = [i for i, x in enumerate(d) if x[:4] == y]
        base_i = idx[0] - 1 if idx[0] > 0 else idx[0]
        out["yearly"][y] = float(s.iloc[idx[-1]] / s.iloc[base_i] - 1.0)

    # 换手 / 成交（按 exec_date 落窗）
    if trades is not None and len(trades):
        t = trades.copy()
        t["exec_date"] = t["exec_date"].astype(str)
        t = t[(t["exec_date"] >= str(start)) & (t["exec_date"] <= str(end))]
        ex = t[t["skipped_reason"].fillna("") == ""]
        out["n_trades"] = int(len(ex))
        out["n_skipped_small"] = int(
            (t["skipped_reason"].fillna("") == "below_min_trade_amount").sum())
        if len(ex):
            out["total_commission"] = float(pd.to_numeric(ex["commission"], errors="coerce").sum())
            traded = float(pd.to_numeric(ex["amount"], errors="coerce").abs().sum())
            avg_nav = float(s.mean())
            if np.isfinite(avg_nav) and avg_nav > 0:
                two = traded / avg_nav
                yrs = max((pd.Timestamp(d.iloc[-1]) - pd.Timestamp(d.iloc[0])).days / 365.25, 1e-9)
                out["turnover_two_side_annual"] = float(two / yrs)
                out["turnover_one_side_annual"] = float(
                    two * C.TURNOVER_ONE_SIDE_FACTOR / yrs)
    return out


# --------------------------------------------------------------------------
#: 开盲编排
# --------------------------------------------------------------------------
def run_unseal(arm: str, feat: pd.DataFrame, *, folds: Sequence[tuple],
               oos_window: Sequence[str], out_dir: Path, policy: GatePolicy,
               top_k: Optional[int] = None, v2_caliber: bool = False,
               forbid_from: Optional[str] = None,
               cash_yield_annual: float = 0.0) -> dict:
    """跑一次开盲口径的滚动前推（**原样复用** `run_walkforward`）。"""
    # 🔴 **输入侧窗口硬裁**：特征表可能延伸到盲窗之后（实测到 2026-12-04）⇒
    #    先按 `forbid_from` 裁掉，再交给 `run_walkforward`（否则它的盲段护栏会 fail-closed）。
    #    🔴 裁的是**尾部**，2018-01-02 起的日历前缀逐字不变 ⇒ 调仓锚点、折切分、
    #    2019–2023 段结果**全部不变**（回归比对会验证这一点）。
    ff = str(forbid_from if forbid_from is not None else C.UNSEAL_FORBID_FROM)
    feat = feat.copy()
    feat["date"] = feat["date"].astype(str)
    feat = feat[feat["date"] < ff].reset_index(drop=True)
    engine, cfg = make_engine(policy, v2_caliber=v2_caliber, forbid_from=forbid_from,
                              cash_yield_annual=cash_yield_annual,
                              start_from=str(oos_window[0]))
    with unsealed(ff, folds, oos_window):
        res = run_walkforward(arm, feat, out_dir=Path(out_dir), engine=engine,
                              top_k=top_k, policy=policy)
    res["engine_config"] = {
        "initial_capital": cfg.initial_capital, "lot_size": cfg.lot_size,
        "commission_min": cfg.commission_min, "commission_rate": cfg.commission_rate,
        "slippage_bp": cfg.slippage_bp, "min_trade_amount": cfg.min_trade_amount,
        "execution_offset_days": cfg.execution_offset_days,
        "forbid_from": cfg.forbid_from, "caliber": "v2_comparable" if v2_caliber else "real_friction",
        "cash_yield_annual": cfg.cash_yield_annual,
        "start_from": cfg.start_from,
    }
    return res


def defensive_exposure(res: dict, feat: pd.DataFrame) -> dict:
    """🔴 诊断：模型**主动**持有避险资产（黄金/国债）的权重分布。

    用户 2026-12-04 拍板「闲置现金不强制买黄金/国债」⇒ 必须能**证明** V5 没有偷偷
    把闲钱塞进避险资产。本函数直接从落盘的 `targets.csv`（**目标权重**，非成交）统计：
      * 每次调仓的「避险资产权重合计」与「黄金/国债各自权重」
      * 出现避险仓位的调仓次数、平均/最大权重
    🔴 注意区分：这里的避险仓位来自 **LOW_SNR 降仓后的主动承接** 与 **模型把黄金/国债
       排进前 3 名**，**不是**闲置现金停泊（`cash_parking` 已锁 off）。
    """
    out: dict = {
        "n_rebalances": 0, "n_with_defensive": 0,
        "mean_defensive_weight": float("nan"), "max_defensive_weight": float("nan"),
        "mean_gold_weight": float("nan"), "max_gold_weight": float("nan"),
        "mean_bond_weight": float("nan"), "max_bond_weight": float("nan"),
        "gold_code": C.PARK_GOLD_CODE, "bond_code": C.PARK_BOND_CODE,
    }
    frames = []
    for f in res.get("folds") or []:
        p = Path(f.get("dir", "")) / "targets.csv"
        if p.is_file():
            t = pd.read_csv(p, dtype={"code": str, "signal_date": str})
            if len(t):
                frames.append(t)
    if not frames:
        return out
    tg = pd.concat(frames, ignore_index=True)
    tg["code"] = tg["code"].astype(str).str.zfill(6)
    key = feat[["date", "code", "is_defensive"]].copy()
    key["date"] = key["date"].astype(str)
    key["code"] = key["code"].astype(str).str.zfill(6)
    key = key.drop_duplicates(subset=["date", "code"])
    m = tg.merge(key, left_on=["signal_date", "code"], right_on=["date", "code"], how="left")
    m["is_defensive"] = m["is_defensive"].fillna(False).astype(bool)
    m["weight"] = pd.to_numeric(m["weight"], errors="coerce").fillna(0.0)
    g = m.groupby("signal_date")
    dw = g.apply(lambda x: float(x.loc[x["is_defensive"], "weight"].sum()), include_groups=False)
    gw = g.apply(lambda x: float(x.loc[x["code"] == C.PARK_GOLD_CODE, "weight"].sum()),
                 include_groups=False)
    bw = g.apply(lambda x: float(x.loc[x["code"] == C.PARK_BOND_CODE, "weight"].sum()),
                 include_groups=False)
    out.update({
        "n_rebalances": int(len(dw)),
        "n_with_defensive": int((dw > 1e-9).sum()),
        "mean_defensive_weight": float(dw.mean()),
        "max_defensive_weight": float(dw.max()),
        "mean_gold_weight": float(gw.mean()),
        "max_gold_weight": float(gw.max()),
        "mean_bond_weight": float(bw.mean()),
        "max_bond_weight": float(bw.max()),
    })
    return out


def slice_report(res: dict, windows: Iterable[Sequence[str]]) -> dict:
    """对同一条连续净值序列按多个窗口切片出指标（盲窗 / 全周期 / 分段）。"""
    nav = res.get("nav_oos")
    trades = res.get("trades_oos")
    out: dict = {}
    for w in windows:
        key = "%s~%s" % (w[0], w[1])
        out[key] = window_metrics(nav, trades, str(w[0]), str(w[1]))
    return out


__all__ = [
    "TRADING_DAYS_PER_YEAR", "unsealed", "make_engine", "final_policy",
    "window_metrics", "run_unseal", "slice_report", "defensive_exposure",
]
