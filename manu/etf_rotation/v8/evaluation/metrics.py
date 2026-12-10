"""v8 纯统计评估：RankIC / ICIR / IC 胜率 / 十分组单调性（**不计交易成本**）。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

口径（全部**逐日**、只用当日截面 ⇒ 不跨天、不看未来）
--------------------------------------------------
* **RankIC**：当日「预测分 vs 标签」的 **Spearman 秩相关**（先各自取平均秩再算 Pearson）；
  当日有效样本 < 2、或任一侧当日**常量** ⇒ 该日 IC = NaN（不可算就算不出，不填 0）。
* **ic_mean / ic_std**：逐日 IC 的均值 / **样本标准差（ddof=1）**；
* **ICIR** = ic_mean / ic_std（ic_std = 0 ⇒ NaN，未定义不编造）；
  **年化口径** = ICIR × sqrt(252)（252 = A 股年交易日数，只做口径换算，不改符号）；
* **IC 胜率** = IC > 0 的交易日占比（分母 = IC 有效交易日数）；
* **十分组**：当日按预测分升序切成 10 组（第 1 组 = 预测分最低，第 10 组 = 最高），
  每组取**标签（未来收益）均值** ⇒ 输出每组跨日均值序列；
  **单调性** = 组序号(1..10) 与组均值的 Spearman；**顶底差** = 第 10 组均值 − 第 1 组均值。

🔴 边界口径
----------
* 当日有效样本 < 10 ⇒ 该日**不参与**十分组（凑不满 10 组就不硬凑）；
* 预测或标签为 NaN 的行 ⇒ 当日**剔除**（不做任何填充）；
* 全部交易日都不可算 ⇒ 各统计量返回 NaN、`n_days` = 0（**不返回 0 冒充「无信号」**）。

本模块**只做统计**，不计算手续费 / 冲击成本 / 换手（成本口径属于回测层，不在这里混）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

__all__ = ["daily_rank_ic", "ic_statistics", "decile_analysis"]

#: 年交易日数（ICIR 年化换算用）
TRADING_DAYS_PER_YEAR: int = 252


def _frame(pred, label, dates) -> pd.DataFrame:
    """把 (pred, label, dates) 规整成一张 `date / pred / label` 的长表。"""
    p = np.asarray(pred, dtype=float).ravel()
    y = np.asarray(label, dtype=float).ravel()
    d = pd.to_datetime(np.asarray(dates)).ravel()
    if p.shape != y.shape:
        raise ValueError(f"pred 长度 {p.shape[0]} 与 label 长度 {y.shape[0]} 不一致")
    if d.shape[0] != p.shape[0]:
        raise ValueError(f"dates 长度 {d.shape[0]} 与 pred 长度 {p.shape[0]} 不一致")
    return pd.DataFrame({"date": d, "pred": p, "label": y})


def _spearman(x: np.ndarray, y: np.ndarray) -> float:
    """Spearman 秩相关（平均秩 + Pearson）；任一侧常量 ⇒ NaN。"""
    rx = pd.Series(x).rank(method="average").to_numpy(dtype=float)
    ry = pd.Series(y).rank(method="average").to_numpy(dtype=float)
    if np.std(rx) == 0.0 or np.std(ry) == 0.0:
        return float("nan")
    return float(np.corrcoef(rx, ry)[0, 1])


def daily_rank_ic(pred, label, dates) -> pd.Series:
    """逐日 RankIC（Spearman）。

    参数
    ----
    pred : 预测分（数组 / Series，长度 n）
    label : 标签（数组 / Series，长度 n）
    dates : 日期数组（长度 n）

    返回
    ----
    以日期为索引的 Series（名 `rank_ic`）：不可算的交易日为 NaN。
    """
    frame = _frame(pred, label, dates)
    out: dict = {}
    for day, g in frame.groupby("date", sort=True):
        g = g.dropna()
        if len(g) < 2:
            out[day] = float("nan")
            continue
        out[day] = _spearman(g["pred"].to_numpy(dtype=float), g["label"].to_numpy(dtype=float))
    series = pd.Series(out, dtype=float).sort_index()
    series.name = "rank_ic"
    series.index.name = "date"
    return series


def ic_statistics(pred, label, dates) -> dict:
    """逐日 RankIC 的汇总统计（纯统计，不计成本）。

    返回
    ----
    dict，键：`ic_mean` / `ic_std` / `icir` / `icir_annualized` / `win_rate` / `n_days`
    （`ic_std` 为样本标准差 ddof=1；`icir_annualized` = ICIR × sqrt(252)）。
    """
    ic = daily_rank_ic(pred, label, dates)
    valid = ic.dropna()
    n_days = int(len(valid))
    if n_days == 0:
        return {
            "ic_mean": float("nan"),
            "ic_std": float("nan"),
            "icir": float("nan"),
            "icir_annualized": float("nan"),
            "win_rate": float("nan"),
            "n_days": 0,
        }
    ic_mean = float(valid.mean())
    ic_std = float(valid.std(ddof=1)) if n_days >= 2 else float("nan")
    if np.isfinite(ic_std) and ic_std > 0:
        icir = ic_mean / ic_std
        icir_annualized = icir * np.sqrt(TRADING_DAYS_PER_YEAR)
    else:
        icir = float("nan")
        icir_annualized = float("nan")
    return {
        "ic_mean": ic_mean,
        "ic_std": ic_std,
        "icir": float(icir),
        "icir_annualized": float(icir_annualized),
        "win_rate": float((valid > 0).mean()),
        "n_days": n_days,
    }


def decile_analysis(pred, label, dates, n_groups: int = 10) -> dict:
    """十分组分析（逐日按预测分切组 ⇒ 每组未来收益均值）。

    参数
    ----
    pred, label, dates : 同 `daily_rank_ic`
    n_groups : int，组数（默认 10；**第 1 组 = 预测分最低**）

    返回
    ----
    dict，键：
      * `group_mean_return` : Series（索引 1..n_groups）各组跨日均值；
      * `daily_group_return` : DataFrame（索引 = 日期，列 = 组号）逐日各组均值；
      * `monotonicity` : float，组序号 vs 组均值的 Spearman（单调性）；
      * `top_bottom` : float，第 n_groups 组均值 − 第 1 组均值（顶底差）；
      * `n_days` : int，参与分组的交易日数。
    """
    n_groups = int(n_groups)
    if n_groups < 2:
        raise ValueError(f"n_groups 必须 >= 2，实际 {n_groups}")
    frame = _frame(pred, label, dates)
    rows: dict = {}
    for day, g in frame.groupby("date", sort=True):
        g = g.dropna()
        n = len(g)
        if n < n_groups:  # 凑不满组 ⇒ 该日不参与（不硬凑、不跨日借样本）
            continue
        g = g.sort_values("pred", kind="mergesort")
        labels = g["label"].to_numpy(dtype=float)
        bucket = np.minimum((np.arange(n) * n_groups) // n, n_groups - 1)
        rows[day] = np.array([labels[bucket == k].mean() for k in range(n_groups)], dtype=float)

    if not rows:
        empty = pd.DataFrame(columns=list(range(1, n_groups + 1)), dtype=float)
        empty.index.name = "date"
        return {
            "group_mean_return": pd.Series(dtype=float),
            "daily_group_return": empty,
            "monotonicity": float("nan"),
            "top_bottom": float("nan"),
            "n_days": 0,
        }

    daily = pd.DataFrame.from_dict(rows, orient="index")
    daily.columns = list(range(1, n_groups + 1))
    daily.index = pd.DatetimeIndex(daily.index)
    daily.index.name = "date"
    group_mean = daily.mean(axis=0)
    group_mean.index.name = "group"
    monotonicity = _spearman(group_mean.index.to_numpy(dtype=float), group_mean.to_numpy(dtype=float))
    return {
        "group_mean_return": group_mean,
        "daily_group_return": daily,
        "monotonicity": float(monotonicity),
        "top_bottom": float(group_mean.iloc[-1] - group_mean.iloc[0]),
        "n_days": int(len(daily)),
    }
