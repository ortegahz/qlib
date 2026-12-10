"""分片管线（`features/chunked.py`）等价性单测：**分片结果必须与整段一次性计算逐位一致**。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

🔴 为什么是 **symbol** 轴（历史教训，必须守住）：按**日期**分片时，pandas `rolling` 的增量累加器
会让 21 个含 rolling 的因子出现末位浮点差异（实测 11,510 个单元格 `equals` = False）。
按 symbol 分片（每只标的整条历史完整）＋ 外部注入市场收益 ⇒ 逐位一致。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.data.mock_source import MockSource  # noqa: E402
from v8.features.chunked import (  # noqa: E402
    build_labels_chunked,
    compute_factors_chunked,
    compute_market_return,
    iter_blocks,
    map_date_blocks,
    max_factor_window,
    read_features,
    write_features_chunked,
)
from v8.features.factors import compute_factors, prepare_panel  # noqa: E402
from v8.features.label import build_labels, zscore  # noqa: E402

SEED = 20261210


def _panel(n_symbols: int = 40, n_days: int = 420):
    src = MockSource(n_symbols=n_symbols, n_days=n_days, seed=SEED)
    cal = pd.DatetimeIndex(src.calendar())
    symbols = sorted(src.instruments()["symbol"].astype(str).tolist())
    return src.fetch_reindexed(symbols, cal[0], cal[-1])


def test_max_factor_window_is_60():
    assert max_factor_window() == 60
    assert max_factor_window(["mom_5", "vol_20"]) == 20


def test_iter_blocks_covers_everything_exactly_once():
    blocks = iter_blocks(10, 3)
    assert blocks == [(0, 3), (3, 6), (6, 9), (9, 10)]
    assert iter_blocks(0, 3) == []
    with pytest.raises(ValueError):
        iter_blocks(10, 0)


def test_market_return_matches_internal_computation_bitwise():
    panel = _panel()
    w = prepare_panel(panel)
    internal = w.groupby(level="date", sort=False)["_ret"].transform("mean")
    internal = internal.reset_index(level="symbol", drop=True)
    internal = internal[~internal.index.duplicated(keep="first")].sort_index()
    assert compute_market_return(panel).equals(internal)


def test_factors_chunked_equals_unchunked_bitwise():
    panel = _panel()
    f1 = compute_factors(panel).sort_index()
    f2 = compute_factors_chunked(panel, symbol_chunk=7)
    assert f1.equals(f2)  # 含 NaN 位置逐位一致
    meta = f2.attrs["chunked"]
    assert meta["axis"] == "symbol"  # 🔴 不许退回日期分片
    assert meta["n_chunks"] >= 5
    assert meta["market_ret_injected"] is True
    assert sum(c["rows"] for c in meta["chunks"]) == len(f2)


def test_factors_chunked_with_explicit_market_ret():
    panel = _panel()
    mr = compute_market_return(panel)
    f1 = compute_factors(panel).sort_index()
    f2 = compute_factors_chunked(panel, symbol_chunk=9, market_ret=mr)
    assert f1.equals(f2)


def test_labels_chunked_equals_unchunked_for_h3_h4_h5():
    panel = _panel(n_symbols=20, n_days=200)
    for h in (3, 4, 5):
        y1 = build_labels(panel, h=h).sort_index()
        y2 = build_labels_chunked(panel, h=h, symbol_chunk=6)
        assert y1.equals(y2)


def test_chunked_handles_unsorted_panel():
    panel = _panel(n_symbols=20, n_days=200)
    shuffled = panel.sample(frac=1.0, random_state=7)
    f1 = compute_factors(panel).sort_index()
    f2 = compute_factors_chunked(shuffled, symbol_chunk=6)
    assert f1.equals(f2)


def test_map_date_blocks_equals_direct_for_per_date_transform():
    panel = _panel(n_symbols=20, n_days=200)
    y = build_labels(panel, h=5).sort_index()
    direct = zscore(y).sort_index()
    chunked = map_date_blocks(y, zscore, block_days=40).sort_index()
    assert direct.equals(chunked)


def test_chunked_rejects_bad_input():
    with pytest.raises(TypeError):
        compute_factors_chunked(pd.DataFrame({"a": [1, 2]}))
    with pytest.raises(ValueError):
        compute_factors_chunked(_panel(n_symbols=20, n_days=200), symbol_chunk=0)


def test_write_read_features_roundtrip_bitwise(tmp_path):
    panel = _panel(n_symbols=20, n_days=200)
    f1 = compute_factors(panel).sort_index()
    y1 = build_labels(panel, h=5).sort_index()
    manifest = write_features_chunked(panel, tmp_path, h=5, symbol_chunk=6)
    assert manifest["axis"] == "symbol"
    assert manifest["n_chunks"] >= 4
    f2, y2 = read_features(tmp_path)
    assert f1.equals(f2)
    assert y1.equals(y2)


def test_read_features_date_filter_matches_slice(tmp_path):
    panel = _panel(n_symbols=20, n_days=200)
    write_features_chunked(panel, tmp_path, h=5, symbol_chunk=6)
    cal = pd.DatetimeIndex(sorted(set(panel.index.get_level_values("date"))))
    lo, hi = cal[50], cal[120]
    f_win, _ = read_features(tmp_path, start=lo, end=hi)
    f_all, _ = read_features(tmp_path)
    d = f_all.index.get_level_values("date")
    expected = f_all[(d >= lo) & (d <= hi)]
    assert expected.equals(f_win)
