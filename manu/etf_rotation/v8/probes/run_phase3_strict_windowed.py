"""v8 **窗口化**严格口径跑批：训练侧「按滚动窗口按需读盘」（用户 2026-12-10 第 2 项拍板）。

🔴 隔离纪律：本脚本**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`；产物只落 `/mnt/data`。

为什么需要窗口化（实测口径）：
  * 全市场 `6,178 只 × 6,521 日 = 4,029 万行`；因子矩阵 29 列 ⇒ **≈9.4 GB**，
    再加 `concat` 临时量与中性化输出，整段装配峰值 **>20 GB**；
  * 本脚本把 `(因子, 标签, 辅助列)` **按 symbol 分片落盘**，训练时**只读本折窗口**
    （504 训练 + embargo 7 + 63 测试 = 574 日 ⇒ ≈3,546 万格 ⇒ ≈0.8 GB）⇒ 内存由**窗口**决定。
  * 数值口径与整段内存路径**逐位一致**（因子按 symbol 分片计算、标签前视按面板日期轴、
    标准化与中性化都是**逐日截面**变换）⇒ `--validate-in-memory` 做逐位比对自证。

用法（服务器 ql env）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python \
        manu/etf_rotation/v8/probes/run_phase3_strict_windowed.py \
        --out /mnt/data/siping/runs/etf_rotation_results/v8/phase3_strict_full.json \
        --feat-dir /mnt/data/siping/datasets/manu/etf_rotation/datasets/v8/features_full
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
    ext_root,
)
from v8.data.provider import DataSource, QlibSource  # noqa: E402
from v8.data.universe import build_universe, universe_summary  # noqa: E402
from v8.evaluation.metrics import decile_analysis, ic_statistics  # noqa: E402
from v8.features.chunked import (  # noqa: E402
    DEFAULT_SYMBOL_CHUNK,
    compute_market_return,
    read_features,
    read_meta,
    write_features_chunked,
)
from v8.features.factors import compute_factors  # noqa: E402
from v8.features.label import build_labels, winsorize_mad, zscore  # noqa: E402
from v8.features.neutralize import neutralize  # noqa: E402
from v8.features.split import assert_no_overlap, walk_forward_splits  # noqa: E402
from v8.models.bagging import BaggedModel  # noqa: E402
from v8.models.gbdt import GBDTModel  # noqa: E402
from v8.probes.run_phase3_ablation import _jsonable, _res, _write, _yearly, sample_symbols  # noqa: E402
from v8.probes.run_phase3_strict import _is_index_like, _perf_row  # noqa: E402

DEFAULT_OUT = "/mnt/data/siping/runs/etf_rotation_results/v8/phase3_strict_full.json"
DEFAULT_FEAT_DIR = "/mnt/data/siping/datasets/manu/etf_rotation/datasets/v8/features_full"
DEFAULT_START = "2000-01-04"
DEFAULT_END = "2026-12-01"


class _PanelSource(DataSource):
    """把**已补齐**的面板当作 `fetch` 结果喂给 `build_universe`（省掉第二次全市场拉数）。

    🔴 语义等价性：补齐后的面板里「上市前 / 退市后」是 NaN 行 ⇒ `has_row` 恒 True，
    但 `not_listed_yet` / `delisted` / `listed_lt_60d` 三个原因码由 instruments 日期优先判定，
    真正停牌仍由 `nan_ohlc` 命中 ⇒ **可交易口径与原始行版本一致**（实测：上市区间内缺行 = 0）。
    """

    name = "panel_source"

    def __init__(self, src: DataSource, panel: pd.DataFrame):
        self._src = src
        self._panel = panel

    def calendar(self) -> pd.DatetimeIndex:
        return self._src.calendar()

    def instruments(self) -> pd.DataFrame:
        return self._src.instruments()

    def fetch(self, symbols, start, end) -> pd.DataFrame:
        return self._panel


def _fit_predict_fold(X_tr, y_tr, d_tr, X_te, seeds, num_threads):
    bag = BaggedModel(
        lambda seed: GBDTModel(seed=int(seed), num_threads=int(num_threads)),
        seeds=seeds,
    ).fit(X_tr, y_tr, d_tr)
    return pd.Series(np.asarray(bag.predict(X_te), dtype=float).ravel(), index=X_te.index)


def _folds_in_memory(panel, universe, mkt, dates_all, splits, args, root):
    """整段内存路径（用于与窗口化路径**逐位比对**）。"""
    factors = compute_factors(panel, market_ret=mkt)
    ind, _ = build_industry_series(
        factors.index, root=root, allow_bulk_fallback=not args.no_bulk_industry_fallback
    )
    mc = build_log_mktcap_series(panel, root=root, index=factors.index)
    has_ext = (ind.notna() & mc.notna()).to_numpy()
    frame = factors[has_ext]
    neut = neutralize(frame, industry_map=ind[has_ext], log_mktcap=mc[has_ext], mode="strict")
    y_raw = build_labels(panel, h=int(args.h))
    y_std = zscore(winsorize_mad(y_raw))
    idx = neut.index
    date_level = pd.DatetimeIndex(idx.get_level_values("date"))
    tradable = universe["tradable"].reindex(idx).fillna(False).to_numpy(dtype=bool)
    y_raw_al = y_raw.reindex(idx)
    ok = tradable & y_raw_al.notna().to_numpy()
    preds: list[pd.Series] = []
    labels: list[pd.Series] = []
    for tr_idx, te_idx in splits:
        tr_dates, te_dates = dates_all[tr_idx], dates_all[te_idx]
        m_tr = ok & np.asarray(date_level.isin(tr_dates), dtype=bool)
        m_te = ok & np.asarray(date_level.isin(te_dates), dtype=bool)
        X_tr, X_te = neut[m_tr], neut[m_te]
        preds.append(
            _fit_predict_fold(
                X_tr,
                y_std.reindex(idx)[m_tr],
                date_level[m_tr].to_numpy(),
                X_te,
                tuple(int(s) for s in str(args.seeds).split(",") if s.strip()),
                args.num_threads,
            )
        )
        labels.append(y_raw_al[m_te])
    return preds, labels


def _folds_windowed(feat_dir, dates_all, splits, args, root, payload):
    """窗口化路径：每折只读 `[训练首, 测试末]` 的 `(因子, 标签, 辅助列)`。"""
    preds: list[pd.Series] = []
    labels: list[pd.Series] = []
    seeds = tuple(int(s) for s in str(args.seeds).split(",") if s.strip())
    for k, (tr_idx, te_idx) in enumerate(splits):
        t_f = time.perf_counter()
        tr_dates, te_dates = dates_all[tr_idx], dates_all[te_idx]
        win_start, win_end = pd.Timestamp(tr_dates[0]), pd.Timestamp(te_dates[-1])
        f_win, y_win = read_features(feat_dir, start=win_start, end=win_end)
        m_win = read_meta(feat_dir, start=win_start, end=win_end)
        ind_w, _ = build_industry_series(
            f_win.index, root=root, allow_bulk_fallback=not args.no_bulk_industry_fallback
        )
        mc_w = build_log_mktcap_series(
            m_win[["close", "factor"]], root=root, index=f_win.index
        )
        has_ext = (ind_w.notna() & mc_w.notna()).to_numpy()
        # 🔴 标签标准化必须落在**未剔除**的窗口上（逐日截面 ⇒ 与整段路径逐位一致）
        y_std_w = zscore(winsorize_mad(y_win))
        frame = f_win[has_ext]
        neut = neutralize(frame, industry_map=ind_w[has_ext], log_mktcap=mc_w[has_ext], mode="strict")
        idx = neut.index
        date_level = pd.DatetimeIndex(idx.get_level_values("date"))
        tradable = m_win["tradable"].reindex(idx).fillna(False).to_numpy(dtype=bool)
        y_raw_al = y_win.reindex(idx)
        ok = tradable & y_raw_al.notna().to_numpy()
        m_tr = ok & np.asarray(date_level.isin(tr_dates), dtype=bool)
        m_te = ok & np.asarray(date_level.isin(te_dates), dtype=bool)
        X_tr, X_te = neut[m_tr], neut[m_te]
        preds.append(_fit_predict_fold(X_tr, y_std_w.reindex(idx)[m_tr], date_level[m_tr].to_numpy(), X_te, seeds, args.num_threads))
        labels.append(y_raw_al[m_te])
        payload["stages"]["walk_forward"]["folds_done"] = k + 1
        print(
            f"[fold {k:03d}] win {win_start.date()}~{win_end.date()} | 窗口 {len(f_win)} 行 → 训练 {len(X_tr)} / 测试 {len(X_te)}"
            f" | {time.perf_counter() - t_f:.1f}s",
            flush=True,
        )
        payload["timing"] = {"elapsed_sec": round(time.perf_counter() - payload["_t_all"], 3)}
        payload["resources"]["after"] = _res()
        _write(Path(args.out), payload)
    return preds, labels


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--feat-dir", default=DEFAULT_FEAT_DIR)
    ap.add_argument("--n-stocks", type=int, default=0, help="0 = 全市场（默认）")
    ap.add_argument("--symbols-file", default="")
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    ap.add_argument("--seed", type=int, default=20261210)
    ap.add_argument("--h", type=int, default=H_DAYS)
    ap.add_argument("--num-threads", type=int, default=8)
    ap.add_argument("--seeds", default="0,1,2,3,4")
    ap.add_argument("--symbol-chunk", type=int, default=DEFAULT_SYMBOL_CHUNK)
    ap.add_argument("--deadline-sec", type=float, default=0.0, help="0 = 不设截止")
    ap.add_argument("--ext-root", default="")
    ap.add_argument("--no-bulk-industry-fallback", action="store_true")
    ap.add_argument("--no-st-filter", action="store_true")
    ap.add_argument(
        "--validate-in-memory",
        action="store_true",
        help="小样本校验：同时跑整段内存路径并与窗口化路径**逐位比对**预测分",
    )
    ap.add_argument("--skip-backtest", action="store_true", help="只跑到预测分（校验用）")
    args = ap.parse_args()

    out = Path(args.out)
    root = ext_root(args.ext_root or None)
    t_all = time.perf_counter()
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)

    src = QlibSource()
    inst = src.instruments()
    if args.symbols_file:
        symbols = [
            ln.strip()
            for ln in Path(args.symbols_file).read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        board_counts = {b: sum(1 for s in symbols if board_of(s) == b) for b in ("main", "chinext", "star", "bse")}
    elif int(args.n_stocks) > 0:
        symbols, board_counts = sample_symbols(inst, start, end, int(args.n_stocks), args.seed)
    else:
        symbols = sorted({str(s) for s in inst["symbol"].astype(str)})
        board_counts = {b: sum(1 for s in symbols if board_of(s) == b) for b in ("main", "chinext", "star", "bse")}
    symbols = [s for s in symbols if not _is_index_like(s)]
    print(
        f"[windowed] provider={src.provider_uri} | {start.date()}~{end.date()} | 标的 {len(symbols)} 只 {board_counts}"
        f" | threads={args.num_threads} | feat_dir={args.feat_dir}",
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
            "h_days": int(args.h),
            "top_k": TOP_K,
            "hold_buffer_rank": HOLD_BUFFER_RANK,
            "initial_capital": INITIAL_CAPITAL,
            "train_days": TRAIN_DAYS,
            "predict_days": PREDICT_DAYS,
            "embargo_days": EMBARGO_DAYS,
            "signal_model": "BaggedModel(GBDTModel(huber), seeds)",
            "bagging_seeds": [int(s) for s in str(args.seeds).split(",") if s.strip()],
            "num_threads": args.num_threads,
            "external_root": str(root),
            "bulk_industry_fallback": not args.no_bulk_industry_fallback,
            "st_filter": not args.no_st_filter,
            "windowed": True,
            "symbol_chunk": int(args.symbol_chunk),
            "note": "训练侧按滚动窗口按需读盘；口径与整段内存路径逐位一致（见 validation 段）",
        },
        "resources": {"before": _res()},
        "stages": {},
        "ablation": {},
        "_t_all": t_all,
    }

    # ---------- 阶段 1：面板 + 可交易池 + 市场收益代理 ----------
    t0 = time.perf_counter()
    panel = src.fetch_reindexed(symbols, start, end)
    t_fetch = time.perf_counter() - t0
    print(f"[stage1] 面板 {len(panel)} 行 × {panel.shape[1]} 列 | {t_fetch:.1f}s", flush=True)
    t0 = time.perf_counter()
    st_sample = None if args.no_st_filter else build_st_series(panel.index, root=root)
    universe = build_universe(_PanelSource(src, panel), symbols, start, end, st_status=st_sample)
    usum = universe_summary(universe)
    mkt = compute_market_return(panel[["close"]], tradable=universe)
    payload["stages"]["universe"] = {
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "fetch_sec": round(t_fetch, 3),
        **{k: v for k, v in usum.items() if k != "st_disclosure"},
        "st_disclosure": usum["st_disclosure"],
    }
    payload["stages"]["market_return"] = {
        "n_days": int(len(mkt)),
        "mean": float(mkt.mean()),
        "std": float(mkt.std()),
        "definition": "当日**可交易**全市场等权平均收益率（剔除指数；不可交易行不参与均值）",
    }
    print(
        f"[stage1] 可交易率={usum['tradable_ratio']:.4f} | 市场收益 {len(mkt)} 日 "
        f"mean={float(mkt.mean()):.6f} std={float(mkt.std()):.6f}",
        flush=True,
    )

    dates_all = pd.DatetimeIndex(sorted(panel.index.get_level_values("date").unique()))
    splits = walk_forward_splits(dates_all, TRAIN_DAYS, PREDICT_DAYS, EMBARGO_DAYS)
    assert_no_overlap(splits, dates_all, EMBARGO_DAYS)
    payload["stages"]["walk_forward"] = {"n_folds": len(splits), "folds_done": 0}
    print(f"[stage1] 折数 = {len(splits)}（train={TRAIN_DAYS}/embargo={EMBARGO_DAYS}/predict={PREDICT_DAYS}）", flush=True)

    # ---------- 阶段 2：整段内存路径（仅校验时） ----------
    preds_mem = labels_mem = None
    if args.validate_in_memory:
        t0 = time.perf_counter()
        preds_mem, labels_mem = _folds_in_memory(panel, universe, mkt, dates_all, splits, args, root)
        payload["stages"]["in_memory"] = {"elapsed_sec": round(time.perf_counter() - t0, 3)}
        print(f"[stage2] 整段内存路径完成 {payload['stages']['in_memory']['elapsed_sec']}s", flush=True)

    # ---------- 阶段 3：分片落盘（因子 / 标签 / 辅助列） ----------
    t0 = time.perf_counter()
    meta = pd.DataFrame(
        {
            "close": panel["close"],
            "factor": panel["factor"] if "factor" in panel.columns else 1.0,
            "tradable": universe["tradable"].reindex(panel.index).fillna(False).astype(bool),
        },
        index=panel.index,
    )
    manifest = write_features_chunked(
        panel,
        args.feat_dir,
        h=int(args.h),
        symbol_chunk=int(args.symbol_chunk),
        market_ret=mkt,
        meta=meta,
    )
    payload["stages"]["write_features"] = {
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "n_chunks": int(manifest["n_chunks"]),
        "symbol_chunk": int(manifest["symbol_chunk"]),
        "feat_dir": str(args.feat_dir),
        "meta_columns": ["close", "factor", "tradable"],
    }
    print(
        f"[stage3] 分片落盘 {manifest['n_chunks']} 片 | {payload['stages']['write_features']['elapsed_sec']}s → {args.feat_dir}",
        flush=True,
    )
    del panel, universe, meta

    # ---------- 阶段 4：窗口化训练 ----------
    preds, labels = _folds_windowed(args.feat_dir, dates_all, splits, args, root, payload)
    if not preds:
        payload["ablation"]["_empty"] = "没有样本外预测，无法回测"
        _write(out, {k: v for k, v in payload.items() if k != "_t_all"})
        return 0

    # ---------- 阶段 5：与整段内存路径逐位比对（校验） ----------
    if preds_mem is not None:
        a = pd.concat(preds).sort_index()
        b = pd.concat(preds_mem).sort_index()
        same_index = bool(a.index.equals(b.index))
        diff = float(np.nanmax(np.abs(a.to_numpy() - b.to_numpy()))) if same_index and len(a) else float("nan")
        nan_equal = bool((a.isna().to_numpy() == b.isna().to_numpy()).all()) if same_index else False
        payload["validation"] = {
            "in_memory_rows": int(len(b)),
            "windowed_rows": int(len(a)),
            "index_identical": same_index,
            "max_abs_diff": diff,
            "nan_mask_identical": nan_equal,
            "bitwise_identical": bool(same_index and nan_equal and diff == 0.0),
        }
        print(f"[stage5] 逐位比对：{payload['validation']}", flush=True)

    pred_all = pd.concat(preds)
    y_all = pd.concat(labels)
    d_all = y_all.index.get_level_values("date").to_numpy()
    stats = ic_statistics(pred_all.to_numpy(), y_all.to_numpy(), d_all)
    dec = decile_analysis(pred_all.to_numpy(), y_all.to_numpy(), d_all, n_groups=10)
    payload["signal"] = {
        "model": "gbdt_bagged_strict_windowed",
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
    payload["meta"].update(
        {
            "oos_first": str(pd.Timestamp(oos_first).date()),
            "oos_last": str(pd.Timestamp(oos_last).date()),
            "n_oos_days_with_scores": int(len(scores)),
            "n_pred_rows": int(len(pred_all)),
        }
    )
    _write(out, {k: v for k, v in payload.items() if k != "_t_all"})
    if args.skip_backtest:
        print(f"[done] --skip-backtest ⇒ {out}", flush=True)
        return 0

    # ---------- 阶段 6：回测（需要 OOS 面板 ⇒ 重新拉一次） ----------
    t0 = time.perf_counter()
    panel_oos = src.fetch_reindexed(symbols, oos_first, oos_last)
    st_oos = None if args.no_st_filter else build_st_series(panel_oos.index, root=root)
    ind_oos, _ = build_industry_series(
        panel_oos.index, root=root, allow_bulk_fallback=not args.no_bulk_industry_fallback
    )
    payload["stages"]["panel_oos"] = {
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "n_rows": int(len(panel_oos)),
    }
    print(f"[stage6] OOS 面板 {len(panel_oos)} 行 | {payload['stages']['panel_oos']['elapsed_sec']}s", flush=True)

    exps = [
        ("Exp-1_topk", {"mode": "topk"}),
        ("Exp-2_hold_buffer", {"mode": "hold_buffer", "hold_buffer_rank": HOLD_BUFFER_RANK}),
        ("Exp-3_optimized_strict", {"mode": "optimized", "industry_map": ind_oos, "strict_industry": True}),
    ]
    for name, kw in exps:
        if float(args.deadline_sec) > 0 and time.perf_counter() - t_all > float(args.deadline_sec):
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
        _write(out, {k: v for k, v in payload.items() if k != "_t_all"})

    payload["timing"] = {"elapsed_sec": round(time.perf_counter() - t_all, 3)}
    payload["resources"]["after"] = _res()
    _write(out, {k: v for k, v in payload.items() if k != "_t_all"})
    print(f"[done] {payload['timing']['elapsed_sec']}s -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
