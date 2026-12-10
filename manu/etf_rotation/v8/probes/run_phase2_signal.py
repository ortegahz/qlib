"""v8 Phase 2：walk-forward 训练 + 纯统计评估（**不计交易成本**）。

🔴 隔离纪律：本脚本**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`。
🔴 产物只落 `/mnt/data`（仓库里不许落任何数据件）。
🔴 本轮只跑**子集**（默认 800 只），**不是全市场**；中性化是 degraded（无行业映射 / 无股本）；ST 未过滤。

用法（服务器 ql env）：
    cd /tmp/pycharm_project_3b68a403 && \
      timeout 2400 /home/huangzhe/anaconda3/envs/ql/bin/python \
        manu/etf_rotation/v8/probes/run_phase2_signal.py \
        --out /mnt/data/siping/runs/etf_rotation_results/v8/phase2_signal.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.config_v8 import (  # noqa: E402
    EMBARGO_DAYS,
    H_DAYS,
    PREDICT_DAYS,
    TRAIN_DAYS,
    board_of,
)
from v8.data.provider import QlibSource  # noqa: E402
from v8.data.universe import build_universe, universe_summary  # noqa: E402
from v8.evaluation.metrics import daily_rank_ic, decile_analysis, ic_statistics  # noqa: E402
from v8.features.factors import compute_factors, factor_names  # noqa: E402
from v8.features.label import build_labels, winsorize_mad, zscore  # noqa: E402
from v8.features.neutralize import NeutralizeDegradedWarning, neutralize  # noqa: E402
from v8.features.split import assert_no_overlap, walk_forward_splits  # noqa: E402
from v8.models.bagging import BaggedModel  # noqa: E402
from v8.models.gbdt import GBDTModel  # noqa: E402
from v8.models.ridge import RidgeModel  # noqa: E402

DEFAULT_OUT = "/mnt/data/siping/runs/etf_rotation_results/v8/phase2_signal.json"
DEFAULT_START = "2019-01-02"
DEFAULT_END = "2026-12-01"
DEFAULT_N_STOCKS = 800
DEFAULT_SEED = 20261210
BOARD_QUOTA: dict[str, float] = {"main": 0.40, "chinext": 0.15, "star": 0.15, "bse": 0.30}


def _res() -> dict:
    mem = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith(("MemAvailable:", "SwapTotal:", "SwapFree:")):
                    k, v = line.split(":", 1)
                    mem[k] = int(v.strip().split()[0]) // 1024  # MB
    except OSError:
        pass
    load = os.getloadavg()
    return {
        "available_mb": mem.get("MemAvailable"),
        "swap_total_mb": mem.get("SwapTotal"),
        "swap_free_mb": mem.get("SwapFree"),
        "load_1_5_15": [round(x, 2) for x in load],
        "nproc": os.cpu_count(),
    }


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


def _coverage(df: pd.DataFrame) -> dict:
    n_rows, n_cols = int(len(df)), int(df.shape[1])
    if n_rows == 0 or n_cols == 0:
        return {"n_rows": n_rows, "n_cols": n_cols, "coverage_mean": 0.0, "nan_rate_mean": 1.0}
    cov = df.notna().sum() / n_rows
    return {
        "n_rows": n_rows,
        "n_cols": n_cols,
        "coverage_mean": float(cov.mean()),
        "coverage_min": float(cov.min()),
        "coverage_max": float(cov.max()),
        "nan_rate_mean": float(1.0 - cov.mean()),
        "all_nan_cols": [c for c, v in cov.items() if v == 0.0],
    }


def _write(out: Path, payload: dict) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    tmp.replace(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--n-stocks", type=int, default=DEFAULT_N_STOCKS)
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--num-threads", type=int, default=4)
    ap.add_argument("--seeds", default="0,1,2,3,4")
    ap.add_argument("--deadline-sec", type=float, default=2300.0)
    ap.add_argument(
        "--h",
        type=int,
        default=H_DAYS,
        help="调仓周期 H（交易日，3~5；缺省 = config_v8.H_DAYS）",
    )
    args = ap.parse_args()

    out = Path(args.out)
    seeds = tuple(int(s) for s in str(args.seeds).split(",") if s.strip())
    t_all = time.perf_counter()
    res_before = _res()
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)

    src = QlibSource()
    cal = src.calendar()
    inst = src.instruments()
    symbols, board_counts = sample_symbols(inst, start, end, args.n_stocks, args.seed)
    cal_win = cal[(cal >= start) & (cal <= end)]
    print(
        f"[phase2] provider={src.provider_uri} | {start.date()}~{end.date()} | 交易日 {len(cal_win)} | "
        f"样本 {len(symbols)} 只 {board_counts} | seed={args.seed} | threads={args.num_threads} | seeds={seeds}",
        flush=True,
    )

    payload: dict = {
        "meta": {
            "provider_uri": str(src.provider_uri),
            "start": str(start.date()),
            "end": str(end.date()),
            "n_calendar_days": int(len(cal_win)),
            "n_symbols": len(symbols),
            "board_counts": board_counts,
            "seed": args.seed,
            "h_days": int(args.h),
            "train_days": TRAIN_DAYS,
            "predict_days": PREDICT_DAYS,
            "embargo_days": EMBARGO_DAYS,
            "num_threads": args.num_threads,
            "bagging_seeds": list(seeds),
            "full_run": False,
            "full_run_authorized": False,
            "cost_included": False,
            "note": "纯统计信号评估，**不计交易成本**；子集 ≠ 全市场；中性化 degraded；ST 未过滤",
        },
        "resources": {"before": res_before},
        "stages": {},
        "splits": {"folds": []},
        "models": {},
    }

    # ---------- 阶段 1：可交易池 ----------
    t0 = time.perf_counter()
    universe = build_universe(src, symbols, start, end)
    usum = universe_summary(universe)
    payload["stages"]["universe"] = {"elapsed_sec": round(time.perf_counter() - t0, 3), **{k: v for k, v in usum.items() if k != "st_disclosure"}, "st_disclosure": usum["st_disclosure"]}
    print(f"[stage1 universe] {payload['stages']['universe']['elapsed_sec']}s | 可交易率={usum['tradable_ratio']:.4f} | 原因码={usum['reason_counts']}", flush=True)

    # ---------- 阶段 2：面板 + 因子 ----------
    t0 = time.perf_counter()
    panel = src.fetch_reindexed(symbols, start, end)
    t_fetch = time.perf_counter() - t0
    t0 = time.perf_counter()
    factors = compute_factors(panel)
    t_fac = time.perf_counter() - t0
    payload["stages"]["factors"] = {"fetch_sec": round(t_fetch, 3), "elapsed_sec": round(t_fac, 3), "n_factors": len(factor_names()), **_coverage(factors)}
    print(f"[stage2 factors] fetch {t_fetch:.1f}s + compute {t_fac:.1f}s | rows={len(factors)} | 因子={factors.shape[1]}", flush=True)

    # ---------- 阶段 3：中性化（degraded，必须捕获披露） ----------
    t0 = time.perf_counter()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        neut = neutralize(factors, mode="degraded")
    t_neu = time.perf_counter() - t0
    degraded_msgs = [str(w.message) for w in caught if issubclass(w.category, NeutralizeDegradedWarning)]
    payload["stages"]["neutralize"] = {
        "elapsed_sec": round(t_neu, 3),
        "mode": "degraded",
        "degraded_disclosure_captured": bool(degraded_msgs),
        "degraded_disclosure": degraded_msgs,
        "neutralize_report": dict(neut.attrs.get("neutralize_report", {})),
        **_coverage(neut),
    }
    print(f"[stage3 neutralize] {t_neu:.1f}s | degraded 披露捕获={bool(degraded_msgs)}", flush=True)
    del factors

    # ---------- 阶段 4：标签 ----------
    t0 = time.perf_counter()
    y_raw = build_labels(panel, h=int(args.h))
    y_std = zscore(winsorize_mad(y_raw))
    payload["stages"]["labels"] = {
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "h": int(args.h),
        "coverage": float(y_raw.notna().mean()),
        "nan_rate": float(y_raw.isna().mean()),
        "label_formula": "y(T)=open(T+1+h)/open(T+1)-1（后复权比值口径）",
    }
    print(f"[stage4 labels] {payload['stages']['labels']['elapsed_sec']}s | 覆盖={payload['stages']['labels']['coverage']:.4f}", flush=True)

    # ---------- 样本掩码：可交易 + 标签非 NaN ----------
    idx = neut.index
    date_level = pd.DatetimeIndex(idx.get_level_values("date"))
    tradable = universe["tradable"].reindex(idx).fillna(False).to_numpy(dtype=bool)
    y_raw_al = y_raw.reindex(idx)
    ok = tradable & y_raw_al.notna().to_numpy()
    dates_all = pd.DatetimeIndex(sorted(date_level.unique()))
    print(f"[mask] 可交易且有标签的样本行 = {int(ok.sum())} / {len(idx)}", flush=True)

    # ---------- 阶段 5：walk-forward ----------
    splits = walk_forward_splits(dates_all, TRAIN_DAYS, PREDICT_DAYS, EMBARGO_DAYS)
    assert_no_overlap(splits, dates_all, EMBARGO_DAYS)
    payload["splits"]["n_folds"] = len(splits)
    print(f"[split] 折数 = {len(splits)}（train={TRAIN_DAYS} / embargo={EMBARGO_DAYS} / predict={PREDICT_DAYS}）", flush=True)

    preds: dict[str, list[pd.Series]] = {"ridge": [], "gbdt_bagged": []}
    labels: list[pd.Series] = []
    for k, (tr_idx, te_idx) in enumerate(splits):
        if time.perf_counter() - t_all > args.deadline_sec:
            print(f"[deadline] 第 {k} 折前超时（{args.deadline_sec}s）⇒ 停止，已完成 {k} 折", flush=True)
            payload["splits"]["stopped_early"] = True
            break
        t_fold = time.perf_counter()
        tr_dates = dates_all[tr_idx]
        te_dates = dates_all[te_idx]
        m_tr = ok & np.asarray(date_level.isin(tr_dates), dtype=bool)
        m_te = ok & np.asarray(date_level.isin(te_dates), dtype=bool)
        X_tr, X_te = neut[m_tr], neut[m_te]
        y_tr = y_std.reindex(idx)[m_tr]
        y_te_raw = y_raw_al[m_te]
        d_tr = date_level[m_tr].to_numpy()
        d_te = date_level[m_te].to_numpy()
        fold_rec = {
            "fold": k,
            "train_first": str(pd.Timestamp(tr_dates[0]).date()),
            "train_last": str(pd.Timestamp(tr_dates[-1]).date()),
            "test_first": str(pd.Timestamp(te_dates[0]).date()),
            "test_last": str(pd.Timestamp(te_dates[-1]).date()),
            "n_train": int(len(X_tr)),
            "n_test": int(len(X_te)),
        }
        if len(X_tr) == 0 or len(X_te) == 0:
            fold_rec["skipped"] = "空窗口"
            payload["splits"]["folds"].append(fold_rec)
            continue

        t0 = time.perf_counter()
        ridge = RidgeModel(alpha=1000.0).fit(X_tr, y_tr, d_tr)
        p_ridge = pd.Series(np.asarray(ridge.predict(X_te), dtype=float).ravel(), index=X_te.index)
        fold_rec["ridge_sec"] = round(time.perf_counter() - t0, 3)

        t0 = time.perf_counter()
        bag = BaggedModel(
            lambda seed: GBDTModel(seed=int(seed), num_threads=int(args.num_threads)),
            seeds=seeds,
        ).fit(X_tr, y_tr, d_tr)
        p_gbdt = pd.Series(np.asarray(bag.predict(X_te), dtype=float).ravel(), index=X_te.index)
        fold_rec["gbdt_sec"] = round(time.perf_counter() - t0, 3)

        for name, p in (("ridge", p_ridge), ("gbdt_bagged", p_gbdt)):
            ic = daily_rank_ic(p.to_numpy(), y_te_raw.to_numpy(), d_te)
            fold_rec[f"{name}_ic_mean"] = float(ic.dropna().mean()) if ic.notna().any() else None
            preds[name].append(p)
        labels.append(y_te_raw)
        fold_rec["elapsed_sec"] = round(time.perf_counter() - t_fold, 3)
        payload["splits"]["folds"].append(fold_rec)
        print(
            f"[fold {k:02d}] train {fold_rec['train_first']}~{fold_rec['train_last']} ({fold_rec['n_train']}) | "
            f"test {fold_rec['test_first']}~{fold_rec['test_last']} ({fold_rec['n_test']}) | "
            f"ridge IC={fold_rec['ridge_ic_mean']} | gbdt IC={fold_rec['gbdt_bagged_ic_mean']} | "
            f"{fold_rec['elapsed_sec']}s",
            flush=True,
        )
        payload["timing"] = {"elapsed_sec": round(time.perf_counter() - t_all, 3)}
        payload["resources"]["after"] = _res()
        _write(out, payload)

    # ---------- 阶段 6：汇总评估（不计成本） ----------
    if labels:
        y_all = pd.concat(labels)
        d_all = y_all.index.get_level_values("date").to_numpy()
        for name, parts in preds.items():
            if not parts:
                continue
            p_all = pd.concat(parts)
            stats = ic_statistics(p_all.to_numpy(), y_all.to_numpy(), d_all)
            dec = decile_analysis(p_all.to_numpy(), y_all.to_numpy(), d_all, n_groups=10)
            payload["models"][name] = {
                "ic_statistics": {k: (None if isinstance(v, float) and np.isnan(v) else v) for k, v in stats.items()},
                "decile": {
                    "group_mean_return": {int(i): float(v) for i, v in dec["group_mean_return"].items()},
                    "monotonicity": float(dec["monotonicity"]),
                    "top_bottom": float(dec["top_bottom"]),
                    "n_days": int(dec["n_days"]),
                },
                "n_pred_rows": int(len(p_all)),
            }
            print(f"[eval {name}] {payload['models'][name]['ic_statistics']}", flush=True)
    else:
        payload["models"]["_empty"] = "没有任何折产出预测"

    payload["timing"] = {"elapsed_sec": round(time.perf_counter() - t_all, 3)}
    payload["resources"]["after"] = _res()
    _write(out, payload)
    print(f"[done] {payload['timing']['elapsed_sec']}s -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
