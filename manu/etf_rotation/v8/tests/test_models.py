"""v8 模型层单测：Ridge / LightGBM / Bagging 的 fit-predict / 可复现 / **零泄漏**。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

零泄漏门禁的形状（与 `tests/test_leakage.py` 同源思路）：
  1. **正例**：训练窗固定 ⇒ 污染**测试窗之后**的数据 ⇒ 测试窗预测**逐字节不变**
     （若模型/标准化偷偷用了「训练窗以外」的任何数据，这里必然报警）；
  2. **反例**：污染**训练窗之内**的数据 ⇒ 预测**必须变**（否则门禁是空转的）；
  3. **标准化统计来自训练窗**：改测试窗数值 ⇒ 训练窗内的标准化结果逐字节不变。

运行（服务器）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest \
        manu/etf_rotation/v8/tests/test_models.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from v8.data.mock_source import MockSource  # noqa: E402
from v8.data.poison import PoisonAfterDate  # noqa: E402
from v8.features.factors import compute_factors  # noqa: E402
from v8.features.label import build_labels  # noqa: E402
from v8.features.split import walk_forward_splits  # noqa: E402
from v8.models import (  # noqa: E402
    BaggedModel,
    CrossSectionalStandardizer,
    GBDTModel,
    RidgeModel,
)

SEED = 20261210
N_SYMBOLS = 20
N_DAYS = 260
TRAIN_DAYS = 150
PREDICT_DAYS = 30
EMBARGO_DAYS = 7


def _panel(src: MockSource) -> pd.DataFrame:
    cal = src.calendar()
    return src.fetch_reindexed(src.symbols(), cal[0], cal[-1])


def _take(obj, dates):
    mask = obj.index.get_level_values("date").isin(pd.DatetimeIndex(dates))
    return obj.loc[mask]


def _row_dates(frame) -> np.ndarray:
    """逐样本的日期数组（长度 = 行数；模型 API 的 `dates` 口径）。"""
    return frame.index.get_level_values("date").to_numpy()


@pytest.fixture(scope="module")
def src() -> MockSource:
    return MockSource(n_symbols=N_SYMBOLS, n_days=N_DAYS, seed=SEED)


@pytest.fixture(scope="module")
def data(src):
    """(panel, factors, labels, train_dates, test_dates)。"""
    cal = src.calendar()
    panel = _panel(src)
    factors = compute_factors(panel)
    labels = build_labels(panel)
    train_idx, test_idx = walk_forward_splits(cal, train=TRAIN_DAYS, predict=PREDICT_DAYS, embargo=EMBARGO_DAYS)[0]
    return panel, factors, labels, cal[train_idx], cal[test_idx]


def _factories():
    """三个模型族（同一套训练/测试数据上跑同一组断言）。"""
    return {
        "ridge": lambda: RidgeModel(alpha=10.0),
        "gbdt": lambda: GBDTModel(seed=SEED, n_estimators=120),
        "bagging": lambda: BaggedModel(lambda s: GBDTModel(seed=s, n_estimators=60), seeds=(0, 1, 2)),
    }


# ------------------------------------------------------------- fit / predict
@pytest.mark.parametrize("name", ["ridge", "gbdt", "bagging"])
def test_fit_predict_shape_and_finite(data, name):
    _, factors, labels, train_dates, test_dates = data
    x_train = _take(factors, train_dates)
    y_train = _take(labels, train_dates)
    x_test = _take(factors, test_dates)
    model = _factories()[name]().fit(x_train, y_train, _row_dates(x_train))
    pred = model.predict(x_test)
    assert isinstance(pred, np.ndarray)
    assert pred.shape == (len(x_test),)
    assert pred.dtype == np.float64
    assert np.isfinite(pred).all()


@pytest.mark.parametrize("name", ["ridge", "gbdt", "bagging"])
def test_predictions_are_reproducible(data, name):
    """同种子两次拟合 ⇒ 预测**逐字节**一致。"""
    _, factors, labels, train_dates, test_dates = data
    x_train = _take(factors, train_dates)
    y_train = _take(labels, train_dates)
    x_test = _take(factors, test_dates)
    first = _factories()[name]().fit(x_train, y_train, _row_dates(x_train)).predict(x_test)
    second = _factories()[name]().fit(x_train, y_train, _row_dates(x_train)).predict(x_test)
    assert first.tobytes() == second.tobytes()


def test_ridge_learns_a_linear_relation():
    """Ridge 在**线性可分**的合成关系上必须学到（防「拟合了但没学」的假实现）。"""
    rng = np.random.RandomState(SEED)
    n, p = 600, 3
    x = rng.normal(size=(n, p))
    w = np.array([1.0, -2.0, 0.5])
    y = x @ w + rng.normal(0.0, 0.01, n)
    dates = np.repeat(pd.Timestamp("2024-01-02"), n)
    model = RidgeModel(alpha=1e-6).fit(x, y, dates)
    pred = model.predict(x)
    assert float(np.corrcoef(pred, y)[0, 1]) > 0.99


def test_gbdt_lambdarank_path_runs(data):
    """lambdarank 分支：标签逐日分档 + 按日分组 ⇒ 能 fit / predict 且可复现。"""
    _, factors, labels, train_dates, test_dates = data
    x_train = _take(factors, train_dates)
    y_train = _take(labels, train_dates)
    x_test = _take(factors, test_dates)
    model = GBDTModel(objective="lambdarank", seed=SEED, n_estimators=60).fit(x_train, y_train, _row_dates(x_train))
    pred = model.predict(x_test)
    assert pred.shape == (len(x_test),)
    assert np.isfinite(pred).all()


def test_bagging_equals_mean_of_submodels(data):
    """Bagging 的预测 = 各子模型预测的算术平均。"""
    _, factors, labels, train_dates, test_dates = data
    x_train = _take(factors, train_dates)
    y_train = _take(labels, train_dates)
    x_test = _take(factors, test_dates)
    seeds = (0, 1, 2)
    subs = [GBDTModel(seed=s, n_estimators=60).fit(x_train, y_train, _row_dates(x_train)) for s in seeds]
    bagged = BaggedModel(lambda s: GBDTModel(seed=s, n_estimators=60), seeds=seeds)
    bagged.fit(x_train, y_train, _row_dates(x_train))
    expected = np.mean([m.predict(x_test) for m in subs], axis=0)
    assert np.allclose(bagged.predict(x_test), expected, rtol=0.0, atol=1e-12)


# ----------------------------------------------------------------- 零泄漏
@pytest.mark.parametrize("name", ["ridge", "gbdt", "bagging"])
def test_poison_after_test_window_keeps_test_predictions_identical(src, data, name):
    """正例：污染**测试窗之后**的数据 ⇒ 测试窗预测逐字节不变。"""
    _, factors, labels, train_dates, test_dates = data
    x_train = _take(factors, train_dates)
    y_train = _take(labels, train_dates)
    x_test = _take(factors, test_dates)

    cal = src.calendar()
    poisoned_panel = PoisonAfterDate(src, cutoff=test_dates[-1]).fetch_reindexed(src.symbols(), cal[0], cal[-1])
    pf = compute_factors(poisoned_panel)
    pl = build_labels(poisoned_panel)

    clean_pred = _factories()[name]().fit(x_train, y_train, _row_dates(x_train)).predict(x_test)
    dirty_pred = (
        _factories()[name]()
        .fit(_take(pf, train_dates), _take(pl, train_dates), _row_dates(_take(pf, train_dates)))
        .predict(_take(pf, test_dates))
    )
    assert clean_pred.tobytes() == dirty_pred.tobytes()


@pytest.mark.parametrize("name", ["ridge", "gbdt"])
def test_poison_inside_training_window_changes_predictions(src, data, name):
    """反例：污染**训练窗之内**的数据 ⇒ 预测必须变（否则上面的门禁是空转的）。"""
    _, factors, labels, train_dates, test_dates = data
    x_train = _take(factors, train_dates)
    y_train = _take(labels, train_dates)
    x_test = _take(factors, test_dates)

    cal = src.calendar()
    cutoff = train_dates[len(train_dates) // 2]
    poisoned_panel = PoisonAfterDate(src, cutoff=cutoff).fetch_reindexed(src.symbols(), cal[0], cal[-1])
    pf = compute_factors(poisoned_panel)
    pl = build_labels(poisoned_panel)

    clean_pred = _factories()[name]().fit(x_train, y_train, _row_dates(x_train)).predict(x_test)
    dirty_pred = (
        _factories()[name]()
        .fit(_take(pf, train_dates), _take(pl, train_dates), _row_dates(_take(pf, train_dates)))
        .predict(_take(pf, test_dates))
    )
    assert clean_pred.tobytes() != dirty_pred.tobytes()


def test_standardization_statistics_come_from_training_window(data):
    """改测试窗数值 ⇒ **训练窗内**的标准化结果逐字节不变（统计量只来自训练窗）。"""
    _, factors, labels, train_dates, test_dates = data
    x_train = _take(factors, train_dates)
    x_test = _take(factors, test_dates)
    std = CrossSectionalStandardizer().fit(x_train, _row_dates(x_train))
    center_before, scale_before = std.center_.copy(), std.scale_.copy()
    before = std.transform(x_train)

    scaled_test = x_test * 100.0
    std_after = CrossSectionalStandardizer().fit(x_train, _row_dates(x_train))
    assert np.array_equal(center_before, std_after.center_)
    assert np.array_equal(scale_before, std_after.scale_)
    assert before.tobytes() == std_after.transform(x_train).tobytes()
    # 测试窗被放大 100 倍 ⇒ 其标准化结果**必须**变（否则说明标准化根本没生效）
    assert not np.allclose(std.transform(x_test), std_after.transform(scaled_test))


def test_standardization_parameters_react_to_training_window_only(data):
    """反例：训练窗内的数值改了 ⇒ 标准化参数必须跟着改（证明参数确实来自训练窗）。"""
    _, factors, labels, train_dates, test_dates = data
    x_train = _take(factors, train_dates)
    std = CrossSectionalStandardizer().fit(x_train, _row_dates(x_train))
    scaled = x_train * 100.0
    std2 = CrossSectionalStandardizer().fit(scaled, _row_dates(scaled))
    assert not np.allclose(std.center_, std2.center_)
    assert not np.allclose(std.scale_, std2.scale_)


# ------------------------------------------------------------------- 契约
def test_predict_before_fit_raises():
    with pytest.raises(RuntimeError):
        RidgeModel().predict(np.zeros((3, 2)))
    with pytest.raises(RuntimeError):
        GBDTModel().predict(np.zeros((3, 2)))
    with pytest.raises(RuntimeError):
        BaggedModel(lambda s: RidgeModel()).predict(np.zeros((3, 2)))


def test_fit_without_dates_raises():
    with pytest.raises(ValueError):
        RidgeModel().fit(np.zeros((5, 2)), np.zeros(5))


def test_misaligned_y_raises(data):
    _, factors, labels, train_dates, _ = data
    x_train = _take(factors, train_dates)
    with pytest.raises(ValueError):
        RidgeModel().fit(x_train, _take(labels, train_dates).to_numpy()[:-1], train_dates)
