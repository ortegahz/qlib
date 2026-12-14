"""v8 Phase 3 · **严格口径重跑**（行业/市值 PIT 中性化 ＋ ST 过滤 ＋ 真 Exp-3 单行业 ≤20%）。

🔴 隔离纪律：本脚本**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`；产物只落 `/mnt/data`。
🔴 与 `run_phase3_ablation.py`（degraded 基线）的**唯一差异 = 口径**：
    1) `ivol_60` 市场代理 = **当日可交易全市场等权平均收益率**（全市场面板 + 可交易掩码，不依赖外部指数）；
    2) 中性化 = `mode="strict"`，行业 = **申万一级 PIT**，市值 = **PIT 总股本 × 未复权收盘价**；
    3) 可交易池 = 额外施加 **ST / *ST / 退市整理期** 过滤（外部数据；**仅深市有 PIT 源**）；
    4) Exp-3 = **真行业上限 ≤20%**（`industry_map` 传 PIT 面板，`strict_industry=True`）。
🔴 缺行业 / 缺股本的 (date, symbol) 行**直接剔除**（strict 模式 fail-closed，不静默降级），
    剔除量写进产物 `stages.external.dropped_*`。

用法（服务器 ql env）：
    cd /tmp/pycharm_project_3b68a403 && \
      timeout 3000 /home/huangzhe/anaconda3/envs/ql/bin/python \
        manu/etf_rotation/v8/probes/run_phase3_strict.py \
        --out /mnt/data/siping/runs/etf_rotation_results/v8/phase3_strict.json
"""

from __future__ import annotations

import argparse
import json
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
from v8.data.external import (  # noqa: E402
    build_industry_series,
    build_log_mktcap_series,
    build_st_series,
    coverage_report,
    ext_root,
)
from v8.data.provider import DataSource, QlibSource  # noqa: E402
from v8.data.universe import build_universe, universe_summary  # noqa: E402
from v8.evaluation.metrics import decile_analysis, ic_statistics  # noqa: E402
from v8.features.chunked import compute_market_return  # noqa: E402
from v8.features.factors import compute_factors, factor_names  # noqa: E402
from v8.features.label import build_labels, winsorize_mad, zscore  # noqa: E402
from v8.features.neutralize import neutralize  # noqa: E402
from v8.features.split import assert_no_overlap, walk_forward_splits  # noqa: E402
from v8.models.bagging import BaggedModel  # noqa: E402
from v8.models.gbdt import GBDTModel  # noqa: E402
from v8.probes.run_phase3_ablation import (  # noqa: E402
    _jsonable,
    _res,
    _write,
    _yearly,
    sample_symbols,
)

DEFAULT_OUT = "/mnt/data/siping/runs/etf_rotation_results/v8/phase3_strict.json"
DEFAULT_BASELINE_PHASE3 = "/mnt/data/siping/runs/etf_rotation_results/v8/phase3_ablation.json"
DEFAULT_BASELINE_SIGNAL = "/mnt/data/siping/runs/etf_rotation_results/v8/phase2_signal.json"
DEFAULT_START = "2019-01-02"
DEFAULT_END = "2026-12-01"
DEFAULT_N_STOCKS = 800
DEFAULT_SEED = 20261210


def _is_index_like(symbol: str) -> bool:
    """cn_data 的 `instruments/all.txt` 里混进了**指数**（SH000300 / SZ399300 / SH000852…）。

    🔴 2026-12-10 实测：6178 行里有 6 个指数代码（其中 4 个代码在 SH / SZ 各出现一次 ⇒ 裸代码重复）。
    指数**不是股票** ⇒ 既不进样本池、也不进「全市场等权市场收益」。
    """
    s = str(symbol).upper()
    return s[:5] in ("SH000", "SZ399")


class _PrefetchedSource(DataSource):
    """把已经 fetch 好的原始面板喂给 `build_universe`（避免全市场重复拉一次）。"""

    name = "prefetched"

    def __init__(self, src: DataSource, raw: pd.DataFrame):
        self._src = src
        self._raw = raw

    def calendar(self) -> pd.DatetimeIndex:
        return self._src.calendar()

    def instruments(self) -> pd.DataFrame:
        return self._src.instruments()

    def fetch(self, symbols, start, end) -> pd.DataFrame:
        return self._raw


def _perf_row(rep: dict) -> dict:
    post = rep.get("fee_post", {}) or {}
    pre = rep.get("fee_pre", {}) or {}
    turn = rep.get("turnover", {}) or {}
    return {
        "fee_post_annual": post.get("annual_return"),
        "fee_post_sharpe": post.get("sharpe"),
        "fee_post_mdd": post.get("max_drawdown"),
        "fee_post_final_nav": post.get("final_nav"),
        "fee_pre_annual": pre.get("annual_return"),
        "fee_pre_sharpe": pre.get("sharpe"),
        "turnover_annual_two_sided_avg_nav": turn.get("annualized_two_sided_avg_nav"),
        "n_trades": rep.get("n_trades"),
        "fee_drag": rep.get("fee_drag"),
    }


def _baseline_phase3(path: str) -> dict | None:
    p = Path(path)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    out = {}
    for name, rec in (d.get("ablation") or {}).items():
        if not isinstance(rec, dict) or "performance" not in rec:
            continue
        out[name] = _perf_row(rec["performance"])
    return out


def _baseline_signal(path: str) -> dict | None:
    p = Path(path)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    models = d.get("models") or {}
    out = {}
    for name, rec in models.items():
        if not isinstance(rec, dict) or "ic_statistics" not in rec:
            continue
        out[name] = {
            "ic_statistics": rec.get("ic_statistics"),
            "decile": rec.get("decile"),
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--n-stocks", type=int, default=DEFAULT_N_STOCKS)
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument(
        "--symbols-file",
        default="",
        help="显式标的清单（每行一个 qlib symbol，如 SH600000）⇒ 跳过抽样（冒烟 / 复现用）",
    )
    ap.add_argument("--num-threads", type=int, default=4)
    ap.add_argument("--seeds", default="0,1,2,3,4")
    ap.add_argument("--deadline-sec", type=float, default=2900.0)
    ap.add_argument("--h", type=int, default=H_DAYS)
    ap.add_argument("--ext-root", default="")
    ap.add_argument(
        "--allow-current-industry-snapshot",
        action="store_true",
        help="显式允许用乐咕乐股**当前**行业快照兜底（含前视成分；默认关）",
    )
    ap.add_argument("--no-bulk-industry-fallback", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--baseline-phase3", default=DEFAULT_BASELINE_PHASE3)
    ap.add_argument("--baseline-signal", default=DEFAULT_BASELINE_SIGNAL)
    ap.add_argument(
        "--market-scope",
        default="full",
        choices=["full", "sample"],
        help="`full` = 用户锁定口径（当日可交易**全市场**等权平均收益）；`sample` = 旧口径（样本截面均值）⇒ 仅用于**口径拆解**",
    )
    ap.add_argument(
        "--no-st-filter",
        action="store_true",
        help="不施加 ST 过滤（仅用于**口径拆解**：把「中性化」与「ST 过滤」的贡献分开）",
    )
    args = ap.parse_args()

    out = Path(args.out)
    seeds = tuple(int(s) for s in str(args.seeds).split(",") if s.strip())
    t_all = time.perf_counter()
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    root = ext_root(args.ext_root or None)

    src = QlibSource()
    inst = src.instruments()
    if args.symbols_file:
        symbols = [
            ln.strip()
            for ln in Path(args.symbols_file).read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        board_counts = {
            b: sum(1 for s in symbols if board_of(s) == b) for b in ("main", "chinext", "star", "bse")
        }
    else:
        symbols, board_counts = sample_symbols(inst, start, end, args.n_stocks, args.seed)
    symbols = [s for s in symbols if not _is_index_like(s)]
    full_symbols = sorted(
        {str(s) for s in inst["symbol"].astype(str) if not _is_index_like(s)}
    )
    print(
        f"[strict] provider={src.provider_uri} | {start.date()}~{end.date()} | 样本 {len(symbols)} 只 {board_counts}"
        f" | 全市场 {len(full_symbols)} 只（已剔除指数）| ext={root}",
        flush=True,
    )

    payload: dict = {
        "meta": {
            "provider_uri": str(src.provider_uri),
            "start": str(start.date()),
            "end": str(end.date()),
            "n_symbols": len(symbols),
            "board_counts": board_counts,
            "seed": args.seed,
            "symbols_file": args.symbols_file or None,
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
            "external_root": str(root),
            "current_industry_snapshot_fallback": bool(
                args.allow_current_industry_snapshot and not args.no_bulk_industry_fallback
            ),
            "bulk_industry_fallback": bool(
                args.allow_current_industry_snapshot and not args.no_bulk_industry_fallback
            ),
        "market_scope": args.market_scope,
        "st_filter": not args.no_st_filter,
            "note": "严格口径：行业/市值 PIT 中性化 + ST 过滤（仅深市有 PIT 源）+ 真 Exp-3 行业上限",
        },
        "resources": {"before": _res()},
        "stages": {},
        "ablation": {},
    }

    # ---------- 阶段 1：全市场面板 + 可交易掩码 → 市场收益代理 ----------
    mkt = None
    if args.market_scope == "full":
        t0 = time.perf_counter()
        raw_full = src.fetch(full_symbols, start, end)
        t_fetch_full = time.perf_counter() - t0
        print(f"[stage1] 全市场原始面板 {len(raw_full)} 行 | {t_fetch_full:.1f}s", flush=True)

        t0 = time.perf_counter()
        cal_win = pd.DatetimeIndex(src.calendar())
        cal_win = cal_win[(cal_win >= start) & (cal_win <= end)]
        full_idx = pd.MultiIndex.from_product([cal_win, full_symbols], names=["date", "symbol"])
        st_full = build_st_series(full_idx, root=root) if not args.no_st_filter else None
        universe_full = build_universe(
            _PrefetchedSource(src, raw_full), full_symbols, start, end, st_status=st_full
        )
        usum_full = universe_summary(universe_full)
        payload["stages"]["universe_full"] = {
            "elapsed_sec": round(time.perf_counter() - t0, 3),
            "fetch_sec": round(t_fetch_full, 3),
            **{k: v for k, v in usum_full.items() if k != "st_disclosure"},
            "st_disclosure": usum_full["st_disclosure"],
        }
        t0 = time.perf_counter()
        # 🔴 必须用**补齐后的网格**（与样本侧 `fetch_reindexed` 同口径）：
        #    否则停牌后首日的 prev_close 口径与因子侧不一致（原始行 vs 网格行）。
        close_full = raw_full["close"].reindex(full_idx)
        mkt = compute_market_return(pd.DataFrame({"close": close_full}), tradable=universe_full)
        payload["stages"]["market_return"] = {
            "elapsed_sec": round(time.perf_counter() - t0, 3),
            "n_days": int(len(mkt)),
            "mean": float(mkt.mean()),
            "std": float(mkt.std()),
            "definition": "当日**可交易**全市场等权平均收益率（剔除指数；不可交易行不参与均值）",
        }
        print(
            f"[stage1] 市场收益代理 {len(mkt)} 日 | mean={float(mkt.mean()):.6f} std={float(mkt.std()):.6f} "
            f"| 全市场可交易率={usum_full['tradable_ratio']:.4f}",
            flush=True,
        )
        del raw_full, universe_full, st_full, close_full, full_idx
    else:
        payload["stages"]["market_return"] = {
            "skipped": "market_scope=sample ⇒ 沿用旧口径（样本截面收益均值，由 compute_factors 现场计算）"
        }
        print("[stage1] market_scope=sample ⇒ 不注入全市场市场收益（口径拆解用）", flush=True)

    # ---------- 阶段 2：样本面板 + 可交易池（含 ST） ----------
    t0 = time.perf_counter()
    panel = src.fetch_reindexed(symbols, start, end)
    t_fetch = time.perf_counter() - t0
    st_sample = build_st_series(panel.index, root=root)
    universe = build_universe(
        src, symbols, start, end, st_status=None if args.no_st_filter else st_sample
    )
    usum = universe_summary(universe)
    payload["stages"]["universe"] = {
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "fetch_sec": round(t_fetch, 3),
        **{k: v for k, v in usum.items() if k != "st_disclosure"},
        "st_disclosure": usum["st_disclosure"],
    }
    print(
        f"[stage2] 样本面板 {len(panel)} 行 | 可交易率={usum['tradable_ratio']:.4f} | 原因码={usum['reason_counts']}",
        flush=True,
    )

    # ---------- 阶段 3：因子（注入全市场市场收益代理） ----------
    t0 = time.perf_counter()
    factors = compute_factors(panel, market_ret=mkt)
    payload["stages"]["factors"] = {
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "n_rows": int(len(factors)),
        "n_factors": int(factors.shape[1]),
        "factor_names": list(factor_names()),
        "market_ret_injected": mkt is not None,
    }
    print(f"[stage3] 因子 {len(factors)} 行 × {factors.shape[1]} 列 | {payload['stages']['factors']['elapsed_sec']}s", flush=True)

    # ---------- 阶段 4：外部数据 PIT 对齐 + 剔除缺数据行 ----------
    t0 = time.perf_counter()
    ind_all, ind_src_all = build_industry_series(
        factors.index,
        root=root,
        allow_bulk_fallback=bool(args.allow_current_industry_snapshot and not args.no_bulk_industry_fallback),
    )
    mc_all = build_log_mktcap_series(panel, root=root, index=factors.index)
    has_ext = ind_all.notna() & mc_all.notna()
    dropped_rows = int((~has_ext).sum())
    dropped_symbols = sorted(
        {str(s) for s in factors.index.get_level_values("symbol")[~has_ext.to_numpy()]}
    )
    cov = coverage_report(factors.index, root=root)
    payload["stages"]["external"] = {
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "coverage": cov,
        "industry_source_counts": {
            str(k): int(v) for k, v in ind_src_all.value_counts().to_dict().items()
        },
        "dropped_rows_no_industry_or_mktcap": dropped_rows,
        "dropped_rows_ratio": float(dropped_rows / max(1, len(factors))),
        "n_symbols_with_any_drop": len(dropped_symbols),
        "dropped_symbols_sample": dropped_symbols[:20],
        "note": "strict 模式 fail-closed：缺行业或缺 PIT 市值的 (date, symbol) 行**直接剔除**，不静默降级",
    }
    print(
        f"[stage4] 外部数据覆盖：行业 PIT={cov['industry_pit_ratio']:.3f} 兜底={cov['industry_bulk_fallback_ratio']:.3f} "
        f"缺={cov['industry_missing_ratio']:.3f} | 股本 PIT={cov['shares_pit_ratio']:.3f} | "
        f"剔除 {dropped_rows} 行（{payload['stages']['external']['dropped_rows_ratio']:.2%}）",
        flush=True,
    )

    frame = factors[has_ext.to_numpy()]
    ind = ind_all[has_ext.to_numpy()]
    mc = mc_all[has_ext.to_numpy()]
    del factors, ind_all, mc_all

    # ---------- 阶段 5：strict 中性化 ----------
    t0 = time.perf_counter()
    neut = neutralize(frame, industry_map=ind, log_mktcap=mc, mode="strict")
    payload["stages"]["neutralize"] = {
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "mode": "strict",
        "report": dict(neut.attrs.get("neutralize_report", {})),
    }
    print(
        f"[stage5] strict 中性化完成 {payload['stages']['neutralize']['elapsed_sec']}s | "
        f"报告={payload['stages']['neutralize']['report']}",
        flush=True,
    )

    # ---------- 阶段 6：标签 + 掩码 + walk-forward ----------
    y_raw = build_labels(panel, h=int(args.h))
    y_std = zscore(winsorize_mad(y_raw))
    idx = neut.index
    date_level = pd.DatetimeIndex(idx.get_level_values("date"))
    tradable = universe["tradable"].reindex(idx).fillna(False).to_numpy(dtype=bool)
    y_raw_al = y_raw.reindex(idx)
    ok = tradable & y_raw_al.notna().to_numpy()
    dates_all = pd.DatetimeIndex(sorted(date_level.unique()))
    splits = walk_forward_splits(dates_all, TRAIN_DAYS, PREDICT_DAYS, EMBARGO_DAYS)
    assert_no_overlap(splits, dates_all, EMBARGO_DAYS)
    payload["stages"]["walk_forward"] = {"n_folds": len(splits), "folds_done": 0}
    print(f"[stage6] 折数={len(splits)} | 可训练行={int(ok.sum())}/{len(idx)}", flush=True)

    preds: list[pd.Series] = []
    labels: list[pd.Series] = []
    for k, (tr_idx, te_idx) in enumerate(splits):
        if time.perf_counter() - t_all > args.deadline_sec:
            print(f"[deadline] 训练阶段超时（已完成 {k} 折）", flush=True)
            payload["stages"]["walk_forward"]["stopped_early"] = True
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
        p = pd.Series(np.asarray(bag.predict(X_te), dtype=float).ravel(), index=X_te.index)
        preds.append(p)
        labels.append(y_raw_al[m_te])
        payload["stages"]["walk_forward"]["folds_done"] = k + 1
        print(
            f"[fold {k:02d}] test {pd.Timestamp(te_dates[0]).date()}~{pd.Timestamp(te_dates[-1]).date()} "
            f"({len(X_te)}) | {time.perf_counter() - t_f:.1f}s",
            flush=True,
        )
        payload["timing"] = {"elapsed_sec": round(time.perf_counter() - t_all, 3)}
        payload["resources"]["after"] = _res()
        _write(out, payload)

    if not preds:
        payload["ablation"]["_empty"] = "没有样本外预测，无法回测"
        _write(out, payload)
        return 0

    pred_all = pd.concat(preds)
    y_all = pd.concat(labels)
    d_all = y_all.index.get_level_values("date").to_numpy()
    stats = ic_statistics(pred_all.to_numpy(), y_all.to_numpy(), d_all)
    dec = decile_analysis(pred_all.to_numpy(), y_all.to_numpy(), d_all, n_groups=10)
    payload["signal"] = {
        "model": "gbdt_bagged_strict",
        "ic_statistics": {k: (None if isinstance(v, float) and np.isnan(v) else v) for k, v in stats.items()},
        "decile": {
            "group_mean_return": {int(i): float(v) for i, v in dec["group_mean_return"].items()},
            "monotonicity": float(dec["monotonicity"]),
            "top_bottom": float(dec["top_bottom"]),
            "n_days": int(dec["n_days"]),
        },
        "n_pred_rows": int(len(pred_all)),
    }
    print(f"[signal] {payload['signal']['ic_statistics']}", flush=True)

    scores = pred_all.unstack(level="symbol").sort_index()
    oos_first, oos_last = scores.index[0], scores.index[-1]
    panel_oos = panel[
        (panel.index.get_level_values("date") >= oos_first)
        & (panel.index.get_level_values("date") <= oos_last)
    ]
    ind_oos = ind.reindex(panel_oos.index)
    st_oos = None if args.no_st_filter else build_st_series(panel_oos.index, root=root)
    payload["meta"].update(
        {
            "oos_first": str(pd.Timestamp(oos_first).date()),
            "oos_last": str(pd.Timestamp(oos_last).date()),
            "n_oos_days_with_scores": int(len(scores)),
            "n_pred_rows": int(len(pred_all)),
        }
    )

    # ---------- 阶段 7：三组消融（Exp-3 = 真行业上限） ----------
    exps = [
        ("Exp-1_topk", {"mode": "topk"}),
        ("Exp-2_hold_buffer", {"mode": "hold_buffer", "hold_buffer_rank": HOLD_BUFFER_RANK}),
        (
            "Exp-3_optimized_strict",
            {"mode": "optimized", "industry_map": ind_oos, "strict_industry": True},
        ),
    ]
    for name, kw in exps:
        if time.perf_counter() - t_all > float(args.deadline_sec):
            payload["ablation"][name] = {"skipped": "deadline"}
            continue
        t_e = time.perf_counter()
        eng = BacktestEngine(
            panel_oos,
            scores,
            initial_capital=INITIAL_CAPITAL,
            h_days=int(args.h),
            rebalance_offset=0,
            top_k=TOP_K,
            st_status=st_oos,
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
        payload["ablation"][name] = {
            "config": {
                k: (str(v) if not isinstance(v, (int, float, str, bool, type(None))) else v)
                for k, v in kw.items()
            },
            "elapsed_sec": round(time.perf_counter() - t_e, 3),
            "performance": _jsonable(rep),
            "fees": _jsonable(res.fees),
            "turnover": _jsonable(res.turnover),
            "failures": _jsonable(res.failures),
            "summary": _jsonable(res.summary),
            "n_trades": int(len(res.trades)),
            "n_rebalance_days": int(len(res.rebalance_targets)),
            "nav_first_last": [float(res.nav.iloc[0]), float(res.nav.iloc[-1])],
            "nav_gross_first_last": [float(res.nav_gross.iloc[0]), float(res.nav_gross.iloc[-1])],
            "yearly": {"fee_post": _yearly(res.nav), "fee_pre": _yearly(res.nav_gross)},
            "row": _perf_row(rep),
        }
        print(
            f"[{name}] {payload['ablation'][name]['elapsed_sec']}s | NAV {res.nav.iloc[-1]:,.2f}"
            f"（费前 {res.nav_gross.iloc[-1]:,.2f}）| 成交 {len(res.trades)} 笔",
            flush=True,
        )
        payload["timing"] = {"elapsed_sec": round(time.perf_counter() - t_all, 3)}
        payload["resources"]["after"] = _res()
        _write(out, payload)

    # ---------- 阶段 8：与 degraded 基线对比 ----------
    base_p3 = _baseline_phase3(args.baseline_phase3)
    base_sig = _baseline_signal(args.baseline_signal)
    payload["comparison"] = {
        "baseline_phase3_path": args.baseline_phase3,
        "baseline_signal_path": args.baseline_signal,
        "baseline_phase3": base_p3,
        "baseline_signal": base_sig,
        "strict_phase3": {
            name: rec.get("row") for name, rec in payload["ablation"].items() if isinstance(rec, dict)
        },
        "strict_signal": payload["signal"],
        "caveats": [
            "基线（degraded）与本轮（strict）**除口径外还有样本差异**：strict 剔除了缺行业/缺 PIT 市值的行",
            "ST 过滤**仅深市有 PIT 源**（沪市 / 北交所历史 ST 无 akshare 源）⇒ 该口径差必须披露",
            "同一 OOS 区间内的任何对比都**不得**用于反向选参（防过拟合红线）",
        ],
    }
    payload["timing"] = {"elapsed_sec": round(time.perf_counter() - t_all, 3)}
    payload["resources"]["after"] = _res()
    _write(out, payload)
    print(f"[done] {payload['timing']['elapsed_sec']}s -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
