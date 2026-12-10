"""v8 标签层单测：标签公式 / 未来数据污染 / 逐日截面隔离性 / H 可配 / 无 inf。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

运行（服务器）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest \
        manu/etf_rotation/v8/tests/test_label.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from v8.config_v8 import H_DAYS, H_DAYS_MAX, H_DAYS_MIN  # noqa: E402
from v8.data.mock_source import MockSource  # noqa: E402
from v8.data.poison import PoisonAfterDate  # noqa: E402
from v8.features.label import (  # noqa: E402
    build_labels,
    rankgauss,
    winsorize_mad,
    zscore,
)

SEED = 20261210
N_SYMBOLS = 12
N_DAYS = 120
CUT_POS = 60  # 污染起点在日历上的位置


def _clean_source() -> MockSource:
    """无停牌 / 无晚上市 / 无退市 / 无 NaN 行的干净合成源（便于手算）。"""
    return MockSource(
        n_symbols=N_SYMBOLS,
        n_days=N_DAYS,
        seed=SEED,
        n_late_listings=0,
        n_delisted=0,
        n_suspended=0,
        n_nan_rows=0,
    )


def _panel(src: MockSource, symbols: list[str] | None = None) -> pd.DataFrame:
    cal = src.calendar()
    syms = symbols if symbols is not None else src.symbols()
    return src.fetch_reindexed(syms, cal[0], cal[-1])


@pytest.fixture(scope="module")
def src() -> MockSource:
    return _clean_source()


@pytest.fixture(scope="module")
def panel(src) -> pd.DataFrame:
    return _panel(src)


@pytest.fixture(scope="module")
def cal(src) -> pd.DatetimeIndex:
    return src.calendar()


def _open_at(panel: pd.DataFrame, symbol: str, day: pd.Timestamp) -> float:
    """从**长表**取某 symbol 某日的 open（独立于实现的构造路径 ⇒ 手算校验是真的）。"""
    return float(panel.loc[(day, symbol), "open"])


# --------------------------------------------------------------------- 标签公式
def test_label_formula_matches_handcalc(panel, cal):
    """y(T) = open(T+1+h) / open(T+1) − 1：逐点手算校验。"""
    h = H_DAYS
    labels = build_labels(panel, h=h)
    assert labels.index.equals(panel.index)  # 索引与 panel 逐行一致

    symbol = panel.index.get_level_values("symbol").unique()[0]
    checked = 0
    for pos in (10, 30, 45):
        t_day = cal[pos]
        entry = _open_at(panel, symbol, cal[pos + 1])
        exit_ = _open_at(panel, symbol, cal[pos + 1 + h])
        expect = exit_ / entry - 1.0
        got = float(labels.loc[(t_day, symbol)])
        assert got == pytest.approx(expect, rel=1e-12, abs=1e-12)
        checked += 1
    assert checked == 3


def test_label_tail_is_nan_without_future_price(panel, cal):
    """尾部没有未来价 ⇒ 标签 NaN（不许用旧价凑数）。"""
    labels = build_labels(panel, h=H_DAYS)
    last_day = cal[-1]
    assert pd.isna(labels.loc[(last_day, panel.index.get_level_values("symbol").unique()[0])])


def test_label_nan_iff_entry_or_exit_missing(panel, cal):
    """标签为 NaN 的**充要条件**：T+1（买入）或 T+1+h（卖出）当日缺行/缺价。

    ⇒ 停牌日不能成交 ⇒ 无标签（不是 0，也不是拿旧价凑的数）。
    """
    src = MockSource(n_symbols=N_SYMBOLS, n_days=N_DAYS, seed=SEED, n_suspended=6, n_nan_rows=0)
    p = _panel(src)
    labels = build_labels(p, h=H_DAYS)
    wide = p["open"].unstack("symbol")
    entry = wide.shift(-1)
    exit_ = wide.shift(-(1 + H_DAYS))
    expect_nan = (entry.isna() | exit_.isna()).stack().reindex(p.index)
    assert expect_nan.sum() > 0  # 构造里确实有停牌缺行
    assert bool((labels.isna() == expect_nan).all())


# --------------------------------------------------------------------- 未来数据污染
def test_poison_changes_label_of_cutoff_day(src, panel, cal):
    """🔴 核心断言：污染 cutoff 之后的数据 ⇒ **cutoff 当天的标签必须变**。

    这证明标签**确实**用了未来数据（不是抄当天收益），也证明污染确实生效。
    """
    cutoff = cal[CUT_POS]
    symbol = panel.index.get_level_values("symbol").unique()[0]
    clean = build_labels(panel, h=H_DAYS)

    poisoned_panel = PoisonAfterDate(src, cutoff=cutoff).fetch_reindexed(src.symbols(), cal[0], cal[-1])
    # 污染确实生效：cutoff 之后的 open 变了
    after = panel.index.get_level_values("date") > cutoff
    assert not np.allclose(
        poisoned_panel.loc[after, "open"].to_numpy(dtype=float),
        panel.loc[after, "open"].to_numpy(dtype=float),
    )
    poisoned = build_labels(poisoned_panel, h=H_DAYS)
    # cutoff 当天的标签必须改变（它用到了 T+1+h 的价格）
    assert poisoned.loc[(cutoff, symbol)] != clean.loc[(cutoff, symbol)]
    # cutoff 之前（含当天）之外的、更早的标签不受影响：标签只用未来价 ⇒ 更早的 T 也会变，
    # 但**当天之前的行情本身没被污染** ⇒ 手工核对污染区间
    assert not np.isclose(float(poisoned.loc[(cutoff, symbol)]), float(clean.loc[(cutoff, symbol)]))


# --------------------------------------------------------------------- 逐日截面隔离性
@pytest.mark.parametrize("fn", [winsorize_mad, zscore, rankgauss])
def test_standardization_is_date_local(src, panel, cal, fn):
    """🔴 核心断言：改**其它日期**的数据 ⇒ 本日标准化结果**逐字节不变**。

    ⇒ 证明没有偷偷做全样本标准化（载体是原始收盘价序列：标签本身含未来信息，
    不能用来证明"标准化只看当日截面"）。
    """
    cutoff = cal[CUT_POS]
    base = fn(panel["close"])
    poisoned_panel = PoisonAfterDate(src, cutoff=cutoff).fetch_reindexed(src.symbols(), cal[0], cal[-1])
    after = fn(poisoned_panel["close"])

    before = panel.index.get_level_values("date") <= cutoff
    assert np.array_equal(
        base.loc[before].to_numpy(dtype=float),
        after.loc[before].to_numpy(dtype=float),
        equal_nan=True,
    )
    # 反证：cutoff **之后**的日期确实变了（否则上面的断言是空的）
    later = panel.index.get_level_values("date") > cutoff
    assert not np.array_equal(
        base.loc[later].to_numpy(dtype=float),
        after.loc[later].to_numpy(dtype=float),
        equal_nan=True,
    )


def test_zscore_differs_from_global_standardization(panel):
    """反例：逐日 z-score 必须与全样本 z-score 不同（否则就是偷偷做了全局标准化）。"""
    labels = build_labels(panel, h=H_DAYS)
    daily = zscore(labels)
    glob = (labels - labels.mean()) / labels.std(ddof=0)
    assert not np.allclose(daily.to_numpy(dtype=float), glob.to_numpy(dtype=float), equal_nan=True)
    # 逐日口径：每个日期截面的均值≈0、std≈1（尾部无未来价的日期整组为空 ⇒ 跳过）
    checked = 0
    for _day, grp in daily.groupby(level="date"):
        vals = grp.dropna()
        if len(vals) < 2:
            continue
        assert abs(float(vals.mean())) < 1e-9
        assert float(vals.std(ddof=0)) == pytest.approx(1.0, rel=1e-9)
        checked += 1
    assert checked > 0


def test_winsorize_mad_clips_outlier_and_keeps_others(panel):
    """MAD 去极值：极端值被裁剪、正常值不动、NaN 保留。"""
    labels = build_labels(panel, h=H_DAYS)
    day = labels.index.get_level_values("date")[len(labels) // 2]
    syms = panel.index.get_level_values("symbol").unique()
    idx = pd.MultiIndex.from_product([[day], list(syms)], names=["date", "symbol"])
    s = labels.loc[idx].copy()
    s.iloc[0] = 1e6  # 注入极端值
    clipped = winsorize_mad(s, n=3)
    med = float(s.dropna().median())
    mad = float((s.dropna() - med).abs().median())
    sigma = 1.4826 * mad
    assert float(clipped.iloc[0]) <= med + 3 * sigma + 1e-9
    assert float(clipped.iloc[0]) < float(s.iloc[0])
    unchanged = (clipped.iloc[1:].to_numpy() == s.iloc[1:].to_numpy()) | (
        pd.isna(clipped.iloc[1:].to_numpy()) & pd.isna(s.iloc[1:].to_numpy())
    )
    assert bool(np.all(unchanged))


def test_rankgauss_matches_known_quantiles(panel):
    """Rank-Gauss：与已知正态分位一致（同时验证 numpy 自实现的 Φ⁻¹ 精度）。"""
    labels = build_labels(panel, h=H_DAYS)
    rg = rankgauss(labels)
    day = labels.index.get_level_values("date")[len(labels) // 2]
    syms = list(panel.index.get_level_values("symbol").unique())
    idx = pd.MultiIndex.from_product([[day], syms], names=["date", "symbol"])
    grp = rg.loc[idx].dropna()
    n = len(grp)
    assert float(grp.mean()) == pytest.approx(0.0, abs=1e-9)
    # 逐秩核对：第 r 名 ⇒ Φ⁻¹((r − 0.5)/n)（同时验证 numpy 自实现的 Φ⁻¹ 精度）
    for rank, value in enumerate(sorted(grp.to_numpy(dtype=float)), start=1):
        expect = _ref_norm_ppf((rank - 0.5) / n)
        assert float(value) == pytest.approx(expect, abs=1e-6)


def _ref_norm_ppf(p: float) -> float:
    """参考正态分位（A&S 近似，独立于实现的二分实现）。"""
    from math import erf, sqrt

    lo, hi = -10.0, 10.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        cdf = 0.5 * (1.0 + erf(mid / sqrt(2.0)))
        if cdf < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


# --------------------------------------------------------------------- H 可配 & 数值健康
@pytest.mark.parametrize("h", [H_DAYS_MIN, 4, H_DAYS_MAX])
def test_h_is_configurable(panel, h):
    """H ∈ {3,4,5} 都能跑，且默认 H 与 config 一致。"""
    labels = build_labels(panel, h=h)
    assert labels.index.equals(panel.index)
    finite = labels.dropna()
    assert len(finite) > 0


def test_h_out_of_range_raises(panel):
    for bad in (H_DAYS_MIN - 1, H_DAYS_MAX + 1, 0, -1):
        with pytest.raises(ValueError):
            build_labels(panel, h=bad)


def test_default_h_matches_config(panel):
    import inspect

    default = inspect.signature(build_labels).parameters["h"].default
    assert default == H_DAYS


def test_no_inf_and_bounded(panel):
    """无 inf、无极端值爆炸（标签是比值口径 ⇒ 天然有界）。"""
    labels = build_labels(panel, h=H_DAYS)
    finite = labels.dropna()
    assert np.isfinite(finite.to_numpy(dtype=float)).all()
    assert float(finite.abs().max()) < 10.0
    for fn in (zscore, rankgauss):
        out = fn(labels).dropna()
        assert np.isfinite(out.to_numpy(dtype=float)).all()
