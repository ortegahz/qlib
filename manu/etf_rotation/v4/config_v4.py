"""🔴 V4 唯一配置源（2026-12-03 起）—— **「抗平滑」宏观/基本面因子研究分支**。

**V4 是什么**：一条**研究分支**，把「行业估值水位 / 盈利景气 / 真实资金流 / 成交拥挤度」
四类**抗平滑**因子注入 V2 的 ETF 组合层，用 **2019–2023 五折滚动前推（25 日 Embargo）**
做**配对控制变量检验**。

🔴 **V4 不替换、不改写、不接管 V2**：V2 是**现役执行版**（2026-12-03 起正在做**一年盲测**），
它的文件与产物**原样保留**；V4 只能**读**，**不能写**。

**两条注入路线（用户 2026-12-03 目标文档）**

| 路线 | 做法 | V4 里的位置 |
| --- | --- | --- |
| **A（E 层外挂合成）** | 保留冻结的 ``S`` 分不变，在 E 层为每只 ETF 算 ``F_etf``，截面标准化后与现役分凸组合 | ``v4/etf_layer_v4.py``（``build_targets`` 的**副本**）＋ ``v4/factors/`` |
| **B（S 层联合训练）** | 为全市场个股算 PIT 基本面/资金流特征，**并入 Alpha158 宽表**重训 S 层 | ``v4/handler_v4.py`` ＋ ``v4/factors/`` |

**🔴 三条工程差异（用户点名，做路线 B 时必须遵守）**

1. **时间戳对齐**：财报按 ``NOTICE_DATE``（**公告日**）向后 ffill；**禁用**会计截止日
   （``REPORTDATE``）⇒ 前视偏差防线在 :mod:`v4.factors.pit` 里用 ``merge_asof`` 硬保证。
2. **截面归一化**：``PE``/``PB`` 有**行业天然断层**（银行常年 5 倍 PE、半导体常年 40 倍）
   ⇒ **禁止全市场 Z-Score**（会让模型学成「永远只买银行」）⇒ 一律用
   **个股自身 3 年（750 交易日）历史分位数**。
3. **缺失值与更新频率**：基本面是**低频阶梯**、融资融券只覆盖约 3000+ 只 ⇒
   **依赖 LightGBM 原生 NaN 分桶**，**禁止全局均值填充**非两融股票的资金流。

**🔴 硬隔离契约（与 ``v3`` 同款）**

* 本包**不 import、不改写** V1 / V2 / V3 的任何**可执行模块**
  （V2 冻结件 md5 由 ``v4/probes/v2_v3_frozen_md5.json`` 钉死）；
* 本包**不写** ``runs/etf_rotation_results/v2|v3/**``、**不写** ``manu/etf_rotation/daily/**``；
* V4 产物只落 ``<RESULTS_ROOT>/v4/``；V4 数据只落 ``<DATASET_ROOT>/v4/``。
"""

from __future__ import annotations

from pathlib import Path

#: 🔴 V4 版本标识
V4_VERSION = "v4"
V4_LABEL = "ETF 穿透评分 V4 抗平滑因子版（研究分支）"
#: 🔴 写进产物 manifest / 报告口径表的版本标签（V2 现役 = ``"V2"``）
V4_MODEL_VERSION_TAG = "V4"
V2_MODEL_VERSION_TAG = "V2"

# ----------------------------------------------------------------- 落点根
#: 🔴 V4 产物根（与 ``v2/``、``v3/`` **物理隔离**）
RESULTS_ROOT = Path("/mnt/data/siping/runs/etf_rotation_results/v4")
#: 🔴 V4 数据根（append-only 新目录 ⇒ 不碰任何现役数据）
DATASET_ROOT = Path("/mnt/data/siping/datasets/manu/etf_rotation/datasets/v4")

#: PIT 业绩报表（``NOTICE_DATE`` 锚）
FUNDAMENTALS_PIT_CSV = DATASET_ROOT / "fundamentals_pit.csv"
#: 融资融券日频明细
MARGIN_DAILY_CSV = DATASET_ROOT / "margin_daily.csv"
#: 🔴 ETF 层面的**抗平滑因子面板**（由 ``v4/factors/build_etf_factors.py`` 产出）
ETF_FACTOR_CSV = DATASET_ROOT / "etf_factors.csv"
#: 🔴 个股层面的**PIT 基本面/资金流面板**（路线 B 用）
STOCK_FACTOR_CSV = DATASET_ROOT / "stock_factors.csv"

# ----------------------------------------------------------------- 行情/成分
#: 🔴 **照抄 V2** ``config_v2.ETF_PRICES_CSV``（V2 冻结件不许被 V4 import ⇒ 复刻常量）
ETF_PRICES_CSV = Path("/mnt/data/siping/datasets/manu/etf_rotation/datasets/etf/etf_prices.csv")
#: 🔴 **因子面板专用**行情面板：**2018-01-02 起**（333,630 行 / 2147×297）的**前复权**合并面板。
#:    【为什么不用上面那份（2020-01-02 起）】拥挤度因子要 **250 个交易日**分位预热
#:    ⇒ 折 1（2019 年）需要 2018 年起步；且**必须与 ``probe_diversity_oos_ab`` 的
#:    基准面板同源** ⇒ 否则「λ=0 逐位复现 V2 冻结基准」的自证会因行情面板不同而失效。
ETF_PRICES_EXT_CSV = Path(
    "/mnt/data/siping/datasets/manu/etf_rotation/datasets/etf_ext_qfq_merged/etf_prices.csv"
)
#: 🔴 **照抄 V2** ``config_v2.HOLDINGS_CSV``
HOLDINGS_CSV = Path("/mnt/data/siping/datasets/manu/etf_rotation/datasets/etf/etf_holdings.csv")

# ----------------------------------------------------------------- S 层（路线 B）照抄 V2 的常量
#: 🔴 **路线 B 不 import V2 的可执行模块** ⇒ V2 的 S 层常量在这里**逐项复刻**
#:    （数值与 ``manu/etf_rotation/v2/config_v2.py`` **逐字一致**；守卫测试逐条比对）。
#:    【口径同源红线】改了下面任何一个数 ⇒ 路线 B 与 V2 的**配对检验**立即失效。
START_TIME = "2015-01-01"
#: 🔴 训练名义段（末段按 embargo 裁剪）
TRAIN = ("2016-01-01", "2021-12-31")
#: 🔴 验证段（V2 消融判定用的那一段：2022-01-11 ~ 2023-11-21，n=46 个截面）
VALID = ("2022-01-01", "2023-12-31")
#: 🔴 **单盲封存段**（V2 已消耗）⇒ V4 路线 B **绝不读**
TEST = ("2024-01-01", "2026-11-03")
FIT_START = "2016-01-01"
#: 🔴 embargo 规格下限（实际取 25 = max(20, 标签窗口末端 25)）
EMBARGO_DAYS = 20
#: 🔴 标签退出窗口（t+15 ~ t+25）与 qlib 表达式（**照抄 V2**）
LABEL_EXIT_WINDOW = (15, 25)
LABEL_HORIZON_DAYS = LABEL_EXIT_WINDOW[1]
LABEL_PRICE_FIELD = "$vwap"
LABEL_EXPRESSION = "Ref(Mean($vwap,11),-25)/$vwap-1"
BENCHMARK = "sh000300"
#: 🔴 训练池（2016-2023 union 601 只）/ 打分池（全市场）
TRAIN_UNIVERSE = "csi300"
SCORE_UNIVERSE = "all"
#: 🔴 打分窗口向前延伸的**预热日历天数**（Alpha158 最长回看 60 日 ⇒ 120 日足够）
SCORE_WARMUP_CALENDAR_DAYS = 120
#: 🔴 LightGBM 超参（**照抄 V2**：V2 未在 val 段重搜 S 层超参，这里如实沿用）
LGB_PARAMS = dict(
    loss="mse",
    colsample_bytree=0.88,
    learning_rate=0.02,
    subsample=0.87,
    bagging_freq=1,
    lambda_l1=0.0,
    lambda_l2=0.0,
    max_depth=8,
    num_leaves=210,
    num_threads=4,          # 🔴 资源铁律：线程钉 4（不抢别人的作业）
    random_state=42,
    deterministic=True,
    force_row_wise=True,
    verbosity=-1,
)
NUM_BOOST_ROUND = 500
#: 🔴 早停必须关（qlib 会把 [train, valid] 一起塞进 valid_sets）
EARLY_STOPPING_ROUNDS = None
#: 🔴 消融锚点（**照抄 V2 的现行口径**：默认 = 消融 ROC5）
REVERSAL_FEATURE = "ROC5"
DROPPED_FEATURES: tuple[str, ...] = (REVERSAL_FEATURE,)
ABLATION_WINNER = "ablate_roc5"
ABLATION_GROUPS: dict[str, tuple[str, ...]] = {
    "baseline_full": (),
    "ablate_roc5": ("ROC5",),
    "ablate_roc_family": ("ROC5", "ROC10", "ROC20"),
}
#: 🔴 5 折滚动前推的切分表（**照抄 V2**）：``(fold_id, 名义训练末日, 验证段起, 验证段止)``
WALK_FORWARD_TRAIN_START = TRAIN[0]
WALK_FORWARD_FOLDS: tuple[tuple[int, str, str, str], ...] = (
    (1, "2018-12-31", "2019-01-01", "2019-12-31"),
    (2, "2019-12-31", "2020-01-01", "2020-12-31"),
    (3, "2020-12-31", "2021-01-01", "2021-12-31"),
    (4, "2021-12-31", "2022-01-01", "2022-12-31"),
    (5, "2022-12-31", "2023-01-01", "2023-12-31"),
)
#: 🔴 打分栅格步长（V2 S 层消融判定用的就是 **10** 个交易日 ⇒ 复现 n=46 必须用它）
S_LAYER_SCORE_STRIDE = 10

# ----------------------------------------------------------------- qlib 数据源
#: 🔴 qlib ``cn_data``（V2 的**只读**数据源；日历也从这里取）
QLIB_CN_DATA = Path("/mnt/data/siping/datasets/manu/etf_rotation/datasets/qlib/cn_data")
#: 🔴 qlib ``cn_data_live``（V2 训练/打分实际 init 的 provider ⇒ 照抄）
QLIB_CN_DATA_LIVE = QLIB_CN_DATA.parent / "cn_data_live"
DEFAULT_PROVIDER_URI = str(QLIB_CN_DATA_LIVE)
#: 🔴 交易日历文件（**照抄 V2**：``v2/splits.py`` 从这里读）
CALENDAR_FILE = QLIB_CN_DATA / "calendars" / "day.txt"
#: 🔴 路线 B 的 S 层产物根（V4 产物只许落 ``<RESULTS_ROOT>/v4/`` 之下）
ROUTE_B_ROOT = RESULTS_ROOT / "route_b"
#: 🔴 **V4 的 S 层宽表缓存**（长表 ``stock_factors.csv`` 的宽化产物，落数据根）
STOCK_FACTOR_WIDE_NPZ = DATASET_ROOT / "stock_factors_wide.npz"

# ----------------------------------------------------------------- 照抄 V2 的口径常量
#: 🔴 信号栅格步长（V2 ``SIGNAL_STRIDE_N_DAYS``）
SIGNAL_STRIDE_N_DAYS = 10
#: 🔴 调仓周期（V2 ``REBALANCE_EVERY_N_DAYS``）
REBALANCE_EVERY_N_DAYS = 20
#: 🔴 调仓栅格步长（V2 ``REBALANCE_SIGNAL_STRIDE`` = 20 // 10）
REBALANCE_SIGNAL_STRIDE = REBALANCE_EVERY_N_DAYS // SIGNAL_STRIDE_N_DAYS

#: 🔴 照抄 V2 ``config_v2`` 的**平滑臂**常量（路线 A 用臂 B 原生慢变量 ⇒ 不平滑）
ARM_A_HALF_LIFE_DAYS = (15, 20)
ARM_B_ID = "B_native_slow"
ARM_C_ALPHA = 0.20
ARM_C_WINDOW = 5
ARM_C_HISTORY_SPAN_DAYS = 30
#: 🔴 **由常量推导**（不自写字面量 ⇒ 不可能与注册表漂移）：
#:    臂 A 的 ID = ``A_half_life_<半衰期>``；臂 B = 原生慢变量；臂 C = V1 现状对照。
SMOOTHING_ARM_IDS = (
    *(f"A_half_life_{int(round(_hl))}" for _hl in ARM_A_HALF_LIFE_DAYS),
    ARM_B_ID,
    "C_v1_current",
)

# ----------------------------------------------------------------- V4 因子口径
#: 🔴 **估值分位**的滚动窗（交易日）＝ 3 年（用户文档：``Percentile_750d``）
VAL_PERCENTILE_WINDOW = 750
#: 🔴 历史长度不足时的最小样本（不足则该股该因子为 NaN ⇒ 由 LGBM 原生 NaN 处理）
VAL_PERCENTILE_MIN_PERIODS = 250
#: 🔴 **拥挤度**的滚动窗（交易日）＝ 1 年
CROWDING_WINDOW = 250
#: 🔴 拥挤度的**惩罚阈值**（分位 > 90% ⇒ 施加负向惩罚；用户文档原文）
CROWDING_PENALTY_QUANTILE = 0.90
#: 🔴 拥挤度惩罚的强度（乘在 z 分上；0 = 只披露不惩罚）
CROWDING_PENALTY_STRENGTH = 1.0
#: 🔴 **资金流**的滚动窗（交易日）＝ 1 个月（用户文档：近 20 日）
FLOW_WINDOW = 20
#: 🔴 SUE 的**标准差窗**（过去 8 个季度；用户文档原文）
SUE_LOOKBACK_QUARTERS = 8

#: 🔴 **综合分（ETF 层面）的因子权重** —— **唯一事实源**。
#:    【为什么在这里定死】综合分一旦在两处各算一套（面板构建器 vs 探针），
#:    就会出现「口径漂移」⇒ λ 曲线不可比 ⇒ 结论不可信。
#:    ⇒ **面板构建器（``factors/build_panel.py``）按这份权重产出 ``composite_z``，
#:    探针只读不重算**。
#:    各因子已在**各自口径内做过截面 Z**（见 ``factors/etf_factors.py``）⇒ 可直接加权。
#:    🔴 ``margin_flow`` 权重暂为 0：两融只覆盖约 3,000+ 只（非全市场 5,500），
#:    缺覆盖的 ETF 会被系统性压低 ⇒ 先作为**披露列**不做决策依据；
#:    若覆盖率体检通过（见探针 ``--min-coverage``），再开权重重跑一版对照。
FACTOR_WEIGHTS = {
    "val_score": 1.0 / 3.0,
    "sue": 1.0 / 3.0,
    "roe_delta": 1.0 / 3.0,
    "margin_flow": 0.0,
}
#: 🔴 综合分**是否扣**拥挤度惩罚（>90% 分位 ⇒ 负向惩罚；用户文档原文）
APPLY_CROWDING_PENALTY = True

#: 🔴 **λ 网格**（用户文档：``λ ∈ [0.2, 0.5]`` 平滑稳定 ⇒ 含 0 与边界）
LAMBDA_GRID = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5)

#: 🔴 **融合公式**
#:   - ``"convex"``：``final = (1-λ)·z_base + λ·z_F``（**默认**；λ=0 ⇒ 与 V2 **逐位一致**）
#:   - ``"additive"``：``final = z_base + λ·z_F``（用户文档原式；作为**稳健性对照**）
FUSION_MODES = ("convex", "additive")
DEFAULT_FUSION_MODE = "convex"

# ----------------------------------------------------------------- 验收线（用户文档）
#: 🔴 验收①：E 层 20 日 RankIC ≥ 0.06 且 t > 1.80（基线 0.0488 / t=0.795）
TARGET_RANK_IC = 0.06
TARGET_T_STAT = 1.80
#: 🔴 验收②：2023 痛点年亏损收窄到 −10% 以内，且换手下降（基线 −19.87% / 19.7×）
TARGET_2023_RETURN = -0.10

#: 🔴 五折 OOS 窗口（**绝不碰** 2024–2026 单盲段）
OOS_WINDOW = ("2019-01-01", "2023-12-31")
#: 🔴 单盲封存段（V2 已消耗 ⇒ V4 绝不许读）
SEALED_BLIND_WINDOW = ("2024-01-01", "2026-11-03")

DISCLOSURE = [
    "🔴 **V4 是研究分支**：V2 = **现役执行版**（2026-12-03 起做一年盲测）⇒ V4 一个字节都没动 V2。",
    "🔴 **路线 A 的融合公式是凸组合** ``(1-λ)·z_base + λ·z_F``，而用户文档原式是 ``Z(W×S) + λ·Z(F)``。"
    "两者在「只有 alpha 项」时单调等价；但 V2 现役分还含动量项（冠军臂 momentum_weight=0 ⇒ 本次实验"
    "``z_base = z_alpha``）⇒ 凸组合是原式的忠实推广，**已在报告里显式披露这处偏离**。",
    "🔴 **W（成分股权重）是单快照 2026-11-04** ⇒ 历史成分变更不可观测（前视偏差）。"
    "🔴 但 **V2 的 E=W×S 用的是同一份快照** ⇒ 配对检验里这一项在对照臂与实验臂**完全相同**，不构成不公平。",
    "🔴 **拥挤度因子用「成交额分位」代理「换手率分位」**：换手率需要流通份额，本轮可用接口"
    "（东财 ``push2his`` f61）被网络策略屏蔽（``fundf10`` 侧也 404）⇒ 用同面板的 ``amount`` 做 250 日分位。",
    "🔴 **路线 B 的 PE/PB 不用全市场 Z-Score**（行业天然断层 ⇒ 模型会学成「永远买银行」）"
    "⇒ 一律用**个股自身 3 年（750 交易日）历史分位数**。",
    "🔴 **基本面低频阶梯 + 融资融券只覆盖约 3000+ 只** ⇒ 资金流缺失**保留 NaN**，"
    "由 LightGBM 原生 NaN 分桶处理，**禁止全局均值填充**。",
]
