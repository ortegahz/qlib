#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 唯一配置源（阶段 1：候选池 + 原生宽表）。

🔴 **V5 ＝ 研究分支**（不进实盘、不改 V2）：V2 正在做一年盲测 ⇒ 本文件**零** V2 依赖。
本模块只放「路径 / 落点 / 口径常量」，**不含**任何取数逻辑（取数在 data/）。

落点铁律（rules.md §十六 · 双根化）：
  * 数据根 <DATASET_ROOT> ＝ /mnt/data/siping/datasets/manu/etf_rotation/datasets
  * 结果根 <RESULTS_ROOT> ＝ /mnt/data/siping/runs/etf_rotation_results
  ⇒ V5 数据只落 <DATASET_ROOT>/v5/，产物只落 <RESULTS_ROOT>/v5/
"""
from __future__ import annotations

import os
from pathlib import Path

#: --------------------------------------------------------------------------
#: 路径（env 可覆盖，默认值＝服务器标准落点）
#: --------------------------------------------------------------------------
DATASET_ROOT = Path(os.environ.get("ETF_ROTATION_DATASET_ROOT",
                                  "/mnt/data/siping/datasets/manu/etf_rotation/datasets"))
RESULTS_ROOT = Path(os.environ.get("ETF_ROTATION_RESULTS_ROOT",
                                  "/mnt/data/siping/runs/etf_rotation_results"))

#: V5 专属子根（🔴 禁写 v1/v2/v3/v4/daily 的任何目录）
V5_DATASET_ROOT = DATASET_ROOT / "v5"
V5_RESULTS_ROOT = RESULTS_ROOT / "v5"
CACHE_ROOT = V5_DATASET_ROOT / "_cache"

#: 已有事实源（**只读**）：V2 的前复权合并行情面板（2018-01-02 起，297 只 ETF，OHLCV+volume+amount）
LOCAL_PRICE_PANEL = DATASET_ROOT / "etf_ext_qfq_merged" / "etf_prices.csv"
LOCAL_PRICE_MANIFEST = DATASET_ROOT / "etf_ext_qfq_merged" / "etf_prices.csv.manifest.json"

#: 输出产物
PANEL_CSV = V5_DATASET_ROOT / "etf_native_panel.csv"
PANEL_MANIFEST = V5_DATASET_ROOT / "etf_native_panel.manifest.json"
AUDIT_DIR = V5_RESULTS_ROOT / "stage1_audit"

#: 候选池定义（阶段 1 交付物）
UNIVERSE_YAML = Path(__file__).resolve().parent / "config" / "etf_universe_v5.yaml"
UNIVERSE_VERIFICATION_CSV = Path(__file__).resolve().parent / "config" / "_universe_verification.csv"

#: --------------------------------------------------------------------------
#: 口径常量（规范 V5_DESIGN_SPEC.md）
#: --------------------------------------------------------------------------
#: 面板区间（规范 §3 阶段 1：2018-01-01 至今）
PANEL_START = "2018-01-01"

#: 评价窗口（🔴 绝不触碰 2024-01-01 起的单盲段 —— config_v2.TEST 已消耗）
EVAL_START = "2019-01-01"
EVAL_END = "2023-12-31"
FORBIDDEN_FROM = "2024-01-01"

#: 滚动前推的 Embargo（交易日），沿用 V2/V3/V4 口径
EMBARGO_TRADING_DAYS = 25

#: PIT 入池掩码（规范 §2.1 A「动态 Point-in-Time 入池掩码」）
MIN_LISTED_TRADING_DAYS = 120
MIN_AVG_AMOUNT_20D_YUAN = 50_000_000  # 过去 20 日日均成交额 ≥ 5000 万元

#: 换手率**代理**标定系数（🔴 派生口径，误差约 ±10%）
#: 推导：turnover% = 100 * k * (volume_hand / shares_wan)
#: 标定样本（2026-11-04 快照换手率 × 同日上交所官方份额 × 本地面板成交量）：
#:   510300 k=0.0112 / 512800 k=0.0097 / 518880 k=0.0098 / 513100 k=0.0100 ⇒ 取 k=0.0102
#: 🔴 **只对有上交所官方日频份额的代码可用**；深市代码无份额 ⇒ 换手率仍缺（待东财回溯）
VOL_TURNOVER_CALIB = 0.0102
VOL_TURNOVER_CALIB_SAMPLES = (
    ("510300", 0.0112), ("512800", 0.0097), ("518880", 0.0098), ("513100", 0.0100),
)

#: 小资金执行口径（规范 §2.2.3，3 万元未免五）
LOT_SIZE = 100
COMMISSION_RATE = 0.000232
COMMISSION_MIN_YUAN = 5.0
SLIPPAGE_BPS = 5.0
ACCOUNT_CAPITAL_YUAN = 30_000.0
MIN_TRADE_AMOUNT_YUAN = 2_500.0  # 单笔调仓 < 2500 元 ⇒ 跳过
TOP_K = 3

#: 原生特征清单（规范 §2.1 B）—— 严格 6–8 个正交特征
NATIVE_FEATURES = (
    "share_chg_5d", "share_chg_20d",
    "iopv_prem_5d", "iopv_prem_z20",
    "turnover_crowding",
    "mom_20", "mom_60", "mom_120",
)

#: 折溢价口径说明（🔴 披露项）：**交易所历史 IOPV 不可得** ⇒ 用「**不复权**收盘价 / 当日单位净值 - 1」作代理
#: 🔴 **2026-12-04 P0 修复**：原来用的是**前复权 close（qfq）**去除**单位净值** ⇒ 两者不同口径 ⇒
#:    分红/拆分过的标的上系统性失真（实测 15/44 只失真，512800 的 median 比值 0.50）⇒
#:    **必须用不复权 close_raw**；动量/波动/MA60 **继续用 qfq close**（不动）。
IOPV_PROXY_NOTE = (
    "IOPV(盘中参考净值) 无历史官方源 ⇒ 用 不复权 close_raw / 单位净值 NAV - 1 作折溢价代理；"
    "NAV 当日盘后公布 ⇒ 作为信号输入须滞后 1 个交易日（PIT）；"
    "🔴 严禁用前复权 close（qfq）去除单位净值（两者不同口径 ⇒ 分红标的上失真）"
)

#: 取数节流（东财 push2 有 IP 限流 ⇒ 保守间隔 + 指数退避）
EM_CALL_MIN_INTERVAL_S = 2.0
EM_CALL_MAX_RETRY = 4
EM_CALL_BACKOFF_S = 45.0

#: 交易所份额源（SSE 日频官方 / SZSE 仅快照）
SSE_SCALE_SQLID = "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L"
SSE_SCALE_URL = "https://query.sse.com.cn/commonQuery.do"
SZSE_LIST_URL = "https://fund.szse.cn/api/report/ShowReport"
EASTMONEY_PZH_URL = "https://fund.eastmoney.com/pingzhongdata/{code}.js"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def ensure_dirs() -> None:
    """建目录（🔴 只许建 V5 自己的两个根）。"""
    for d in (V5_DATASET_ROOT, V5_RESULTS_ROOT, CACHE_ROOT, AUDIT_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_universe(path: Path | None = None) -> list[dict]:
    """读候选池 YAML ⇒ [{code,name,bucket,track}, ...]（按 YAML 顺序，去重保首）。

    🔴 **fail-closed**：文件不存在 / 解析失败 ⇒ 直接 raise（不许静默返回空池）。
    """
    import yaml

    p = Path(path or UNIVERSE_YAML)
    if not p.is_file():
        raise FileNotFoundError("🔴 候选池 YAML 不存在：%s" % p)
    doc = yaml.safe_load(p.read_text()) or {}
    out: list[dict] = []
    seen: set[str] = set()
    for pool in doc.get("pools", []) or []:
        bucket = pool.get("bucket") or pool.get("name") or "unknown"
        for item in pool.get("codes", []) or []:
            if isinstance(item, str):
                item = {"code": item}
            code = str(item.get("code", "")).strip().zfill(6)
            if not code or code in seen:
                continue
            seen.add(code)
            out.append({
                "code": code,
                "name": str(item.get("name", "")).strip(),
                "bucket": str(bucket),
                "track": str(item.get("track", "")).strip(),
            })
    if not out:
        raise ValueError("🔴 候选池 YAML 解析后为空：%s" % p)
    return out


#: ==========================================================================
#: 阶段 2：原生特征工程 ＋ 无 TA 纯量化五折回测（2026-12-04 用户拍板后授权）
#: ==========================================================================
#: 🔴 **单一真值**：本节常量是阶段 2 的唯一口径来源；features/ execution/ arms/ report/
#:    **只许 import 本文件**，不许在各自模块里写死数字（防口径分叉）。
#: 🔴 **V2 零改动**：本节只**逐字引用** V2 的冻结口径常量值（cadence / folds / embargo），
#:    **不 import v2/ 任何模块**（隔离探针 B1 会断言）。

# ---- 2.1 时间与折（逐字对齐 V2 冻结基线）----
#: 调仓节奏（交易日）＝ V2 REBALANCE_EVERY_N_DAYS
REBALANCE_EVERY_N_DAYS = 20
#: 标签退出窗口（t+15 ~ t+25）＝ V2 LABEL_EXIT_WINDOW；标签地平线 = 25
LABEL_EXIT_WINDOW = (15, 25)
LABEL_HORIZON_DAYS = LABEL_EXIT_WINDOW[1]
#: embargo（交易日）＝ V2 effective_embargo = max(EMBARGO_DAYS, LABEL_HORIZON_DAYS)
EMBARGO_DAYS = 20
EFFECTIVE_EMBARGO_DAYS = max(EMBARGO_DAYS, LABEL_HORIZON_DAYS)  # = 25
#: 五折滚动前推（逐字复制 V2 WALK_FORWARD_FOLDS）
WALK_FORWARD_FOLDS = (
    (1, "2018-12-31", "2019-01-01", "2019-12-31"),
    (2, "2019-12-31", "2020-01-01", "2020-12-31"),
    (3, "2020-12-31", "2021-01-01", "2021-12-31"),
    (4, "2021-12-31", "2022-01-01", "2022-12-31"),
    (5, "2022-12-31", "2023-01-01", "2023-12-31"),
)
WALK_FORWARD_OOS_WINDOW = ("2019-01-01", "2023-12-31")
#: 🔴 2024-01-01 起是 V2 的单盲段 ⇒ V5 全流程严禁使用（与阶段 1 同口径）
FORBIDDEN_FROM = "2024-01-01"

# ---- 2.2 特征口径（用户 2026-12-04 拍板）----
#: 折溢价代理：**同日配对** prem_d = close_raw_d / nav_d - 1（严禁 close_T / nav_{T-1}）
#: 🔴 2026-12-04 P0 修复：价格侧由 qfq `close` 改为**不复权 `close_raw`**（口径唯一真值）
PREMIUM_FORMULA = "close_raw/nav-1"
#: 折溢价所用的价格列（🔴 唯一真值 ⇒ 特征引擎必须引用本常量，不许写死列名）
PREMIUM_PRICE_FIELD = "close_raw"
#: 折溢价失真判定容差（|median(premium)| > tol ⇒ 判该标的失真；体检探针用）
DISTORTION_TOL = 0.02
#: 因果滞后（交易日）：国内资产取 prem_{T-1}；跨境 QDII 取 prem_{T-2}
PREMIUM_LAG_DOMESTIC = 1
PREMIUM_LAG_QDII = 2
#: 折溢价衍生窗口
PREMIUM_MEAN_WINDOW = 5
PREMIUM_ZSCORE_WINDOW = 20
#: 份额净申赎变化率窗口
SHARE_CHG_WINDOWS = (5, 20)
#: 交易拥挤度（用户裁决：**无量纲量比**，分子分母的份额与系数 k 自动消去）
TURNOVER_CROWDING_WINDOWS = (5, 60)
#: 量价特征窗口
MOM_WINDOWS = (20, 60, 120)
VOL_PRICE_CORR_WINDOW = 20
RSV_WINDOW = 60
REALIZED_VOL_WINDOW = 20
MA_GATE_WINDOW = 60
#: 训练标签（对齐 V2：窗口均价退出 + 截面排名）
LABEL_PRICE_FIELD = "close"          # V2 用 $vwap；V5 面板无 vwap ⇒ 用 close（报告里披露）
LABEL_LEARN_PROCESSOR = "CSRankNorm"

# ---- 2.3 资产分类（由候选池 code 前缀 / track 派生，不许手写名单）----
#: 跨境 QDII（前缀 513）⇒ 溢价熔断 + prem_{T-2}
QDII_CODE_PREFIXES = ("513",)
#: 避险资产（国债 / 黄金）⇒ 不受 MA60 门控约束，且是 LOW_SNR_CHOP 的承接标的
DEFENSIVE_TRACKS = ("十年国债", "三十年国债", "黄金")
#: 深市（前缀 159）⇒ 无官方日频份额 ⇒ share_chg_* 保留 NaN ⇒ 截面 Rank 中性填充
SZ_CODE_PREFIXES = ("159",)
#: 截面 Rank 中性填充值（用户裁决：既不惩罚也不奖励）
RANK_NEUTRAL_FILL = 0.5

# ---- 2.4 特征集（严格 6–8 个正交特征；用户拍板的四臂）----
ARM_FEATURE_SETS = {
    # Arm-0：纯量价 + 折溢价基线（不含 share_chg_*）
    "arm0": ("mom_20", "rsv_60", "realized_vol_20", "turnover_crowding",
             "iopv_prem_5d", "iopv_prem_z20"),
    # Arm-1：叠加沪市份额流（规则线性，Rank 加权）
    "arm1": ("mom_20", "rsv_60", "realized_vol_20", "turnover_crowding",
             "iopv_prem_5d", "iopv_prem_z20", "share_chg_5d", "share_chg_20d"),
}
#: Arm-2 / Arm-3 用 Arm-1 的特征集（同一特征、换模型）
ARM_FEATURE_SETS["arm2"] = ARM_FEATURE_SETS["arm1"]
ARM_FEATURE_SETS["arm3"] = ARM_FEATURE_SETS["arm1"]
#: 计算但**不进模型**的候选特征（报告里给相关系数与取舍理由）
CANDIDATE_ONLY_FEATURES = ("mom_60", "mom_120", "mom_accel", "vol_price_corr_20")
#: 规则线性臂（不训练、直接打分）；arm2/arm3 走模型
RULE_LINEAR_ARMS = ("arm0", "arm1")

# ---- 2.5 规则层门控（规范 §2.2）----
#: 趋势门控：风险资产新买入必须 Close_t > MA60_t
MA_GATE_ENABLED = True
#: QDII 溢价熔断：信号日收盘折溢价率 > 1.5% ⇒ 禁止新买入
#: QDII 溢价熔断：信号日折溢价率（`prem_used`）> 阈值 ⇒ 禁止新买入
#: 🔴 **2026-12-04 用户拍板下调 1.5% → 0.8%**：实测 2019-2023 窗口内 `prem_used` **从未 > 1.5%**
#:    ⇒ 熔断触发 **0 次** ＝ 该闸**从未被真实检验**；降到 0.8% 才能在窗口内真正触发并检验。
QDII_PREMIUM_HALT = 0.008
QDII_PREMIUM_HALT_V1 = 0.015  # 旧阈值留档（2026-12-04 之前口径，只作对照，不用于决策）
#: 低信噪比 / 电风扇避险开关
LOW_SNR_BREADTH_MAX = 0.30              # 市场宽度（MA60 之上占比）< 30%
LOW_SNR_DISPERSION_PCT = 0.25           # 且 截面得分分化度 < 历史 25% 分位
LOW_SNR_DISPERSION_TRAILING_DAYS = 252  # 分位数取滚动 252 交易日（防前视）
LOW_SNR_EQUITY_CAP = 0.20               # 权益总仓位上限（规范给 15%~20%，取上界：3 万本金 + 整手约束）
LOW_SNR_HOLD_BUFFER = 4                 # hold_buffer 2 → 4
#: 🔴 **最小样本护栏**（2026-12-04 实测裁决）：breadth 的分母只取**当日 PIT 可入池**的 A 股权益只数；
#: 早期折（如 2019-01 仅 8 只过 PIT）下 30% 阈值的分辨率只有 2.4 只 ⇒ 噪声不可用
#: ⇒ 池内只数 < 本常量时**不触发** LOW_SNR_CHOP（fail-closed：宁可不动，也不拿噪声开门）。
LOW_SNR_MIN_BREADTH_SAMPLE = 15
NORMAL_EQUITY_CAP = 0.80                # 与 TA 契约的 equity_cap 硬上界同口径
NORMAL_HOLD_BUFFER = 2

# ---- 2.6 小资金真实撮合（规范 §2.2 第 3 条，回测与实盘同口径）----
INITIAL_CAPITAL = 30_000.0
LOT_SIZE = 100                          # 100 股向下取整
COMMISSION_MIN = 5.0                    # 未免五
COMMISSION_RATE = 0.000232
SLIPPAGE_BP = 5.0                       # 单边滑点
MIN_TRADE_AMOUNT = 2_500.0              # 单笔调仓 < 2500 元 ⇒ 跳过微调
TOP_K = 3                               # 候选席位数（规范允许 2 或 3；主口径 3，2 作敏感性）
TOP_K_SENSITIVITY = 2
#: 换手口径（对齐 V2 的单边定义）：单边 = 0.5 × Σ|Δw|；双边 = Σ|Δw|
TURNOVER_ONE_SIDE_FACTOR = 0.5
#: 成交价口径：信号日 t 收盘出信号 ⇒ **t+1 开盘**成交（防前视）
EXECUTION_PRICE_FIELD = "open"
EXECUTION_OFFSET_DAYS = 1

# ---- 2.8 阶段 2.5：门控逐层归因 ＋ 验收红线改版（2026-12-04 用户拍板）----
#: 🔴 **验收红线改版**：原 `sharpe >= 0.90` 是按「无摩擦连续权重」的经验值拍的；
#:    V5 阶段 2 跑的是 **3 万本金 + 未免五 5 元 + 100 股整手 + 5bp 滑点** 的真实摩擦口径
#:    ⇒ 红线对齐真实摩擦口径（**红线是绝对阈值，同时必须全面超越 V2 冻结基线**）。
ACCEPT_SHARPE_MIN = 0.75
ACCEPT_MDD_FLOOR = -0.16
ACCEPT_RET_2023_FLOOR = -0.08
ACCEPT_TURNOVER_TWO_SIDE_MAX = 12.0
#: V2 冻结基线（权威源 = V5_DESIGN_SPEC §4 表 / manu/report/v4_report_20261203.md control 臂）
V2_FROZEN_BASELINE = {
    "sharpe": 0.6412,
    "mdd": -0.3229,
    "ret_2023": -0.1987,
    "turnover_two_side": 14.10,
    "turnover_2023": 19.73,
}
#: **避险停泊**（执行层，2026-12-04 用户要求核实并补做）：
#:    实测 MA60 拦截后仓位 ⇒ **0% 闲置现金**（未自动轮动到国债/黄金）；
#:    LOW_SNR 释放的仓位 ⇒ 已停泊到**自身 above_ma60** 的避险资产，否则留现金。
#:    本开关把 **MA60 拦截释放的仓位** 也停泊到趋势向上的国债/黄金（**不改树结构与特征**）。
DEFENSIVE_PARKING_ENABLED = True
#: V2 **同口径对照**（连续权重 + 单边 1.5bp、无整手截断、无最低佣金）⇒ 与 V2 严格可比
V2_COMPARABLE_SLIPPAGE_BP = 1.5
V2_COMPARABLE_LOT_SIZE = 0        # 0 = 不做整手截断
V2_COMPARABLE_COMMISSION = False  # False = 不收佣金
#: 门控归因的层序（阶段 2.5 的一页表按此顺序逐层叠加）
STAGE25_GATE_LAYERS = (
    "none", "ma60", "ma60_low_snr", "ma60_low_snr_qdii", "ma60_low_snr_qdii_park",
)

# ---- 2.9 阶段 3：TA 结构化 JSON 契约（V5_DESIGN_SPEC §2.3）----
#: TA 输出 JSON 的 schema 版本（**改结构必须改版本号**）
TA_SCHEMA_VERSION = "v5-ta-1"
#: 投喂给 TA 的候选席位数（🔴 严禁投喂全量表）
TA_TOP_K = 8
#: **5 维浓缩摘要**（每维**一个数**；规范 §2.3 原文列了 6 项却写「5 维」⇒
#:   此处把「MA60 安全垫」归为**上下文字段**，5 维 = 总分/排名变化/动量/资金流/折溢价）
TA_FEATURE_DIMS = ("score", "rank_delta", "mom", "flow", "prem")
#: 每候选的上下文字段（**不算 5 维之一**，但必给 ⇒ TA 才知道能不能买）
TA_CONTEXT_FIELDS = ("ma60_buffer", "above_ma60", "is_qdii", "is_defensive")
#: 规则层硬边界钳位（🔴 `equity_cap` 强制落在 [0.0, 0.80]）
TA_EQUITY_CAP_MIN = 0.0
TA_EQUITY_CAP_MAX = 0.80
TA_HOLD_BUFFER_MIN = 1
TA_REGIMES = ("trend", "chop", "bear")
TA_DEFENSIVE_ALLOCATIONS = ("cash", "gold_bond", "neutral")
TA_REASON_TYPES = ("POLICY_RISK", "OVERLAP", "CROWDING")
TA_RATIONALE_MAX_CHARS = 150
#: 🔴 **盲段铁律**：`config_v2.TEST = ("2024-01-01", "2026-11-03")` ＝ **V2 的一年盲测段**
#:    ⇒ V5 任何**读取**该窗口的运行必须显式 `--blind-ack` 才会执行（默认封死）。
BLIND_SEGMENT_START = "2024-01-01"
BLIND_SEGMENT_END = "2026-11-03"

# ---- 2.10 阶段 4：结构性现金再配置 ＋ 折溢价口径修复（2026-12-04 用户拍板）----
#: 🔴 **P0 折溢价口径修复**：面板的 `close` 是**前复权(qfq)**，而 `nav` 是**单位净值(netWorthTrend)**
#:    ⇒ 两者**不同口径** ⇒ `close/nav-1` 在分红/拆分过的标的上系统性失真（实测 22/43 只 median 偏 0.50）
#:    ⇒ 折溢价必须用**同日「不复权收盘价 / 单位净值」**；动量/波动/MA60 **继续用 qfq**（不动）。
#: 不复权收盘价的两个来源：**服务器本地 RAW 面板（37/44 只）** ＋ **新浪不复权（ak.fund_etf_hist_sina，覆盖全部 44）**
#: 🔴 新浪源**不撞东财 push2 限流**；本地 RAW 用于**交叉校验**（新浪 44 只全量，本地 37 只逐位比对）。
RAW_CLOSE_LOCAL = DATASET_ROOT / "etf_ext" / "etf_prices_RAW_UNADJUST_DO_NOT_USE.csv"
RAW_CLOSE_CSV = V5_DATASET_ROOT / "etf_raw_close.csv"
RAW_CLOSE_MANIFEST = V5_DATASET_ROOT / "etf_raw_close.manifest.json"

#: 🔴 **结构性现金再配置**（阶段 4 实验 1）：结构性现金 ＝ 权益上限之外的**永久**留存部分（1 − equity_cap）
#:    ⇒ **不是**门控释放的（实测门控释放权重恒 0.000 ⇒ 门控型避险停泊无效）；本实验是**资产配置决策**。
STRUCTURAL_CASH_REALLOC_ENABLED = True
#: 停泊标的：黄金 ETF（518880，单手约 465 元 ⇒ 6,000 元可买约 10 手 ⇒ 整手损耗小）
PARK_GOLD_CODE = "518880"
#: 大资金对照组：十年国债 ETF（511260，单手约 9,940~13,630 元 ⇒ 6,000 元买不了 ⇒ 预期「买不进」）
PARK_BOND_CODE = "511260"
#: 停泊必须**自身 above_ma60**（与避险门控同口径，不许放宽）
PARK_REQUIRE_ABOVE_MA60 = True

# ---- 2.7 产物落点（🔴 只许落 v5 子根）----
FEATURES_DIR = V5_DATASET_ROOT / "features"
FEATURES_CSV = FEATURES_DIR / "features_daily.csv"
FEATURES_MANIFEST = FEATURES_DIR / "features_daily.manifest.json"
STAGE2_RESULTS_DIR = V5_RESULTS_ROOT / "stage2"


def is_qdii(code: str) -> bool:
    """跨境 QDII 判定（前缀 513）⇒ 溢价熔断 + prem_{T-2}。"""
    return str(code).zfill(6).startswith(QDII_CODE_PREFIXES)


def is_sz(code: str) -> bool:
    """深市判定（前缀 159）⇒ 无官方日频份额 ⇒ share_chg_* 保留 NaN。"""
    return str(code).zfill(6).startswith(SZ_CODE_PREFIXES)


def is_defensive(track: str) -> bool:
    """避险资产判定（国债 / 黄金）⇒ 不受 MA60 门控，且是 LOW_SNR_CHOP 的承接标的。"""
    return str(track).strip() in DEFENSIVE_TRACKS


#: ==========================================================================
#: 阶段 5：终局锁定 ＋ 2024–2026 单次开盲（2026-12-04 用户拍板授权 One-Shot Unsealing）
#: ==========================================================================
#: 🔴 **本节是「开盲前写死、开盲后不许改」的唯一真值**。任何对下列常量的修改都
#:    等于事后调参 ⇒ 必须在最终验收报告里显式披露（本节常量会被写进
#:    <RESULTS_ROOT>/v5/stage5/_pre_unseal_frozen.json 作可审计证据）。
#: 🔴 **C1 红线不动**：`EVAL_START/EVAL_END/FORBIDDEN_FROM` 保持 2019-2023 / 2024-01-01
#:    （隔离探针 C1 断言）；开盲靠**运行期显式覆盖**（见 arms/unseal.py 的 `unsealed()`），
#:    **不改本文件**、**不改 walkforward.py**。

# ---- 5.1 终局锁定配置（用户 2026-12-04 拍板）----
#: 主干模型：**arm2（强 L2 正则 Ridge）** —— 干净数据下全面压过 arm3（极浅树）
FINAL_MODEL_ARM = "arm2"
#: 门控：**S2** ＝ 正式删除 MA60 入场过滤，仅保留 LOW_SNR 低信噪比降仓 ＋ QDII 0.8% 熔断
#:         ＋ 门控释放仓位避险停泊（policy.parking=True）
FINAL_GATE_POLICY = "s2"
FINAL_GATE_MA60 = False
FINAL_GATE_LOW_SNR = True
FINAL_GATE_QDII = True
FINAL_GATE_PARKING = True
#: 🔴 **敏感性开关**（用户 2026-12-04「市场没机会就留现金」）：
#:    LOW_SNR 降仓释放的仓位是否**轮动到避险资产**。
#:    * False（终局锁定）＝ 现行已验证口径：释放仓位按得分承接 **above_ma60** 的避险资产
#:      （若没有任何避险资产站上 MA60 ⇒ 自动留现金，**不凭空造仓**）
#:    * True（`locked_nocashrot` 敏感性臂）＝ 释放仓位**一律留现金**，完全不碰黄金/国债
#:    ⇒ 报告同时给两行，由用户决定是否切换（**不在本轮擅自改锁定配置**）。
FINAL_GATE_LOW_SNR_KEEP_CASH = False
#: 🔴🔴 **2026-12-04 用户拍板（开盲前修订，盲窗尚未产生任何结果）**：
#:    **闲置现金不强制买黄金/国债** —— 结构性 `20%` 保留仓 ＋ 整手买入后的零头
#:    **一律保留现金**；实盘账户的零钱由券商「零钱自动理财」打理（零佣金 / T+0 / 无回撤）。
#:    ⇒ 终局锁定 `cash_parking = "off"`（＝ 阶段 4 的 `arm2__B0_cash` 口径）。
FINAL_CASH_PARKING = "off"
FINAL_CASH_PARKING_ALT = "off"
#: **已否决**的停泊方案（用户 2026-12-04 明确不采用）⇒ **只留档对照，不参与验收判定**
REJECTED_CASH_PARKING_MODES = ("gold", "bond")
#: 闲置现金收益率（年化）—— 两档，**验收以保守档为准**：
#:   * `CASH_YIELD_ANNUAL_CONSERVATIVE = 0.0` ⇒ **验收口径**（不引入不可验证的外部收益假设）
#:   * `CASH_YIELD_ANNUAL_ACCOUNT = 0.015`    ⇒ 实盘账户「零钱自动理财」参考档（零佣金/T+0/R1-R2）
#: 🔴 两档都**不是**策略收益：策略只负责「不强制买避险资产」，现金收益属于账户层。
CASH_YIELD_ANNUAL_CONSERVATIVE = 0.0
CASH_YIELD_ANNUAL_ACCOUNT = 0.015
#: 席位数（沿用阶段 2/4 主口径）
FINAL_TOP_K = TOP_K

# ---- 5.2 开盲窗口与折（🔴 One-Shot：跑完不许回头改）----
#: 盲测窗口 ＝ config_v2.TEST（2024-01-01 ~ 2026-11-03）
BLIND_UNSEAL_WINDOW = (BLIND_SEGMENT_START, BLIND_SEGMENT_END)
#: 全周期窗口（训练滚动 + 盲测无缝衔接）
FULL_CYCLE_WINDOW = (EVAL_START, BLIND_SEGMENT_END)
#: 🔴 引擎侧 `forbid_from`（**开区间上界**）：必须 > 盲窗末日，
#:    取「盲窗末日 + 1 日」⇒ 日历恰好覆盖到 2026-11-03（含），不越过。
UNSEAL_FORBID_FROM = "2026-11-04"
#: 盲段三折（train_end_nominal, oos_start, oos_end）；embargo 由 LABEL_HORIZON_DAYS 自动倒推
BLIND_WALK_FORWARD_FOLDS = (
    (6, "2023-12-31", "2024-01-01", "2024-12-31"),
    (7, "2024-12-31", "2025-01-01", "2025-12-31"),
    (8, "2025-12-31", "2026-01-01", "2026-11-03"),
)
#: 全周期八折 ＝ 阶段 2 的五折（**逐字不改**）＋ 盲段三折
FULL_CYCLE_FOLDS = WALK_FORWARD_FOLDS + BLIND_WALK_FORWARD_FOLDS
#: 阶段 5 产物落点（🔴 只许落 v5 子根）
STAGE5_RESULTS_DIR = V5_RESULTS_ROOT / "stage5"

# ---- 5.3 开盲验收硬指标（用户 2026-12-04 拍板）----
#: 2024–2026 盲窗内：**夏普 > V2** 且 **最大回撤显著小于 V2 且 <= -16%** ⇒ 宣告 V5 研发成功
ACCEPT_BLIND_SHARPE_GT_V2 = True
ACCEPT_BLIND_MDD_FLOOR = -0.16
#: 盲窗内 V2 冻结基线的对照口径（**实测值由 stage5 runner 从 V2 现成产物读入**，
#: 读不到 ⇒ 报告里标 `v2_blind_baseline=UNAVAILABLE`，不许臆造）
V2_BLIND_BASELINE_SOURCE = "<RESULTS_ROOT>/v2/ 现成盲测产物（只读）"
