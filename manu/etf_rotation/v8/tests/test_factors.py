"""v8 因子层单测：数量/形态/PIT 安全性/跨 symbol 隔离。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

运行（服务器）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest \
        manu/etf_rotation/v8/tests/test_factors.py -q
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
from v8.features.factors import FACTORS, compute_factors, feature_nan_gate  # noqa: E402
from v8.features.neutralize import (  # noqa: E402
    MissingNeutralizationData,
    NeutralizeDegradedWarning,
    neutralize,
)

SEED = 20261210
N_SYMBOLS = 24
N_DAYS = 260
CUT_POS = 180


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


@pytest.fixture(scope="module")
def src() -> MockSource:
    return _mock()


@pytest.fixture(scope="module")
def panel(src) -> pd.DataFrame:
    return _panel(src)


@pytest.fixture(scope="module")
def factors(panel) -> pd.DataFrame:
    return compute_factors(panel)


# ------------------------------------------------------------------ 注册表
def test_factor_count_in_range():
    assert 20 <= len(FACTORS) <= 30, f"因子数 {len(FACTORS)} 不在 [20, 30]"
    assert len(set(FACTORS)) == len(FACTORS)


def test_factor_specs_are_documented():
    for name, spec in FACTORS.items():
        assert spec.name == name
        assert spec.formula and len(spec.formula) > 5, f"{name} 缺公式说明"
        assert spec.family
        assert isinstance(spec.cross_sectional, bool)


def test_feature_nan_gate_modes():
    frame = pd.DataFrame(
        {
            "vol_60": [np.nan, np.nan, 1.0],
            "ivol_60": [np.nan, 2.0, 3.0],
            "mom_20": [4.0, np.nan, 5.0],
        }
    )
    keep, bad = feature_nan_gate(frame, "none")
    assert keep.tolist() == [True, True, True] and not bad.any()
    keep, bad = feature_nan_gate(frame, "all_60d")
    assert keep.tolist() == [False, True, True] and bad.tolist() == [True, False, False]
    keep, bad = feature_nan_gate(frame, "any")
    assert keep.tolist() == [False, False, True] and bad.tolist() == [True, True, False]
    keep, bad = feature_nan_gate(frame, "assert_only")
    assert keep.tolist() == [True, True, True] and bad.tolist() == [True, False, False]
    with pytest.raises(ValueError, match="未知 feature_nan_gate"):
        feature_nan_gate(frame, "bad")
    with pytest.raises(ValueError, match="不含任何 60 日因子列"):
        feature_nan_gate(pd.DataFrame({"mom_20": [1.0]}), "all_60d")


def test_only_one_cross_sectional_factor():
    """截面依赖只允许 `ivol_60`（市场收益 = 同日截面均值），其余因子必须逐 symbol 独立。"""
    xs = [n for n, s in FACTORS.items() if s.cross_sectional]
    assert xs == ["ivol_60"], xs


def test_factors_do_not_need_forbidden_fields(panel):
    """`$change` / `$adjclose` 被禁用 ⇒ 面板去掉这两列也要能算。"""
    slim = panel.drop(columns=[c for c in ("change", "adjclose") if c in panel.columns])
    out = compute_factors(slim)
    assert out.shape == (panel.shape[0], len(FACTORS))


# ------------------------------------------------------------------ 形态
def test_output_index_matches_panel(panel, factors):
    assert list(factors.index) == list(panel.index)
    assert list(factors.columns) == list(FACTORS)


def test_no_inf_and_no_all_nan_columns(factors):
    for col in factors.columns:
        v = factors[col].to_numpy(dtype=float)
        assert not np.isinf(v).any(), f"{col} 含 inf"
        assert not np.isnan(v).all(), f"{col} 全 NaN"


def test_coverage_is_reasonable(factors):
    """每个因子的有效覆盖率不得低于 5%（防 NaN 爆炸）。"""
    for col in factors.columns:
        valid = factors[col].notna().mean()
        assert valid >= 0.05, f"{col} 覆盖率仅 {valid:.3%}"


def test_values_are_finite_where_valid(factors):
    for col in factors.columns:
        v = factors[col].dropna().to_numpy(dtype=float)
        assert np.isfinite(v).all(), f"{col} 含非有限值"


# ------------------------------------------------------------ PIT 安全性
def test_factors_are_pit_safe_after_poison(panel, src, factors):
    """篡改 T 之后的全部行情 ⇒ T 日（含）之前的因子矩阵必须逐字节不变。"""
    cutoff = src.calendar()[CUT_POS]
    poisoned = compute_factors(
        _panel(PoisonAfterDate(src, cutoff=cutoff), symbols=src.symbols())
    )
    mask = factors.index.get_level_values("date") <= cutoff
    assert _bytes(factors.loc[mask].to_numpy(dtype=float)) == _bytes(
        poisoned.loc[mask].to_numpy(dtype=float)
    )
    # 反向：T 之后必须确实变了（否则上面的相等是假阳性）
    assert _bytes(factors.loc[~mask].to_numpy(dtype=float)) != _bytes(
        poisoned.loc[~mask].to_numpy(dtype=float)
    )


# ------------------------------------------------------- 跨 symbol 隔离性
def test_no_cross_symbol_leak_for_pure_factors(panel, factors):
    """破坏 A 标的的数据 ⇒ B 标的的**纯因子**必须逐字节不变。"""
    sym_a, sym_b = panel.index.get_level_values("symbol").unique()[:2]
    corrupted = panel.copy()
    dates = corrupted.index.get_level_values("date")
    syms = corrupted.index.get_level_values("symbol")
    mask = (syms == sym_a) & (dates > dates.max() - np.timedelta64(40, "D"))
    rng = np.random.RandomState(7)
    mult = rng.uniform(0.5, 2.0, size=int(mask.sum()))
    cols = ["open", "high", "low", "close", "volume", "amount"]
    corrupted.loc[mask, cols] = corrupted.loc[mask, cols].to_numpy(dtype=float) * mult[:, None]
    out = compute_factors(corrupted)

    b_clean = factors.xs(sym_b, level="symbol")
    b_dirty = out.xs(sym_b, level="symbol")
    for name, spec in FACTORS.items():
        if spec.cross_sectional:
            continue
        assert _bytes(b_clean[name].to_numpy(dtype=float)) == _bytes(
            b_dirty[name].to_numpy(dtype=float)
        ), f"{name} 跨 symbol 串了"


def test_cross_sectional_factor_does_depend_on_peers(panel, factors):
    """`ivol_60` 按构造依赖截面均值 ⇒ 破坏 A 标的必然改变 B 标的的 ivol_60。"""
    sym_a, sym_b = panel.index.get_level_values("symbol").unique()[:2]
    corrupted = panel.copy()
    dates = corrupted.index.get_level_values("date")
    syms = corrupted.index.get_level_values("symbol")
    mask = (syms == sym_a) & (dates > dates.max() - np.timedelta64(40, "D"))
    rng = np.random.RandomState(7)
    mult = rng.uniform(0.5, 2.0, size=int(mask.sum()))
    cols = ["open", "high", "low", "close", "volume", "amount"]
    corrupted.loc[mask, cols] = corrupted.loc[mask, cols].to_numpy(dtype=float) * mult[:, None]
    out = compute_factors(corrupted)
    a = factors.xs(sym_b, level="symbol")["ivol_60"].to_numpy(dtype=float)
    b = out.xs(sym_b, level="symbol")["ivol_60"].to_numpy(dtype=float)
    assert _bytes(a) != _bytes(b), "ivol_60 未随截面均值变化 ⇒ 口径可能没按定义实现"


# --------------------------------------------------------------- 选择性因子
def test_subset_of_factors(panel):
    out = compute_factors(panel, factors=["mom_5", "vol_20"])
    assert list(out.columns) == ["mom_5", "vol_20"]


def test_unknown_factor_raises(panel):
    with pytest.raises(KeyError):
        compute_factors(panel, factors=["no_such_factor"])


# ------------------------------------------------------------ 中性化契约
def _toy_factor_frame():
    """构造「行业效应 + 市值效应」明确的截面 ⇒ 中性化后应当被吃掉。"""
    dates = pd.to_datetime(["2024-01-02", "2024-01-03"])
    symbols = [f"S{i:02d}" for i in range(12)]
    ind = {s: f"IND{i % 3}" for i, s in enumerate(symbols)}
    mc = {s: float(i) for i, s in enumerate(symbols)}
    rows = []
    for d in dates:
        for i, s in enumerate(symbols):
            # 行业效应 + 市值效应 + 一个**不可被回归解释**的非线性项（否则残差恒为 0，
            # 只能验证数值噪声、验证不了正交性）
            base = 3.0 * (ind[s] == "IND0") + 0.5 * mc[s] + 0.37 * float(np.sin(i * 1.7))
            rows.append((d, s, base, base + 0.01 * i))
    df = pd.DataFrame(rows, columns=["date", "symbol", "f1", "f2"])
    idx = pd.MultiIndex.from_frame(df[["date", "symbol"]])
    return df.set_index(idx)[["f1", "f2"]], ind, mc


def test_neutralize_strict_fails_closed_without_data():
    frame, _, _ = _toy_factor_frame()
    with pytest.raises(MissingNeutralizationData):
        neutralize(frame, industry_map=None, log_mktcap=None, mode="strict")
    with pytest.raises(MissingNeutralizationData):
        neutralize(frame, industry_map={"S00": "IND0"}, log_mktcap=None, mode="strict")


def test_neutralize_strict_removes_industry_and_size_exposure():
    frame, ind, mc = _toy_factor_frame()
    out = neutralize(frame, industry_map=ind, log_mktcap=mc, mode="strict")
    rep = out.attrs["neutralize_report"]
    assert rep["mode"] == "strict" and rep["degraded"] is False
    assert rep["industry_applied"] and rep["log_mktcap_applied"]
    for d, sub in out.groupby(level="date"):
        vals = sub["f1"].to_numpy(dtype=float)
        assert np.abs(vals).max() > 1e-6, f"{d} 残差恒为 0 ⇒ 回归没跑"
        assert abs(vals.mean()) < 1e-8, f"{d} 残差未去均值"
        x = np.array([mc[s] for s in sub.index.get_level_values("symbol")], dtype=float)
        corr = np.corrcoef(x, vals)[0, 1]
        assert abs(corr) < 1e-8, f"{d} 残差仍带市值暴露 corr={corr}"
        syms = [str(s) for s in sub.index.get_level_values("symbol")]
        for g in sorted(set(ind.values())):
            gm = vals[[i for i, s in enumerate(syms) if ind[s] == g]]
            assert abs(gm.mean()) < 1e-8, f"{d} 行业 {g} 的残差均值不为 0"


def test_neutralize_degraded_discloses_explicitly():
    frame, _, _ = _toy_factor_frame()
    with pytest.warns(NeutralizeDegradedWarning):
        out = neutralize(frame, industry_map=None, log_mktcap=None, mode="degraded")
    rep = out.attrs["neutralize_report"]
    assert rep["mode"] == "degraded"
    assert rep["degraded"] is True
    assert rep["industry_applied"] is False and rep["log_mktcap_applied"] is False
    assert rep["reason"] and "降级" in rep["reason"]
    for d, sub in out.groupby(level="date"):
        vals = sub["f1"].to_numpy(dtype=float)
        assert abs(vals.mean()) < 1e-9, f"{d} 降级输出未做截面去均值"


def test_neutralize_rejects_unknown_mode():
    frame, _, _ = _toy_factor_frame()
    with pytest.raises(ValueError):
        neutralize(frame, mode="whatever")
