"""v8 中性化层单测：degraded 向量化等价性 / strict fail-closed / 三处披露 / 边界。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

运行（服务器）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest \
        manu/etf_rotation/v8/tests/test_neutralize.py -q
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from v8.data.mock_source import MockSource  # noqa: E402
from v8.features.factors import compute_factors  # noqa: E402
from v8.features.neutralize import (  # noqa: E402
    MissingNeutralizationData,
    NeutralizeDegradedWarning,
    _rank_zscore,
    neutralize,
)

SEED = 20261210
GOLDEN_PATH = Path(__file__).resolve().parent / "golden" / "neutralize_degraded_mock.json"
RTOL = 1e-12  # 黄金基准 / 参考实现 的相对误差上限
ATOL = 1e-15  # 近 0 值的绝对容差（rank z-score 量级 O(1)）


def _mock_panel(n_symbols: int = 20, n_days: int = 120) -> pd.DataFrame:
    """黄金基准同款面板：MockSource(20, 120, seed=20261210) 的完整 (日 × 标的) 网格。"""
    src = MockSource(n_symbols=n_symbols, n_days=n_days, seed=SEED)
    cal = src.calendar()
    return src.fetch_reindexed(src.symbols(), cal[0], cal[-1])


def _reference_degraded(frame: pd.DataFrame) -> pd.DataFrame:
    """degraded 口径的**参考实现**（逐日逐列 pandas 循环）——等价性基准。"""
    out = pd.DataFrame(np.nan, index=frame.index, columns=frame.columns, dtype=float)
    for _, sub in frame.groupby(level="date", sort=False):
        for col in frame.columns:
            y = sub[col].dropna()
            if y.empty:
                continue
            out.loc[y.index, col] = _rank_zscore(y - y.mean()).to_numpy()
    return out


def _max_rel_err(actual: np.ndarray, expected: np.ndarray) -> float:
    """最大相对误差（|expected| < 1 的位置按绝对误差看；NaN 位置由 mask 断言单独兜住）。"""
    a = np.asarray(actual, dtype=float)
    e = np.asarray(expected, dtype=float)
    both = np.isfinite(a) & np.isfinite(e)
    if not both.any():
        return 0.0
    diff = np.abs(a[both] - e[both])
    scale = np.maximum(np.abs(e[both]), 1.0)
    return float(np.max(diff / scale))


@pytest.fixture(scope="module")
def golden() -> dict:
    with GOLDEN_PATH.open(encoding="utf-8") as fh:
        return json.load(fh)


@pytest.fixture(scope="module")
def mock_factors() -> pd.DataFrame:
    return compute_factors(_mock_panel())


def test_golden_fixture_matches_vectorized_implementation(golden, mock_factors) -> None:
    """新实现必须与「改动前实现」产出的黄金基准逐值一致（相对误差 ≤ 1e-12 + NaN 位置一致）。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NeutralizeDegradedWarning)
        out = neutralize(mock_factors, mode="degraded")

    meta = golden["meta"]
    assert out.shape == (meta["n_rows"], meta["n_cols"])
    assert [str(c) for c in out.columns] == meta["factor_names"]

    # ① NaN 位置一致（整块 mask 的 md5；mask 全等 ⇔ 位置全等）
    values = out.to_numpy(dtype=float)
    mask = np.isnan(values)
    assert hashlib.md5(np.packbits(mask.ravel()).tobytes()).hexdigest() == meta["nan_mask_md5"]

    # ② 采样日期的全量数值：相对误差 ≤ 1e-12
    dates = [str(pd.Timestamp(d).date()) for d in out.index.get_level_values("date")]
    syms = [str(s) for s in out.index.get_level_values("symbol")]
    pos = {(d, s): i for i, (d, s) in enumerate(zip(dates, syms))}
    cols = [str(c) for c in out.columns]
    worst = 0.0
    for d, per_factor in golden["values_sampled"].items():
        for fac, expected_row in per_factor.items():
            j = cols.index(fac)
            for s, exp in zip(meta["symbols"], expected_row):
                act = values[pos[(d, s)], j]
                if exp is None:
                    assert np.isnan(act), f"{d}/{fac}: 期望 NaN，实际 {act}"
                    continue
                assert not np.isnan(act), f"{d}/{fac}: 期望 {exp}，实际 NaN"
                assert abs(act - exp) <= ATOL + RTOL * abs(exp), f"{d}/{fac}: {act} vs {exp}"
                worst = max(worst, _max_rel_err(np.array([act]), np.array([exp])))
    assert worst <= RTOL

    # ③ 逐列统计量（mean/std/min/max/n_nan）——粗口径，防整体偏移
    for j, fac in enumerate(out.columns):
        col = values[:, j]
        good = col[~np.isnan(col)]
        stat = golden["column_stats"][str(fac)]
        assert int(np.isnan(col).sum()) == stat["n_nan"]
        assert good.size == stat["n_rows"] - stat["n_nan"]
        assert abs(float(good.mean()) - stat["mean"]) <= 1e-9
        assert abs(float(good.std(ddof=0)) - stat["std_ddof0"]) <= 1e-9
        assert abs(float(good.min()) - stat["min"]) <= 1e-9
        assert abs(float(good.max()) - stat["max"]) <= 1e-9


def test_vectorized_equals_reference_on_full_panel(mock_factors) -> None:
    """整块向量实现 vs 逐日逐列参考实现：全量数值一致 + NaN 位置一致。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NeutralizeDegradedWarning)
        out = neutralize(mock_factors, mode="degraded")
    ref = _reference_degraded(mock_factors)

    a = out.to_numpy(dtype=float)
    e = ref.to_numpy(dtype=float)
    assert np.array_equal(np.isnan(a), np.isnan(e))
    assert _max_rel_err(a, e) <= RTOL


def test_strict_mode_fails_closed_without_data(mock_factors) -> None:
    """strict 缺行业/市值 ⇒ fail-closed 抛 MissingNeutralizationData（不许静默降级）。"""
    with pytest.raises(MissingNeutralizationData):
        neutralize(mock_factors, mode="strict")


def test_strict_mode_fails_closed_on_missing_symbol(mock_factors) -> None:
    """strict 下单个标的缺数据也要 fail-closed（不是整表都缺才报）。"""
    syms = sorted({str(s) for s in mock_factors.index.get_level_values("symbol")})
    ind = {s: f"ind{i % 3}" for i, s in enumerate(syms)}
    mc = {s: float(i) for i, s in enumerate(syms)}
    ind.pop(syms[0])
    with pytest.raises(MissingNeutralizationData):
        neutralize(mock_factors, industry_map=ind, log_mktcap=mc, mode="strict")


def test_strict_mode_residuals_when_data_complete() -> None:
    """strict 数据齐备 ⇒ 逐日截面回归残差（截距项被吸收 ⇒ 残差均值≈0）。"""
    dates = pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"])
    syms = [f"SH6000{i:02d}" for i in range(10)]
    idx = pd.MultiIndex.from_product([dates, syms], names=["date", "symbol"])
    frame = pd.DataFrame(
        {
            "f1": np.arange(len(idx), dtype=float) % 7,
            "f2": np.linspace(-1.0, 1.0, len(idx)),
        },
        index=idx,
    )
    ind = {s: f"ind{i % 2}" for i, s in enumerate(syms)}
    mc = {s: float(i) for i, s in enumerate(syms)}
    out = neutralize(frame, industry_map=ind, log_mktcap=mc, mode="strict")
    assert out.shape == frame.shape
    assert np.isfinite(out.to_numpy(dtype=float)).all()
    for _, sub in out.groupby(level="date", sort=False):
        assert abs(float(sub["f1"].mean())) < 1e-8


def test_degraded_disclosed_in_three_places(mock_factors, caplog) -> None:
    """降级必须三处披露：返回值 attrs + warnings.warn + logger.warning。"""
    with caplog.at_level(logging.WARNING), pytest.warns(NeutralizeDegradedWarning):
        out = neutralize(mock_factors, mode="degraded")
    report = out.attrs["neutralize_report"]
    assert report["degraded"] is True
    assert report["mode"] == "degraded"
    assert report["industry_applied"] is False
    assert report["log_mktcap_applied"] is False
    assert report["n_dates"] == mock_factors.index.get_level_values("date").nunique()
    assert report["reason"]
    assert any("中性化已降级" in rec.getMessage() for rec in caplog.records)


def test_edge_all_nan_column(mock_factors) -> None:
    """整列全 NaN ⇒ 输出整列 NaN（不许抛错、不许填 0）。"""
    frame = mock_factors.copy()
    frame["all_nan"] = np.nan
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NeutralizeDegradedWarning)
        out = neutralize(frame, mode="degraded")
    assert out["all_nan"].isna().all()
    assert out.drop(columns=["all_nan"]).notna().sum().sum() > 0


def test_edge_single_day_single_symbol() -> None:
    """单日单标的 ⇒ 截面标准差为 0 ⇒ 该 (日, 列) 整列 NaN（与旧口径一致）。"""
    idx = pd.MultiIndex.from_product([pd.to_datetime(["2026-01-05"]), ["SH600001"]], names=["date", "symbol"])
    frame = pd.DataFrame({"f1": [1.0]}, index=idx)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NeutralizeDegradedWarning)
        out = neutralize(frame, mode="degraded")
    assert out["f1"].isna().all()


def test_edge_infinite_value_matches_reference() -> None:
    """含 inf ⇒ 去均值后变 NaN ⇒ 该 (日, 列) 整列 NaN；与参考实现一致。"""
    dates = pd.to_datetime(["2026-01-05", "2026-01-06"])
    syms = ["SH600001", "SH600002", "SH600003"]
    idx = pd.MultiIndex.from_product([dates, syms], names=["date", "symbol"])
    frame = pd.DataFrame(
        {"with_inf": np.array([1.0, 2.0, np.inf, 4.0, 5.0, 6.0]), "clean": np.arange(6, dtype=float)},
        index=idx,
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NeutralizeDegradedWarning)
        out = neutralize(frame, mode="degraded")
    ref = _reference_degraded(frame)
    a = out.to_numpy(dtype=float)
    e = ref.to_numpy(dtype=float)
    assert np.array_equal(np.isnan(a), np.isnan(e))
    assert _max_rel_err(a, e) <= RTOL
    # inf 落在第一天的第三只 ⇒ 第一天该列整体 NaN（去均值 ⇒ NaN ⇒ 秩全空）
    day1 = out.loc[(pd.Timestamp("2026-01-05"), slice(None)), "with_inf"]
    day2 = out.loc[(pd.Timestamp("2026-01-06"), slice(None)), "with_inf"]
    assert day1.isna().all()
    # 第二天没有 inf ⇒ 正常输出（说明 inf 只污染所在截面，不牵连其它截面）
    assert day2.notna().all()
    assert out.loc[(pd.Timestamp("2026-01-06"), slice(None)), "clean"].notna().all()


def test_public_api_unchanged() -> None:
    """公开 API / 异常类 / 返回类型不许变。"""
    sig = inspect.signature(neutralize)
    assert list(sig.parameters) == ["factor_df", "industry_map", "log_mktcap", "mode"]
    assert sig.parameters["mode"].default == "strict"
    assert sig.parameters["industry_map"].default is None
    assert sig.parameters["log_mktcap"].default is None
    assert issubclass(MissingNeutralizationData, RuntimeError)
    assert issubclass(NeutralizeDegradedWarning, UserWarning)


def test_series_input_returns_series(mock_factors) -> None:
    """Series 输入 ⇒ Series 输出（单因子口径不变）。"""
    s = mock_factors.iloc[:, 0]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NeutralizeDegradedWarning)
        out = neutralize(s, mode="degraded")
    assert isinstance(out, pd.Series)
    assert out.index.equals(s.index)
    assert out.attrs["neutralize_report"]["degraded"] is True
