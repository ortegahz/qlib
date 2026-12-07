#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 V4 · **路线 B**：S 层并入 PIT 基本面/资金流因子**重训**（配对控制变量检验）。

【问的问题】
  在 **S 层**（个股打分）里并入 V4 的 **PIT 基本面 / 资金流** 因子重训，
  能不能把 S 层的**预测精度**从 V2 的基线（val 段截面 RankIC **0.072281** / t **4.22** / n=**46**）
  拉起来？并且这个提升在 **2019–2023 五折滚动前推（25 交易日 Embargo）**上**站得住**？

【🔴 硬隔离（rules.md §十四.184 铁律四）】
  本文件**不 import、不改写** V2 的任何**可执行模块** ⇒
  * 标签 / 超参 / 切分 / 消融锚点 / 交易栅格 / RankIC 口径 **全部照抄** V2
    （常量落在 :mod:`config_v4`，切分落在 :mod:`splits_v4`，特征落在 :mod:`handler_v4`）；
  * **只读** V2 的**冻结产物**（``v2/_walkforward/stock_scores_v2_wf*.csv``、
    ``v2/ablation_val/stock_scores_v2_val_ablate_roc5.csv``）当**对照臂**。

【成对检验的设计（不许只看单边数字）】
  | 臂 | S 层特征 | 说明 |
  | --- | --- | --- |
  | ``control`` | Alpha158（消融 ROC5） | **V2 同口径**（V4 管线重跑 ⇒ 验证复刻） |
  | ``exp``     | Alpha158（消融 ROC5）**＋ V4 因子列** | 路线 B 的实验臂 |
  | ``v2_frozen`` | V2 冻结产物（只读） | **V2 的权威对照数**（0.072281 / t=4.22 / n=46） |

  三条对照同时给：
  1. **自证**：``control`` 必须复现 ``v2_frozen``（同 val 窗 / 同栅格 / 同池 ⇒ RankIC 逐项对上）；
  2. **配对**：``exp`` vs ``control``（同一管线、同一切分、只差 V4 因子列）；
  3. **对标**：``exp`` vs ``v2_frozen``（V2 权威基线 0.072281 / t=4.22 / n=46）。

【🔴 绝不触碰 2024 年起的单盲段】
  OOS 只到 2023-12-31；``splits_v4.assert_fold_discipline`` 会在越界时**直接 raise**。

【产物】只落 ``<RESULTS_ROOT>/v4/route_b/``（守卫：越界即 raise）。
"""

from __future__ import annotations

import argparse
import json
import math
import pickle
import platform
import sys
import time
import warnings
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

_V4_DIR = Path(__file__).resolve().parent
if str(_V4_DIR) not in sys.path:
    sys.path.insert(0, str(_V4_DIR))

import config_v4 as C  # noqa: E402
import handler_v4 as H  # noqa: E402
import splits_v4 as SP  # noqa: E402

#: 🔴 V2 的**冻结产物**（只读）：5 折 S 层分数（打分池 = all）
V2_WALKFORWARD_DIR = Path("/mnt/data/siping/runs/etf_rotation_results/v2/_walkforward")
#: 🔴 V2 的**冻结产物**（只读）：消融判定用的 val 段分数（打分池 = csi300）
V2_ABLATION_VAL_DIR = Path("/mnt/data/siping/runs/etf_rotation_results/v2/ablation_val")
#: 🔴 V2 冻结件里的 S 层基线（``ablation_choice.json``：ablate_roc5 那一行）
V2_S_BASELINE = {"ic": 0.072281, "icir": 0.621707, "t_stat": 4.2166, "n_cross_sections": 46}
#: 🔴 V2 冻结件里的 **ETF 层**基线（路线 A 的对照）
#: 🔴 **双边换手必须与单边并列落盘**（`rules.md` 换手口径铁律）⇒ 两个键都在同一个 dict 里
V2_E_BASELINE = {"etf_rank_ic": 0.04882771659192434, "annualized_return": 0.135115265855817,
                  "annualized_turnover": 14.100247974306782,
                  "annualized_turnover_one_way": 7.050123987153391}


# ----------------------------------------------------------------- 工具
def md5_of(path: Path) -> str:
    import hashlib

    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if hasattr(obj, "item") and not isinstance(obj, (str, bytes, bool, int)):
        try:
            return _json_safe(obj.item())
        except Exception:  # pragma: no cover
            return str(obj)
    if isinstance(obj, (str, int, bool)) or obj is None:
        return obj
    return str(obj)


def init_qlib(provider_uri: str) -> None:
    """初始化 qlib（**必须先 init**，否则 handler 构造直接报错）。"""
    import qlib
    from qlib.constant import REG_CN

    qlib.init(provider_uri=str(provider_uri), region=REG_CN)


# ----------------------------------------------------------------- handler 构建
def _infer_processors(frozen=None, keep_nan_cols: tuple[str, ...] = ()):
    """推理期处理器链：``ProcessInf`` → 归一化 → ``Fillna``（**照抄 V2 口径**）。

    🔴 ``keep_nan_cols`` 非空 ⇒ 用 :class:`FillnaKeepNaN` 顶替 qlib 自带 ``Fillna``
       ⇒ **只填 Alpha158 列**，V4 因子列的 NaN 原样进 LightGBM（原生分桶）。
    """
    base = [
        {"class": "ProcessInf", "kwargs": {}},
        {"class": "ZScoreNorm", "kwargs": {"fields_group": "feature"}},
    ]
    if keep_nan_cols:
        base.append(H.fillna_keep_nan_class()(keep_nan_cols=keep_nan_cols, fill_value=0.0))
    else:
        base.append({"class": "Fillna", "kwargs": {"fields_group": "feature", "fill_value": 0}})
    if frozen is None:
        return base
    return [
        {"class": "ProcessInf", "kwargs": {}},
        frozen,
        base[-1],
    ]


def _learn_processors():
    """学习期处理器链：``DropnaLabel`` → ``CSRankNorm``（与 V2 同口径）。"""
    return [
        {"class": "DropnaLabel", "kwargs": {}},
        {"class": "CSRankNorm", "kwargs": {"fields_group": "label"}},
    ]


def build_train_handler(universe: str, drop: tuple[str, ...], fit_end: str,
                        v4_panel=None):
    """训练期 handler：股票池 = universe，**fit 窗 = 裁剪后的训练段**。"""
    handler_cls = H.alpha158_v4_handler_class(drop)
    keep = H.V4_S_FEATURE_COLS if v4_panel is not None else ()
    return handler_cls(
        start_time=C.START_TIME,
        end_time=fit_end,
        fit_start_time=C.FIT_START,
        fit_end_time=fit_end,
        instruments=universe,
        label=([C.LABEL_EXPRESSION], ["LABEL0"]),
        infer_processors=_infer_processors(keep_nan_cols=keep),
        learn_processors=_learn_processors(),
        v4_panel=v4_panel,
    )


def build_score_handler(universe: str, drop: tuple[str, ...], frozen,
                        start_time: str, end_time: str, v4_panel=None):
    """打分期 handler：股票池 = 打分池，**归一化统计量冻结自训练期**。"""
    handler_cls = H.alpha158_v4_handler_class(drop)
    keep = H.V4_S_FEATURE_COLS if v4_panel is not None else ()
    return handler_cls(
        start_time=start_time,
        end_time=end_time,
        fit_start_time=C.FIT_START,
        fit_end_time=frozen.fit_end_time,
        instruments=universe,
        label=([C.LABEL_EXPRESSION], ["LABEL0"]),
        infer_processors=_infer_processors(frozen, keep_nan_cols=keep),
        learn_processors=[],
        v4_panel=v4_panel,
    )


def extract_frozen_norm(fit_handler):
    """从训练期 handler 里取出拟合好的 ZScoreNorm，冻结成推理期可用的实例。

    🔴 与 V2 同款逻辑；**额外**把「整列 NaN」的统计量兜底成 ``mean=0 / std=1``
       （V4 因子列在早期训练窗可能整列缺失 ⇒ 不能让归一化把整列毁成 NaN）。
    """
    from qlib.data.dataset.processor import ZScoreNorm

    frozen_cls = H.frozen_norm_class()
    zs = None
    for proc in fit_handler.get_all_processors():
        if isinstance(proc, ZScoreNorm) and not isinstance(proc, frozen_cls):
            zs = proc
    if zs is None:
        raise RuntimeError("训练期 handler 里找不到 ZScoreNorm")
    mean = np.array(zs.mean_train, copy=True)
    std = np.array(zs.std_train, copy=True)
    bad = ~np.isfinite(mean) | ~np.isfinite(std)
    if bad.any():
        _log(f"[WARN] 归一化统计量含 NaN/Inf 的列 {int(bad.sum())} 个 ⇒ 兜底成 mean=0/std=1")
        mean[bad] = 0.0
        std[bad] = 1.0
    frozen = frozen_cls(zs.fit_start_time, zs.fit_end_time, fields_group=zs.fields_group)
    frozen.mean_train = mean
    frozen.std_train = std
    frozen.ignore = np.array(zs.ignore, copy=True)
    frozen.cols = list(zs.cols)
    return frozen


# ----------------------------------------------------------------- 训练
def train_s_layer(universe: str, drop: tuple[str, ...], out_dir: Path, model_name: str,
                  spec: Any, v4_panel=None) -> dict:
    """在**裁剪后**的训练段上重训 S 层（标签 = V2 标签口径）。"""
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.data.dataset import DatasetH

    if getattr(spec, "fold_id", None) is not None:
        SP.assert_fold_discipline(spec)
    else:
        SP.assert_split_discipline(spec)
    _log(f"[INFO] 训练段：{spec.train_start} ~ {spec.train_end}"
         f"（名义末日 {spec.train_end_raw}，embargo={spec.embargo_days} 交易日）"
         + (f"｜折号 fold_id={spec.fold_id}" if getattr(spec, "fold_id", None) else ""))
    _log(f"[INFO] fit 窗：{spec.fit_start} ~ {spec.fit_end}"
         f"｜标签：{C.LABEL_EXPRESSION}")
    _log(f"[INFO] 消融组：{C.ABLATION_GROUPS.get(C.ABLATION_WINNER, ())}"
         f"｜V4 因子列：{list(H.V4_S_FEATURE_COLS) if v4_panel is not None else '（无 ⇒ 对照臂）'}")

    handler = build_train_handler(universe, drop, spec.train_end, v4_panel=v4_panel)
    _log("[INFO] 训练期 handler 构建中（含 ZScoreNorm 拟合）...")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        handler.fit()
    frozen = extract_frozen_norm(handler)
    _log(f"[INFO] 训练期 ZScoreNorm 已冻结：{len(frozen.cols)} 个特征列，"
         f"fit 窗 {frozen.fit_start_time} ~ {frozen.fit_end_time}")

    dataset = DatasetH(
        handler=handler,
        segments={
            "train": (spec.train_start, spec.train_end),
            # 🔴 valid 段**故意**指向训练段（**照抄 V2**）：早停已关 ⇒ 不影响模型，
            #    且不给 val 段任何机会触碰模型。
            "valid": (spec.train_start, spec.train_end),
            "test": (spec.valid_start, spec.test_end),
        },
    )

    rounds = int(C.NUM_BOOST_ROUND)
    model = LGBModel(
        loss=C.LGB_PARAMS["loss"],
        colsample_bytree=C.LGB_PARAMS["colsample_bytree"],
        learning_rate=C.LGB_PARAMS["learning_rate"],
        subsample=C.LGB_PARAMS["subsample"],
        bagging_freq=C.LGB_PARAMS["bagging_freq"],
        lambda_l1=C.LGB_PARAMS["lambda_l1"],
        lambda_l2=C.LGB_PARAMS["lambda_l2"],
        max_depth=C.LGB_PARAMS["max_depth"],
        num_leaves=C.LGB_PARAMS["num_leaves"],
        num_threads=C.LGB_PARAMS["num_threads"],
        random_state=C.LGB_PARAMS["random_state"],
        deterministic=C.LGB_PARAMS["deterministic"],
        force_row_wise=C.LGB_PARAMS["force_row_wise"],
        verbosity=C.LGB_PARAMS["verbosity"],
    )
    t0 = time.time()
    model.fit(dataset, num_boost_round=rounds)
    elapsed = time.time() - t0
    _log(f"[INFO] 训练完成：{elapsed:.1f}s，rounds={rounds}")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    model_path = out_dir / f"model_{model_name}.pkl"
    with model_path.open("wb") as fh:
        pickle.dump(model, fh)
    frozen_path = out_dir / f"frozen_norm_{model_name}.pkl"
    with frozen_path.open("wb") as fh:
        pickle.dump({
            "mean_train": frozen.mean_train, "std_train": frozen.std_train,
            "ignore": frozen.ignore, "cols": frozen.cols,
            "fit_start_time": frozen.fit_start_time, "fit_end_time": frozen.fit_end_time,
            "fields_group": frozen.fields_group,
        }, fh)

    manifest = {
        "model_name": model_name,
        "trained_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
        "elapsed_sec": round(elapsed, 1),
        "host": platform.node(),
        "python": platform.python_version(),
        "train_universe": universe,
        "label_expression": C.LABEL_EXPRESSION,
        "label_exit_window": list(C.LABEL_EXIT_WINDOW),
        "label_horizon_days": C.LABEL_HORIZON_DAYS,
        "dropped_features": list(drop),
        "ablation_report": H.ablation_report(drop),
        "v4_factor_cols": list(H.V4_S_FEATURE_COLS) if v4_panel is not None else [],
        "train_segment": [spec.train_start, spec.train_end],
        "train_end_raw": spec.train_end_raw,
        "embargo_days": spec.embargo_days,
        "fit_window": [spec.fit_start, spec.fit_end],
        "num_boost_round": rounds,
        "lgb_params": dict(C.LGB_PARAMS),
        "model_path": str(model_path),
        "model_md5": md5_of(model_path),
        "frozen_norm_path": str(frozen_path),
        "segments": {"train": [spec.train_start, spec.train_end],
                     "valid": [spec.valid_start, spec.valid_end],
                     "test": [spec.test_start, spec.test_end]},
        "fold_id": getattr(spec, "fold_id", None),
        "split_spec": spec.as_dict() if hasattr(spec, "as_dict") else None,
        "hyperparam_note": (
            "🔴 超参**照抄 V2**（V2 未在 val 段重搜 S 层超参，这里如实沿用，不装作 V4 自己搜过）。"),
    }
    manifest_path = out_dir / f"train_manifest_{model_name}.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, default=str),
                             encoding="utf-8")
    _log(f"[OK] 模型已写出：{model_path}")
    return manifest


# ----------------------------------------------------------------- 打分
def _assert_non_degenerate(pred: pd.DataFrame, day: Any) -> None:
    """打分日守卫：分数塌成常数 ⇒ 直接抛错（宁可不产出，也绝不产出假分数）。"""
    vals = pred["score"].to_numpy(dtype=float)
    finite = vals[np.isfinite(vals)]
    n_unique = int(np.unique(finite).size)
    std = float(finite.std()) if finite.size else 0.0
    if finite.size == 0:
        raise RuntimeError(f"{day} 打分全为空")
    if std <= 0.0 or n_unique < 10:
        raise RuntimeError(
            f"{day} 打分退化：n={finite.size}, std={std:.3e}, 唯一值={n_unique} ⇒ 拒绝写出")


def fetch_forward_returns(dates: list[pd.Timestamp], universe: str) -> pd.DataFrame:
    """取**V2 标签口径**的前瞻收益（列 date, instrument, fwd_ret）。"""
    from qlib.data import D

    insts = list(D.list_instruments({"market": universe, "filter_pipe": []}, as_list=True))
    if not insts:
        raise RuntimeError(f"qlib 股票池 {universe!r} 为空")
    df = D.features(insts, [C.LABEL_EXPRESSION], start_time=str(dates[0].date()),
                    end_time=str(dates[-1].date()), freq="day")
    df = df.reset_index().rename(columns={"datetime": "date"})
    df = df.rename(columns={c: "fwd_ret" for c in df.columns if c not in ("date", "instrument")})
    df["date"] = pd.to_datetime(df["date"])
    df["instrument"] = df["instrument"].astype(str)
    return df[["date", "instrument", "fwd_ret"]]


def _rebalance_dates(cal: pd.DatetimeIndex, every_n: int, start: str, end: str):
    """按 ``every_n`` 个交易日取一个调仓日（**照抄 V2**）。"""
    grid = cal[:: max(1, int(every_n))]
    return [d for d in grid if pd.Timestamp(start) <= d <= pd.Timestamp(end)]


def score_universe(model_path: Path, frozen_path: Path, drop: tuple[str, ...],
                   universe: str, out_dir: Path, score_start: str, score_end: str,
                   rebalance_every: int, chunk_months: int = 12, model_name: str = "baseline",
                   v4_panel=None) -> dict:
    """在 ``universe`` 池上按栅格打分（**照抄 V2 ``train_s.score_universe``**）。"""
    from qlib.data import D
    from qlib.data.dataset import DatasetH

    with model_path.open("rb") as fh:
        model = pickle.load(fh)
    frozen_blob = pickle.loads(frozen_path.read_bytes())
    frozen_cls = H.frozen_norm_class()
    frozen = frozen_cls(frozen_blob["fit_start_time"], frozen_blob["fit_end_time"],
                        fields_group=frozen_blob["fields_group"])
    frozen.mean_train = frozen_blob["mean_train"]
    frozen.std_train = frozen_blob["std_train"]
    frozen.ignore = frozen_blob["ignore"]
    frozen.cols = frozen_blob["cols"]

    cal = D.calendar(start_time=C.START_TIME, end_time=score_end, freq="day")
    dates = _rebalance_dates(cal, rebalance_every, score_start, score_end)
    if not dates:
        raise RuntimeError(f"打分窗口 {score_start}~{score_end} 内没有交易日")
    _log(f"[INFO] 打分日 {len(dates)} 个：{dates[0].date()} ~ {dates[-1].date()}")

    frames: list[pd.DataFrame] = []
    chunk = max(1, int(chunk_months))
    groups: list[list[pd.Timestamp]] = []
    cur: list[pd.Timestamp] = []
    for d in dates:
        if cur and (d.year * 12 + d.month) - (cur[0].year * 12 + cur[0].month) >= chunk:
            groups.append(cur)
            cur = []
        cur.append(d)
    if cur:
        groups.append(cur)
    _log(f"[INFO] 分 {len(groups)} 块打分（每块 ≤ {chunk} 个月）")

    for gi, group in enumerate(groups, 1):
        warmup = (group[0] - pd.Timedelta(days=C.SCORE_WARMUP_CALENDAR_DAYS)).strftime("%Y-%m-%d")
        handler = build_score_handler(universe, drop, frozen, warmup,
                                      group[-1].strftime("%Y-%m-%d"), v4_panel=v4_panel)
        dataset = DatasetH(handler=handler,
                            segments={"test": (warmup, group[-1].strftime("%Y-%m-%d"))})
        for d in group:
            pred = model.predict(dataset, segment=slice(d, d))
            if pred is None or len(pred) == 0:
                _log(f"[WARN] {d.date()} 无预测")
                continue
            pred = pred.reset_index()
            pred = pred.rename(columns={pred.columns[0]: "date", pred.columns[1]: "instrument",
                                        pred.columns[2]: "score"})
            _assert_non_degenerate(pred, d)
            frames.append(pred[["date", "instrument", "score"]])
        _log(f"[{gi}/{len(groups)}] 打完一块（{group[0].date()} ~ {group[-1].date()}）")
        del handler, dataset

    scores = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    scores["date"] = pd.to_datetime(scores["date"])
    scores = scores.sort_values(["date", "instrument"]).reset_index(drop=True)

    _log("[INFO] 拉取前瞻收益（V2 标签口径）...")
    try:
        fwd = fetch_forward_returns(dates, universe)
        scores = scores.merge(fwd, on=["date", "instrument"], how="left")
        _log(f"[INFO] 前瞻收益合并完成：{int(scores['fwd_ret'].notna().sum())}/{len(scores)} 行有效")
    except Exception as exc:  # noqa: BLE001 —— IC 算不出来**如实记录**，不许编
        _log(f"[WARN] 前瞻收益拉取失败（IC 将缺失）：{exc!r}")
        scores["fwd_ret"] = np.nan

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"stock_scores_v4_{model_name}.csv"
    scores.to_csv(csv_path, index=False, encoding="utf-8-sig")
    _log(f"[OK] 分数已写出：{csv_path}（{len(scores)} 行，{scores['date'].nunique()} 个交易日）")
    return {"scores_csv": str(csv_path), "n_rows": int(len(scores)),
            "n_dates": int(scores["date"].nunique())}


# ----------------------------------------------------------------- RankIC（照抄 V2 口径）
def rank_ic(dates, pred, fwd) -> dict:
    """逐日**截面** Spearman IC ⇒ 时间序列汇总（**照抄 V2 ``metrics.rank_ic``**）。"""
    df = pd.DataFrame({
        "date": [_norm_date(d) for d in list(dates)],
        "pred": pd.to_numeric(pd.Series(list(pred)), errors="coerce").to_numpy(),
        "fwd": pd.to_numeric(pd.Series(list(fwd)), errors="coerce").to_numpy(),
    })
    ics: list[float] = []
    if not df.empty:
        for _, grp in df.groupby("date", sort=False):
            if len(grp) < 2:
                continue
            sub = grp[["pred", "fwd"]].dropna()
            if len(sub) < 2:
                continue
            ic = sub["pred"].corr(sub["fwd"], method="spearman")
            if ic is None or not np.isfinite(ic):
                continue
            ics.append(float(ic))
    n = len(ics)
    if n < 2:
        return {"ic": None, "icir": None, "t_stat": None, "n_cross_sections": int(n)}
    arr = np.asarray(ics, dtype="float64")
    mean = float(arr.mean())
    std = float(arr.std(ddof=1))
    icir = float(mean / std) if std > 0.0 else None
    t_stat = float(mean / (std / np.sqrt(n))) if std > 0.0 else None
    return {"ic": mean, "icir": icir, "t_stat": t_stat, "n_cross_sections": int(n)}


def _norm_date(d) -> pd.Timestamp:
    ts = pd.Timestamp(d)
    return ts.normalize()


def rank_ic_of(scores: pd.DataFrame, min_cross_section: int = 30) -> dict:
    """从 ``date/instrument/score/fwd_ret`` 计算逐日截面 RankIC（**照抄 V2**）。"""
    df = scores.dropna(subset=["score", "fwd_ret"]).copy()
    if df.empty:
        return {"ic": None, "icir": None, "t_stat": None, "n_cross_sections": 0}
    dates, pred, fwd = [], [], []
    for day, grp in df.groupby("date", sort=True):
        if len(grp) < min_cross_section:
            continue
        dates.extend([day] * len(grp))
        pred.extend(grp["score"].tolist())
        fwd.extend(grp["fwd_ret"].tolist())
    return rank_ic(dates, pred, fwd)


def rank_ic_of_window(scores: pd.DataFrame, start: str, end: str) -> dict:
    """只在该折**验证窗**内算 RankIC（**照抄 V2 的折级口径**）。"""
    df = scores.copy()
    df["date"] = pd.to_datetime(df["date"])
    mask = (df["date"] >= pd.Timestamp(start)) & (df["date"] <= pd.Timestamp(end))
    return rank_ic_of(df[mask])


# ----------------------------------------------------------------- CLI
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="V4 路线 B：S 层并入 PIT 基本面/资金流重训")
    p.add_argument("--out-dir", default=str(C.ROUTE_B_ROOT))
    p.add_argument("--provider-uri", default=C.DEFAULT_PROVIDER_URI)
    p.add_argument("--stage", choices=["train", "score", "all"], default="all")
    p.add_argument("--folds", default="1,2,3,4,5,val",
                   help="逗号分隔：折号 1~5 表示 5 折滚动前推；``val`` 表示 V2 默认切分"
                        "（训练 2016~2021 / 验证 2022~2023，**复现 V2 的 n=46 口径**）")
    p.add_argument("--arms", default="control,exp",
                   help="``control`` = 只用 Alpha158（V2 同口径）；``exp`` = ＋ V4 因子列")
    p.add_argument("--train-universe", default=C.TRAIN_UNIVERSE)
    p.add_argument("--score-universe", default=C.SCORE_UNIVERSE)
    p.add_argument("--score-universe-val", default="csi300",
                   help="``val`` 段打分的股票池（**照抄 V2 消融判定**：csi300）")
    p.add_argument("--chunk-months", type=int, default=12)
    p.add_argument("--chunk-months-val", type=int, default=24)
    p.add_argument("--warmup-days", type=int, default=240,
                   help="折级打分的预热交易日数（**照抄 V2 滚动前推探针**）")
    p.add_argument("--stock-factors-csv", default=str(C.STOCK_FACTOR_CSV))
    p.add_argument("--skip-train", action="store_true", help="复用已有模型/分数")
    p.add_argument("--skip-v2-frozen", action="store_true", help="不读 V2 冻结对照")
    return p.parse_args(argv)


# ----------------------------------------------------------------- 主流程
def _fold_spec(fid: str):
    """折号 → ``(spec, 打分口径)``。``val`` = V2 默认切分（复现 n=46 口径）。"""
    if str(fid).lower() == "val":
        spec = SP.split()
        return spec, "val"
    return SP.assert_fold_only(int(fid)), f"wf{fid}"


def _run_one(fid: str, arm: str, args, v4_panel, out_dir: Path) -> dict:
    """跑一条（折 × 臂）：训练 → 打分 → 落盘。"""
    spec, tag = _fold_spec(fid)
    is_val = (tag == "val")
    model_name = f"{tag}_{arm}"
    drop = tuple(C.ABLATION_GROUPS[C.ABLATION_WINNER])
    panel = v4_panel if arm == "exp" else None

    if is_val:
        score_universe_name = args.score_universe_val
        score_start = C.VALID[0]
        score_end = SP.val_end_without_label_leak()
        chunk = int(args.chunk_months_val)
    else:
        score_universe_name = args.score_universe
        score_start = SP.trading_days_before(
            SP._d(spec.valid_start), int(args.warmup_days)).isoformat()
        score_end = spec.valid_end
        chunk = int(args.chunk_months)

    model_path = out_dir / f"model_{model_name}.pkl"
    frozen_path = out_dir / f"frozen_norm_{model_name}.pkl"
    scores_csv = out_dir / f"stock_scores_v4_{model_name}.csv"

    if args.stage in ("train", "all") and not (args.skip_train and model_path.is_file()):
        _log(f"=== [{model_name}] 训练 ===")
        train_s_layer(args.train_universe, drop, out_dir, model_name, spec, v4_panel=panel)
    if args.stage in ("score", "all"):
        if not model_path.is_file():
            raise FileNotFoundError(f"找不到模型 {model_path}")
        _log(f"=== [{model_name}] 打分（{score_start} ~ {score_end}；池={score_universe_name}）===")
        # 🔴 **遮蔽 bug 修复**：局部变量 ``score_universe``（**字符串**，池名）
        #    把**模块级函数** ``score_universe()`` 遮蔽了 ⇒ ``score_universe_fn(...)``
        #    实际调用的是字符串 ⇒ ``TypeError: 'str' object is not callable``。
        #    ⇒ 局部变量改名 ``score_universe_name``，函数**直接按模块名调用**。
        score_universe(model_path=model_path, frozen_path=frozen_path, drop=drop,
                       universe=score_universe_name, out_dir=out_dir,
                           score_start=score_start, score_end=score_end,
                           rebalance_every=int(C.S_LAYER_SCORE_STRIDE),
                           chunk_months=chunk, model_name=model_name, v4_panel=panel)
    return {
        "fold": str(fid), "arm": arm, "tag": tag, "model_name": model_name,
        "scores_csv": str(scores_csv),
        "valid_start": spec.valid_start, "valid_end": spec.valid_end,
        "score_start": score_start, "score_end": score_end,
        "score_universe": score_universe_name,
        "train_start": spec.train_start, "train_end": spec.train_end,
        "embargo_days": spec.embargo_days,
        "split_spec": spec.as_dict(),
    }


def _load_scores(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype={"instrument": str})
    df["date"] = pd.to_datetime(df["date"])
    return df


def _v2_frozen_scores(tag: str) -> Path | None:
    if tag == "val":
        p = V2_ABLATION_VAL_DIR / "stock_scores_v2_val_ablate_roc5.csv"
    else:
        fid = int(tag.replace("wf", ""))
        p = V2_WALKFORWARD_DIR / f"stock_scores_v2_wf{fid}_ablate_roc5.csv"
    return p if p.is_file() else None


def evaluate(runs: list[dict], out_dir: Path, skip_v2_frozen: bool) -> dict:
    """成对检验：``exp`` vs ``control`` vs ``v2_frozen``（V2 权威基线）。"""
    rows: list[dict] = []
    detail: dict[str, Any] = {}
    for run in runs:
        csv = Path(run["scores_csv"])
        if not csv.is_file():
            _log(f"[WARN] 缺分数文件：{csv}")
            continue
        scores = _load_scores(csv)
        ic = rank_ic_of_window(scores, run["valid_start"], run["valid_end"])
        rows.append({"fold": run["fold"], "tag": run["tag"], "arm": run["arm"],
                     "source": "v4_pipeline",
                     "valid_start": run["valid_start"], "valid_end": run["valid_end"], **ic})
        detail.setdefault(run["tag"], {})[run["arm"]] = ic
        _log(f"[IC] {run['tag']:>5} / {run['arm']:<7}：IC={_f(ic['ic'])}｜ICIR={_f(ic['icir'])}"
             f"｜t={_f(ic['t_stat'])}｜n={ic['n_cross_sections']}")
        # ---- V2 冻结对照（只读）----
        if skip_v2_frozen:
            continue
        v2p = _v2_frozen_scores(run["tag"])
        if v2p is None:
            _log(f"[WARN] 缺 V2 冻结件：{v2p}")
            continue
        v2_scores = _load_scores(v2p)
        ic2 = rank_ic_of_window(v2_scores, run["valid_start"], run["valid_end"])
        rows.append({"fold": run["fold"], "tag": run["tag"], "arm": "v2_frozen",
                     "source": "v2_frozen_artifact",
                     "valid_start": run["valid_start"], "valid_end": run["valid_end"], **ic2})
        detail[run["tag"]]["v2_frozen"] = ic2
        _log(f"[IC] {run['tag']:>5} / {'v2_frozen':<7}：IC={_f(ic2['ic'])}｜ICIR={_f(ic2['icir'])}"
             f"｜t={_f(ic2['t_stat'])}｜n={ic2['n_cross_sections']}")
    return {"rows": rows, "detail": detail}


def _f(v: Any) -> str:
    if v is None:
        return "—"
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return str(v)
    if not math.isfinite(fv):
        return "—"
    return f"{fv:.6f}"


def pooled_rank_ic(runs: list[dict], arm: str, tags: list[str]) -> dict:
    """把若干折的**验证窗**分数拼起来算池化 RankIC（2019–2023 拼片）。"""
    frames = []
    for run in runs:
        if run["arm"] != arm or run["tag"] not in tags:
            continue
        csv = Path(run["scores_csv"])
        if not csv.is_file():
            continue
        df = _load_scores(csv)
        df["date"] = pd.to_datetime(df["date"])
        mask = (df["date"] >= pd.Timestamp(run["valid_start"])) & \
               (df["date"] <= pd.Timestamp(run["valid_end"]))
        frames.append(df[mask])
    if not frames:
        return {"ic": None, "icir": None, "t_stat": None, "n_cross_sections": 0}
    return rank_ic_of(pd.concat(frames, ignore_index=True))


def write_report(summary: dict, out_dir: Path) -> Path:
    """路线 B 报告落盘（**结论先行**）。"""
    d = summary["detail"]
    L: list[str] = []
    A = L.append
    A("# 🔴 V4 路线 B 报告：S 层并入 PIT 基本面/资金流因子重训")
    A("")
    A(f"> 生成时间：{summary['generated_at']}｜口径：2019–2023 五折滚动前推（25 交易日 Embargo）"
      f"＋ V2 默认切分（val 段）")
    A("")
    A("## 0. 结论先行")
    A("")
    for line in summary["headline"]:
        A(f"- {line}")
    A("")
    A("## 1. 成对检验设计")
    A("")
    A("| 臂 | S 层特征 | 来源 |")
    A("| --- | --- | --- |")
    A("| `control` | Alpha158（消融 ROC5） | **V4 管线重跑**（V2 同口径复刻） |")
    A("| `exp` | Alpha158（消融 ROC5）**＋ 4 列 V4 因子** | 路线 B 实验臂 |")
    A("| `v2_frozen` | Alpha158（消融 ROC5） | **V2 冻结产物（只读）** |")
    A("")
    A("## 2. 逐折逐臂 RankIC（验证窗内截面 Spearman）")
    A("")
    A("| 折 | 验证窗 | 臂 | IC | ICIR | t | n 截面 |")
    A("| --- | --- | --- | --- | --- | --- | --- |")
    for r in summary["rows"]:
        A(f"| {r['tag']} | {r.get('valid_start','')} ~ {r.get('valid_end','')} | {r['arm']} | "
          f"{_f(r.get('ic'))} | {_f(r.get('icir'))} | {_f(r.get('t_stat'))} | {r.get('n_cross_sections')} |")
    A("")
    A("## 3. 配对差（exp − control）与自证")
    A("")
    A("| 折 | control IC | exp IC | ΔIC | v2_frozen IC | control−v2_frozen |")
    A("| --- | --- | --- | --- | --- | --- |")
    for tag, v in d.items():
        c = v.get("control", {})
        e = v.get("exp", {})
        fz = v.get("v2_frozen", {})
        dc = c.get("ic")
        de = e.get("ic")
        dfz = fz.get("ic")
        delta = (de - dc) if (dc is not None and de is not None) else None
        gap = (dc - dfz) if (dc is not None and dfz is not None) else None
        A(f"| {tag} | {_f(dc)} | {_f(de)} | {_f(delta)} | {_f(dfz)} | {_f(gap)} |")
    A("")
    A("## 4. 池化（2019–2023 五折验证窗拼片）")
    A("")
    A("| 臂 | IC | ICIR | t | n 截面 |")
    A("| --- | --- | --- | --- | --- |")
    for arm, v in summary["pooled"].items():
        A(f"| {arm} | {_f(v.get('ic'))} | {_f(v.get('icir'))} | {_f(v.get('t_stat'))} | "
          f"{v.get('n_cross_sections')} |")
    A("")
    A("## 5. 三条工程差异的落实点")
    A("")
    for line in summary["engineering"]:
        A(f"- {line}")
    A("")
    A("## 6. 偏离与披露")
    A("")
    for line in summary["disclosure"]:
        A(f"- {line}")
    A("")
    path = out_dir / "route_b_report.md"
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out_dir = Path(args.out_dir)
    root = Path(C.RESULTS_ROOT).resolve()
    if root not in out_dir.resolve().parents:
        raise RuntimeError(f"🔴 产物目录越界：{out_dir} 不在 {root} 之下")
    out_dir.mkdir(parents=True, exist_ok=True)
    _log(f"[INFO] 产物目录：{out_dir}")
    _log(f"[INFO] provider_uri = {args.provider_uri}")

    init_qlib(args.provider_uri)

    fids = [f.strip() for f in args.folds.split(",") if f.strip()]
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    bad = [a for a in arms if a not in ("control", "exp")]
    if bad:
        raise ValueError(f"🔴 未知臂：{bad}（只许 control / exp）")

    v4_panel = None
    if "exp" in arms:
        _log("[INFO] 加载 V4 因子宽表（个股 PIT 基本面/资金流）…")
        v4_panel = H.load_v4_factor_panel(args.stock_factors_csv)
        _log(f"[INFO] 宽表：{len(v4_panel.dates)} 个交易日 × {len(v4_panel.insts)} 只个股"
             f"｜列={list(v4_panel.cols)}")

    runs: list[dict] = []
    for fid in fids:
        for arm in arms:
            runs.append(_run_one(fid, arm, args, v4_panel, out_dir))

    ev = evaluate(runs, out_dir, args.skip_v2_frozen)
    wf_tags = [f"wf{i}" for i in range(1, 6)]
    pooled = {}
    for arm in ("control", "exp"):
        pooled[arm] = pooled_rank_ic(runs, arm, wf_tags)
    if not args.skip_v2_frozen:
        pooled["v2_frozen"] = pooled_rank_ic(
            [{"arm": "v2_frozen", "tag": f"wf{i}", "scores_csv": str(_v2_frozen_scores(f"wf{i}")),
              "valid_start": SP.build_fold_spec(i).valid_start,
              "valid_end": SP.build_fold_spec(i).valid_end} for i in range(1, 6)],
            "v2_frozen", wf_tags)

    import csv as _csv

    with (out_dir / "per_fold_rank_ic.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = _csv.DictWriter(fh, fieldnames=["tag", "fold", "arm", "source", "ic", "icir",
                                            "t_stat", "n_cross_sections"])
        w.writeheader()
        for r in ev["rows"]:
            w.writerow(r)

    summary = {
        "generated_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
        "detail": ev["detail"],
        "rows": ev["rows"],
        "pooled": pooled,
        "headline": [],
        "engineering": [
            "① **公告日对齐**：面板由 `v4/factors/stock_factors.py` 的 "
            "`merge_asof(direction=\"backward\")` 按 `NOTICE_DATE` 向后 ffill；"
            "**全程不用会计截止日 `REPORTDATE`**。",
            "② **禁全市场 Z-Score**：`val_score = 1 − Percentile_750d(PE_TTM)`"
            "（**个股自身 3 年 = 750 交易日历史分位数**，时间序列口径 ⇒ 天生无行业断层）；"
            "入模时的 `ZScoreNorm` 是**训练期时间序列**标准化（qlib 口径，"
            "非逐日截面 Z）⇒ 对每列单调 ⇒ **不引入行业断层**。",
            "③ **缺失值保留**：V4 因子列的 NaN **一格都不填**"
            "（自研 `FillnaKeepNaN` 只填 Alpha158 列）⇒ 交给 **LightGBM 原生分桶**；"
            "**无全局均值填充**。",
        ],
        "disclosure": [
            "🔴 路线 B **不 import V2 的可执行模块**（常量/切分/特征/指标全部复刻）；"
            "V2 的**冻结产物只读**当对照。",
            "🔴 对照臂 `v2_frozen` = V2 2026-11-18 滚动前推 / 2026-11-17 消融判定的"
            "**冻结分数 csv**（只读）⇒ 配对检验的对照组不是「我重跑的」，而是**V2 本尊**。",
            "🔴 `val` 段（2022-01-11 ~ 2023-11-21）与 5 折的折 4/5 在**时间上重叠**"
            "⇒ 它只是「与 V2 同口径」的对标件，**不是额外的样本外证据**。",
            "🔴 V4 因子列的**缺失率天然很高**（基本面低频阶梯 + 两融只覆盖约 3000+ 只）"
            "⇒ LightGBM 用**原生 NaN 分桶**学「有没有值」这件事本身 ⇒ 该信息量**未**被剔除。",
        ],
        "v2_s_baseline": V2_S_BASELINE,
        "v2_e_baseline": V2_E_BASELINE,
    }
    write_report(summary, out_dir)
    (out_dir / "summary.json").write_text(
        json.dumps(_json_safe(summary), ensure_ascii=False, indent=2), encoding="utf-8")
    _log(f"[OK] 报告：{out_dir / 'route_b_report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
