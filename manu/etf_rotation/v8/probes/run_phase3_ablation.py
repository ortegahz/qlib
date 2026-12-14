"""v8 Phase 3：三组消融回测（Exp-1 无缓冲 / Exp-2 Hold Buffer / Exp-3 优化器）。

🔴 隔离纪律：本脚本**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`。
🔴 产物只落 `/mnt/data`（仓库里不许落任何数据件）。
🔴 信号 = Phase 2 同口径 walk-forward **样本外**预测（bagged LightGBM）；**不是全市场**；中性化 degraded；ST 未过滤。
🔴 Exp-3 无行业映射 ⇒ 走 **degraded**（行业上限**未施加**，只留换手惩罚 + 三处披露）。

用法（服务器 ql env）：
    cd /tmp/pycharm_project_3b68a403 && \
      timeout 3000 /home/huangzhe/anaconda3/envs/ql/bin/python \
        manu/etf_rotation/v8/probes/run_phase3_ablation.py \
        --out /mnt/data/siping/runs/etf_rotation_results/v8/phase3_ablation.json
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
from v8.backtest.engine import BacktestEngine  # noqa: E402
from v8.backtest.metrics import performance_report  # noqa: E402
from v8.config_v8 import (  # noqa: E402
    EMBARGO_DAYS,
    H_DAYS,
    HOLD_BUFFER_RANK,
    INITIAL_CAPITAL,
    PREDICT_DAYS,
    TOP_K,
    TRAIN_DAYS,
    board_of,
)
from v8.data.provider import QlibSource  # noqa: E402
from v8.data.universe import build_universe, universe_summary  # noqa: E402
from v8.features.factors import compute_factors  # noqa: E402
from v8.features.label import build_labels, winsorize_mad, zscore  # noqa: E402
from v8.features.neutralize import NeutralizeDegradedWarning, neutralize  # noqa: E402
from v8.features.split import assert_no_overlap, walk_forward_splits  # noqa: E402
from v8.models.bagging import BaggedModel  # noqa: E402
from v8.models.gbdt import GBDTModel  # noqa: E402

DEFAULT_OUT = "/mnt/data/siping/runs/etf_rotation_results/v8/phase3_ablation.json"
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
                    mem[k] = int(v.strip().split()[0]) // 1024
    except OSError:
        pass
    return {
        "available_mb": mem.get("MemAvailable"),
        "swap_free_mb": mem.get("SwapFree"),
        "load_1_5_15": [round(x, 2) for x in os.getloadavg()],
        "nproc": os.cpu_count(),
    }


def sample_symbols(
    inst,
    start,
    end,
    n,
    seed,
    *,
    exclude_bse: bool = False,
    exclude_index_like: bool = False,
    board_quota: dict[str, float] | None = None,
):
    """按板块配额确定性抽样。

    `exclude_bse=True` 时先剔北交所并把剩余板块配额重新归一；
    `exclude_index_like=True` 时先剔 `all.txt` 混入的指数。两者同时开即「与全量同口径」样本。
    """
    inst = inst.copy()
    inst["symbol"] = inst["symbol"].astype(str)
    inst = inst[(inst["start_date"] <= end) & (inst["end_date"] >= start)]
    if exclude_index_like:
        inst = inst[~inst["symbol"].str.upper().str[:5].isin(["SH000", "SZ399"])]
    if exclude_bse:
        inst = inst[inst["symbol"].map(board_of) != "bse"]
    quota = dict(board_quota or BOARD_QUOTA)
    if exclude_bse:
        quota.pop("bse", None)
    total_share = float(sum(quota.values()))
    if total_share <= 0:
        raise ValueError("board_quota 有效份额必须为正")
    quota = {k: float(v) / total_share for k, v in quota.items()}
    boards = inst["symbol"].map(board_of)
    rng = np.random.RandomState(seed)
    picked: list[str] = []
    counts: dict[str, int] = {}
    for board, share in quota.items():
        pool = sorted(inst.loc[boards == board, "symbol"].tolist())
        k = min(len(pool), int(round(n * share)))
        idx = rng.choice(len(pool), size=k, replace=False) if k else np.array([], dtype=int)
        picked += [pool[i] for i in sorted(idx)]
        counts[board] = k
    if len(picked) < n:
        rest = sorted(set(inst["symbol"]) - set(picked))
        fill = rest[: n - len(picked)]
        picked += fill
        counts["filler"] = len(fill)
    return picked, counts


def _jsonable(obj):
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        v = float(obj)
        return None if not np.isfinite(v) else v
    if isinstance(obj, float):
        return None if not np.isfinite(obj) else obj
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, pd.Series):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, pd.DataFrame):
        return obj.to_dict(orient="list")
    if isinstance(obj, (pd.Timestamp, np.datetime64)):
        return str(obj)
    return obj


def _write(out: Path, payload: dict) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    tmp.replace(out)


def _yearly(nav) -> list[dict]:
    """按自然年切分的区间收益（首年以序列首值为起点；末年可能不完整 ⇒ `n_days` 披露）。"""
    out: list[dict] = []
    prev: float | None = None
    for year, grp in nav.groupby(nav.index.year):
        start = float(prev) if prev is not None else float(grp.iloc[0])
        end = float(grp.iloc[-1])
        out.append(
            {
                "year": int(year),
                "return": (end / start - 1.0) if start else float("nan"),
                "start_nav": start,
                "end_nav": end,
                "n_days": int(len(grp)),
            }
        )
        prev = end
    return out


def _run_ablations(
    payload: dict,
    panel_oos,
    scores,
    out: Path,
    t_all: float,
    deadline_sec: float,
    h_days: int = H_DAYS,
) -> None:
    """三组消融（隔离变量：**只改组合构建**）⇒ 逐组落 JSON（跑完一组就写一次）。"""
    exps = [
        ("Exp-1_topk", {"mode": "topk"}),
        ("Exp-2_hold_buffer", {"mode": "hold_buffer", "hold_buffer_rank": HOLD_BUFFER_RANK}),
        ("Exp-3_optimized_degraded", {"mode": "optimized", "industry_map": None, "strict_industry": False}),
    ]
    for name, kw in exps:
        if time.perf_counter() - t_all > float(deadline_sec):
            print(f"[deadline] 回测阶段超时，{name} 未跑", flush=True)
            payload["ablation"][name] = {"skipped": "deadline"}
            continue
        t_e = time.perf_counter()
        eng = BacktestEngine(
            panel_oos,
            scores,
            initial_capital=INITIAL_CAPITAL,
            h_days=int(h_days),
            rebalance_offset=0,
            top_k=TOP_K,
            **kw,
        )
        res = eng.run()
        rep = performance_report(
            res.nav,
            nav_gross=res.nav_gross,
            trades=res.trades,
            initial_capital=INITIAL_CAPITAL,
            fees=res.fees,
            turnover=res.turnover,
        )
        degraded_portfolio = [
            str(v) for v in res.rebalance_portfolios.values()
            if getattr(v, "attrs", {}).get("degraded") or getattr(v, "attrs", {}).get("industry_applied") is False
        ]
        payload["ablation"][name] = {
            "config": {k: (str(v) if not isinstance(v, (int, float, str, bool, type(None))) else v) for k, v in kw.items()},
            "elapsed_sec": round(time.perf_counter() - t_e, 3),
            "performance": _jsonable(rep),
            "fees": _jsonable(res.fees),
            "turnover": _jsonable(res.turnover),
            "failures": _jsonable(res.failures),
            "summary": _jsonable(res.summary),
            "n_trades": int(len(res.trades)),
            "n_rebalance_days": int(len(res.rebalance_targets)),
            "degraded_portfolio_count": len(degraded_portfolio),
            "nav_first_last": [float(res.nav.iloc[0]), float(res.nav.iloc[-1])],
            "nav_gross_first_last": [float(res.nav_gross.iloc[0]), float(res.nav_gross.iloc[-1])],
            "yearly": {"fee_post": _yearly(res.nav), "fee_pre": _yearly(res.nav_gross)},
        }
        print(
            f"[{name}] {payload['ablation'][name]['elapsed_sec']}s | NAV {res.nav.iloc[-1]:,.2f}"
            f"（费前 {res.nav_gross.iloc[-1]:,.2f}）| 成交 {len(res.trades)} 笔",
            flush=True,
        )
        payload["timing"] = {"elapsed_sec": round(time.perf_counter() - t_all, 3)}
        payload["resources"]["after"] = _res()
        _write(out, payload)

    payload["timing"] = {"elapsed_sec": round(time.perf_counter() - t_all, 3)}
    payload["resources"]["after"] = _res()
    _write(out, payload)
    print(f"[done] {payload['timing']['elapsed_sec']}s -> {out}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--n-stocks", type=int, default=DEFAULT_N_STOCKS)
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--num-threads", type=int, default=4)
    ap.add_argument("--seeds", default="0,1,2,3,4")
    ap.add_argument("--deadline-sec", type=float, default=2900.0)
    ap.add_argument(
        "--h",
        type=int,
        default=H_DAYS,
        help="调仓周期 H（交易日，3~5；缺省 = config_v8.H_DAYS）",
    )
    ap.add_argument(
        "--scores-cache",
        default="",
        help="样本外分数缓存（parquet）。缺省 = <out 同名>_scores.parquet",
    )
    ap.add_argument(
        "--reuse-scores",
        action="store_true",
        help="命中缓存则跳过因子/中性化/训练，只重跑三组消融（秒级）",
    )
    args = ap.parse_args()

    out = Path(args.out)
    cache_path = Path(args.scores_cache) if args.scores_cache else out.with_name(out.stem + "_scores.parquet")
    seeds = tuple(int(s) for s in str(args.seeds).split(",") if s.strip())
    t_all = time.perf_counter()
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)

    src = QlibSource()
    inst = src.instruments()
    symbols, board_counts = sample_symbols(inst, start, end, args.n_stocks, args.seed)
    print(f"[phase3] 样本 {len(symbols)} 只 {board_counts} | seed={args.seed}", flush=True)

    payload: dict = {
        "meta": {
            "provider_uri": str(src.provider_uri),
            "start": str(start.date()),
            "end": str(end.date()),
            "n_symbols": len(symbols),
            "board_counts": board_counts,
            "seed": args.seed,
            "h_days": int(args.h),
            "top_k": TOP_K,
            "hold_buffer_rank": HOLD_BUFFER_RANK,
            "initial_capital": INITIAL_CAPITAL,
            "train_days": TRAIN_DAYS,
            "predict_days": PREDICT_DAYS,
            "embargo_days": EMBARGO_DAYS,
            "signal_model": "BaggedModel(GBDTModel(huber), seeds)",
            "bagging_seeds": list(seeds),
            "num_threads": args.num_threads,
            "full_run": False,
            "full_run_authorized": False,
            "note": "子集 ≠ 全市场；中性化 degraded；ST 未过滤；Exp-3 无行业映射 ⇒ degraded（行业上限未施加）",
        },
        "resources": {"before": _res()},
        "stages": {},
        "ablation": {},
    }

    # ---------- 命中分数缓存：跳过因子 / 中性化 / 训练，只重跑三组消融 ----------
    if args.reuse_scores and cache_path.exists():
        scores = pd.read_parquet(cache_path)
        symbols = [str(c) for c in scores.columns]
        board_counts = {
            b: sum(1 for s in symbols if board_of(s) == b) for b in ("main", "chinext", "star", "bse")
        }
        payload["meta"].update(
            {
                "n_symbols": len(symbols),
                "board_counts": board_counts,
                "scores_reused": True,
                "scores_cache": str(cache_path),
                "oos_first": str(pd.Timestamp(scores.index[0]).date()),
                "oos_last": str(pd.Timestamp(scores.index[-1]).date()),
                "n_oos_days_with_scores": int(len(scores)),
                "n_pred_rows": int(scores.notna().to_numpy().sum()),
            }
        )
        payload["stages"]["scores_reuse"] = {"cache": str(cache_path), "rows": int(len(scores))}
        t0 = time.perf_counter()
        panel = src.fetch_reindexed(symbols, start, end)
        payload["stages"]["panel_refetch"] = {"elapsed_sec": round(time.perf_counter() - t0, 3), "n_rows": int(len(panel))}
        oos_first, oos_last = scores.index[0], scores.index[-1]
        panel_oos = panel[
            (panel.index.get_level_values("date") >= oos_first)
            & (panel.index.get_level_values("date") <= oos_last)
        ]
        print(
            f"[reuse] 命中分数缓存 {cache_path} | {len(scores)} 日 | 面板 {len(panel_oos)} 行",
            flush=True,
        )
        _run_ablations(payload, panel_oos, scores, out, t_all, args.deadline_sec, h_days=int(args.h))
        return 0

    # ---------- 数据链路（与 Phase 2 同口径） ----------
    t0 = time.perf_counter()
    universe = build_universe(src, symbols, start, end)
    usum = universe_summary(universe)
    payload["stages"]["universe"] = {"elapsed_sec": round(time.perf_counter() - t0, 3), **{k: v for k, v in usum.items() if k != "st_disclosure"}, "st_disclosure": usum["st_disclosure"]}
    t0 = time.perf_counter()
    panel = src.fetch_reindexed(symbols, start, end)
    t_fetch = time.perf_counter() - t0
    t0 = time.perf_counter()
    factors = compute_factors(panel)
    t_fac = time.perf_counter() - t0
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        neut = neutralize(factors, mode="degraded")
    degraded_msgs = [str(w.message) for w in caught if issubclass(w.category, NeutralizeDegradedWarning)]
    payload["stages"]["factors"] = {"fetch_sec": round(t_fetch, 3), "elapsed_sec": round(t_fac, 3), "n_rows": int(len(factors)), "n_cols": int(factors.shape[1])}
    payload["stages"]["neutralize"] = {"mode": "degraded", "degraded_disclosure_captured": bool(degraded_msgs), "degraded_disclosure": degraded_msgs}
    del factors
    y_raw = build_labels(panel, h=int(args.h))
    y_std = zscore(winsorize_mad(y_raw))
    print(f"[stage] 数据链路完成 {time.perf_counter() - t_all:.1f}s", flush=True)

    idx = neut.index
    date_level = pd.DatetimeIndex(idx.get_level_values("date"))
    tradable = universe["tradable"].reindex(idx).fillna(False).to_numpy(dtype=bool)
    y_raw_al = y_raw.reindex(idx)
    ok = tradable & y_raw_al.notna().to_numpy()
    dates_all = pd.DatetimeIndex(sorted(date_level.unique()))

    # ---------- walk-forward 样本外预测（bagged GBDT） ----------
    splits = walk_forward_splits(dates_all, TRAIN_DAYS, PREDICT_DAYS, EMBARGO_DAYS)
    assert_no_overlap(splits, dates_all, EMBARGO_DAYS)
    preds: list[pd.Series] = []
    for k, (tr_idx, te_idx) in enumerate(splits):
        if time.perf_counter() - t_all > args.deadline_sec:
            print(f"[deadline] 训练阶段超时（已完成 {k} 折）", flush=True)
            payload["stages"]["walk_forward"] = {"stopped_early": True, "folds_done": k}
            break
        t_f = time.perf_counter()
        tr_dates, te_dates = dates_all[tr_idx], dates_all[te_idx]
        m_tr = ok & np.asarray(date_level.isin(tr_dates), dtype=bool)
        m_te = ok & np.asarray(date_level.isin(te_dates), dtype=bool)
        X_tr, X_te = neut[m_tr], neut[m_te]
        bag = BaggedModel(
            lambda seed: GBDTModel(seed=int(seed), num_threads=int(args.num_threads)),
            seeds=seeds,
        ).fit(X_tr, y_std.reindex(idx)[m_tr], date_level[m_tr].to_numpy())
        preds.append(pd.Series(np.asarray(bag.predict(X_te), dtype=float).ravel(), index=X_te.index))
        print(f"[fold {k:02d}] test {pd.Timestamp(te_dates[0]).date()}~{pd.Timestamp(te_dates[-1]).date()} ({len(X_te)}) | {time.perf_counter() - t_f:.1f}s", flush=True)
    payload["stages"]["walk_forward"] = {"n_folds": len(splits), "folds_done": len(preds)}

    if not preds:
        payload["ablation"]["_empty"] = "没有样本外预测，无法回测"
        _write(out, payload)
        return 0

    pred_all = pd.concat(preds)
    scores = pred_all.unstack(level="symbol").sort_index()
    oos_first, oos_last = scores.index[0], scores.index[-1]
    panel_oos = panel[(panel.index.get_level_values("date") >= oos_first) & (panel.index.get_level_values("date") <= oos_last)]
    payload["meta"]["oos_first"] = str(pd.Timestamp(oos_first).date())
    payload["meta"]["oos_last"] = str(pd.Timestamp(oos_last).date())
    payload["meta"]["n_oos_days_with_scores"] = int(len(scores))
    payload["meta"]["n_pred_rows"] = int(len(pred_all))
    print(f"[scores] {len(scores)} 个有信号的交易日 | {len(pred_all)} 条预测 | 面板 {len(panel_oos)} 行", flush=True)

    # ---------- 分数缓存（供 --reuse-scores 秒级重跑；产物落 /mnt/data，不进仓库） ----------
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        scores.to_parquet(cache_path)
        payload["meta"]["scores_cache"] = str(cache_path)
        payload["meta"]["scores_reused"] = False
    except Exception as exc:  # noqa: BLE001
        payload["meta"]["scores_cache_error"] = repr(exc)

    _run_ablations(payload, panel_oos, scores, out, t_all, args.deadline_sec, h_days=int(args.h))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
