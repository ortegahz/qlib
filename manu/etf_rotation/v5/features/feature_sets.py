# -*- coding: utf-8 -*-
"""截面标准化工具（阶段 2 · 模块 A）。

🔴 **口径来源**：所有常量只从 `config_v5` 取（本模块**不许**写死数字）。

🧭 **为什么用 pct rank 而不是 z-score**
    44 只 ETF 的量纲差异极大（国债 ETF 与黄金 ETF 的成交额差两个数量级），
    z-score 会被极值主导；**截面 pct rank** 把每个特征压到 [0, 1]，
    对异常值稳健，且天然可比、可加权（Arm-1 的规则线性就是「Rank 加权」）。

🔴 **NaN 的中性填充（用户 2026-12-04 拍板）**
    深市标的（159xxx）**没有官方日频份额** ⇒ `share_chg_*` 恒为 NaN。
    直接 drop 会让深市在截面上「消失」；填 0 会**惩罚**深市；
    填 1 会**奖励**深市 ⇒ 用户裁决：**统一填 0.5**（既不惩罚也不奖励）。
"""
from __future__ import annotations

from typing import Sequence

import pandas as pd

import config_v5 as C


def cs_rank(
    df: pd.DataFrame,
    cols: Sequence[str],
    fill: float = C.RANK_NEUTRAL_FILL,
    mask_col: str = "pit_eligible",
) -> pd.DataFrame:
    """把 `cols` 逐列做**同日截面 pct rank**（[0, 1]），NaN → `fill`。

    参数
    ----
    df:
        特征表（须含 `date` 列）。
    cols:
        待标准化的特征列名。
    fill:
        NaN 的填充值（默认 :data:`config_v5.RANK_NEUTRAL_FILL` = 0.5）。
    mask_col:
        参与排名的行掩码列（默认 `pit_eligible`）。
        🔴 **只让当日可入池的行参与排名**：否则「未达流动性门槛」的行会稀释分布，
        使截面 rank 的含义随池子状态漂移。行本身**不被删除**（NaN 特征仍走填充路径）。

    返回
    ----
    拷贝后的 DataFrame，`cols` 已被替换为 rank 值（**其它列原样保留**）。
    """
    if not isinstance(df, pd.DataFrame):
        raise TypeError("🔴 cs_rank 只接受 pandas.DataFrame")
    missing = [c for c in cols if c not in df.columns]
    if missing:
        raise KeyError("🔴 特征列不存在：%s" % missing)
    if "date" not in df.columns:
        raise KeyError("🔴 cs_rank 需要 date 列")

    out = df.copy()
    if mask_col and mask_col in out.columns:
        out = out[out[mask_col].fillna(False).astype(bool)]
    if out.empty:
        raise ValueError("🔴 cs_rank 掩码后无任何行")

    for col in cols:
        out[col] = out.groupby("date", sort=False)[col].rank(pct=True, method="average")
    for col in cols:
        out[col] = out[col].fillna(fill)
    return out


def feature_matrix(
    df: pd.DataFrame,
    cols: Sequence[str],
    fill: float = C.RANK_NEUTRAL_FILL,
    mask_col: str = "pit_eligible",
) -> pd.DataFrame:
    """取 [date, code] + cols 的截面 rank 矩阵（便捷封装）。

    与 :func:`cs_rank` 的差别：**只返回需要的列**（便于喂给 Ridge / LightGBM）。
    """
    ranked = cs_rank(df, cols, fill=fill, mask_col=mask_col)
    keep = ["date", "code"] + list(cols)
    return ranked[keep].copy()
