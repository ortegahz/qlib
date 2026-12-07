"""🔴 V4 因子层：把 **PIT 基本面 / 资金流 / 拥挤度** 变成 ETF 层面的 ``F_etf``。

**模块分工**

| 模块 | 负责 |
| --- | --- |
| :mod:`v4.factors.pit` | 🔴 **PIT 对齐**（``NOTICE_DATE`` 向后 ffill）＋ 归一化工具（**禁全市场 Z**） |
| :mod:`v4.factors.stock_factors` | 个股层面因子面板（PE/PB 分位、SUE、ΔROE、资金流） |
| :mod:`v4.factors.etf_factors` | ETF 层面聚合（``W`` 加权）＋ 拥挤度惩罚 → ``F_etf`` |
"""
