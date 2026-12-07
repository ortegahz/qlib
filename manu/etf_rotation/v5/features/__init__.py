# -*- coding: utf-8 -*-
"""V5 阶段 2 · 模块 A：原生特征引擎。

对外只暴露两件东西：
  * :func:`build_features.build_features` —— 面板 → 日频特征表
  * :func:`feature_sets.cs_rank` —— 截面 pct rank（NaN → 中性值）
"""
from __future__ import annotations

from .build_features import build_features
from .feature_sets import cs_rank

__all__ = ["build_features", "cs_rank"]
