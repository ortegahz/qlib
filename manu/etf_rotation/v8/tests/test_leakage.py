"""v8 零泄漏门禁（Phase 1 核心）：T 之后的行情被任意篡改 ⇒ T 日（含）之前的
特征矩阵 / 预测分数必须**逐字节一致**。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

方法
----
1. 固定种子抽取若干历史截面日 T；
2. 干净源算一遍因子，`PoisonAfterDate(src, cutoff=T)`（把 date > T 的全部行情打成垃圾值）
   再算一遍；
3. 取 date ≤ T 的行，`to_numpy(dtype=float).tobytes()` **逐字节比较**；
4. 反向断言 date > T 的部分**确实变了**（否则「相等」可能是假阳性）。

运行（服务器）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest \
        manu/etf_rotation/v8/tests/test_leakage.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from v8.data.mock_source import MockSource  # noqa: E402
from v8.data.poison import PoisonAfterDate  # noqa: E402
from v8.features.factors import FACTORS, compute_factors  # noqa: E402

SEED = 20261210
N_SYMBOLS = 20
N_DAYS = 260
CUT_POSITIONS = (120, 165, 200)

ScoreFn = Callable[[pd.DataFrame], np.ndarray]


def _mock() -> MockSource:
    return MockSource(n_symbols=N_SYMBOLS, n_days=N_DAYS, seed=SEED)


def _panel(src, symbols=None) -> pd.DataFrame:
    # `PoisonAfterDate` 只是 DataSource 包装器，没有 `symbols()` ⇒ 显式传入标的列表
    cal = src.calendar()
    if symbols is None:
        symbols = src.symbols()
    return src.fetch_reindexed(symbols, cal[0], cal[-1])


def _bytes(arr) -> bytes:
    return np.asarray(arr, dtype=float).tobytes()


def default_score_fn(factors: pd.DataFrame) -> np.ndarray:
    """Phase 2 的模型分数入口占位：把最后一列做截面 z 分后压成一行向量。

    Phase 1 只用它验证「分数同样不泄漏」；Phase 2 换成真模型分数即可复用同一门禁。
    """
    last = factors.iloc[:, -1].to_numpy(dtype=float)
    mu = np.nanmean(last)
    sd = np.nanstd(last)
    if not np.isfinite(sd) or sd == 0:
        return np.zeros_like(last)
    return (last - mu) / sd


def assert_no_future_leakage(
    clean: pd.DataFrame,
    poisoned: pd.DataFrame,
    cutoff: pd.Timestamp,
    score_fn: ScoreFn | None = None,
) -> None:
    """≤cutoff 的特征（及可选的分数）必须逐字节一致；>cutoff 必须发生变化。"""
    assert clean.shape == poisoned.shape
    assert list(clean.columns) == list(poisoned.columns)
    mask = clean.index.get_level_values("date") <= cutoff
    assert mask.any() and (~mask).any(), "cutoff 必须把样本切成两段"

    a = clean.loc[mask].to_numpy(dtype=float)
    b = poisoned.loc[mask].to_numpy(dtype=float)
    assert _bytes(a) == _bytes(b), f"≤{cutoff.date()} 的特征矩阵被未来数据污染了"

    if score_fn is not None:
        sa = np.asarray(score_fn(clean.loc[mask]), dtype=float)
        sb = np.asarray(score_fn(poisoned.loc[mask]), dtype=float)
        assert _bytes(sa) == _bytes(sb), f"≤{cutoff.date()} 的预测分数被未来数据污染了"

    # 污染必须真的生效（防止上面「相等」是假阳性）
    assert _bytes(clean.loc[~mask].to_numpy(dtype=float)) != _bytes(
        poisoned.loc[~mask].to_numpy(dtype=float)
    ), "投毒没有生效 ⇒ 泄漏测试无效"


@pytest.fixture(scope="module")
def src() -> MockSource:
    return _mock()


@pytest.mark.parametrize("cut_pos", CUT_POSITIONS)
def test_no_future_leakage_features(src, cut_pos):
    cutoff = src.calendar()[cut_pos]
    syms = src.symbols()
    clean = compute_factors(_panel(src, symbols=syms))
    poisoned = compute_factors(_panel(PoisonAfterDate(src, cutoff=cutoff), symbols=syms))
    assert_no_future_leakage(clean, poisoned, cutoff)


@pytest.mark.parametrize("cut_pos", CUT_POSITIONS)
def test_no_future_leakage_with_score_hook(src, cut_pos):
    """带分数 hook 的门禁（Phase 2 直接复用）。"""
    cutoff = src.calendar()[cut_pos]
    syms = src.symbols()
    clean = compute_factors(_panel(src, symbols=syms))
    poisoned = compute_factors(_panel(PoisonAfterDate(src, cutoff=cutoff), symbols=syms))
    assert_no_future_leakage(clean, poisoned, cutoff, score_fn=default_score_fn)


def test_poison_only_touches_rows_after_cutoff(src):
    """投毒器本身的自检：≤cutoff 的原始行情必须逐字节不变。"""
    cutoff = src.calendar()[150]
    syms = src.symbols()
    clean = _panel(src, symbols=syms)
    poisoned = _panel(PoisonAfterDate(src, cutoff=cutoff), symbols=syms)
    mask = clean.index.get_level_values("date") <= cutoff
    assert _bytes(clean.loc[mask].to_numpy(dtype=float)) == _bytes(
        poisoned.loc[mask].to_numpy(dtype=float)
    )
    assert _bytes(clean.loc[~mask].to_numpy(dtype=float)) != _bytes(
        poisoned.loc[~mask].to_numpy(dtype=float)
    )


def test_all_factors_are_covered_by_the_gate(src):
    """门禁必须覆盖**全部**注册因子（漏一个就等于没测）。"""
    cutoff = src.calendar()[165]
    syms = src.symbols()
    clean = compute_factors(_panel(src, symbols=syms))
    poisoned = compute_factors(_panel(PoisonAfterDate(src, cutoff=cutoff), symbols=syms))
    assert set(clean.columns) == set(FACTORS)
    mask = clean.index.get_level_values("date") <= cutoff
    for col in FACTORS:
        a = clean.loc[mask, col].to_numpy(dtype=float)
        b = poisoned.loc[mask, col].to_numpy(dtype=float)
        assert _bytes(a) == _bytes(b), f"因子 {col} 泄漏"


def test_leakage_gate_is_not_vacuous(src):
    """反例自检：把「未来」换成「全部」污染 ⇒ 门禁必须报警（否则测试无意义）。

    做法：cutoff 取**第一天之前** ⇒ 整个样本都被篡改 ⇒ ≤cutoff 的因子必须变化。
    """
    cutoff = src.calendar()[165]
    syms = src.symbols()
    clean = compute_factors(_panel(src, symbols=syms))
    poisoned = compute_factors(
        _panel(
            PoisonAfterDate(
                src, cutoff=src.calendar()[0].to_datetime64() - np.timedelta64(1, "D")
            ),
            symbols=syms,
        )
    )
    mask = clean.index.get_level_values("date") <= cutoff
    assert _bytes(clean.loc[mask].to_numpy(dtype=float)) != _bytes(
        poisoned.loc[mask].to_numpy(dtype=float)
    )
