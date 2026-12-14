"""v8 外部 PIT 数据覆盖率只读报告（行业 / 股本 / ST）。

只读 `instruments/all.txt` + 外部 CSV，不拉行情、不训练、不回测。
按每只标的的上市区间构造**活跃单元格**，避免把退市后的开放区间算进分母。

用法（服务器 `ql` env）：
    python manu/etf_rotation/v8/probes/external_coverage_report.py \
        --start 2012-09-06 --end 2026-12-01 --warmup-days 60 \
        --out /mnt/data/siping/runs/etf_rotation_results/v8/external_coverage_2012.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.config_v8 import board_of  # noqa: E402
from v8.data.external import (  # noqa: E402
    bare_code,
    build_industry_series,
    build_shares_series,
    build_st_series,
    coverage_report,
    ext_root,
    load_st_coverage,
    load_st_pit,
)
from v8.data.provider import QlibSource  # noqa: E402
from v8.probes.run_phase3_strict_windowed import (  # noqa: E402
    board_counts_of,
    drop_index_like,
    resolve_fetch_start,
)


def _active_index(dates: pd.DatetimeIndex, symbols: list[str], ranges: pd.DataFrame) -> pd.MultiIndex:
    starts = ranges.set_index("symbol")["start_date"].reindex(symbols)
    ends = ranges.set_index("symbol")["end_date"].reindex(symbols)
    start_ns = starts.to_numpy(dtype="datetime64[ns]")
    end_ns = ends.to_numpy(dtype="datetime64[ns]")
    sym_arr = np.asarray(symbols, dtype=object)
    date_parts, sym_parts = [], []
    for day in pd.DatetimeIndex(dates):
        hit = (start_ns <= day.to_datetime64()) & (end_ns >= day.to_datetime64())
        if hit.any():
            n = int(hit.sum())
            date_parts.append(np.full(n, day, dtype=object))
            sym_parts.append(sym_arr[hit])
    if not date_parts:
        return pd.MultiIndex.from_arrays([[], []], names=["date", "symbol"])
    return pd.MultiIndex.from_arrays([np.concatenate(date_parts), np.concatenate(sym_parts)], names=["date", "symbol"])


def _empty_counts() -> dict:
    return {
        "n_rows": 0,
        "industry_cninfo_pit": 0,
        "industry_sw_fallback": 0,
        "industry_current_snapshot": 0,
        "industry_missing": 0,
        "shares_pit": 0,
        "st_source_covered": 0,
        "st_ann_covered": 0,
        "st_known": 0,
        "st_flagged": 0,
    }


def _accumulate(dst: dict, rep: dict) -> None:
    n = int(rep["n_rows"])
    dst["n_rows"] += n
    for key, rep_key in (
        ("industry_cninfo_pit", "industry_pit_ratio"),
        ("industry_sw_fallback", "industry_sw_fallback_ratio"),
        ("industry_current_snapshot", "industry_bulk_fallback_ratio"),
        ("industry_missing", "industry_missing_ratio"),
        ("shares_pit", "shares_pit_ratio"),
        ("st_source_covered", "st_source_covered_ratio"),
        ("st_ann_covered", "st_ann_covered_ratio"),
        ("st_known", "st_known_ratio"),
    ):
        dst[key] += int(round(float(rep[rep_key]) * n))
    dst["st_flagged"] += int(rep["st_flagged_rows"])


def _ratios(counts: dict) -> dict:
    n = max(1, int(counts["n_rows"]))
    return {**counts, **{f"{k}_ratio": float(v) / n for k, v in counts.items() if k not in ("n_rows", "st_flagged")}}


def _last_snapshot(index: pd.MultiIndex, root: Path) -> dict:
    ind, src = build_industry_series(index, root=root)
    shares = build_shares_series(index, root=root)
    st = build_st_series(index, root=root)
    st_symbols = set(load_st_pit(root)["symbol"].unique())
    ann_covered = load_st_coverage(root)
    bare = pd.Index([bare_code(s) for s in index.get_level_values("symbol")])
    missing_ind = sorted(set(bare[src.to_numpy() == "missing"]))
    missing_shares = sorted(set(bare[shares.isna().to_numpy()]))
    st_uncovered = sorted(set(bare[~bare.isin(st_symbols)]))
    st_unknown = sorted(set(bare[~bare.isin(st_symbols | ann_covered)]))
    return {
        "date": str(pd.Timestamp(index.get_level_values("date")[0]).date()) if len(index) else None,
        "n_active_symbols": int(len(index)),
        "industry_source_counts": {k: int((src == k).sum()) for k in ("cninfo_pit", "sw_classify_pit_fallback", "bulk_current_not_pit", "missing")},
        "shares_pit_covered": int(shares.notna().sum()),
        "st_source_covered": int(bare.isin(st_symbols).sum()),
        "st_ann_covered": int(bare.isin(ann_covered).sum()),
        "st_known": int(bare.isin(st_symbols | ann_covered).sum()),
        "st_flagged": int(st.sum()),
        "missing_industry_symbols": missing_ind,
        "missing_shares_symbols": missing_shares,
        "st_uncovered_symbols": st_uncovered,
        "st_unknown_symbols": st_unknown,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2012-09-06")
    ap.add_argument("--end", default="2026-12-01")
    ap.add_argument("--warmup-days", type=int, default=60)
    ap.add_argument("--chunk-days", type=int, default=256)
    ap.add_argument("--ext-root", default="")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    t0 = time.perf_counter()
    src = QlibSource()
    cal = src.calendar()
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    fetch_start, warmup_eff = resolve_fetch_start(cal, start, int(args.warmup_days))
    dates = cal[(cal >= fetch_start) & (cal <= end)]
    inst = src.instruments()
    symbols, n_index_like = drop_index_like(sorted({str(s) for s in inst["symbol"].astype(str)}))
    ranges = inst[inst["symbol"].isin(symbols)][["symbol", "start_date", "end_date"]].copy()
    ex_bse = [s for s in symbols if board_of(s) != "bse"]
    root = ext_root(args.ext_root or None)

    sections = {"all_active": _empty_counts(), "ex_bse_active": _empty_counts()}
    active_symbols = {"all_active": set(), "ex_bse_active": set()}
    for lo in range(0, len(dates), max(1, int(args.chunk_days))):
        chunk = dates[lo : lo + max(1, int(args.chunk_days))]
        for name, syms in (("all_active", symbols), ("ex_bse_active", ex_bse)):
            idx = _active_index(chunk, syms, ranges)
            if not len(idx):
                continue
            active_symbols[name].update(idx.get_level_values("symbol"))
            _accumulate(sections[name], coverage_report(idx, root=root))
        print(f"[coverage] {min(lo + len(chunk), len(dates))}/{len(dates)} 日", flush=True)

    last_day = pd.DatetimeIndex([dates[-1]])
    payload = {
        "meta": {
            "provider_uri": str(src.provider_uri),
            "start": str(start.date()),
            "end": str(end.date()),
            "fetch_start": str(fetch_start.date()),
            "warmup_days": int(args.warmup_days),
            "warmup_days_effective": int(warmup_eff),
            "n_symbols": len(symbols),
            "n_index_like_excluded": int(n_index_like),
            "board_counts": board_counts_of(symbols),
            "external_root": str(root),
            "current_industry_snapshot_fallback": False,
            "elapsed_sec": round(time.perf_counter() - t0, 3),
        },
        "all_active": {
            "aggregate": _ratios(sections["all_active"]),
            "n_active_symbols": len(active_symbols["all_active"]),
            "last_date": _last_snapshot(_active_index(last_day, symbols, ranges), root),
        },
        "ex_bse_active": {
            "aggregate": _ratios(sections["ex_bse_active"]),
            "n_active_symbols": len(active_symbols["ex_bse_active"]),
            "last_date": _last_snapshot(_active_index(last_day, ex_bse, ranges), root),
        },
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(out)
    print(json.dumps({"out": str(out), "elapsed_sec": payload["meta"]["elapsed_sec"]}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
