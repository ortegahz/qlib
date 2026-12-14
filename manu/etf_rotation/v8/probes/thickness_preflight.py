"""v8 逐日截面厚度体检（**只读诊断**，不改口径 / 不重跑跑批）。

🔴 隔离纪律：本脚本**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`；**只读**
`features_full` 落盘分片与 `v8.external` 外部数据；产物只落 `/mnt/data/.../v8/`。

为什么需要它（2026-12-11 全量严格口径跑批实测）：fold 008 在 `2004-06-30` 抛
`ValueError: strict 中性化在 2004-06-30 观测数 3 <= 参数数 4（截面太薄，无法回归）`
⇒ fail-closed，整批停在 `folds_done=8`。本探针**不修任何东西**，只回答：

  1. 逐日（6,521 个交易日）到底有多少行能进 strict 中性化回归；
  2. 哪些日期会 fail-closed（`thin_dates`）；
  3. 若把起点推到「之后再也没有薄截面」的 S_T（阈值 T ∈ {30,100,300}），还剩几折 / OOS 区间；
  4. 若按「跳过薄日期并披露」方案，全跨度 95 折里有多少**测试日**变成无信号日。

口径（与 `probes/run_phase3_strict_windowed.py::_folds_windowed` 逐行同参）：
  * 行业 = `build_industry_series(index, root=ext_root(), allow_bulk_fallback=False)`（当前快照含前视，默认禁用）；
  * 市值 = `build_log_mktcap_series(meta[["close","factor"]], root=ext_root(), index=factors.index)`；
  * `has_ext = ind.notna() & mc.notna()` ⇒ strict 中性化的**输入帧**（跑批里 `frame = f_win[has_ext]`）；
  * 回归参数数 **按 `features/neutralize.py` 实际构建设计矩阵的口径**：
    `X = [1, get_dummies(industry, drop_first=True), log_mktcap]`
    ⇒ `params = 1(截距) + (K−1)(行业 dummy) + 1(市值) = K + 1`（K = 该掩码内**不同行业数**）；
    ⚠️ 需求书写的「行业 dummy 数 + 1 个 log_mktcap；**无截距**」少算了截距那一列
    （实测报错 `观测数 3 <= 参数数 4` 正是 3 观测 / 3 行业 ⇒ K+1 = 4）。本探针**两个口径都出**：
    `params_code = K + 1`（真实 fail-closed 判据）/ `params_task = K`（需求书字面口径）。
  * 真实 fail-closed 是**逐列**判定（每列按自己的 NaN 掩码建 X）⇒ 本探针额外给出
    `failclosed_dates_code` = 存在某列 `0 < n_obs_j <= K_j + 1` 的日期（这才是跑批会抛错的日期集合）。

内存：13 片**逐片流式**累加（每片 ≈3.26M 行 × 29 列 ≈ 0.76 GB），**不** concat 整段矩阵。

用法（服务器 ql env）：
    cd /tmp/pycharm_project_3b68a403 && \
      OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
      /home/huangzhe/anaconda3/envs/ql/bin/python \
        manu/etf_rotation/v8/probes/thickness_preflight.py \
        --out /mnt/data/siping/runs/etf_rotation_results/v8/thickness_preflight.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

# 🔴 线程纪律（全局铁律）：禁止框架按 nproc 扇出 —— pyarrow 读 parquet 默认吃满 80 核，
#    这里显式钉死（可用环境变量 V8_PROBE_ARROW_THREADS 覆盖，默认 4）。
try:  # noqa: SIM105
    import pyarrow as _pa

    _nt = max(1, min(4, int(os.environ.get("V8_PROBE_ARROW_THREADS", "4"))))
    _pa.set_cpu_count(_nt)
    _pa.set_io_thread_count(_nt)
except Exception:  # noqa: BLE001 —— 没有 pyarrow 就走 pandas 默认引擎
    pass

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.config_v8 import EMBARGO_DAYS, PREDICT_DAYS, TRAIN_DAYS  # noqa: E402
from v8.data.external import ext_root  # noqa: E402
from v8.features.split import walk_forward_splits  # noqa: E402

DEFAULT_FEAT_DIR = "/mnt/data/siping/datasets/manu/etf_rotation/datasets/v8/features_full"
DEFAULT_OUT = "/mnt/data/siping/runs/etf_rotation_results/v8/thickness_preflight.json"
THRESHOLDS = (30, 100, 300)
SPOT_DATES = ("2004-06-30", "2010-06-30", "2016-06-30", "2021-02-04", "2026-11-02")


def _res() -> dict:
    """轻量资源快照（只读 /proc，不起子进程）。"""
    out: dict[str, object] = {}
    try:
        out["loadavg"] = [round(x, 2) for x in os.getloadavg()]
    except Exception:  # noqa: BLE001
        pass
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith(("MemTotal:", "MemAvailable:")):
                k, v = line.split(":", 1)
                out[k + "_MB"] = int(int(v.strip().split()[0]) / 1024)
    except Exception:  # noqa: BLE001
        pass
    return out


def _scan_shard(task):
    """扫一片（≈500 只 × 6,521 日）：逐日计数 + 逐 (date, industry) 的列存在位图。

    返回的都是**逐日 / 逐行业**的小数组（≪ 片内行数），父进程再跨片累加。
    """
    feat_dir, item, root_str, factor_names = task
    from v8.data.external import build_industry_series, build_log_mktcap_series

    t0 = time.perf_counter()
    f = pd.read_parquet(Path(feat_dir) / item["factors_file"])
    idx = f.index
    cols = [c for c in factor_names if c in f.columns]
    missing_cols = [c for c in factor_names if c not in f.columns]
    ok = f[cols].notna().to_numpy()
    del f
    m = pd.read_parquet(Path(feat_dir) / item["meta_file"])
    ind, _src = build_industry_series(idx, root=root_str, allow_bulk_fallback=False)
    mc = build_log_mktcap_series(m[["close", "factor"]], root=root_str, index=idx)
    del m
    has_ext = (ind.notna() & mc.notna()).to_numpy()

    dates_level = pd.DatetimeIndex(idx.get_level_values("date"))
    date_codes, uniq = pd.factorize(dates_level, sort=True)
    n_dates = len(uniq)
    n = len(idx)
    ncols = len(cols)
    all_ok = ok.all(axis=1)

    def _cnt(mask: np.ndarray) -> np.ndarray:
        return np.bincount(date_codes[mask], minlength=n_dates).astype(np.int64)

    out: dict[str, object] = {
        "chunk": int(item["chunk"]),
        "rows": int(n),
        "n_symbols": int(item.get("n_symbols", 0)),
        "dates": pd.DatetimeIndex(uniq),
        "cols": cols,
        "missing_cols": missing_cols,
        "n_rows": np.bincount(date_codes, minlength=n_dates).astype(np.int64),
        "n_factor_ok": _cnt(all_ok),
        "n_ext": _cnt(has_ext),
        "n_strict_usable": _cnt(all_ok & has_ext),
    }
    per_col_obs = np.zeros((n_dates, ncols), dtype=np.int64)
    for j in range(ncols):
        per_col_obs[:, j] = _cnt(ok[:, j] & has_ext)
    out["per_col_obs"] = per_col_obs
    for name in ("ivol_60", "vol_60"):
        if name in cols:
            j = cols.index(name)
            out[f"n_{name}_ok"] = _cnt(ok[:, j])
            out[f"n_{name}_ok_ext"] = _cnt(ok[:, j] & has_ext)

    # ---- 逐 (date, industry) 的「列非 NaN 存在」位图 ⇒ 还原每列的 K_j（不同行业数）
    ext_pos = np.flatnonzero(has_ext)
    if len(ext_pos):
        ind_vals = np.asarray(ind.to_numpy()[ext_pos], dtype=str)
        ind_names, ind_codes = np.unique(ind_vals, return_inverse=True)
        n_ind = len(ind_names)
        key = date_codes[ext_pos].astype(np.int64) * n_ind + ind_codes
        n_keys = n_dates * n_ind
        pres = np.zeros((n_dates, n_ind, ncols), dtype=bool)
        for j in range(ncols):
            sel = ok[ext_pos, j]
            pres[:, :, j] = (np.bincount(key[sel], minlength=n_keys) > 0).reshape(n_dates, n_ind)
        pres_all = (np.bincount(key[all_ok[ext_pos]], minlength=n_keys) > 0).reshape(n_dates, n_ind)
        out["ind_names"] = [str(x) for x in ind_names]
        out["pres"] = pres
        out["pres_all"] = pres_all
    else:
        out["ind_names"] = []
        out["pres"] = np.zeros((n_dates, 0, ncols), dtype=bool)
        out["pres_all"] = np.zeros((n_dates, 0), dtype=bool)
    out["sec"] = round(time.perf_counter() - t0, 2)
    return out


def _folds_summary(dates: pd.DatetimeIndex) -> dict:
    """从 `dates` 起跑 walk-forward（train=504 / embargo=7 / predict=63，步长 63）。"""
    try:
        splits = walk_forward_splits(dates)
    except Exception as exc:  # noqa: BLE001 —— 历史不足时如实记录
        return {"n_folds": 0, "error": f"{type(exc).__name__}: {exc}", "n_days": int(len(dates))}
    if not splits:
        return {"n_folds": 0, "error": "splits 为空", "n_days": int(len(dates))}
    oos_start = pd.Timestamp(dates[splits[0][1][0]])
    oos_end = pd.Timestamp(dates[splits[-1][1][-1]])
    return {
        "n_folds": int(len(splits)),
        "n_days": int(len(dates)),
        "train_start": str(pd.Timestamp(dates[splits[0][0][0]]).date()),
        "oos_start": str(oos_start.date()),
        "oos_end": str(oos_end.date()),
        "n_oos_days": int(sum(len(te) for _, te in splits)),
        "first_fold": {
            "train": [str(pd.Timestamp(dates[splits[0][0][0]]).date()), str(pd.Timestamp(dates[splits[0][0][-1]]).date())],
            "test": [str(pd.Timestamp(dates[splits[0][1][0]]).date()), str(pd.Timestamp(dates[splits[0][1][-1]]).date())],
        },
        "last_fold": {
            "train": [str(pd.Timestamp(dates[splits[-1][0][0]]).date()), str(pd.Timestamp(dates[splits[-1][0][-1]]).date())],
            "test": [str(pd.Timestamp(dates[splits[-1][1][0]]).date()), str(pd.Timestamp(dates[splits[-1][1][-1]]).date())],
        },
    }


def _by_year(dates: pd.DatetimeIndex, mask: np.ndarray) -> dict:
    if not mask.any():
        return {}
    yrs = pd.DatetimeIndex(dates[mask]).year
    vc = pd.Series(yrs).value_counts().sort_index()
    return {str(int(k)): int(v) for k, v in vc.items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--feat-dir", default=DEFAULT_FEAT_DIR)
    ap.add_argument("--ext-root", default="")
    ap.add_argument("--workers", type=int, default=1, help="进程池 worker 数（≤4；默认 1 = 单进程串行）")
    ap.add_argument("--stagger-sec", type=float, default=30.0, help="前 workers 个通道的错峰间隔（秒）")
    ap.add_argument("--limit-shards", type=int, default=0, help=">0 ⇒ 只扫前 N 片（smoke 用，产物不可用于决策）")
    ap.add_argument("--no-per-date", action="store_true", help="不落逐日明细（只落汇总）")
    args = ap.parse_args()

    t_all = time.perf_counter()
    feat_dir = Path(args.feat_dir)
    manifest = json.loads((feat_dir / "manifest.json").read_text(encoding="utf-8"))
    factor_names = [str(c) for c in manifest["factor_names"]]
    files = list(manifest["files"])
    if int(args.limit_shards) > 0:
        files = files[: int(args.limit_shards)]
    root = str(ext_root(args.ext_root or None))

    payload: dict[str, object] = {
        "probe": "v8/thickness_preflight",
        "mode": "read_only_diagnostic",
        "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
        "feat_dir": str(feat_dir),
        "ext_root": root,
        "n_shards_scanned": len(files),
        "shards_total_in_manifest": int(manifest["n_chunks"]),
        "factor_names": factor_names,
        "split_params": {"train": int(TRAIN_DAYS), "embargo": int(EMBARGO_DAYS), "predict": int(PREDICT_DAYS)},
        "notes": {
            "params_code": "K + 1 = 1(截距) + (K-1)(行业 dummy, drop_first) + 1(log_mktcap)；K = 该列 NaN 掩码内不同行业数 —— 与 features/neutralize.py 实际设计矩阵一致",
            "params_task": "K（需求书字面口径：行业 dummy 数 + 1 个 log_mktcap，无截距）—— 少算截距一列",
            "failclosed_rule": "存在某列 j 使 0 < n_obs_j <= K_j + 1 ⇒ 该日 strict 中性化抛 ValueError（逐列判定，与跑批同源）",
            "n_factor_ok": "该日 29 个因子列全部非 NaN 的行数（不要求行业/市值）",
            "n_strict_usable": "n_factor_ok 且有 PIT 行业 且有 PIT log_mktcap 的行数",
            "skip_plan_definition": "无信号日 = failclosed_dates_code（真实会抛错的日期）；另附 thin_dates 口径对照",
        },
        "resources": {"before": _res()},
    }

    tasks = [(str(feat_dir), item, root, factor_names) for item in files]
    results: list[dict] = []
    if int(args.workers) <= 1:
        for t in tasks:
            r = _scan_shard(t)
            results.append(r)
            print(f"[shard {r['chunk']:04d}] rows={r['rows']:,} dates={len(r['dates'])} {r['sec']}s", flush=True)
    else:
        import multiprocessing as mp
        from concurrent.futures import ProcessPoolExecutor

        ctx = mp.get_context("spawn")
        with ProcessPoolExecutor(max_workers=int(args.workers), mp_context=ctx) as ex:
            futs = []
            for i, t in enumerate(tasks):
                if i < int(args.workers) and i > 0 and float(args.stagger_sec) > 0:
                    time.sleep(float(args.stagger_sec))  # 通道错峰
                futs.append(ex.submit(_scan_shard, t))
            for fu in futs:
                r = fu.result()
                results.append(r)
                print(f"[shard {r['chunk']:04d}] rows={r['rows']:,} dates={len(r['dates'])} {r['sec']}s", flush=True)

    # ---------------- 跨片合并 ----------------
    all_dates = pd.DatetimeIndex(sorted(set().union(*[set(r["dates"]) for r in results])))
    n_dates = len(all_dates)
    cols = results[0]["cols"]
    ncols = len(cols)
    axis_identical = all(len(r["dates"]) == n_dates and (r["dates"] == all_dates).all() for r in results)

    def _sum(key: str) -> np.ndarray:
        acc = np.zeros(n_dates, dtype=np.int64)
        for r in results:
            s = pd.Series(r[key], index=r["dates"])
            acc += s.reindex(all_dates).fillna(0).to_numpy(dtype=np.int64)
        return acc

    n_rows = _sum("n_rows")
    n_factor_ok = _sum("n_factor_ok")
    n_ext = _sum("n_ext")
    n_strict_usable = _sum("n_strict_usable")
    per_col_obs = np.zeros((n_dates, ncols), dtype=np.int64)
    for r in results:
        pos = all_dates.get_indexer(r["dates"])
        per_col_obs[pos, :] += r["per_col_obs"]
    extra: dict[str, np.ndarray] = {}
    for name in ("ivol_60", "vol_60"):
        for suffix in ("_ok", "_ok_ext"):
            key = f"n_{name}{suffix}"
            if key in results[0]:
                extra[key] = _sum(key)

    pres_global: dict[str, np.ndarray] = {}
    pres_all_global: dict[str, np.ndarray] = {}
    for r in results:
        pos = all_dates.get_indexer(r["dates"])
        for i, nm in enumerate(r["ind_names"]):
            g = pres_global.setdefault(nm, np.zeros((n_dates, ncols), dtype=bool))
            g[pos, :] |= r["pres"][:, i, :]
            ga = pres_all_global.setdefault(nm, np.zeros(n_dates, dtype=bool))
            ga[pos] |= r["pres_all"][:, i]
    ind_list = sorted(pres_global)
    K_col = np.zeros((n_dates, ncols), dtype=np.int64)
    for nm in ind_list:
        K_col += pres_global[nm].astype(np.int64)
    K_allok = np.zeros(n_dates, dtype=np.int64)
    for nm in ind_list:
        K_allok += pres_all_global[nm].astype(np.int64)

    params_col = K_col + 1
    fail_col = (per_col_obs > 0) & (per_col_obs <= params_col)
    failclosed_code = fail_col.any(axis=1)
    n_fail_cols = fail_col.sum(axis=1)
    margin = np.where(per_col_obs > 0, per_col_obs - params_col, np.iinfo(np.int64).max)
    min_margin = margin.min(axis=1)
    params_code = K_allok + 1
    params_task = K_allok
    thin_code = n_strict_usable <= params_code
    thin_task = n_strict_usable <= params_task

    def _dates_of(mask: np.ndarray) -> list[str]:
        return [str(pd.Timestamp(d).date()) for d in all_dates[mask]]

    def _first_last(mask: np.ndarray) -> dict:
        if not mask.any():
            return {"count": 0, "first": None, "last": None}
        ds = all_dates[mask]
        return {"count": int(mask.sum()), "first": str(pd.Timestamp(ds[0]).date()), "last": str(pd.Timestamp(ds[-1]).date())}

    # ---------------- 决策汇总 ----------------
    thresholds: dict[str, dict] = {}
    for T in THRESHOLDS:
        below = np.flatnonzero(n_strict_usable < T)
        s_idx = 0 if len(below) == 0 else int(below[-1]) + 1
        if s_idx >= n_dates:
            thresholds[str(T)] = {
                "S_T": None,
                "note": "全跨度内没有任何一天 n_strict_usable >= T",
                "n_days_below_T": int(len(below)),
                "last_day_below_T": str(pd.Timestamp(all_dates[below[-1]]).date()) if len(below) else None,
                "folds": {"n_folds": 0},
            }
            continue
        s_date = pd.Timestamp(all_dates[s_idx])
        sub = all_dates[s_idx:]
        thresholds[str(T)] = {
            "S_T": str(s_date.date()),
            "n_days_below_T": int(len(below)),
            "last_day_below_T": str(pd.Timestamp(all_dates[below[-1]]).date()) if len(below) else None,
            "n_days_from_S_T": int(len(sub)),
            "n_strict_usable_min_from_S_T": int(n_strict_usable[s_idx:].min()),
            "folds": _folds_summary(sub),
        }

    years = pd.DatetimeIndex(all_dates).year
    yearly: dict[str, dict] = {}
    for y in sorted(set(int(v) for v in years)):
        m = years == y
        yearly[str(y)] = {
            "n_days": int(m.sum()),
            "n_strict_usable_min": int(n_strict_usable[m].min()),
            "n_strict_usable_median": float(np.median(n_strict_usable[m])),
            "n_strict_usable_max": int(n_strict_usable[m].max()),
            "n_factor_ok_min": int(n_factor_ok[m].min()),
            "n_factor_ok_median": float(np.median(n_factor_ok[m])),
            "n_rows_min": int(n_rows[m].min()),
            "n_rows_max": int(n_rows[m].max()),
            "n_failclosed_days": int(failclosed_code[m].sum()),
            "n_thin_days": int(thin_code[m].sum()),
        }

    full_folds = _folds_summary(all_dates)
    splits_full = walk_forward_splits(all_dates) if full_folds.get("n_folds") else []
    test_idx = np.concatenate([te for _, te in splits_full]) if splits_full else np.array([], dtype=np.int64)
    test_mask = np.zeros(n_dates, dtype=bool)
    if len(test_idx):
        test_mask[test_idx] = True
    skip_plan = {
        "definition": "无信号日 = failclosed_dates_code（strict 中性化会抛错的日期）",
        "n_test_days_total": int(test_mask.sum()),
        "n_test_days_no_signal": int((test_mask & failclosed_code).sum()),
        "no_signal_test_days_by_year": _by_year(all_dates, test_mask & failclosed_code),
        "n_test_days_thin_task_def": int((test_mask & thin_code).sum()),
        "thin_task_test_days_by_year": _by_year(all_dates, test_mask & thin_code),
        "n_test_days_thin_no_intercept": int((test_mask & thin_task).sum()),
    }

    # 每折窗口内是否含 fail-closed 日期（= 当前代码下该折会不会崩）+ 首个崩的折
    fold_crash: list[dict] = []
    for k, (tr, te) in enumerate(splits_full):
        lo, hi = int(tr[0]), int(te[-1])
        hit = np.flatnonzero(failclosed_code[lo : hi + 1])
        if len(hit):
            fold_crash.append({"fold": k, "first_fail_date": str(pd.Timestamp(all_dates[lo + int(hit[0])]).date()), "n_fail_days_in_window": int(len(hit))})

    spot: dict[str, dict] = {}
    for sd in SPOT_DATES:
        ts = pd.Timestamp(sd)
        if ts not in all_dates:
            spot[sd] = {"present": False}
            continue
        i = int(all_dates.get_loc(ts))
        failing = [cols[j] for j in range(ncols) if fail_col[i, j]]
        spot[sd] = {
            "present": True,
            "n_rows": int(n_rows[i]),
            "n_factor_ok": int(n_factor_ok[i]),
            "n_ext": int(n_ext[i]),
            "n_strict_usable": int(n_strict_usable[i]),
            "n_ivol_60_ok": int(extra.get("n_ivol_60_ok", np.zeros(1))[i]) if "n_ivol_60_ok" in extra else None,
            "n_vol_60_ok": int(extra.get("n_vol_60_ok", np.zeros(1))[i]) if "n_vol_60_ok" in extra else None,
            "n_ivol_60_ok_ext": int(extra["n_ivol_60_ok_ext"][i]) if "n_ivol_60_ok_ext" in extra else None,
            "n_vol_60_ok_ext": int(extra["n_vol_60_ok_ext"][i]) if "n_vol_60_ok_ext" in extra else None,
            "params_code": int(params_code[i]),
            "params_task": int(params_task[i]),
            "n_industries_allok": int(K_allok[i]),
            "failclosed_code": bool(failclosed_code[i]),
            "failing_columns": failing,
            "failing_columns_detail": [
                {"col": cols[j], "n_obs": int(per_col_obs[i, j]), "K": int(K_col[i, j]), "params": int(params_col[i, j])}
                for j in range(ncols)
                if fail_col[i, j]
            ],
            "thin_code": bool(thin_code[i]),
            "thin_task": bool(thin_task[i]),
        }

    payload["summary"] = {
        "n_dates": int(n_dates),
        "date_min": str(pd.Timestamp(all_dates[0]).date()),
        "date_max": str(pd.Timestamp(all_dates[-1]).date()),
        "date_axis_identical_across_shards": bool(axis_identical),
        "n_rows_per_date_min": int(n_rows.min()),
        "n_rows_per_date_max": int(n_rows.max()),
        "total_rows": int(n_rows.sum()),
        "n_industries_total": int(len(ind_list)),
        "industries": ind_list,
        "thin_dates": {
            "definition": "n_strict_usable <= params_code(=K+1)",
            **_first_last(thin_code),
            "dates": _dates_of(thin_code),
        },
        "thin_dates_no_intercept": {
            "definition": "n_strict_usable <= params_task(=K，需求书字面口径)",
            **_first_last(thin_task),
            "dates": _dates_of(thin_task),
        },
        "failclosed_dates_code": {
            "definition": "存在某列 0 < n_obs_j <= K_j + 1（逐列口径 = 跑批真实抛错集合）",
            **_first_last(failclosed_code),
            "dates": _dates_of(failclosed_code),
            "n_fail_columns_max": int(n_fail_cols.max()) if n_dates else 0,
        },
        "thresholds": thresholds,
        "full_span_folds": full_folds,
        "skip_plan": skip_plan,
        "folds_with_failclosed_date": {
            "n_folds": int(len(fold_crash)),
            "first_crash_fold": fold_crash[0]["fold"] if fold_crash else None,
            "first_crash_date": fold_crash[0]["first_fail_date"] if fold_crash else None,
            "detail": fold_crash[:50],
        },
        "yearly": yearly,
        "spot_checks": spot,
    }

    if not args.no_per_date:
        rows = []
        for i in range(n_dates):
            rec = {
                "date": str(pd.Timestamp(all_dates[i]).date()),
                "n_rows": int(n_rows[i]),
                "n_factor_ok": int(n_factor_ok[i]),
                "n_ext": int(n_ext[i]),
                "n_strict_usable": int(n_strict_usable[i]),
                "params_code": int(params_code[i]),
                "params_task": int(params_task[i]),
                "n_industries_allok": int(K_allok[i]),
                "failclosed_code": bool(failclosed_code[i]),
                "n_fail_columns": int(n_fail_cols[i]),
                "min_margin_code": int(min_margin[i]) if min_margin[i] != np.iinfo(np.int64).max else None,
                "thin_code": bool(thin_code[i]),
                "thin_task": bool(thin_task[i]),
            }
            for k, v in extra.items():
                rec[k] = int(v[i])
            rows.append(rec)
        payload["per_date"] = rows

    payload["shard_timing_sec"] = {str(r["chunk"]): r["sec"] for r in results}
    payload["resources"]["after"] = _res()
    payload["elapsed_sec"] = round(time.perf_counter() - t_all, 2)
    payload["partial"] = bool(int(args.limit_shards) > 0)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    s = payload["summary"]
    print(
        f"[done] dates={s['n_dates']} rows/date={s['n_rows_per_date_min']}~{s['n_rows_per_date_max']}"
        f" | thin(参数=K+1)={s['thin_dates']['count']} | failclosed(逐列)={s['failclosed_dates_code']['count']}"
        f" | 全跨度折数={s['full_span_folds'].get('n_folds')}"
        f" | 首个崩折={s['folds_with_failclosed_date']['first_crash_fold']}@{s['folds_with_failclosed_date']['first_crash_date']}"
        f" | {payload['elapsed_sec']}s -> {out}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
