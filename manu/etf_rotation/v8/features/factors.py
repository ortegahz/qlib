"""v8 基准因子层：纯量价 / 流动性 / 波动率 / 资金流因子（全部 PIT-safe）。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

PIT 纪律（硬约束，逐条对应需求书「严禁未来函数」）：
  * 第 T 日的因子取值只能用 **≤ T 的行情**：滚动窗口只含历史（`rolling` 含当行，
    `shift(k)` 只向后看），**不存在 centered window / bfill / 全样本统计量**；
  * 滚动窗口**按 symbol 分组**（`groupby(level="symbol")`），绝不跨 symbol 串；
  * **禁用** `$change`（未复权涨跌幅，含除权跳空）与 `$adjclose`（close×每只常数，冗余）
    ⇒ 本层只吃 `open/high/low/close/volume/amount/factor/vwap`；
  * 唯一的截面依赖是 `ivol_60` 的「市场收益」（**同日期**截面收益均值）⇒ 它按构造
    依赖同截面其它标的，已在 `FactorSpec.cross_sectional=True` 显式标注，
    跨 symbol 隔离性测试对它单独断言（见 `tests/test_factors.py`）。

价格空间口径（见 `v8/config_v8.py` 第 7 节，实测自 cn_data）：
  * `open/high/low/close/vwap` = **后复权**（上市首日归一 1.0）⇒ 收益率、振幅一律用它；
  * `factor` = close / 未复权价；`amount` 被 factor 缩放 ⇒ 真实成交额(千元) = `amount / factor`；
  * `volume` = 手（100 股）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

import numpy as np
import pandas as pd

__all__ = [
    "FACTORS",
    "FactorSpec",
    "compute_factors",
    "feature_nan_gate",
    "factor_names",
    "prepare_panel",
]

#: 面板必需字段（`provider.RAW_FIELDS` 的子集；`factor`/`vwap` 可缺但会降级）
REQUIRED_RAW_FIELDS: tuple[str, ...] = ("open", "high", "low", "close", "volume", "amount")
OPTIONAL_RAW_FIELDS: tuple[str, ...] = ("factor", "vwap")


@dataclass(frozen=True)
class FactorSpec:
    """因子说明书。"""

    name: str
    family: str
    window: int | None
    formula: str
    cross_sectional: bool
    compute: Callable[[pd.DataFrame], pd.Series]


_REGISTRY: dict[str, FactorSpec] = {}


def factor(
    name: str,
    family: str,
    window: int | None,
    formula: str,
    cross_sectional: bool = False,
) -> Callable[[Callable[[pd.DataFrame], pd.Series]], Callable[[pd.DataFrame], pd.Series]]:
    """因子注册装饰器。"""

    def deco(fn: Callable[[pd.DataFrame], pd.Series]) -> Callable[[pd.DataFrame], pd.Series]:
        _REGISTRY[name] = FactorSpec(
            name=name,
            family=family,
            window=window,
            formula=formula,
            cross_sectional=cross_sectional,
            compute=fn,
        )
        return fn

    return deco


# --------------------------------------------------------------------- 工具
def _shift(s: pd.Series, k: int) -> pd.Series:
    """按 symbol 分组的滞后（只向后看 ⇒ PIT-safe）。"""
    return s.groupby(level="symbol", sort=False).shift(k)


def _roll(s: pd.Series, window: int, how: str = "mean") -> pd.Series:
    """按 symbol 分组的滚动统计（窗口含当行 ⇒ 只用 ≤T 数据）。

    `min_periods=window` ⇒ 窗口内任一观测缺失即置 NaN（不做部分窗口外推）。
    """
    return s.groupby(level="symbol", sort=False).transform(
        lambda x: getattr(x.rolling(window, min_periods=window), how)()
    )


def _safe_div(a: pd.Series, b: pd.Series) -> pd.Series:
    """安全除法：分母为 0 → NaN（避免 inf 污染下游）。"""
    return a / b.where(b != 0)


def _roll_corr(a: pd.Series, b: pd.Series, window: int) -> pd.Series:
    """按 symbol 分组的滚动相关系数（用矩恒等式向量化，避免逐组 apply）。

    因 `min_periods=window`，五个矩（均值 a/b/ab、均值 a²/b²）在同一窗口上同时有效，
    恒等式成立；分母非正 → NaN。
    """
    m_a = _roll(a, window)
    m_b = _roll(b, window)
    m_ab = _roll(a * b, window)
    m_a2 = _roll(a * a, window)
    m_b2 = _roll(b * b, window)
    cov = m_ab - m_a * m_b
    var_a = m_a2 - m_a * m_a
    var_b = m_b2 - m_b * m_b
    denom = np.sqrt(var_a * var_b)
    return _safe_div(cov, denom).where(denom > 0)


def prepare_panel(panel: pd.DataFrame) -> pd.DataFrame:
    """校验面板 + 按 (symbol, date) 排序 + 派生中间列（全部 ≤ 当行数据）。

    返回的工作表额外含 `_` 前缀中间列：`_prev_close/_ret/_range/_clpos/_up_shadow/
    _lo_shadow/_gap/_amount_kyuan`。
    """
    if not isinstance(panel, pd.DataFrame):
        raise TypeError(f"panel 必须是 pandas.DataFrame，实际 {type(panel)!r}")
    if not isinstance(panel.index, pd.MultiIndex) or panel.index.nlevels != 2:
        raise ValueError("panel 必须是 MultiIndex(date, symbol) 两层索引")
    names = list(panel.index.names)
    if names != ["date", "symbol"]:
        raise ValueError(f"panel 索引名必须是 ['date', 'symbol']，实际 {names}")
    missing = [c for c in REQUIRED_RAW_FIELDS if c not in panel.columns]
    if missing:
        raise ValueError(f"panel 缺少必需字段: {missing}（已有 {list(panel.columns)}）")

    w = panel.sort_index(level=["symbol", "date"]).copy()
    close = w["close"]
    prev_close = _shift(close, 1)
    w["_prev_close"] = prev_close
    w["_ret"] = close / prev_close.where(prev_close != 0) - 1.0

    hl = w["high"] - w["low"]
    denom = hl.where(hl > 0)
    w["_range"] = _safe_div(hl, close)
    w["_clpos"] = ((w["close"] - w["low"]) / denom).mask(denom <= 0, 0.0)
    w["_up_shadow"] = ((w["high"] - w[["open", "close"]].max(axis=1)) / denom).mask(denom <= 0, 0.0)
    w["_lo_shadow"] = ((w[["open", "close"]].min(axis=1) - w["low"]) / denom).mask(denom <= 0, 0.0)
    w["_gap"] = w["open"] / prev_close.where(prev_close != 0) - 1.0

    if "factor" in w.columns:
        fac = w["factor"]
        w["_amount_kyuan"] = _safe_div(w["amount"], fac.where(fac > 0))
    else:
        # 无 factor ⇒ amount 无法还原真实成交额；保留原值但**不**假装已还原（docstring 披露）
        w["_amount_kyuan"] = w["amount"]
    return w


# ----------------------------------------------------------------- 动量族
@factor("mom_5", "momentum", 5, "close / close[-5] - 1")
def _mom_5(w: pd.DataFrame) -> pd.Series:
    return _safe_div(w["close"], _shift(w["close"], 5)) - 1.0


@factor("mom_10", "momentum", 10, "close / close[-10] - 1")
def _mom_10(w: pd.DataFrame) -> pd.Series:
    return _safe_div(w["close"], _shift(w["close"], 10)) - 1.0


@factor("mom_20", "momentum", 20, "close / close[-20] - 1")
def _mom_20(w: pd.DataFrame) -> pd.Series:
    return _safe_div(w["close"], _shift(w["close"], 20)) - 1.0


@factor("mom_60", "momentum", 60, "close / close[-60] - 1")
def _mom_60(w: pd.DataFrame) -> pd.Series:
    return _safe_div(w["close"], _shift(w["close"], 60)) - 1.0


# ----------------------------------------------------------------- 反转族
@factor("rev_1", "reversal", 1, "-(close / close[-1] - 1)（1 日反转）")
def _rev_1(w: pd.DataFrame) -> pd.Series:
    return -w["_ret"]


@factor("rev_3", "reversal", 20, "-(close/close[-3]-1) / (vol_20 * sqrt(3))（波动调整 3 日反转 z 分数）")
def _rev_3(w: pd.DataFrame) -> pd.Series:
    raw = -(_safe_div(w["close"], _shift(w["close"], 3)) - 1.0)
    return _safe_div(raw, _roll(w["_ret"], 20, "std") * np.sqrt(3.0))


@factor("rev_5", "reversal", 20, "-(close/close[-5]-1) / (vol_20 * sqrt(5))（波动调整 5 日反转 z 分数）")
def _rev_5(w: pd.DataFrame) -> pd.Series:
    raw = -(_safe_div(w["close"], _shift(w["close"], 5)) - 1.0)
    return _safe_div(raw, _roll(w["_ret"], 20, "std") * np.sqrt(5.0))


# --------------------------------------------------------------- 波动率族
@factor("vol_20", "volatility", 20, "std(日收益, 20)（已实现波动，年化因子在下游统一处理）")
def _vol_20(w: pd.DataFrame) -> pd.Series:
    return _roll(w["_ret"], 20, "std")


@factor("vol_60", "volatility", 60, "std(日收益, 60)")
def _vol_60(w: pd.DataFrame) -> pd.Series:
    return _roll(w["_ret"], 60, "std")


@factor(
    "ivol_60",
    "volatility",
    60,
    "std(resid, 60)，resid = ret - beta60*mkt；beta60 = cov(ret,mkt)/var(mkt)，mkt = 同日截面收益均值",
    cross_sectional=True,
)
def _ivol_60(w: pd.DataFrame) -> pd.Series:
    if "_mkt_ext" in w.columns:
        # 外部注入的市场收益（分片管线用）：与截面均值口径**逐位一致**（同一算法、同一顺序）
        mkt = w["_mkt_ext"]
    else:
        mkt = w.groupby(level="date", sort=False)["_ret"].transform("mean")
    rm = w["_ret"] * mkt
    m_ret = _roll(w["_ret"], 60)
    m_mkt = _roll(mkt, 60)
    m_rm = _roll(rm, 60)
    m_mkt2 = _roll(mkt * mkt, 60)
    cov = m_rm - m_ret * m_mkt
    var = m_mkt2 - m_mkt * m_mkt
    beta = _safe_div(cov, var)
    resid = w["_ret"] - beta * mkt
    return _roll(resid, 60, "std")


# ------------------------------------------------------------- 流动性族
@factor(
    "turn_proxy_20",
    "liquidity",
    20,
    "真实成交额(千元) / 自身 20 日均额 - 1（成交额异常度代理）",
)
def _turn_proxy_20(w: pd.DataFrame) -> pd.Series:
    amt = w["_amount_kyuan"]
    return _safe_div(amt, _roll(amt, 20)) - 1.0


@factor("amt_z_20", "liquidity", 20, "(真实成交额 - 20 日均额) / 20 日标准差")
def _amt_z_20(w: pd.DataFrame) -> pd.Series:
    amt = w["_amount_kyuan"]
    return _safe_div(amt - _roll(amt, 20), _roll(amt, 20, "std"))


@factor("vol_surprise_20", "liquidity", 20, "volume / 自身 20 日均量 - 1（量能突增）")
def _vol_surprise_20(w: pd.DataFrame) -> pd.Series:
    vol = w["volume"]
    return _safe_div(vol, _roll(vol, 20)) - 1.0


@factor("amihud_20", "liquidity", 20, "mean(|日收益| / 真实成交额(千元), 20)（Amihud 非流动性，越小越流动）")
def _amihud_20(w: pd.DataFrame) -> pd.Series:
    illiq = _safe_div(w["_ret"].abs(), w["_amount_kyuan"])
    return _roll(illiq, 20)


@factor("corr_pv_20", "liquidity", 20, "corr(close, volume, 20)（量价相关性）")
def _corr_pv_20(w: pd.DataFrame) -> pd.Series:
    return _roll_corr(w["close"], w["volume"], 20)


@factor("log_amt_20", "liquidity", 20, "log(mean(真实成交额(千元), 20))（流动性规模）")
def _log_amt_20(w: pd.DataFrame) -> pd.Series:
    m = _roll(w["_amount_kyuan"], 20)
    return pd.Series(np.log(m.where(m > 0)), index=m.index)


# --------------------------------------------------------------- 资金流族
@factor("mf_ratio_20", "moneyflow", 20, "sum(sign(日收益)*真实成交额, 20) / sum(真实成交额, 20)（资金流方向比）")
def _mf_ratio_20(w: pd.DataFrame) -> pd.Series:
    amt = w["_amount_kyuan"]
    signed = np.sign(w["_ret"]) * amt
    return _safe_div(_roll(signed, 20, "sum"), _roll(amt, 20, "sum"))


# --------------------------------------------------------------- 日内族
@factor("range_20", "intraday", 20, "mean((high - low) / close, 20)（日内振幅均值）")
def _range_20(w: pd.DataFrame) -> pd.Series:
    return _roll(w["_range"], 20)


@factor("clpos_20", "intraday", 20, "mean((close - low) / (high - low), 20)（尾盘强度）")
def _clpos_20(w: pd.DataFrame) -> pd.Series:
    return _roll(w["_clpos"], 20)


@factor("up_shadow_20", "intraday", 20, "mean((high - max(open, close)) / (high - low), 20)（上影线比）")
def _up_shadow_20(w: pd.DataFrame) -> pd.Series:
    return _roll(w["_up_shadow"], 20)


@factor("lo_shadow_20", "intraday", 20, "mean((min(open, close) - low) / (high - low), 20)（下影线比）")
def _lo_shadow_20(w: pd.DataFrame) -> pd.Series:
    return _roll(w["_lo_shadow"], 20)


@factor("vwap_dev_20", "intraday", 20, "mean((close - vwap) / vwap, 20)（收盘相对 VWAP 偏离）")
def _vwap_dev_20(w: pd.DataFrame) -> pd.Series:
    if "vwap" not in w.columns:
        return pd.Series(np.nan, index=w.index)
    return _roll(_safe_div(w["close"] - w["vwap"], w["vwap"]), 20)


# --------------------------------------------------------- 价格位置 / 均线
@factor("price_pos_60", "price_position", 60, "(close - min(low, 60)) / (max(high, 60) - min(low, 60))")
def _price_pos_60(w: pd.DataFrame) -> pd.Series:
    lo = _roll(w["low"], 60, "min")
    hi = _roll(w["high"], 60, "max")
    return _safe_div(w["close"] - lo, hi - lo)


@factor("ma_dev_20", "trend", 20, "close / MA20 - 1")
def _ma_dev_20(w: pd.DataFrame) -> pd.Series:
    return _safe_div(w["close"], _roll(w["close"], 20)) - 1.0


@factor("ma_dev_60", "trend", 60, "close / MA60 - 1")
def _ma_dev_60(w: pd.DataFrame) -> pd.Series:
    return _safe_div(w["close"], _roll(w["close"], 60)) - 1.0


@factor("ma_spread_20_60", "trend", 60, "MA20 / MA60 - 1（均线相对强弱）")
def _ma_spread_20_60(w: pd.DataFrame) -> pd.Series:
    return _safe_div(_roll(w["close"], 20), _roll(w["close"], 60)) - 1.0


# ------------------------------------------------------------- 动量变体
@factor("rsi_14", "momentum", 14, "100 - 100/(1 + avg_gain14 / avg_loss14)（RSI 类，简单均值版）")
def _rsi_14(w: pd.DataFrame) -> pd.Series:
    gain = w["_ret"].clip(lower=0.0)
    loss = (-w["_ret"]).clip(lower=0.0)
    ag = _roll(gain, 14).to_numpy()
    al = _roll(loss, 14).to_numpy()
    ratio = np.where(al > 0, ag / np.where(al > 0, al, 1.0), np.where(ag > 0, np.inf, np.nan))
    return pd.Series(100.0 - 100.0 / (1.0 + ratio), index=w.index)


@factor("rwm_20", "momentum", 20, "sum(日收益*日内振幅, 20) / sum(日内振幅, 20)（振幅加权动量）")
def _rwm_20(w: pd.DataFrame) -> pd.Series:
    return _safe_div(_roll(w["_ret"] * w["_range"], 20, "sum"), _roll(w["_range"], 20, "sum"))


@factor("gap_20", "intraday", 20, "mean(open / prev_close - 1, 20)（跳空均值）")
def _gap_20(w: pd.DataFrame) -> pd.Series:
    return _roll(w["_gap"], 20)


#: 注册表（因子名 → 说明书）
FACTORS: dict[str, FactorSpec] = dict(_REGISTRY)


def factor_names() -> list[str]:
    """全部因子名（注册顺序）。"""
    return list(FACTORS)


def feature_nan_gate(frame: pd.DataFrame, mode: str) -> tuple[np.ndarray, np.ndarray]:
    """特征 NaN 门禁 → `(keep_mask, bad_mask)`，均与 `frame` 同长。

    * `none`：不检查、不剔除（现行行为）
    * `all_60d`：剔除 60 日因子列**全 NaN** 的行
    * `any`：剔除任一因子列 NaN 的行
    * `assert_only`：不改样本池；调用方若在入选行里发现 `bad_mask` 必须抛错
    """
    if mode not in ("none", "all_60d", "any", "assert_only"):
        raise ValueError(f"未知 feature_nan_gate: {mode!r}")
    n = len(frame)
    if mode == "none":
        return np.ones(n, dtype=bool), np.zeros(n, dtype=bool)
    if mode == "any":
        bad = frame.isna().any(axis=1).to_numpy(dtype=bool)
        return ~bad, bad
    cols60 = [c for c in frame.columns if c in FACTORS and FACTORS[c].window == 60]
    if not cols60:
        raise ValueError("frame 不含任何 60 日因子列，无法施加 all_60d / assert_only 门禁")
    bad = frame[cols60].isna().all(axis=1).to_numpy(dtype=bool)
    if mode == "all_60d":
        return ~bad, bad
    return np.ones(n, dtype=bool), bad


def compute_factors(
    panel: pd.DataFrame,
    factors: Sequence[str] | None = None,
    market_ret: pd.Series | None = None,
) -> pd.DataFrame:
    """计算因子矩阵。

    参数
    ----
    panel : MultiIndex(date, symbol) 的行情面板（`DataSource.fetch_reindexed` 的返回）
    factors : 因子名列表；None ⇒ 全部因子
    market_ret : 可选的**外部市场收益序列**（index = date）
        只服务于「按 symbol 分片」的管线（`features/chunked.py`）：`ivol_60` 的市场代理
        由调用方一次性算好再注入 ⇒ 分片结果与整段计算**逐位一致**。
        缺省 `None` ⇒ 沿用「同日截面收益均值」的现场计算。

    返回
    ----
    与 `panel` **同索引同顺序**的 DataFrame，列为因子名；
    ±inf 一律清洗为 NaN（不静默产生 inf 污染下游）。
    """
    if factors is None:
        names = factor_names()
    else:
        names = list(factors)
        unknown = [n for n in names if n not in FACTORS]
        if unknown:
            raise KeyError(f"未知因子 {unknown}；可用因子: {factor_names()}")

    if not names:
        return pd.DataFrame(index=panel.index, dtype=float)

    w = prepare_panel(panel)
    if market_ret is not None:
        mr = pd.Series(market_ret)
        w["_mkt_ext"] = mr.reindex(w.index.get_level_values("date")).to_numpy()
    data = {n: FACTORS[n].compute(w) for n in names}
    res = pd.DataFrame(data, index=w.index)
    res = res.replace([np.inf, -np.inf], np.nan)
    res = res.reindex(panel.index)
    res.index.names = panel.index.names
    res.attrs["factor_names"] = names
    return res


def factor_specs() -> dict[str, str]:
    """因子名 → 公式（报告用）。"""
    return {n: FACTORS[n].formula for n in factor_names()}
