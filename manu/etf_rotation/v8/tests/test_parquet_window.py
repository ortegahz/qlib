"""窗口读（parquet 谓词下推）等价性单测：**下推路径必须与「整片读 + 内存过滤」逐位一致**。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

背景：窗口化训练每折只读 `[训练首, 测试末]`，旧实现是「整片读 parquet → 内存过滤」，
全市场每折要解码 ~9 GB。改成 pyarrow 谓词下推（配合小 row group）后实测 11.7× 加速，
但**加速不许换口径** ⇒ 本文件把「逐位一致」钉死（index / 数值 / NaN 掩码全等）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.data.mock_source import MockSource  # noqa: E402
from v8.features.chunked import (  # noqa: E402
    DEFAULT_ROW_GROUP_SIZE,
    _date_index_column,
    read_features,
    read_meta,
    write_features_chunked,
)

SEED = 20261210


def _panel(n_symbols: int = 20, n_days: int = 200):
    src = MockSource(n_symbols=n_symbols, n_days=n_days, seed=SEED)
    cal = pd.DatetimeIndex(src.calendar())
    symbols = sorted(src.instruments()["symbol"].astype(str).tolist())
    return src.fetch_reindexed(symbols, cal[0], cal[-1])


def _meta(panel: pd.DataFrame) -> pd.DataFrame:
    m = panel[["close"]].copy()
    m["factor"] = 1.0
    m["tradable"] = True
    return m


def test_default_row_group_size_is_small_enough_for_pushdown():
    assert 0 < DEFAULT_ROW_GROUP_SIZE <= 250_000


def test_date_index_column_resolved_from_metadata(tmp_path):
    panel = _panel(n_symbols=8, n_days=120)
    manifest = write_features_chunked(panel, tmp_path, h=5, symbol_chunk=4, row_group_size=500)
    f_path = tmp_path / manifest["files"][0]["factors_file"]
    col = _date_index_column(f_path)
    assert col is not None
    import pyarrow.parquet as pq

    assert col in set(pq.ParquetFile(f_path).schema_arrow.names)


def test_row_group_size_applied_and_recorded(tmp_path):
    # 单片行数必须 **远大于** row_group_size，否则只会写出 1 个 row group（推不动下推）
    panel = _panel(n_symbols=20, n_days=200)
    manifest = write_features_chunked(panel, tmp_path, h=5, symbol_chunk=20, row_group_size=500)
    assert manifest["row_group_size"] == 500
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(tmp_path / manifest["files"][0]["factors_file"])
    assert pf.num_row_groups > 1  # 小 row group ⇒ 每组覆盖一段连续日期
    assert pf.metadata.num_rows == 20 * 200


def test_pushdown_matches_in_memory_filter_bitwise(tmp_path):
    panel = _panel(n_symbols=20, n_days=200)
    write_features_chunked(
        panel, tmp_path, h=5, symbol_chunk=6, meta=_meta(panel), row_group_size=500
    )
    cal = pd.DatetimeIndex(sorted(set(panel.index.get_level_values("date"))))
    lo, hi = cal[50], cal[120]

    f_pd, y_pd = read_features(tmp_path, start=lo, end=hi, pushdown=True)
    f_mem, y_mem = read_features(tmp_path, start=lo, end=hi, pushdown=False)
    assert f_pd.index.equals(f_mem.index)
    assert f_pd.equals(f_mem)
    assert y_pd.equals(y_mem)
    assert f_pd.isna().to_numpy().tolist() == f_mem.isna().to_numpy().tolist()

    m_pd = read_meta(tmp_path, start=lo, end=hi, pushdown=True)
    m_mem = read_meta(tmp_path, start=lo, end=hi, pushdown=False)
    assert m_pd.index.equals(m_mem.index)
    assert m_pd.equals(m_mem)


def test_pushdown_window_bounds_respected(tmp_path):
    panel = _panel(n_symbols=20, n_days=200)
    write_features_chunked(panel, tmp_path, h=5, symbol_chunk=6, row_group_size=500)
    cal = pd.DatetimeIndex(sorted(set(panel.index.get_level_values("date"))))
    lo, hi = cal[50], cal[120]
    f_win, y_win = read_features(tmp_path, start=lo, end=hi)
    d = f_win.index.get_level_values("date")
    assert d.min() >= lo
    assert d.max() <= hi
    assert len(f_win) == len(y_win)
    assert len(f_win) > 0


def test_pushdown_falls_back_when_filters_unsupported(tmp_path, monkeypatch):
    """下推抛异常时必须**静默退回**内存过滤，且结果不变（不许因优化改口径）。"""
    panel = _panel(n_symbols=12, n_days=150)
    write_features_chunked(panel, tmp_path, h=5, symbol_chunk=6, row_group_size=500)
    cal = pd.DatetimeIndex(sorted(set(panel.index.get_level_values("date"))))
    lo, hi = cal[30], cal[90]
    ref, _ = read_features(tmp_path, start=lo, end=hi, pushdown=False)

    real_read_parquet = pd.read_parquet

    def _boom(path, *args, **kwargs):
        if kwargs.get("filters"):
            raise RuntimeError("filters not supported")
        return real_read_parquet(path, *args, **kwargs)

    monkeypatch.setattr(pd, "read_parquet", _boom)
    got, _ = read_features(tmp_path, start=lo, end=hi, pushdown=True)
    assert got.equals(ref)


def test_read_features_without_window_unchanged(tmp_path):
    panel = _panel(n_symbols=12, n_days=150)
    write_features_chunked(panel, tmp_path, h=5, symbol_chunk=6, row_group_size=500)
    f_all, y_all = read_features(tmp_path)
    assert len(f_all) == len(y_all)
    assert list(f_all.index.names) == ["date", "symbol"]


@pytest.mark.parametrize("bad", [0, -1])
def test_row_group_size_non_positive_uses_engine_default(tmp_path, bad):
    panel = _panel(n_symbols=8, n_days=120)
    manifest = write_features_chunked(panel, tmp_path, h=5, symbol_chunk=4, row_group_size=bad)
    assert manifest["row_group_size"] == bad
    f, y = read_features(tmp_path)
    assert len(f) == len(y) > 0
