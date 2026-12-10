"""v8 Phase 1 冒烟（真实 cn_data 子集）：可交易池 → 因子 → 中性化 → 标签 全链路跑通一次。

🔴 隔离纪律：本脚本**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`。
🔴 产物只落 `/mnt/data`（**仓库里不许落任何数据件**）；墙钟硬截止 10 min。

用法（服务器 ql env）：
    cd /tmp/pycharm_project_3b68a403 && \
      timeout 600 /home/huangzhe/anaconda3/envs/ql/bin/python \
        manu/etf_rotation/v8/probes/smoke_phase1.py \
        --out /mnt/data/siping/runs/etf_rotation_results/v8/smoke_phase1.json
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.config_v8 import H_DAYS, board_of  # noqa: E402
from v8.data.provider import QlibSource  # noqa: E402
from v8.data.universe import build_universe, universe_summary  # noqa: E402
from v8.features.factors import compute_factors, factor_names  # noqa: E402
from v8.features.label import build_labels  # noqa: E402
from v8.features.neutralize import NeutralizeDegradedWarning, neutralize  # noqa: E402

DEFAULT_OUT = "/mnt/data/siping/runs/etf_rotation_results/v8/smoke_phase1.json"
DEFAULT_START = "2023-01-02"
DEFAULT_END = "2026-12-01"
DEFAULT_N_STOCKS = 300
DEFAULT_SEED = 20261210

#: 分板块抽样配额（SH/SZ 主板 + 创业板 + 科创板 + 北交所全覆盖；占比之和 = 1）
BOARD_QUOTA: dict[str, float] = {"main": 0.40, "chinext": 0.15, "star": 0.15, "bse": 0.30}

#: 全量口径（外推用；实测见 probes/probe_cn_data.py 与 reports/phase1_data_probe.md）
FULL_UNIVERSE_SYMBOLS = 6178
FULL_UNIVERSE_DAYS = 6521


def sample_symbols(
    inst: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp, n: int, seed: int
) -> tuple[list[str], dict[str, int]]:
    """按板块分层抽样（固定种子 ⇒ 可复现），只保留与窗口有交集的标的。

    返回 (标的清单, 各板块抽到的只数)。
    """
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
    if len(picked) < n:  # 板块池子不够 ⇒ 按代码序补齐，保证样本量 = n
        rest = sorted(set(inst["symbol"]) - set(picked))
        picked += rest[: n - len(picked)]
        counts["filler"] = min(n - len(picked), len(rest))
    return picked, counts


def _coverage(df: pd.DataFrame) -> dict:
    """逐列非 NaN 覆盖率（= 非 NaN 行数 / 总行数）+ 汇总。"""
    n_rows, n_cols = int(len(df)), int(df.shape[1])
    if n_rows == 0 or n_cols == 0:
        return {
            "n_rows": n_rows,
            "n_cols": n_cols,
            "coverage_mean": 0.0,
            "coverage_min": 0.0,
            "coverage_max": 0.0,
            "nan_rate_mean": 1.0,
            "all_nan_cols": [],
            "worst_cols": {},
        }
    cov = df.notna().sum() / n_rows
    return {
        "n_rows": n_rows,
        "n_cols": n_cols,
        "coverage_mean": float(cov.mean()),
        "coverage_min": float(cov.min()),
        "coverage_max": float(cov.max()),
        "nan_rate_mean": float(1.0 - cov.mean()),
        "all_nan_cols": [c for c, v in cov.items() if v == 0.0],
        "worst_cols": {c: float(v) for c, v in cov.nsmallest(5).items()},
    }


def main() -> int:
    """跑一遍 Phase 1 全链路（子集），落 JSON 产物并打印每阶段耗时/覆盖率。"""
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--n-stocks", type=int, default=DEFAULT_N_STOCKS)
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = ap.parse_args()

    t_all = time.perf_counter()
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    src = QlibSource()
    cal = src.calendar()
    inst = src.instruments()
    symbols, board_counts = sample_symbols(inst, start, end, args.n_stocks, args.seed)
    cal_win = cal[(cal >= start) & (cal <= end)]
    print(
        f"[smoke] provider={src.provider_uri} | 窗口 {start.date()}~{end.date()} | "
        f"交易日 {len(cal_win)} | 样本 {len(symbols)} 只 {board_counts} | seed={args.seed}",
        flush=True,
    )

    stages: dict[str, dict] = {}

    # ---------- 阶段 1：可交易池 ----------
    t0 = time.perf_counter()
    universe = build_universe(src, symbols, start, end)
    dt = time.perf_counter() - t0
    summary = universe_summary(universe)
    stages["universe"] = {
        "elapsed_sec": round(dt, 3),
        **{k: v for k, v in summary.items() if k != "st_disclosure"},
        "st_disclosure": summary["st_disclosure"],
    }
    print(
        f"[stage1 universe] {dt:.1f}s | rows={summary['n_rows']} | 可交易率={summary['tradable_ratio']:.4f} "
        f"| 原因码={summary['reason_counts']}",
        flush=True,
    )

    # ---------- 阶段 2：因子 ----------
    t0 = time.perf_counter()
    panel = src.fetch_reindexed(symbols, start, end)
    t_fetch = time.perf_counter() - t0
    t0 = time.perf_counter()
    factors = compute_factors(panel)
    dt = time.perf_counter() - t0
    cov = _coverage(factors)
    stages["factors"] = {
        "elapsed_sec": round(dt, 3),
        "fetch_sec": round(t_fetch, 3),
        "n_factors": len(factor_names()),
        **cov,
    }
    print(
        f"[stage2 factors] fetch {t_fetch:.1f}s + compute {dt:.1f}s | rows={cov['n_rows']} | "
        f"因子={cov['n_cols']} | 平均覆盖率={cov['coverage_mean']:.4f} | 最低={cov['coverage_min']:.4f} "
        f"| 全 NaN 因子={cov['all_nan_cols']}",
        flush=True,
    )

    # ---------- 阶段 3：中性化（degraded；必须捕获降级披露） ----------
    t0 = time.perf_counter()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        neut = neutralize(factors, mode="degraded")
    dt = time.perf_counter() - t0
    degraded_msgs = [str(w.message) for w in caught if issubclass(w.category, NeutralizeDegradedWarning)]
    nrep = dict(neut.attrs.get("neutralize_report", {}))
    cov = _coverage(neut)
    stages["neutralize"] = {
        "elapsed_sec": round(dt, 3),
        "mode": nrep.get("mode"),
        "degraded": bool(nrep.get("degraded")),
        "degraded_disclosure": degraded_msgs,
        "degraded_disclosure_captured": bool(degraded_msgs),
        "neutralize_report": nrep,
        **cov,
    }
    print(
        f"[stage3 neutralize] {dt:.1f}s | mode={nrep.get('mode')} degraded={nrep.get('degraded')} "
        f"| 降级披露捕获={len(degraded_msgs)} 条 | rows={cov['n_rows']} | 覆盖率={cov['coverage_mean']:.4f}",
        flush=True,
    )

    # ---------- 阶段 4：标签 ----------
    t0 = time.perf_counter()
    labels = build_labels(panel, h=H_DAYS)
    dt = time.perf_counter() - t0
    cov = _coverage(labels.to_frame())
    stages["labels"] = {"elapsed_sec": round(dt, 3), "h": H_DAYS, **cov}
    print(
        f"[stage4 labels] {dt:.1f}s | h={H_DAYS} | rows={cov['n_rows']} | "
        f"标签覆盖率={cov['coverage_mean']:.4f} | NaN 率={cov['nan_rate_mean']:.4f}",
        flush=True,
    )

    # ---------- 外推全量（🔴 全量未跑、未授权） ----------
    cells_sub = len(symbols) * len(cal_win)
    cells_full = FULL_UNIVERSE_SYMBOLS * FULL_UNIVERSE_DAYS
    scale = cells_full / cells_sub
    per_stage = {k: v["elapsed_sec"] for k, v in stages.items()}
    total_sub = sum(per_stage.values())
    extrapolation = {
        "full_universe": {
            "symbols": FULL_UNIVERSE_SYMBOLS,
            "trading_days": FULL_UNIVERSE_DAYS,
            "cells": cells_full,
        },
        "subset": {"symbols": len(symbols), "trading_days": len(cal_win), "cells": cells_sub},
        "scale_factor": round(scale, 2),
        "subset_total_sec": round(total_sub, 3),
        "per_stage_sec": per_stage,
        "full_estimate_sec": {k: round(v * scale, 1) for k, v in per_stage.items()},
        "full_estimate_total_sec": round(total_sub * scale, 1),
        "full_estimate_total_min": round(total_sub * scale / 60.0, 1),
        "caveat": (
            "线性外推（按面板格子数比例）：universe / labels 阶段 ≈ O(格子数)；"
            "neutralize 阶段 ≈ O(格子数 × 因子数) 且逐日循环有固定开销 ⇒ 真实全量可能高于本外推；"
            "🔴 全量未跑、未授权（本轮只跑子集）"
        ),
    }

    out = {
        "meta": {
            "host": socket.gethostname(),
            "started_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "provider_uri": str(src.provider_uri),
            "window": [str(start.date()), str(end.date())],
            "trading_days_in_window": int(len(cal_win)),
            "calendar_len": int(len(cal)),
            "n_instruments": int(len(inst)),
            "n_symbols_sampled": len(symbols),
            "board_counts": board_counts,
            "seed": int(args.seed),
            "h_days": int(H_DAYS),
            "elapsed_total_sec": round(time.perf_counter() - t_all, 3),
            "full_run": False,
            "full_run_authorized": False,
        },
        "stages": stages,
        "extrapolation": extrapolation,
    }
    txt = json.dumps(out, ensure_ascii=False, indent=2)
    if args.out:
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(txt, encoding="utf-8")
        print(f"[smoke] wrote {p}")
    print(
        f"[smoke] 子集总耗时 {total_sub:.1f}s | 全量线性外推 {extrapolation['full_estimate_total_min']} min "
        f"(scale ×{extrapolation['scale_factor']}) | 全量未跑、未授权",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
