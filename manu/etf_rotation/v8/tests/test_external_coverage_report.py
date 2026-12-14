"""外部覆盖率报告的纯函数单测。"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.probes.external_coverage_report import _accumulate, _active_index, _empty_counts, _ratios  # noqa: E402


def test_active_index_respects_listing_ranges():
    ranges = pd.DataFrame(
        {
            "symbol": ["SH600001", "SH600002"],
            "start_date": pd.to_datetime(["2020-01-01", "2020-01-03"]),
            "end_date": pd.to_datetime(["2020-01-02", "2020-01-03"]),
        }
    )
    idx = _active_index(pd.DatetimeIndex(pd.date_range("2020-01-01", periods=3)), ["SH600001", "SH600002"], ranges)
    assert list(idx) == [
        (pd.Timestamp("2020-01-01"), "SH600001"),
        (pd.Timestamp("2020-01-02"), "SH600001"),
        (pd.Timestamp("2020-01-03"), "SH600002"),
    ]


def test_accumulate_and_ratios_round_trip():
    counts = _empty_counts()
    _accumulate(
        counts,
        {
            "n_rows": 4,
            "industry_pit_ratio": 0.5,
            "industry_sw_fallback_ratio": 0.25,
            "industry_bulk_fallback_ratio": 0.0,
            "industry_missing_ratio": 0.25,
            "shares_pit_ratio": 0.75,
            "st_source_covered_ratio": 0.5,
            "st_ann_covered_ratio": 0.25,
            "st_known_ratio": 0.75,
            "st_flagged_rows": 1,
        },
    )
    assert counts["n_rows"] == 4
    assert counts["industry_cninfo_pit"] == 2
    assert counts["industry_sw_fallback"] == 1
    assert counts["shares_pit"] == 3
    assert counts["st_flagged"] == 1
    assert counts["st_ann_covered"] == 1
    assert counts["st_known"] == 3
    ratios = _ratios(counts)
    assert ratios["industry_sw_fallback_ratio"] == 0.25
    assert ratios["shares_pit_ratio"] == 0.75
    assert ratios["st_known_ratio"] == 0.75
