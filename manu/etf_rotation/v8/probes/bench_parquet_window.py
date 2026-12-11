"""parquet **窗口读**性能探针：验证「按 date 谓词下推」能否替代「整片读 + 内存过滤」。

背景
----
窗口化训练每折只读 `[训练首, 测试末]`（≈574 个交易日），但 `read_features` / `read_meta`
现在是**整片读 parquet → 再按日期过滤**。全市场 13 片 × 326 万行 ⇒ 每折要解码 ~9 GB，
95 折会慢到数小时。本探针回答三个问题：

1. pandas 写出的 MultiIndex(date, symbol) parquet，**物理索引列名**是什么？
2. `pd.read_parquet(..., filters=[...])` 能不能对**索引层**做谓词下推？结果是否与整片读**逐位一致**？
3. 写盘时把 `row_group_size` 调小（数据按 date 升序 ⇒ 每个 row group 覆盖一段连续日期）后，
   窗口读能省多少解码时间？

用法（服务器 ql env）：

```bash
/home/huangzhe/anaconda3/envs/ql/bin/python -m v8.probes.bench_parquet_window \
    --feat-dir <DATASET_ROOT>/v8/features_val200 --synthetic-rows 3260000
```

🔴 隔离纪律：本探针**不 import、不读、不写** `manu/etf_rotation/v5|v6`；临时 parquet 落
`<DATASET_ROOT>/v8/_bench_parquet/`（项目外，仓库零数据），跑完可删。
"""

from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path

import numpy as np
import pandas as pd


def _index_columns(path: Path) -> list[str]:
    """从 parquet 的 pandas metadata 里取**索引层对应的物理列名**（按层顺序）。

    pandas 写 MultiIndex 时会把索引落成 `__index_level_0__` / `__index_level_1__` 这样的普通列，
    顺序由 `index_columns` 决定（date 在前、symbol 在后）；老版本可能写成 `[{"name": ..., "field_name": ...}]`。
    """
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(path)
    meta = pf.schema_arrow.metadata or {}
    if b"pandas" not in meta:
        return []
    pm = json.loads(meta[b"pandas"].decode("utf-8"))
    out: list[str] = []
    for item in pm.get("index_columns", []):
        if isinstance(item, dict):
            out.append(str(item.get("field_name") or item.get("name")))
        else:
            out.append(str(item))
    return out


def _dump_layout(path: Path) -> dict:
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(path)
    md = pf.metadata
    names = list(pf.schema_arrow.names)
    idx_cols = _index_columns(path)
    date_col = idx_cols[0] if idx_cols else names[0]
    date_col_pos = names.index(date_col)
    groups = []
    for i in range(md.num_row_groups):
        rg = md.row_group(i)
        col = rg.column(date_col_pos)
        stats = col.statistics
        groups.append(
            {
                "rows": rg.num_rows,
                "min": str(stats.min) if stats is not None and stats.has_min_max else None,
                "max": str(stats.max) if stats is not None and stats.has_min_max else None,
            }
        )
    return {
        "file": str(path),
        "size_mb": round(path.stat().st_size / 2**20, 2),
        "num_rows": md.num_rows,
        "num_row_groups": md.num_row_groups,
        "schema_names_head": names[:4],
        "schema_names_tail": names[-4:],
        "index_columns": idx_cols,
        "date_col": date_col,
        "row_groups_head": groups[:6],
    }


def _read_full_then_filter(path: Path, lo, hi, date_col: str):
    t0 = time.perf_counter()
    df = pd.read_parquet(path)
    d = df.index.get_level_values("date")
    keep = np.asarray((d >= lo) & (d <= hi), dtype=bool)
    out = df[keep]
    return out, time.perf_counter() - t0


def _read_pushdown(path: Path, lo, hi, date_col: str):
    t0 = time.perf_counter()
    out = pd.read_parquet(path, filters=[(date_col, ">=", lo), (date_col, "<=", hi)])
    return out, time.perf_counter() - t0


def _bench_one(path: Path, lo, hi, date_col: str) -> dict:
    a, ta = _read_full_then_filter(path, lo, hi, date_col)
    b, tb = _read_pushdown(path, lo, hi, date_col)
    same_index = a.index.equals(b.index)
    same_values = bool(a.equals(b)) if same_index else False
    return {
        "file": path.name,
        "rows_full": int(len(pd.read_parquet(path, columns=[date_col]))),
        "rows_window": int(len(a)),
        "full_then_filter_sec": round(ta, 3),
        "pushdown_sec": round(tb, 3),
        "speedup": round(ta / tb, 2) if tb > 0 else None,
        "index_identical": bool(same_index),
        "bitwise_identical": bool(same_values),
        "nan_mask_identical": bool(
            same_index and a.isna().to_numpy().tolist() == b.isna().to_numpy().tolist()
        ),
    }


def _make_synthetic(out_dir: Path, n_rows: int, n_cols: int, row_group_size: int) -> Path:
    """造一个与真实分片同构的 MultiIndex(date, symbol) parquet（date 升序）。"""
    n_symbols = 500
    n_dates = max(1, n_rows // n_symbols)
    dates = pd.bdate_range("2000-01-04", periods=n_dates)
    symbols = [f"SH{600000 + i:06d}" for i in range(n_symbols)]
    idx = pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"])
    rng = np.random.default_rng(20261211)
    data = rng.standard_normal((len(idx), n_cols))
    df = pd.DataFrame(data, index=idx, columns=[f"f{i:02d}" for i in range(n_cols)])
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"synthetic_rg{row_group_size}.parquet"
    df.to_parquet(path, row_group_size=int(row_group_size))
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--feat-dir", default="", help="已有分片目录（含 manifest.json）")
    ap.add_argument("--synthetic-rows", type=int, default=0, help=">0 时额外造同构合成片做 row-group 扫描测试")
    ap.add_argument("--synthetic-cols", type=int, default=29)
    ap.add_argument("--row-group-sizes", default="100000,250000,1048576")
    ap.add_argument("--window-days", type=int, default=574)
    ap.add_argument(
        "--bench-dir",
        default="/mnt/data/siping/datasets/manu/etf_rotation/datasets/v8/_bench_parquet",
    )
    ap.add_argument("--keep", action="store_true", help="保留合成 parquet（默认跑完删除）")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    import pyarrow as pa

    payload: dict = {
        "env": {"pandas": pd.__version__, "pyarrow": pa.__version__, "numpy": np.__version__},
        "layout": [],
        "bench_real": [],
        "bench_synthetic": [],
    }

    if args.feat_dir:
        d = Path(args.feat_dir)
        manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        item = manifest["files"][0]
        fp = d / item["factors_file"]
        lay = _dump_layout(fp)
        payload["layout"].append(lay)
        date_col = lay["date_col"]
        full = pd.read_parquet(fp, columns=[date_col])
        all_dates = pd.DatetimeIndex(pd.unique(full.index.get_level_values("date"))).sort_values()
        lo = all_dates[max(0, len(all_dates) - int(args.window_days))]
        hi = all_dates[-1]
        payload["bench_real"].append(
            {
                "window": [str(lo.date()), str(hi.date())],
                **_bench_one(fp, lo, hi, date_col),
            }
        )

    if int(args.synthetic_rows) > 0:
        bench_dir = Path(args.bench_dir)
        for rg in [int(x) for x in str(args.row_group_sizes).split(",") if x.strip()]:
            sp = _make_synthetic(bench_dir, int(args.synthetic_rows), int(args.synthetic_cols), rg)
            lay = _dump_layout(sp)
            payload["layout"].append(lay)
            date_col = lay["date_col"]
            idx_dates = pd.DatetimeIndex(
                pd.unique(pd.read_parquet(sp, columns=[date_col]).index.get_level_values("date"))
            ).sort_values()
            lo = idx_dates[max(0, len(idx_dates) - int(args.window_days))]
            hi = idx_dates[-1]
            payload["bench_synthetic"].append(
                {
                    "row_group_size": rg,
                    "window": [str(lo.date()), str(hi.date())],
                    **_bench_one(sp, lo, hi, date_col),
                }
            )
        if not args.keep:
            shutil.rmtree(bench_dir, ignore_errors=True)

    txt = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    if args.out:
        Path(args.out).write_text(txt, encoding="utf-8")
    print(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
