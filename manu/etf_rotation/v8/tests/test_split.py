"""v8 滚动前向切分单测：不重叠 / 隔离带 / 窗口长度 / 滚动推进 / 边界抛错。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

运行（服务器）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest \
        manu/etf_rotation/v8/tests/test_split.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from v8.config_v8 import EMBARGO_DAYS, H_DAYS, PREDICT_DAYS, TRAIN_DAYS  # noqa: E402
from v8.features.split import (  # noqa: E402
    InsufficientHistoryError,
    SplitValidationError,
    assert_no_overlap,
    walk_forward_splits,
)

N_DAYS = 800  # > 504 + 7 + 63 ⇒ 能切出多折


def _dates(n: int = N_DAYS) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(pd.bdate_range("2015-01-05", periods=n), name="date")


def _expected_fold_count(total: int, train: int, predict: int, embargo: int) -> int:
    n = 0
    k = 0
    while k * predict + train - 1 + embargo + predict <= total:
        n += 1
        k += 1
    return n


# --------------------------------------------------------------------- 形状与长度
def test_window_lengths_match_config():
    dates = _dates()
    splits = walk_forward_splits(dates)
    assert splits
    for train_idx, test_idx in splits:
        assert len(train_idx) == TRAIN_DAYS
        assert len(test_idx) == PREDICT_DAYS


def test_fold_count_matches_closed_form():
    dates = _dates()
    splits = walk_forward_splits(dates)
    assert len(splits) == _expected_fold_count(len(dates), TRAIN_DAYS, PREDICT_DAYS, EMBARGO_DAYS)


# --------------------------------------------------------------------- 不重叠 + 隔离带
def test_train_and_test_do_not_overlap_within_fold():
    dates = _dates()
    for train_idx, test_idx in walk_forward_splits(dates):
        assert np.intersect1d(train_idx, test_idx).size == 0


def test_embargo_gap_is_respected():
    """训练末 + embargo ≤ 测试首（取等号）。"""
    dates = _dates()
    for train_idx, test_idx in walk_forward_splits(dates):
        train_end = int(train_idx[-1])
        test_start = int(test_idx[0])
        assert train_end + EMBARGO_DAYS <= test_start
        assert train_end + EMBARGO_DAYS == test_start


def test_embargo_band_covers_training_label_horizon():
    """🔴 隔离带必须**恰好**覆盖训练集最后一天的标签信息窗口（T+1 … T+1+H）。

    ⇒ 训练标签不会偷看到测试期。
    """
    dates = _dates()
    for train_idx, test_idx in walk_forward_splits(dates):
        train_end = int(train_idx[-1])
        test_start = int(test_idx[0])
        label_horizon_end = train_end + 1 + H_DAYS  # 训练末日标签用到的最后一天
        assert label_horizon_end < test_start


# --------------------------------------------------------------------- 滚动推进
def test_rolling_advance():
    """训练窗按 predict 步长滑动；测试窗连续且互不重叠。"""
    dates = _dates()
    splits = walk_forward_splits(dates)
    for (tr0, te0), (tr1, te1) in zip(splits, splits[1:]):
        assert int(tr1[0]) == int(tr0[0]) + PREDICT_DAYS
        assert int(te1[0]) == int(te0[0]) + PREDICT_DAYS
        assert int(tr1[-1]) > int(tr0[-1])
    # 测试窗两两不重叠
    all_test = np.concatenate([te for _, te in splits])
    assert np.unique(all_test).size == all_test.size


def test_splits_are_increasing_in_time():
    dates = _dates()
    splits = walk_forward_splits(dates)
    starts = [int(te[0]) for _, te in splits]
    assert starts == sorted(starts)
    assert dates[splits[0][0][0]] < dates[splits[-1][1][-1]]


# --------------------------------------------------------------------- 校验器
def test_assert_no_overlap_passes_on_generated_splits():
    dates = _dates()
    splits = walk_forward_splits(dates)
    assert_no_overlap(splits, dates)  # 不抛错即通过


def test_assert_no_overlap_detects_overlap():
    dates = _dates()
    splits = walk_forward_splits(dates)
    train_idx, test_idx = splits[0]
    bad = [(np.append(train_idx, test_idx[:5]), test_idx)]
    with pytest.raises(SplitValidationError):
        assert_no_overlap(bad, dates)


def test_assert_no_overlap_detects_insufficient_embargo():
    dates = _dates()
    splits = walk_forward_splits(dates)
    train_idx, test_idx = splits[0]
    squeezed = (train_idx, train_idx[-10:] + 1)  # 测试首被拉到训练窗里
    with pytest.raises(SplitValidationError):
        assert_no_overlap([squeezed], dates)


def test_assert_no_overlap_rejects_empty_splits():
    dates = _dates()
    with pytest.raises(SplitValidationError):
        assert_no_overlap([], dates)


# --------------------------------------------------------------------- 边界（必须抛错）
def test_insufficient_history_raises():
    need = TRAIN_DAYS + EMBARGO_DAYS + PREDICT_DAYS - 1
    dates = _dates(need - 1)
    with pytest.raises(InsufficientHistoryError):
        walk_forward_splits(dates)
    # 刚好够切出一折 ⇒ 不抛错
    splits = walk_forward_splits(_dates(need))
    assert len(splits) == 1


def test_empty_dates_raises():
    with pytest.raises(InsufficientHistoryError):
        walk_forward_splits([])


def test_non_monotonic_dates_raise():
    dates = _dates(50)
    shuffled = list(dates)
    shuffled[0], shuffled[1] = shuffled[1], shuffled[0]
    with pytest.raises(ValueError):
        walk_forward_splits(shuffled)


def test_invalid_params_raise():
    dates = _dates(100)
    with pytest.raises(ValueError):
        walk_forward_splits(dates, train=0)
    with pytest.raises(ValueError):
        walk_forward_splits(dates, predict=0)
    with pytest.raises(ValueError):
        walk_forward_splits(dates, embargo=-1)


# --------------------------------------------------------------------- 可配置窗口
def test_custom_windows():
    dates = _dates(200)
    splits = walk_forward_splits(dates, train=20, predict=5, embargo=2)
    assert splits
    for train_idx, test_idx in splits:
        assert len(train_idx) == 20
        assert len(test_idx) == 5
        assert int(train_idx[-1]) + 2 == int(test_idx[0])
    assert_no_overlap(splits, dates, embargo=2)
