#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2 · 四臂打分（Arm-0/1 规则线性，Arm-2 Ridge，Arm-3 极浅树 LightGBM）。

🔴 **四臂定义（契约 §4.1）**
  arm0  纯量价 + 折溢价基线（**不含** share_chg_*）｜规则线性（截面 pct rank 等权平均）
  arm1  ＋ 沪市份额流（share_chg_5d / share_chg_20d）｜规则线性（深市经 cs_rank 填 0.5）
  arm2  同 arm1 特征集 ｜**强 L2 Ridge**（alpha ∈ {1e2,1e3,1e4}，训练段内 valid 选优）
  arm3  同 arm1 特征集 ｜**极浅树 LightGBM**（max_depth=2、min_child_samples>=100）

🔴 **防前视**：arm2/arm3 的拟合**只许用传入的 train_df**（训练段），标签窗口越界的样本
   由 walkforward 的 embargo 裁剪保证；本模块**不读** OOS 标签。
🔴 **种子只挂模型构造参数**（工程铁律：qlib.init(seed=) 会被静默吞掉）。
"""
from __future__ import annotations

import sys
import warnings
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402

warnings.filterwarnings("ignore")

#: Ridge 的 alpha 网格（契约 §4.1）
RIDGE_ALPHA_GRID = (1e2, 1e3, 1e4)
#: Ridge 的训练段内 valid 比例（**评估不越出训练段** ⇒ 不参与 OOS 选参）
RIDGE_VALID_FRACTION = 0.2
#: LightGBM 超参上界（契约 §4.1）
LGBM_MAX_DEPTH = 2
LGBM_MIN_CHILD_SAMPLES = 100
LGBM_N_ESTIMATORS = 200
LGBM_LEARNING_RATE = 0.05
LGBM_SEED = 42


def _cs_rank_local(df: pd.DataFrame, cols: Sequence[str], fill: float) -> pd.DataFrame:
    """本地等价实现（**仅当模块 A 的 features.feature_sets 不可用时兜底**）。

    🔴 口径：同一 date 内做 rank(pct=True)（值域 [0,1]）⇒ NaN 填 fill；
    🔴 与模块 A 的 features.feature_sets.cs_rank **同口径**：
       只让**当日 PIT 可入池**的行参与排名（缺 pit_eligible 列时才退化为全样本排名）。
    """
    out = df.copy()
    if "pit_eligible" in out.columns:
        out = out[out["pit_eligible"].fillna(False).astype(bool)]
    if out.empty:
        raise ValueError("🔴 cs_rank 掩码后无任何行")
    for c in cols:
        out[c] = out.groupby("date")[c].rank(pct=True).fillna(fill)
    return out


def cs_rank(df: pd.DataFrame, cols: Sequence[str], fill: float | None = None) -> pd.DataFrame:
    """截面 pct rank（NaN → 中性填充 0.5）。

    优先用模块 A 的 features.feature_sets.cs_rank（唯一真值）；
    该模块不可用时退回本地等价实现并**打印告警**（自测用；正式跑必须装好模块 A）。
    """
    if fill is None:
        fill = C.RANK_NEUTRAL_FILL
    try:
        from features.feature_sets import cs_rank as _impl  # type: ignore
    except Exception as exc:  # pragma: no cover
        print("⚠️ features.feature_sets 不可用（%s）⇒ 用本地等价 cs_rank 兜底"
              % type(exc).__name__, flush=True)
        return _cs_rank_local(df, cols, fill)
    return _impl(df, cols, fill=fill)


def feature_columns(arm: str) -> tuple[str, ...]:
    """该臂的特征集（**只许来自 config_v5 的真值**）。"""
    if arm not in C.ARM_FEATURE_SETS:
        raise ValueError("🔴 未知臂：%s（可选 %s）" % (arm, sorted(C.ARM_FEATURE_SETS)))
    return tuple(C.ARM_FEATURE_SETS[arm])


def _ranked_feature_matrix(feat: pd.DataFrame, cols: Sequence[str]) -> pd.DataFrame:
    """把特征列做截面 pct rank（NaN → 0.5）⇒ 四个臂共用同一张设计矩阵。

    🔴 **切片必须带上 pit_eligible**：模块 A 的 cs_rank 默认用 PIT 掩码限定排名样本
       （否则「未达流动性门槛」的行会稀释截面分布）⇒ 丢掉该列会让口径漂移。
    """
    need = ["date", "code"] + list(cols)
    if "pit_eligible" in feat.columns:
        need.append("pit_eligible")
    missing = [c for c in need if c not in feat.columns]
    if missing:
        raise KeyError("🔴 特征表缺列：%s" % missing)
    return cs_rank(feat[need], cols)


def _rule_score(ranked: pd.DataFrame, cols: Sequence[str]) -> pd.Series:
    """规则线性＝各特征截面 pct rank 的**等权平均**（NaN 已填 0.5 ⇒ 不再有 NaN）。"""
    return ranked[list(cols)].mean(axis=1)


def _zscore_matrix(feat: pd.DataFrame, cols: Sequence[str]) -> pd.DataFrame:
    """截面 z-score（**只用于门控的「得分分化度」**，不参与选股）。

    🔴 为什么需要它：规则臂的选股分是「pct rank 等权平均」，其截面标准差几乎是**常数**
    （实测 0.2921±0.0001）⇒ 拿它算 σ(Score_t) 没有任何信息量，LOW_SNR 开关会形同虚设。
    ⇒ 门控改用**原始量纲**的截面 z-score 平均（NaN → 0 中性），σ 才有真实含义。
    统计量只在 **pit_eligible** 行上计算（与排名口径一致）。
    """
    need = ["date", "code"] + list(cols)
    if "pit_eligible" in feat.columns:
        need.append("pit_eligible")
    df = feat[need].copy()
    mask = df["pit_eligible"].astype(bool) if "pit_eligible" in df.columns else pd.Series(True, index=df.index)
    out = pd.DataFrame(index=df.index)
    for c in cols:
        v = pd.to_numeric(df[c], errors="coerce")
        g = v.where(mask).groupby(df["date"].astype(str))
        mu = g.transform("mean")
        sd = g.transform("std")      # pandas 的 std 默认 ddof=1
        z = (v - mu) / sd.replace(0.0, np.nan)
        out[c] = z.fillna(0.0)          # NaN（深市份额等）⇒ 0 中性
    return out


def _daily_spearman_ic(pred: pd.Series, label: pd.Series, dates: pd.Series) -> float:
    """逐日 Spearman IC 的均值（**截面**口径；样本不足的日子跳过）。"""
    ics: list[float] = []
    tmp = pd.DataFrame({"date": dates.values, "p": pred.values, "y": label.values}).dropna()
    for _, g in tmp.groupby("date"):
        if len(g) < 5:
            continue
        if g["p"].nunique() < 2 or g["y"].nunique() < 2:
            continue
        ics.append(float(g["p"].corr(g["y"], method="spearman")))
    return float(np.mean(ics)) if ics else float("nan")


def _fit_ridge(ranked: pd.DataFrame, cols: Sequence[str], train_df: pd.DataFrame):
    """Ridge：alpha 网格在**训练段内部**切 valid 选优 ⇒ 再用全训练段重拟合。"""
    from sklearn.linear_model import Ridge

    tr = ranked.merge(train_df[["date", "code", "label_rank"]], on=["date", "code"], how="inner")
    tr = tr.dropna(subset=["label_rank"])
    if tr.empty:
        raise ValueError("🔴 Ridge 训练样本为空")
    dates = sorted(tr["date"].unique())
    n_valid = max(int(len(dates) * RIDGE_VALID_FRACTION), 1)
    valid_dates = set(dates[-n_valid:])
    fit_dates = set(dates[:-n_valid]) if len(dates) - n_valid > 0 else set(dates)
    fit_df = tr[tr["date"].isin(fit_dates)]
    valid_df = tr[tr["date"].isin(valid_dates)]

    best_alpha, best_ic, ic_table = None, -np.inf, {}
    if not valid_df.empty:
        for alpha in RIDGE_ALPHA_GRID:
            m = Ridge(alpha=alpha)
            m.fit(fit_df[list(cols)].to_numpy(), fit_df["label_rank"].to_numpy())
            ic = _daily_spearman_ic(
                pd.Series(m.predict(valid_df[list(cols)].to_numpy()), index=valid_df.index),
                valid_df["label_rank"], valid_df["date"])
            ic_table[str(alpha)] = ic
            if np.isfinite(ic) and ic > best_ic:
                best_alpha, best_ic = float(alpha), float(ic)
    if best_alpha is None:          # valid 不可用 ⇒ 退回网格最大 alpha（强正则优先）
        best_alpha = float(max(RIDGE_ALPHA_GRID))
    model = Ridge(alpha=best_alpha)
    model.fit(tr[list(cols)].to_numpy(), tr["label_rank"].to_numpy())
    info = {
        "alpha": best_alpha,
        "valid_ic": best_ic,
        "valid_ic_by_alpha": ic_table,
        "n_train_rows": int(len(tr)),
        "n_fit_rows": int(len(fit_df)),
        "n_valid_rows": int(len(valid_df)),
        "n_valid_dates": int(len(valid_dates)),
    }
    return model, info


def _fit_lgbm(ranked: pd.DataFrame, cols: Sequence[str], train_df: pd.DataFrame):
    """极浅树 LightGBM（max_depth=2 / min_child_samples>=100；种子只挂构造参数）。"""
    from lightgbm import LGBMRegressor

    tr = ranked.merge(train_df[["date", "code", "label_rank"]], on=["date", "code"], how="inner")
    tr = tr.dropna(subset=["label_rank"])
    if tr.empty:
        raise ValueError("🔴 LightGBM 训练样本为空")
    model = LGBMRegressor(
        objective="regression",
        max_depth=LGBM_MAX_DEPTH,
        min_child_samples=LGBM_MIN_CHILD_SAMPLES,
        n_estimators=LGBM_N_ESTIMATORS,
        learning_rate=LGBM_LEARNING_RATE,
        random_state=LGBM_SEED,
        n_jobs=1,
        verbose=-1,
    )
    model.fit(tr[list(cols)].to_numpy(), tr["label_rank"].to_numpy())
    info = {
        "max_depth": LGBM_MAX_DEPTH,
        "min_child_samples": LGBM_MIN_CHILD_SAMPLES,
        "n_estimators": LGBM_N_ESTIMATORS,
        "learning_rate": LGBM_LEARNING_RATE,
        "n_train_rows": int(len(tr)),
    }
    return model, info


def score_arm(arm: str, feat: pd.DataFrame, train_df: pd.DataFrame | None = None) -> pd.DataFrame:
    """给某臂在 feat 覆盖的所有日期上打分。

    参数
    ----
    arm      : arm0 / arm1 / arm2 / arm3
    feat     : 特征表（契约 §2.2 的列）
    train_df : **仅 arm2/arm3 需要** —— 训练段特征行（含 label_rank）；
               None ⇒ 抛错（fail-closed，绝不静默用全样本训练）。

    返回
    ----
    [date, code, score]（score 已截面 pct rank 化到 [0,1]，NaN → 0.5）
    """
    cols = feature_columns(arm)
    ranked = _ranked_feature_matrix(feat, cols)
    info: dict = {}
    if arm in C.RULE_LINEAR_ARMS:
        raw = _rule_score(ranked, cols)
    elif arm == "arm2":
        if train_df is None:
            raise ValueError("🔴 arm2 必须给 train_df（训练段）")
        model, info = _fit_ridge(ranked, cols, train_df)
        raw = pd.Series(model.predict(ranked[list(cols)].to_numpy()), index=ranked.index)
    elif arm == "arm3":
        if train_df is None:
            raise ValueError("🔴 arm3 必须给 train_df（训练段）")
        model, info = _fit_lgbm(ranked, cols, train_df)
        raw = pd.Series(model.predict(ranked[list(cols)].to_numpy()), index=ranked.index)
    else:
        raise ValueError("🔴 未知臂：%s" % arm)

    out = ranked[["date", "code"]].copy()
    out["score"] = raw.to_numpy()
    # 🔴 门控用的**原始量纲分**（有信息量的截面分化度）：
    #    规则臂 ⇒ 截面 z-score 等权平均；模型臂 ⇒ 模型原始预测值。
    if arm in C.RULE_LINEAR_ARMS:
        # 🔴 必须 reindex 到 ranked 的索引（cs_rank 会丢掉非 PIT 行 ⇒ 长度不一致）
        gate_raw = _zscore_matrix(feat, cols).mean(axis=1).reindex(ranked.index)
    else:
        gate_raw = raw
    out["score_raw"] = pd.to_numeric(gate_raw, errors="coerce").to_numpy()
    # 最终分统一做一次截面 rank（四臂同口径、可比）；用 merge 对齐，**不许**按位置赋值
    rk = cs_rank(out[["date", "code", "score"]], ["score"])
    out = out.merge(
        rk[["date", "code", "score"]].rename(columns={"score": "score_rk"}),
        on=["date", "code"], how="left",
    )
    out["score"] = out["score_rk"].fillna(C.RANK_NEUTRAL_FILL)
    out = out[["date", "code", "score", "score_raw"]]
    out.attrs["arm"] = arm
    out.attrs["features"] = list(cols)
    out.attrs["fit_info"] = info
    return out


def feature_matrix_report(feat: pd.DataFrame, cols: Sequence[str]) -> pd.DataFrame:
    """特征间相关系数（报告用：说明取舍与正交性）。"""
    need = ["date", "code"] + list(cols)
    if "pit_eligible" in feat.columns:
        need.append("pit_eligible")
    r = cs_rank(feat[need], cols)
    return r[list(cols)].corr()

