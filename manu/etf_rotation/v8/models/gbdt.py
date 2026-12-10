"""v8 LightGBM 主力模型（默认 Huber 回归；可选 lambdarank 排序）。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

目标（objective）
----------------
* 默认 `"huber"`：**Huber 回归**（对极端收益稳健，比 L2 更抗标签噪声）；
* 可选 `"lambdarank"`：**按日截面分组**的排序目标
  ⇒ 标签先在**每个交易日内部**按分位切成 `n_groups`（默认 5）档整数相关性等级，
    `group` = 每天的样本数 ⇒ LightGBM 按「天」做 NDCG 优化，**不跨天比较**。

超参（写死口径，防手滑）
----------------------
* `max_depth` 4~5（默认 5）、`num_leaves` <= 2^max_depth（默认 31）；
* 强正则：`min_child_samples` >= 200（默认 200）、`reg_alpha` / `reg_lambda` > 0；
* `colsample_bytree` = `subsample` = 0.8（`subsample_freq` = 1 ⇒ 采样**真的生效**）；
* `learning_rate` 0.03~0.05（默认 0.05）。

🔴 早停口径（硬纪律）：验证段**从训练窗内部切出**（按日期切最后 `valid_ratio` 的日子），
**绝不碰测试窗**；测试窗只在 `predict` 时出现一次。超参**不许**在测试窗上选。

🔴 零泄漏：特征先过 `CrossSectionalStandardizer`（统计量只来自训练窗、训练后冻结），
测试窗数值从不参与任何统计量。

可复现：`seed` 固定 + `deterministic=True` + `force_row_wise=True` + `num_threads` 固定
⇒ 同种子两次拟合的预测**逐字节一致**。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import CrossSectionalStandardizer, as_matrix, resolve_dates
from .ridge import _align_y

__all__ = ["GBDTModel"]

#: 默认随机种子（工程统一口径）
DEFAULT_SEED: int = 20261210

try:  # pragma: no cover - 服务器 ql env 实测 lightgbm 4.7.0
    import lightgbm as lgb

    _HAS_LIGHTGBM = True
except ImportError:  # pragma: no cover
    lgb = None
    _HAS_LIGHTGBM = False


def quantize_labels(y: np.ndarray, dates: np.ndarray, n_groups: int) -> np.ndarray:
    """逐日截面把标签切成 `n_groups` 档整数相关性等级（lambdarank 用）。

    档位由**当日截面内**的标签分位决定 ⇒ 只用当天信息、不跨天比较、不看未来。
    """
    frame = pd.DataFrame({"y": np.asarray(y, dtype=float), "d": dates})
    out = np.zeros(len(frame), dtype=int)
    for _, g in frame.groupby("d", sort=True):
        idx = g.index.to_numpy()
        vals = g["y"].to_numpy(dtype=float)
        n = len(vals)
        if n == 0:
            continue
        rank = pd.Series(vals).rank(method="average").to_numpy()
        pct = (rank - 1.0) / max(n - 1, 1)
        bucket = np.clip(np.floor(pct * n_groups).astype(int), 0, n_groups - 1)
        out[idx] = bucket
    return out


def _group_sizes(dates: np.ndarray) -> np.ndarray:
    """按日连续分组的每组样本数（行已按日期排序 ⇒ np.unique 的顺序与行序一致）。"""
    _, counts = np.unique(dates, return_counts=True)
    return counts.astype(int)


class GBDTModel:
    """LightGBM 模型（Huber 回归 / lambdarank 排序）。

    参数
    ----
    objective : str，"huber"（默认）或 "lambdarank"
    n_estimators : int，boosting 轮数（默认 500）
    learning_rate : float，学习率（默认 0.05）
    max_depth : int，树深（默认 5）
    num_leaves : int，叶子数（默认 31 = 2^5）
    min_child_samples : int，叶子最小样本数（默认 200）
    reg_alpha / reg_lambda : float，L1 / L2 正则（默认 0.1 / 1.0，均 > 0）
    colsample_bytree / subsample : float，列 / 行采样比例（默认 0.8）
    bagging_freq : int，行采样生效频率（默认 1）
    seed : int，随机种子（默认 `DEFAULT_SEED`）
    num_threads : int，LightGBM 线程数（默认 1 ⇒ 同机可复现）
    valid_ratio : float，训练窗内部验证段占比（默认 0.2；按**日期**切）
    n_groups : int，lambdarank 的档位数（默认 5）
    early_stopping_rounds : int，早停轮数（默认 50）
    """

    def __init__(
        self,
        objective: str = "huber",
        n_estimators: int = 500,
        learning_rate: float = 0.05,
        max_depth: int = 5,
        num_leaves: int = 31,
        min_child_samples: int = 200,
        reg_alpha: float = 0.1,
        reg_lambda: float = 1.0,
        colsample_bytree: float = 0.8,
        subsample: float = 0.8,
        bagging_freq: int = 1,
        seed: int = DEFAULT_SEED,
        num_threads: int = 1,
        valid_ratio: float = 0.2,
        n_groups: int = 5,
        early_stopping_rounds: int = 50,
    ) -> None:
        if objective not in ("huber", "lambdarank"):
            raise ValueError(f"objective 只支持 'huber' / 'lambdarank'，实际 {objective!r}")
        if not 4 <= int(max_depth) <= 5:
            raise ValueError(f"max_depth 必须落在 4~5（写死的防过拟合口径），实际 {max_depth}")
        if int(min_child_samples) < 200:
            raise ValueError(f"min_child_samples 必须 >= 200，实际 {min_child_samples}")
        if float(reg_alpha) <= 0 or float(reg_lambda) <= 0:
            raise ValueError("reg_alpha / reg_lambda 必须 > 0（强正则口径）")
        if not 0.03 <= float(learning_rate) <= 0.05:
            raise ValueError(f"learning_rate 必须落在 0.03~0.05，实际 {learning_rate}")
        self.objective = objective
        self.n_estimators = int(n_estimators)
        self.learning_rate = float(learning_rate)
        self.max_depth = int(max_depth)
        self.num_leaves = int(num_leaves)
        self.min_child_samples = int(min_child_samples)
        self.reg_alpha = float(reg_alpha)
        self.reg_lambda = float(reg_lambda)
        self.colsample_bytree = float(colsample_bytree)
        self.subsample = float(subsample)
        self.bagging_freq = int(bagging_freq)
        self.seed = int(seed)
        self.num_threads = int(num_threads)
        self.valid_ratio = float(valid_ratio)
        self.n_groups = int(n_groups)
        self.early_stopping_rounds = int(early_stopping_rounds)

        self.booster_ = None
        self.best_iteration_: int | None = None
        self.standardizer_ = CrossSectionalStandardizer()
        self.feature_names_: list[str] | None = None
        self.n_features_in_: int | None = None

    # ------------------------------------------------------------------ 内部
    def _params(self) -> dict:
        """LightGBM 参数（目标 + 防过拟合的写死口径）。"""
        metric = "huber" if self.objective == "huber" else "ndcg"
        return {
            "objective": self.objective,
            "metric": metric,
            "learning_rate": self.learning_rate,
            "num_leaves": self.num_leaves,
            "max_depth": self.max_depth,
            "min_child_samples": self.min_child_samples,
            "reg_alpha": self.reg_alpha,
            "reg_lambda": self.reg_lambda,
            "colsample_bytree": self.colsample_bytree,
            "subsample": self.subsample,
            "subsample_freq": self.bagging_freq,
            "seed": self.seed,
            "bagging_seed": self.seed,
            "feature_fraction_seed": self.seed,
            "data_random_seed": self.seed,
            "deterministic": True,
            "force_row_wise": True,
            "num_threads": self.num_threads,
            "verbose": -1,
        }

    # ------------------------------------------------------------------ API
    def fit(self, X, y, dates=None) -> "GBDTModel":
        """在**训练窗**上拟合（验证段从训练窗内部按日期切出，绝不碰测试窗）。

        参数
        ----
        X : DataFrame 或 (n, p) ndarray，训练窗因子矩阵
        y : 标签（Series / 数组），与 X 逐行对齐；NaN 行被丢弃
        dates : 长度 n 的日期数组（`X` 索引含 `date` 层时可省略）
        """
        if not _HAS_LIGHTGBM:  # pragma: no cover
            raise RuntimeError("需要 lightgbm（服务器 ql env 已装 4.7.0）")
        mat, names = as_matrix(X)
        yv = _align_y(X, y)
        if mat.shape[0] != yv.shape[0]:
            raise ValueError(f"X 行数 {mat.shape[0]} 与 y 长度 {yv.shape[0]} 不一致")
        dt = resolve_dates(X, dates)
        if dt is None:
            raise ValueError("fit 需要日期轴：传逐样本的 dates=（长度 = X 行数），或让 X 的索引含 'date' 层")

        keep = np.isfinite(yv)
        if not keep.any():
            raise ValueError("训练窗内没有任何有效标签（y 全 NaN）")
        mat = mat[keep]
        yv = yv[keep]
        dt = dt[keep]

        self.standardizer_.fit(mat, dt)
        z = self.standardizer_.transform(mat)

        # 按日期排序 ⇒ 同一天的行连续（lambdarank 的 group 要求）+ 训练/验证按日期切
        order = np.argsort(dt, kind="stable")
        z = z[order]
        yv = yv[order]
        dt = dt[order]

        uniq = np.unique(dt)
        n_valid = 0 if len(uniq) < 2 else int(round(self.valid_ratio * len(uniq)))
        n_valid = max(0, min(n_valid, len(uniq) - 1))
        if n_valid > 0:
            valid_dates = uniq[-n_valid:]
            is_valid = np.isin(dt, valid_dates)
        else:
            is_valid = np.zeros(len(dt), dtype=bool)

        train_set, valid_set = self._make_sets(z, yv, dt, is_valid, names)
        callbacks = [lgb.log_evaluation(0)]
        if valid_set is not None:
            callbacks.append(lgb.early_stopping(self.early_stopping_rounds, verbose=False))
        self.booster_ = lgb.train(
            self._params(),
            train_set,
            num_boost_round=self.n_estimators,
            valid_sets=[valid_set] if valid_set is not None else [],
            callbacks=callbacks,
        )
        best = self.booster_.best_iteration
        self.best_iteration_ = int(best) if best and best > 0 else None
        self.feature_names_ = names
        self.n_features_in_ = int(mat.shape[1])
        return self

    def _make_sets(self, z, yv, dt, is_valid, names):
        """构造 LightGBM Dataset（训练段 + 训练窗内部的验证段）。"""
        if self.objective == "huber":
            train_set = lgb.Dataset(z[~is_valid], label=yv[~is_valid], feature_name=names)
            valid_set = None
            if is_valid.any():
                valid_set = lgb.Dataset(z[is_valid], label=yv[is_valid], feature_name=names)
            return train_set, valid_set
        # lambdarank：标签逐日分档 + 按日分组
        labels = quantize_labels(yv, dt, self.n_groups)
        train_set = lgb.Dataset(
            z[~is_valid],
            label=labels[~is_valid],
            group=_group_sizes(dt[~is_valid]),
            feature_name=names,
        )
        valid_set = None
        if is_valid.any():
            valid_set = lgb.Dataset(
                z[is_valid],
                label=labels[is_valid],
                group=_group_sizes(dt[is_valid]),
                feature_name=names,
            )
        return train_set, valid_set

    def predict(self, X) -> np.ndarray:
        """预测（返回 float64 ndarray，行序与 X 一致）。"""
        if self.booster_ is None:
            raise RuntimeError("模型尚未 fit")
        z = self.standardizer_.transform(X)
        kwargs = {}
        if self.best_iteration_:
            kwargs["num_iteration"] = self.best_iteration_
        return np.asarray(self.booster_.predict(z, **kwargs), dtype=float).ravel()
