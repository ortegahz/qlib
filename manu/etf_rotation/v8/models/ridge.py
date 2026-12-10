"""v8 Ridge 基准模型（L2 线性回归）。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

为什么是基准：`Ridge` 的 L2 正则对**量纲敏感**（不同量纲的因子在同一个 alpha 下权重完全不同）
⇒ 必须先标准化；而标准化参数**只能来自训练窗**（见 `models/__init__.py` 的口径）⇒
本模型是「零泄漏标准化」这条纪律的**最小可验证样本**。

求解器：优先 `sklearn.linear_model.Ridge`（服务器 `ql` env 实测 sklearn 1.9.1）；
sklearn 不可用时退化为 **numpy 闭式解**（同样的目标函数、同样带截距）：

    min_w  ||y − X·w − c||²  +  alpha · ||w||²

带截距的闭式解（先中心化 ⇒ 截距与权重解耦）：

    x0 = mean(X), y0 = mean(y)
    w  = (A'A + alpha·I)^{-1} · A'b      （A = X − x0, b = y − y0）
    c  = y0 − x0·w

截距口径（写清楚，不含糊）：截距 `c` **只在训练窗上拟合**，且是在**标准化之后**的坐标上
⇒ 它吸收的是「标准化后特征均值为 0 时标签的均值」；测试窗复用同一组 (center, scale) 与同一个 `c`。

NaN 处理：sklearn 不接受 NaN ⇒ 训练窗内**逐列中位数**填补（该中位数同样只来自训练窗，
测试窗沿用）；测试窗里的 NaN 用**同一组**中位数填补 ⇒ 零泄漏。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import CrossSectionalStandardizer, as_matrix, resolve_dates

__all__ = ["RidgeModel"]

#: 默认 alpha（与工程既有口径一致：1000.0）
DEFAULT_ALPHA: float = 1000.0

try:  # pragma: no cover - 取决于运行环境是否装了 sklearn
    from sklearn.linear_model import Ridge as _SklearnRidge

    _HAS_SKLEARN = True
except ImportError:  # pragma: no cover
    _SklearnRidge = None
    _HAS_SKLEARN = False


def _align_y(X, y) -> np.ndarray:
    """把 y 规整成与 X 逐行对齐的 1D float 数组（索引不一致 ⇒ 报错，不静默重排）。"""
    if isinstance(y, pd.Series):
        if isinstance(X, pd.DataFrame) and not y.index.equals(X.index):
            raise ValueError("y 的索引与 X 的索引不一致：请先对齐（禁止静默按位置对齐）")
        arr = y.to_numpy(dtype=float)
    else:
        arr = np.asarray(y, dtype=float)
    arr = arr.ravel()
    if isinstance(X, pd.DataFrame) and len(arr) != len(X.index):
        raise ValueError(f"y 长度 {len(arr)} 与 X 行数 {len(X.index)} 不一致")
    return arr


class RidgeModel:
    """Ridge 基准（标准化 ⇒ L2 闭式/库解 ⇒ 预测）。

    参数
    ----
    alpha : float，L2 强度，默认 `DEFAULT_ALPHA` = 1000.0（>0 ⇒ 有界）

    属性
    ----
    coef_ : (p,) ndarray，标准化坐标下的权重
    intercept_ : float，标准化坐标下的截距
    solver_ : str，实际使用的求解器（"sklearn" / "numpy"）
    median_ : (p,) ndarray，训练窗逐列中位数（NaN 填补用）
    standardizer_ : CrossSectionalStandardizer，训练窗冻结的 (center, scale)
    """

    def __init__(self, alpha: float = DEFAULT_ALPHA) -> None:
        if float(alpha) <= 0:
            raise ValueError(f"alpha 必须为正，实际 {alpha}")
        self.alpha = float(alpha)
        self.coef_: np.ndarray | None = None
        self.intercept_: float | None = None
        self.solver_: str | None = None
        self.median_: np.ndarray | None = None
        self.standardizer_ = CrossSectionalStandardizer()
        self.feature_names_: list[str] | None = None
        self.n_features_in_: int | None = None

    # ------------------------------------------------------------------ 内部
    def _prepare(self, X) -> np.ndarray:
        """标准化 + NaN 填补（填补值来自训练窗，逐字节可复现）。"""
        z = self.standardizer_.transform(X)
        med = self.median_
        if med is None:
            raise RuntimeError("模型尚未 fit")
        if np.isnan(z).any():
            z = np.where(np.isnan(z), med, z)
        return z

    # ------------------------------------------------------------------ API
    def fit(self, X, y, dates=None) -> "RidgeModel":
        """在**训练窗**上拟合。

        参数
        ----
        X : DataFrame 或 (n, p) ndarray，训练窗因子矩阵
        y : 标签（Series / 数组），与 X 逐行对齐；NaN 行被丢弃
        dates : 长度 n 的日期数组（`X` 索引含 `date` 层时可省略）
        """
        mat, names = as_matrix(X)
        yv = _align_y(X, y)
        if mat.shape[0] != yv.shape[0]:
            raise ValueError(f"X 行数 {mat.shape[0]} 与 y 长度 {yv.shape[0]} 不一致")
        dt = resolve_dates(X, dates)
        if dt is None:
            raise ValueError("fit 需要日期轴：传逐样本的 dates=（长度 = X 行数），或让 X 的索引含 'date' 层")

        keep = np.isfinite(yv)  # 无标签的行无法学习 ⇒ 丢弃
        if not keep.any():
            raise ValueError("训练窗内没有任何有效标签（y 全 NaN）")
        mat = mat[keep]
        yv = yv[keep]
        dt = dt[keep]

        self.standardizer_.fit(mat, dt)
        z = self.standardizer_.transform(mat)
        self.median_ = np.nanmedian(z, axis=0)
        self.median_ = np.where(np.isfinite(self.median_), self.median_, 0.0)
        if np.isnan(z).any():
            z = np.where(np.isnan(z), self.median_, z)

        if _HAS_SKLEARN:
            model = _SklearnRidge(alpha=self.alpha, fit_intercept=True)
            model.fit(z, yv)
            self.coef_ = np.asarray(model.coef_, dtype=float).ravel()
            self.intercept_ = float(model.intercept_)
            self.solver_ = "sklearn"
        else:
            self.coef_, self.intercept_ = _solve_ridge_numpy(z, yv, self.alpha)
            self.solver_ = "numpy"

        self.feature_names_ = names
        self.n_features_in_ = int(mat.shape[1])
        return self

    def predict(self, X) -> np.ndarray:
        """预测（返回 float64 ndarray，行序与 X 一致）。"""
        if self.coef_ is None:
            raise RuntimeError("模型尚未 fit")
        z = self._prepare(X)
        return np.asarray(z @ self.coef_ + float(self.intercept_), dtype=float)


def _solve_ridge_numpy(z: np.ndarray, y: np.ndarray, alpha: float) -> tuple[np.ndarray, float]:
    """numpy 闭式解（sklearn 不可用时的退化路径），带截距。"""
    x0 = z.mean(axis=0)
    y0 = float(y.mean())
    a = z - x0
    b = y - y0
    gram = a.T @ a + alpha * np.eye(a.shape[1])
    rhs = a.T @ b
    try:
        w = np.linalg.solve(gram, rhs)
    except np.linalg.LinAlgError:  # pragma: no cover - 病态矩阵的兜底
        w = np.linalg.lstsq(gram, rhs, rcond=None)[0]
    intercept = y0 - float(x0 @ w)
    return np.asarray(w, dtype=float).ravel(), float(intercept)
