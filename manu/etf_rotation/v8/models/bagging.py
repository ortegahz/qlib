"""v8 多随机种子 Bagging（把「换种子」这件事收敛成一个模型）。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

用法
----
    model = BaggedModel(lambda seed: GBDTModel(seed=seed), seeds=(0, 1, 2, 3, 4))
    model.fit(X_train, y_train, dates_train)
    scores = model.predict(X_test)

契约
----
* `base_factory` 的签名必须是 **`base_factory(seed) -> model`**（种子必须真的进到模型构造里）；
* 预测取各子模型预测的**算术平均**；
* 可复现：`seeds` 固定 ⇒ 逐字节一致（前提是子模型本身对种子确定，
  本工程的 `RidgeModel`（无随机性）与 `GBDTModel`（`deterministic=True`）都满足）。

零泄漏口径不变：每个子模型各自在**同一个训练窗**上拟合并各自冻结标准化参数
⇒ 子模型之间不共享任何来自测试窗的统计量。
"""

from __future__ import annotations

import numpy as np

__all__ = ["BaggedModel"]


class BaggedModel:
    """多随机种子 Bagging（预测取平均）。

    参数
    ----
    base_factory : callable，签名 `base_factory(seed) -> model`
    seeds : tuple[int, ...]，各子模型的随机种子（默认 `(0, 1, 2, 3, 4)`）
    """

    def __init__(self, base_factory, seeds=(0, 1, 2, 3, 4)) -> None:
        if not callable(base_factory):
            raise TypeError("base_factory 必须可调用：签名 base_factory(seed) -> model")
        seeds = tuple(int(s) for s in seeds)
        if not seeds:
            raise ValueError("seeds 不能为空（否则 Bagging 退化成单模型）")
        self.base_factory = base_factory
        self.seeds = seeds
        self.models_: list = []

    def fit(self, X, y, dates=None) -> "BaggedModel":
        """在**训练窗**上拟合每个子模型。

        参数
        ----
        X : 训练窗因子矩阵
        y : 标签，与 X 逐行对齐
        dates : 该批样本的日期数组
        """
        self.models_ = [self.base_factory(seed).fit(X, y, dates) for seed in self.seeds]
        return self

    def predict(self, X) -> np.ndarray:
        """预测：各子模型预测的算术平均（float64 ndarray，行序与 X 一致）。"""
        if not self.models_:
            raise RuntimeError("模型尚未 fit")
        preds = np.vstack([np.asarray(m.predict(X), dtype=float).ravel() for m in self.models_])
        return preds.mean(axis=0)
