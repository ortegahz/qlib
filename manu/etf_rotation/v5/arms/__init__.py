"""V5 阶段 2 · 打分与五折编排（模块 C）。

🔴 **只做被交代的事**：本包负责「四臂打分 ＋ 五折滚动前推编排 ＋ 目标权重生成」；
   撮合/净值/指标由 execution.fill 负责，特征由 features.build_features 负责。
🔴 **口径单一真值**：所有常量一律 import config_v5 as C，本包**不写死任何口径数字**。
"""

from __future__ import annotations

__all__ = ["score", "walkforward"]
