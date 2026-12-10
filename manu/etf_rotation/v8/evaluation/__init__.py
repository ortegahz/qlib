"""v8 评估层：纯统计评估（逐日 RankIC / ICIR / IC 胜率 / 十分组单调性）。

🔴 隔离纪律：本包**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。
本层**只做统计**，交易成本 / 冲击成本 / 换手属于回测层，不在这里混。
"""

from __future__ import annotations

from .metrics import daily_rank_ic, decile_analysis, ic_statistics

__all__ = ["daily_rank_ic", "ic_statistics", "decile_analysis"]
