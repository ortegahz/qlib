"""沪 / 北 ST 重建**覆盖名单**的单测（`external.load_st_coverage`）。

🔴 语义：覆盖名单内**无 ST 事件** ＝ **已知非 ST**（不是「未知」）；
名单与 `st_ann_validation.json` 同一道 fail-closed 门禁。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.data.external import load_st_coverage  # noqa: E402


def _write(root: Path, *, coverage: str | None, validation: dict | None) -> None:
    root.mkdir(parents=True, exist_ok=True)
    if coverage is not None:
        (root / "st_ann_coverage.csv").write_text(coverage, encoding="utf-8")
    if validation is not None:
        (root / "st_ann_validation.json").write_text(json.dumps(validation), encoding="utf-8")


def test_missing_coverage_file_returns_empty(tmp_path):
    assert load_st_coverage(tmp_path) == set()


def test_coverage_parses_bare_codes(tmp_path):
    _write(
        tmp_path,
        coverage="symbol,source\n600000,cninfo_announcement_title_pit\n430017,cninfo_announcement_title_pit\n",
        validation={"pass": True},
    )
    assert load_st_coverage(tmp_path) == {"600000", "430017"}


def test_coverage_fail_closed_without_validation(tmp_path):
    _write(tmp_path, coverage="symbol,source\n600000,x\n", validation=None)
    with pytest.raises(RuntimeError, match="fail-closed"):
        load_st_coverage(tmp_path)


def test_coverage_fail_closed_when_validation_not_passed(tmp_path):
    _write(tmp_path, coverage="symbol,source\n600000,x\n", validation={"pass": False})
    with pytest.raises(RuntimeError, match="fail-closed"):
        load_st_coverage(tmp_path)


def test_unknown_st_excludes_covered_symbols():
    """跑批口径：既不在深市真值、也不在覆盖名单 ⇒ 才算未知。"""
    st_symbols = {"000001", "000002"}
    ann_covered = {"600000", "600001"}
    symbols = ["SZ000001", "SZ000002", "SH600000", "SH600001", "SH600002"]
    unknown = {s[-6:] for s in symbols if s[-6:] not in st_symbols and s[-6:] not in ann_covered}
    assert unknown == {"600002"}
