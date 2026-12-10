"""v8 模型层：Ridge 基准 + LightGBM 主力 + 多随机种子 Bagging。

🔴 隔离纪律：本包**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

本模块同时是模型层**唯一**的共享件持有者：特征标准化器 `CrossSectionalStandardizer`
（放在这里而不是新建文件，是遵守「删除 > 替换 > 新增」—— 新增文件必须先证明塞不进既有 owner）。

🔴 标准化口径（零泄漏的核心，三条同时满足）：
  1. **统计量只来自训练窗**：对训练窗里**每一天**的**截面**算逐特征 mean / std(ddof=0)，
     再**按日期等权平均** ⇒ 冻结的 (center, scale)；
  2. **训练后冻结**：训练窗与测试窗**共用同一组** (center, scale)
     ⇒ 测试窗自身的数值**从不参与任何统计量**（严禁用测试窗统计）；
  3. **不是全样本全局标准化**：统计量按「日截面等权」聚合，不是把所有行堆在一起算一遍。
  变换是**逐特征仿射**且 scale > 0 ⇒ 单调 ⇒ 截面内的秩不变 ⇒ RankIC / 十分组单调性不受影响。

模型统一 API：`fit(X, y, dates)` + `predict(X) -> np.ndarray`
  * `X`：因子矩阵（DataFrame ⇒ 取列名；ndarray ⇒ 取列序），行与 `y` **逐行对齐**；
  * `y`：标签（Series / 数组），NaN 行在 `fit` 时丢弃（无标签 ⇒ 无法学习）；
  * `dates`：该批样本的日期数组（`X` 是索引含 `date` 层的 DataFrame 时可省略）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

__all__ = [
    "BaggedModel",
    "CrossSectionalStandardizer",
    "GBDTModel",
    "RidgeModel",
]

#: 面板约定：日期层名（MultiIndex(date, symbol)）
DATE_LEVEL: str = "date"


def as_matrix(X) -> tuple[np.ndarray, list[str] | None]:
    """把 X 规整成 `(n, p)` 的 float 数组 + 列名（DataFrame ⇒ 列名；ndarray ⇒ None）。

    参数
    ----
    X : DataFrame 或 (n, p) ndarray

    返回
    ----
    `(矩阵, 列名或 None)`
    """
    if isinstance(X, pd.DataFrame):
        return X.to_numpy(dtype=float, copy=True), [str(c) for c in X.columns]
    arr = np.asarray(X, dtype=float)
    if arr.ndim == 1:
        arr = arr.reshape(-1, 1)
    if arr.ndim != 2:
        raise ValueError(f"X 必须是 (n, p) 二维，实际 shape={arr.shape}")
    return arr.copy(), None


def resolve_dates(X, dates=None) -> np.ndarray | None:
    """取日期轴：显式 `dates` 优先；否则从 DataFrame 的 `date` 索引层取；都没有 ⇒ None。"""
    if dates is not None:
        return pd.Index(pd.to_datetime(np.asarray(dates))).to_numpy()
    if isinstance(X, pd.DataFrame) and isinstance(X.index, pd.MultiIndex) and DATE_LEVEL in list(X.index.names):
        return X.index.get_level_values(DATE_LEVEL).to_numpy()
    return None


class CrossSectionalStandardizer:
    """训练窗内逐日截面统计 ⇒ 冻结的逐特征仿射变换（零泄漏）。

    参数
    ----
    无（全部状态在 `fit` 后落到 `center_` / `scale_`）。

    属性
    ----
    center_ : (p,) ndarray，训练窗逐日截面均值的**按日等权平均**
    scale_ : (p,) ndarray，训练窗逐日截面 std(ddof=0) 的**按日等权平均**（<=0 ⇒ 取 1.0）
    feature_names_ : list[str] | None，拟合时的列名（ndarray 拟合 ⇒ None）
    """

    def __init__(self) -> None:
        self.center_: np.ndarray | None = None
        self.scale_: np.ndarray | None = None
        self.feature_names_: list[str] | None = None

    def fit(self, X, dates=None) -> "CrossSectionalStandardizer":
        """用**训练窗**的逐日截面统计拟合 (center, scale)。

        参数
        ----
        X : DataFrame 或 (n, p) ndarray，训练窗样本
        dates : 长度 n 的日期数组；`X` 是索引含 `date` 层的 DataFrame 时可省略
        """
        mat, names = as_matrix(X)
        if mat.shape[0] == 0:
            raise ValueError("X 为空：无法拟合标准化器")
        dt = resolve_dates(X, dates)
        if dt is None:
            raise ValueError("fit 需要日期轴：传 dates=，或让 X 的索引含 'date' 层")
        if len(dt) != mat.shape[0]:
            raise ValueError(
                f"dates 必须是**逐样本**的日期数组：长度 {len(dt)} ≠ X 行数 {mat.shape[0]}"
                "（可用 X.index.get_level_values('date') 取）"
            )

        frame = pd.DataFrame(mat)
        frame["__date__"] = dt
        grp = frame.groupby("__date__", sort=True)
        count = grp.count()  # 每日每列的有效样本数
        mean_d = grp.mean()  # 每日截面均值
        std_d = grp.std(ddof=0)  # 每日截面标准差
        # 有效样本 < 2 的日子 ⇒ 该日 std 无定义 ⇒ 不参与 scale 的聚合
        std_d = std_d.where(count >= 2)

        center = mean_d.mean(axis=0, skipna=True)
        scale = std_d.mean(axis=0, skipna=True)
        if not np.isfinite(center).all():
            raise ValueError("训练窗存在整列全 NaN 的因子：无法标准化")
        center = np.where(np.isfinite(center), center, 0.0)
        scale = np.where(np.isfinite(scale) & (scale > 0), scale, 1.0)

        self.center_ = center.astype(float)
        self.scale_ = scale.astype(float)
        self.feature_names_ = names
        return self

    def transform(self, X) -> np.ndarray:
        """用**冻结的** (center, scale) 做仿射变换（NaN 原样保留）。"""
        if self.center_ is None or self.scale_ is None:
            raise RuntimeError("标准化器尚未 fit")
        mat, names = as_matrix(X)
        if mat.shape[1] != self.center_.shape[0]:
            raise ValueError(f"X 列数 {mat.shape[1]} 与拟合时的 {self.center_.shape[0]} 不一致")
        if names is not None and self.feature_names_ is not None and names != self.feature_names_:
            raise ValueError(f"X 列名与拟合时不一致：{names} != {self.feature_names_}")
        return (mat - self.center_) / self.scale_

    def fit_transform(self, X, dates=None) -> np.ndarray:
        """fit + transform（训练窗内部使用）。"""
        return self.fit(X, dates).transform(X)


from .bagging import BaggedModel  # noqa: E402
from .gbdt import GBDTModel  # noqa: E402
from .ridge import RidgeModel  # noqa: E402
