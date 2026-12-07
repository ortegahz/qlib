# -*- coding: utf-8 -*-
"""V5 阶段 3 · TradingAgents（TA）结构化 JSON 契约（规范 §2.3）。

🔴 **为什么有这个包**：V2 的病根之一是「TA 输出**非结构化散文** ⇒ 规则层正则解析失败
   ⇒ 静默触发 35% 保守兜底（而 TA 明明说了 48%）」⇒ V5 把 TA 的输出锁成**可校验 JSON**。

五个模块，各司其职（不许互相越界）：
  * `distill`  —— **输入端特征蒸馏**：只投喂 Top-8 候选 × 5 维浓缩摘要（严禁投喂全量表）
  * `schema`  —— **输出端契约**：严格 JSON Schema 校验 ＋ 规则层硬边界钳位 ＋ 安全降级
  * `client`  —— **TA 调用**：`mock`（默认、确定性、零配额）/ `minimax`（显式 opt-in）
  * `merge`   —— **规则层合并**：TA 的一票否决与仓位上限如何落到目标权重上
  * `rehearse`—— **端到端快照演练**：信号日 → 蒸馏 → TA → 校验 → 合并 → 撮合 → 净值

🔴 **口径单一真值**：所有常量（Top-8 / 5 维 / 钳位区间 / 枚举 / 盲段窗口）一律
   `import config_v5 as C`，本包**不写死任何口径数字**。
"""
from __future__ import annotations

__all__ = [
    "schema",
    "distill",
    "client",
    "merge",
    "rehearse",
]
