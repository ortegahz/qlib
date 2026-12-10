"""v8 全市场分片管线 · 真实数据自检：**分片 == 整段（逐位一致）** ＋ 内存/耗时对照 ＋ 全量外推。

🔴 隔离纪律：本脚本**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`；产物只落 `/mnt/data`。

为什么分两个进程跑（`--mode chunked` / `--mode unchunked`）
--------------------------------------------------------
`VmHWM`（进程峰值常驻内存）是**单调**的：同一进程里先跑的那条路径会把后一条的峰值盖住。
⇒ 两条路径各起一个进程，各自报自己的峰值，再用 `--compare` 比对**结果摘要**（逐位一致性）。

用法（服务器 ql env）
--------------------
    P=/home/huangzhe/anaconda3/envs/ql/bin/python
    $P manu/etf_rotation/v8/probes/smoke_chunked.py --mode chunked   --out <RESULTS_ROOT>/v8/chunked.json
    $P manu/etf_rotation/v8/probes/smoke_chunked.py --mode unchunked --out <RESULTS_ROOT>/v8/unchunked.json
    $P manu/etf_rotation/v8/probes/smoke_chunked.py --compare <RESULTS_ROOT>/v8/chunked.json <RESULTS_ROOT>/v8/unchunked.json
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.config_v8 import H_DAYS, board_of  # noqa: E402
from v8.data.provider import QlibSource  # noqa: E402
from v8.features.chunked import (  # noqa: E402
    build_labels_chunked,
    compute_factors_chunked,
    compute_market_return,
    map_date_blocks,
)
from v8.features.factors import compute_factors  # noqa: E402
from v8.features.label import build_labels  # noqa: E402
from v8.features.neutralize import neutralize  # noqa: E402

DEFAULT_OUT = "/mnt/data/siping/runs/etf_rotation_results/v8/chunked.json"
DEFAULT_START = "2019-01-02"
DEFAULT_END = "2026-12-01"
DEFAULT_N_STOCKS = 800
DEFAULT_SEED = 20261210
DEFAULT_BLOCK_DAYS = 250
DEFAULT_SYMBOL_CHUNK = 200
BOARD_QUOTA: dict[str, float] = {"main": 0.40, "chinext": 0.15, "star": 0.15, "bse": 0.30}


def sample_symbols(inst, start, end, n, seed):
    inst = inst.copy()
    inst["symbol"] = inst["symbol"].astype(str)
    inst = inst[(inst["start_date"] <= end) & (inst["end_date"] >= start)]
    boards = inst["symbol"].map(board_of)
    rng = np.random.RandomState(seed)
    picked: list[str] = []
    counts: dict[str, int] = {}
    for board, share in BOARD_QUOTA.items():
        pool = sorted(inst.loc[boards == board, "symbol"].tolist())
        k = min(len(pool), int(round(n * share)))
        idx = rng.choice(len(pool), size=k, replace=False) if k else np.array([], dtype=int)
        picked += [pool[i] for i in sorted(idx)]
        counts[board] = k
    if len(picked) < n:
        rest = sorted(set(inst["symbol"]) - set(picked))
        picked += rest[: n - len(picked)]
        counts["filler"] = min(n - len(picked), len(rest))
    return picked, counts


def _vmhwm_mb() -> int:
    try:
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return -1


def _digest(obj) -> str:
    """值 + 索引 + NaN 位置的 sha256（`hash_pandas_object` 对 NaN 一致处理）。"""
    h = hashlib.sha256()
    h.update(type(obj).__name__.encode())
    h.update(str(obj.shape).encode())
    h.update(pd.util.hash_pandas_object(obj, index=True).to_numpy().tobytes())
    return h.hexdigest()


def _neutralize_block(frame):
    return neutralize(frame, mode="degraded")


def run_mode(args) -> dict:
    src = QlibSource()
    inst = src.instruments()
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    symbols, board_counts = sample_symbols(inst, start, end, args.n_stocks, args.seed)
    t0 = time.perf_counter()
    panel = src.fetch_reindexed(symbols, start, end)
    t_fetch = time.perf_counter() - t0
    hwm0 = _vmhwm_mb()
    n_dates = int(panel.index.get_level_values("date").nunique())

    def _stage(name: str, fn):
        t = time.perf_counter()
        out = fn()
        print(
            f"[stage] {name} {time.perf_counter() - t:.2f}s | VmHWM {_vmhwm_mb()} MB",
            flush=True,
        )
        return out

    t0 = time.perf_counter()
    if args.mode == "chunked":
        market_ret = _stage("market_ret", lambda: compute_market_return(panel))
        factors = _stage(
            "factors_chunked",
            lambda: compute_factors_chunked(
                panel, symbol_chunk=args.symbol_chunk, market_ret=market_ret
            ).sort_index(),
        )
        labels = _stage(
            "labels_chunked",
            lambda: build_labels_chunked(panel, h=args.h, symbol_chunk=args.symbol_chunk).sort_index(),
        )
        neut = _stage(
            "neutralize_blocks",
            lambda: map_date_blocks(factors, _neutralize_block, block_days=args.block_days),
        )
        chunk_meta = factors.attrs.get("chunked", {})
    else:
        factors = _stage("factors", lambda: compute_factors(panel).sort_index())
        labels = _stage("labels", lambda: build_labels(panel, h=args.h).sort_index())
        neut = _stage("neutralize", lambda: neutralize(factors, mode="degraded").sort_index())
        chunk_meta = {}
    elapsed = time.perf_counter() - t0
    hwm1 = _vmhwm_mb()

    payload = {
        "mode": args.mode,
        "block_days": int(args.block_days) if args.mode == "chunked" else None,
        "symbol_chunk": int(args.symbol_chunk) if args.mode == "chunked" else None,
        "h": int(args.h),
        "n_symbols": len(symbols),
        "board_counts": board_counts,
        "seed": int(args.seed),
        "start": str(start.date()),
        "end": str(end.date()),
        "n_dates": n_dates,
        "panel_rows": int(len(panel)),
        "factors_shape": [int(factors.shape[0]), int(factors.shape[1])],
        "labels_len": int(len(labels)),
        "fetch_sec": round(t_fetch, 3),
        "compute_sec": round(elapsed, 3),
        "vmhwm_before_mb": hwm0,
        "vmhwm_after_mb": hwm1,
        "digest_factors": _digest(factors),
        "digest_labels": _digest(labels),
        "digest_neutralized": _digest(neut),
        "chunk_meta": chunk_meta,
    }
    del factors, labels, neut, panel
    gc.collect()
    return payload


def compare(a_path: str, b_path: str) -> int:
    a = json.loads(Path(a_path).read_text(encoding="utf-8"))
    b = json.loads(Path(b_path).read_text(encoding="utf-8"))
    keys = ("digest_factors", "digest_labels", "digest_neutralized")
    same = {k: a.get(k) == b.get(k) for k in keys}
    verdict = all(same.values())
    full_dates, full_symbols = 6521, 6178
    scale = (full_dates * full_symbols) / max(1, int(a["panel_rows"]))
    d_chunk = max(0, int(a["vmhwm_after_mb"]) - int(a["vmhwm_before_mb"]))
    d_unchunk = max(0, int(b["vmhwm_after_mb"]) - int(b["vmhwm_before_mb"]))
    cols = int(a["factors_shape"][1])
    frame_gb = full_dates * full_symbols * cols * 8 / 1024**3
    print("[compare] 摘要一致性：", same)
    print(f"[compare] 逐位一致 = {verdict}")
    print(
        f"[compare] 耗时：chunked {a['compute_sec']}s vs unchunked {b['compute_sec']}s；"
        f"峰值常驻：chunked {a['vmhwm_after_mb']} MB vs unchunked {b['vmhwm_after_mb']} MB"
    )
    print(
        f"[compare] 计算期增量峰值：chunked +{d_chunk} MB vs unchunked +{d_unchunk} MB"
    )
    print(
        f"[compare] 全量外推（{full_symbols} 只 × {full_dates} 日 = {full_dates * full_symbols:,} 行，"
        f"相对本子集 ×{scale:.1f}）：\n"
        f"           · 整段一次性 ≈ +{d_unchunk * scale / 1024:.1f} GB 计算期增量（线性外推，保守下界）\n"
        f"           · 分片 ≈ 由片大小决定（不随总行数增长），但**最终装配帧**仍需 "
        f"{full_dates * full_symbols:,} × {cols} × 8 B ≈ {frame_gb:.1f} GB（不可省）"
    )
    if a.get("chunk_meta"):
        chunks = a["chunk_meta"].get("chunks", [])
        max_rows = max((int(x["rows"]) for x in chunks), default=0)
        print(
            f"[compare] 分片轴={a['chunk_meta'].get('axis')}：{a['chunk_meta'].get('n_chunks')} 片 × "
            f"symbol_chunk={a['chunk_meta'].get('symbol_chunk')}，单片最大 {max_rows:,} 行 "
            f"⇒ 全量下峰值由「片大小」决定，与总行数无关（中性化另按 block_days 分片）"
        )
    return 0 if verdict else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("chunked", "unchunked"), default="")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--n-stocks", type=int, default=DEFAULT_N_STOCKS)
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--block-days", type=int, default=DEFAULT_BLOCK_DAYS)
    ap.add_argument("--symbol-chunk", type=int, default=DEFAULT_SYMBOL_CHUNK)
    ap.add_argument("--h", type=int, default=H_DAYS)
    ap.add_argument("--compare", nargs=2, default=None)
    args = ap.parse_args()

    if args.compare:
        return compare(args.compare[0], args.compare[1])
    if not args.mode:
        raise SystemExit("必须给 --mode chunked|unchunked 或 --compare A B")

    payload = run_mode(args)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(
        f"[{args.mode}] 因子 {payload['factors_shape']} | 标签 {payload['labels_len']} | "
        f"compute {payload['compute_sec']}s | VmHWM {payload['vmhwm_before_mb']}→{payload['vmhwm_after_mb']} MB | "
        f"digest {payload['digest_factors'][:12]}… -> {out}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
