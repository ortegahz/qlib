"""v8 标签层：前视收益标签 + 逐日截面标准化（去极值 / z-score / Rank-Gauss）。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

🔴 **标签用未来数据是设计使然，标签不是特征**：
`build_labels` 产出的是 **T+1 开盘买入 / T+1+H 开盘卖出** 的真实收益，
它天然要用到 T 之后的价格 ⇒ 标签**永远不能进特征表**，
也**绝不能**参与任何 PIT 约束（特征层的 PIT 单测不覆盖标签，这是有意的）。
把标签当特征用 ⇒ 训练时偷看未来 ⇒ 实盘必崩。

标签口径（`y(T) = open(T+1+h) / open(T+1) − 1`）：
  * 价格空间 = **后复权 open**（`$open` 实测即后复权，见 `v8/config_v8.py` 第 7 节）
    ⇒ 比值口径天然处理除权参考价跳空，**禁用** `$change` / `$adjclose`；
  * `T+1` / `T+1+h` = **面板日期轴上的后移 h+1 个交易日**（不是该 symbol 自己的下一行）
    ⇒ 停牌 / 未上市 / 已退市当日缺行 ⇒ 标签为 NaN（**不可交易 ⇒ 无标签**），
    绝不拿「上一次能成交的价格」凑数；
  * `h` 可配 `H_DAYS_MIN~H_DAYS_MAX`（3~5），默认 `H_DAYS`（与 `config_v8` 一致）。

截面标准化口径（**逐日截面**，绝不全局）：
  * `winsorize_mad(s, n=3)`：按日算 median / MAD（×1.4826 还原成 σ），裁剪到
    `median ± n·σ`；MAD = 0（截面近乎常量）⇒ 不裁剪（没有可检出的极值）；
  * `zscore(s)`：按日 `(x − mean) / std(ddof=0)`；std = 0 ⇒ NaN（不可标准化）；
  * `rankgauss(s)`：按日取秩 ⇒ 均匀分位 `(rank − 0.5) / n` ⇒ 正态分位（numpy 自实现，
    精度 ~2e-7，见 `_norm_ppf`）。
  🔴 三者都**只依赖当日截面**：某日的标准化结果与其它日期的数据**完全无关**
  （单测 `tests/test_label.py::test_standardization_is_date_local` 钉死这一点）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..config_v8 import H_DAYS, H_DAYS_MAX, H_DAYS_MIN

__all__ = ["build_labels", "rankgauss", "winsorize_mad", "zscore"]

#: MAD → σ 的相合系数（正态分布下 1.4826 · MAD ≈ σ）
MAD_TO_SIGMA: float = 1.4826

#: 逐日截面分组所用的索引层名（面板约定：MultiIndex(date, symbol)）
DATE_LEVEL: str = "date"

#: 标的层名（`unstack` 成"行=日期、列=标的"时用）
SYMBOL_LEVEL: str = "symbol"


# --------------------------------------------------------------------- 内部工具
def _check_panel(panel: pd.DataFrame) -> pd.DataFrame:
    """校验面板：MultiIndex(date, symbol) + 必须含 open。"""
    if not isinstance(panel, pd.DataFrame):
        raise TypeError(f"panel 必须是 DataFrame，实际 {type(panel)!r}")
    if not isinstance(panel.index, pd.MultiIndex):
        raise TypeError("panel 的索引必须是 MultiIndex(date, symbol)")
    names = list(panel.index.names)
    for level in (DATE_LEVEL, SYMBOL_LEVEL):
        if level not in names:
            raise ValueError(f"panel 索引必须含 {level!r} 层，实际 {names}")
    if "open" not in panel.columns:
        raise KeyError(f"panel 缺少 'open' 列，实际 {list(panel.columns)}")
    return panel


def _check_h(h: int) -> int:
    """校验持有期 H（需求书：3~5）。"""
    h = int(h)
    if not H_DAYS_MIN <= h <= H_DAYS_MAX:
        raise ValueError(f"H={h} 越界：允许 {H_DAYS_MIN}~{H_DAYS_MAX}（config_v8: H_DAYS_MIN/H_DAYS_MAX）")
    return h


def _date_groups(s: pd.Series):
    """按日分组的 SeriesGroupBy（要求 MultiIndex(date, ...)）。"""
    if not isinstance(s, pd.Series):
        raise TypeError(f"入参必须是 Series，实际 {type(s)!r}")
    if not isinstance(s.index, pd.MultiIndex) or DATE_LEVEL not in list(s.index.names):
        raise ValueError(f"入参索引必须是 MultiIndex(含 {DATE_LEVEL!r} 层)")
    return s.groupby(level=DATE_LEVEL, sort=False)


# --------------------------------------------------------------------- 标签
def build_labels(panel: pd.DataFrame, h: int = H_DAYS) -> pd.Series:
    """构造前视收益标签 `y(T) = open(T+1+h) / open(T+1) − 1`。

    参数
    ----
    panel : MultiIndex(date, symbol) 的行情面板（需含 `open`；后复权口径）
    h : 持有期（交易日），`H_DAYS_MIN~H_DAYS_MAX`（3~5），默认 `H_DAYS`

    返回
    ----
    与 `panel` **同索引**的 Series（name=`label`）：标签算不出来的行（缺未来价、
    停牌缺行、上市未满 H+1 天）一律 NaN。

    🔴 标签用未来数据是设计使然，**标签不是特征**（见模块 docstring）。
    """
    h = _check_h(h)
    _check_panel(panel)
    wide = panel["open"].unstack(SYMBOL_LEVEL)  # 行=交易日、列=symbol
    entry = wide.shift(-1)  # T+1 开盘（买入）
    exit_ = wide.shift(-(1 + h))  # T+1+h 开盘（卖出）
    with np.errstate(divide="ignore", invalid="ignore"):
        y_wide = exit_.div(entry).sub(1.0)
    y = y_wide.stack().reindex(panel.index)  # stack 丢弃 NaN，reindex 补回 ⇒ 索引与 panel 逐行一致
    y.name = "label"
    return y


# --------------------------------------------------------------------- 逐日截面标准化
def winsorize_mad(s: pd.Series, n: float = 3.0) -> pd.Series:
    """逐日截面 MAD 去极值：裁剪到 `median ± n · (1.4826 · MAD)`。

    参数
    ----
    s : MultiIndex(date, symbol) 的 Series
    n : MAD 倍数（默认 3）

    说明
    ----
    * 只用**当日截面**的 median / MAD ⇒ 与其它日期的数据无关；
    * MAD = 0（当日截面近乎常量）⇒ 无可检出的极值 ⇒ 原样返回；
    * NaN 原样保留（NaN 不参与 median/MAD 计算，也不被裁剪成数值）。
    """
    grp = _date_groups(s)
    med = grp.transform("median")
    mad = (s - med).abs().groupby(level=DATE_LEVEL, sort=False).transform("median")
    sigma = MAD_TO_SIGMA * mad
    lo = med - float(n) * sigma
    hi = med + float(n) * sigma
    out = s.copy()
    mask = (sigma > 0) & sigma.notna()
    if mask.any():
        out[mask] = s[mask].clip(lower=lo[mask], upper=hi[mask])
    out.name = s.name
    return out


def zscore(s: pd.Series) -> pd.Series:
    """逐日截面 z-score 标准化：`(x − mean) / std(ddof=0)`。

    当日截面 std = 0 ⇒ 该日结果 NaN（不可标准化）；**绝不做全样本标准化**。
    """
    grp = _date_groups(s)
    mean = grp.transform("mean")
    std = grp.transform(lambda x: x.std(ddof=0))
    out = (s - mean) / std.where(std > 0)
    out.name = s.name
    return out


def rankgauss(s: pd.Series) -> pd.Series:
    """逐日截面 Rank-Gauss 标准化：秩 → 均匀分位 → 正态分位。

    `u = (rank − 0.5) / n`（平均秩，处理并列）⇒ `Φ⁻¹(u)`；
    当日截面无有效值 ⇒ NaN。**只用当日截面**，与其它日期的数据无关。
    """
    grp = _date_groups(s)
    rank = grp.rank(method="average")
    n = grp.transform("count")
    u = (rank - 0.5) / n.where(n > 0)
    out = pd.Series(_norm_ppf(u.to_numpy(dtype=float)), index=s.index)
    out = out.where(u.notna())
    out.name = s.name
    return out


# --------------------------------------------------------------------- 正态分位（numpy 自实现）
#: Abramowitz & Stegun 7.1.26 的 erf 近似系数（|误差| <= 1.5e-7）
_ERF_A = (0.254829592, -0.284496736, 1.421413741, -1.453152027, 1.061405429)
_ERF_P = 0.3275911


def _erf(x: np.ndarray) -> np.ndarray:
    """误差函数近似（A&S 7.1.26）。"""
    x = np.asarray(x, dtype=float)
    sign = np.sign(x)
    ax = np.abs(x)
    t = 1.0 / (1.0 + _ERF_P * ax)
    poly = t * (_ERF_A[0] + t * (_ERF_A[1] + t * (_ERF_A[2] + t * (_ERF_A[3] + t * _ERF_A[4]))))
    return sign * (1.0 - poly * np.exp(-ax * ax))


def _norm_cdf(x: np.ndarray) -> np.ndarray:
    """标准正态 CDF。"""
    return 0.5 * (1.0 + _erf(np.asarray(x, dtype=float) / np.sqrt(2.0)))


def _norm_ppf(p: np.ndarray) -> np.ndarray:
    """标准正态分位数 `Φ⁻¹(p)`（numpy 自实现：erf 近似 + 向量二分，|误差| <= ~2e-7）。

    只对 `0 < p < 1` 有定义；其余（NaN / 0 / 1）返回 NaN。
    """
    p = np.asarray(p, dtype=float)
    out = np.full(p.shape, np.nan, dtype=float)
    ok = np.isfinite(p) & (p > 0.0) & (p < 1.0)
    if not ok.any():
        return out
    q = p[ok]
    lo = np.full(q.shape, -10.0)
    hi = np.full(q.shape, 10.0)
    for _ in range(50):  # 二分 50 次 ⇒ 区间宽度 20/2^50（实际受 erf 近似限制在 ~2e-7）
        mid = 0.5 * (lo + hi)
        too_small = _norm_cdf(mid) < q
        lo = np.where(too_small, mid, lo)
        hi = np.where(too_small, hi, mid)
    out[ok] = 0.5 * (lo + hi)
    return out
