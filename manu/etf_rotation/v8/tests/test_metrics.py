"""v8 纯统计评估单测：RankIC / ICIR / IC 胜率 / 十分组单调性 + 边界口径。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

运行（服务器）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest \
        manu/etf_rotation/v8/tests/test_metrics.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from v8.evaluation.metrics import (  # noqa: E402
    daily_rank_ic,
    decile_analysis,
    ic_statistics,
)

SEED = 20261210
N_SYMBOLS = 20
N_DAYS = 25


def _days(n_days: int = N_DAYS) -> pd.DatetimeIndex:
    return pd.bdate_range("2024-01-01", periods=n_days)


def _make(kind: str, n_days: int = N_DAYS, n_symbols: int = N_SYMBOLS, seed: int = SEED):
    """构造 (pred, label, dates)：positive / negative / unrelated / perfect。"""
    rng = np.random.RandomState(seed)
    pred, label, dates = [], [], []
    for day in _days(n_days):
        base = np.arange(n_symbols, dtype=float)
        if kind == "perfect":
            p = base.copy()
            y = base.copy()
        elif kind == "positive":
            p = base + rng.normal(0.0, 0.01, n_symbols)
            y = base + rng.normal(0.0, 0.5, n_symbols)
        elif kind == "negative":
            p = base + rng.normal(0.0, 0.01, n_symbols)
            y = -base + rng.normal(0.0, 0.5, n_symbols)
        elif kind == "unrelated":
            p = rng.normal(size=n_symbols)
            y = rng.normal(size=n_symbols)
        else:  # pragma: no cover - 防御性
            raise ValueError(f"未知 kind={kind!r}")
        pred.append(p)
        label.append(y)
        dates.append(np.repeat(day, n_symbols))
    return np.concatenate(pred), np.concatenate(label), np.concatenate(dates)


# ----------------------------------------------------------------- RankIC
def test_rank_ic_perfectly_monotonic_is_one():
    pred, label, dates = _make("perfect")
    ic = daily_rank_ic(pred, label, dates)
    assert len(ic) == N_DAYS
    assert np.allclose(ic.to_numpy(dtype=float), 1.0)


def test_rank_ic_perfectly_inverted_is_minus_one():
    pred, label, dates = _make("perfect")
    ic = daily_rank_ic(pred, -label, dates)
    assert np.allclose(ic.to_numpy(dtype=float), -1.0)


def test_rank_ic_is_date_local():
    """改其它日的标签**不得**影响本日的 IC（日期边界正确）。"""
    pred, label, dates = _make("positive")
    ic_before = daily_rank_ic(pred, label, dates)
    label2 = label.copy()
    other_days = dates != dates[0]
    label2[other_days] = label2[other_days] * -37.0 + 5.0  # 只污染第 1 天之外的日子
    ic_after = daily_rank_ic(pred, label2, dates)
    assert ic_before.iloc[0] == pytest.approx(ic_after.iloc[0], abs=1e-12)


def test_rank_ic_drops_nan_rows_and_matches_hand_computation():
    pred = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    label = np.array([1.0, np.nan, 3.0, 4.0, 5.0])
    dates = np.repeat(pd.Timestamp("2024-01-02"), 5)
    ic = daily_rank_ic(pred, label, dates)
    # 去掉 NaN 行后剩 [1, 3, 4, 5] vs [1, 3, 4, 5] ⇒ 完全同序 ⇒ IC = 1
    assert ic.iloc[0] == pytest.approx(1.0)


def test_constant_prediction_column_is_not_scored():
    """预测分当日常量 ⇒ IC 不可算（NaN），**不许**填 0 冒充「无信号」。"""
    pred = np.ones(10)
    label = np.arange(10, dtype=float)
    dates = np.repeat(pd.Timestamp("2024-01-02"), 10)
    ic = daily_rank_ic(pred, label, dates)
    assert np.isnan(ic.iloc[0])
    stats = ic_statistics(pred, label, dates)
    assert stats["n_days"] == 0
    assert np.isnan(stats["ic_mean"])
    assert np.isnan(stats["win_rate"])


# ------------------------------------------------------------- 汇总统计
def test_ic_statistics_positive_signal():
    pred, label, dates = _make("positive")
    stats = ic_statistics(pred, label, dates)
    assert stats["n_days"] == N_DAYS
    assert stats["ic_mean"] > 0.9
    assert stats["win_rate"] == pytest.approx(1.0)
    assert stats["ic_std"] > 0.0
    assert stats["icir"] > 0.0
    assert stats["icir_annualized"] == pytest.approx(stats["icir"] * np.sqrt(252.0))


def test_ic_statistics_negative_signal():
    pred, label, dates = _make("negative")
    stats = ic_statistics(pred, label, dates)
    assert stats["ic_mean"] < -0.9
    assert stats["win_rate"] == pytest.approx(0.0)
    assert stats["icir"] < 0.0


def test_ic_statistics_unrelated_signal_is_weak():
    pred, label, dates = _make("unrelated")
    stats = ic_statistics(pred, label, dates)
    assert abs(stats["ic_mean"]) < 0.2
    assert 0.0 < stats["win_rate"] < 1.0


def test_ic_statistics_single_day_has_no_std():
    """只有 1 个交易日 ⇒ 样本标准差/ICIR **无定义**（NaN），不许编造。"""
    pred, label, dates = _make("positive", n_days=1)
    stats = ic_statistics(pred, label, dates)
    assert stats["n_days"] == 1
    assert np.isnan(stats["ic_std"])
    assert np.isnan(stats["icir"])
    assert stats["win_rate"] == pytest.approx(1.0)


# ----------------------------------------------------------------- 十分组
def test_decile_group_means_are_exact():
    """20 个样本、10 组 ⇒ 每组 2 个；标签 0..19 ⇒ 组均值 0.5, 2.5, ..., 18.5。"""
    pred = np.arange(20, dtype=float)
    label = np.arange(20, dtype=float)
    dates = np.repeat(pd.Timestamp("2024-01-02"), 20)
    out = decile_analysis(pred, label, dates)
    expected = np.arange(10, dtype=float) * 2.0 + 0.5
    assert np.allclose(out["group_mean_return"].to_numpy(dtype=float), expected)
    assert out["monotonicity"] == pytest.approx(1.0)
    assert out["top_bottom"] == pytest.approx(18.0)
    assert out["n_days"] == 1


def test_decile_monotonicity_flips_with_sign():
    pred = np.arange(20, dtype=float)
    label = -np.arange(20, dtype=float)
    dates = np.repeat(pd.Timestamp("2024-01-02"), 20)
    out = decile_analysis(pred, label, dates)
    assert out["monotonicity"] == pytest.approx(-1.0)
    assert out["top_bottom"] == pytest.approx(-18.0)


def test_decile_monotonicity_on_realistic_signal():
    pred, label, dates = _make("positive")
    out = decile_analysis(pred, label, dates)
    assert out["n_days"] == N_DAYS
    assert out["monotonicity"] > 0.9
    assert out["top_bottom"] > 0.0


def test_decile_skips_days_with_too_few_samples():
    """当日有效样本 < 组数 ⇒ 该日不参与（不跨日借样本、不硬凑）。"""
    pred = np.concatenate([np.arange(20, dtype=float), np.arange(5, dtype=float)])
    label = np.concatenate([np.arange(20, dtype=float), np.arange(5, dtype=float)])
    dates = np.concatenate(
        [
            np.repeat(pd.Timestamp("2024-01-02"), 20),
            np.repeat(pd.Timestamp("2024-01-03"), 5),
        ]
    )
    out = decile_analysis(pred, label, dates)
    assert out["n_days"] == 1
    assert len(out["daily_group_return"]) == 1
    assert pd.Timestamp("2024-01-03") not in out["daily_group_return"].index


def test_decile_handles_nan_rows():
    pred = np.arange(20, dtype=float)
    label = np.arange(20, dtype=float)
    label[:3] = np.nan
    dates = np.repeat(pd.Timestamp("2024-01-02"), 20)
    out = decile_analysis(pred, label, dates)
    assert out["n_days"] == 1
    assert not out["group_mean_return"].isna().any()


def test_metrics_reject_misaligned_inputs():
    with pytest.raises(ValueError):
        daily_rank_ic(np.zeros(5), np.zeros(4), np.repeat(pd.Timestamp("2024-01-02"), 5))
    with pytest.raises(ValueError):
        daily_rank_ic(np.zeros(5), np.zeros(5), np.repeat(pd.Timestamp("2024-01-02"), 4))
