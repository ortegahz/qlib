"""daily_config.py —— **每日 ETF 轮动流水线**的全部常量（单一事实源）。

【本模块是干什么的】
`manu/etf_rotation/daily/` 是**每日 15:30 自动执行**的流水线（触发 → 日历门 → 增量取数 →
Qlib 穿透打分 → 组合映射 → 邮件推送）。它与 `manu/etf_rotation/` 的**研究链**是两套东西：

| | 研究链（`manu/etf_rotation/*.py`） | 每日流水线（`manu/etf_rotation/daily/`） |
|:--|:--|:--|
| 触发 | 手工 | cron，**每个 A 股交易日 15:30** |
| 产物 | 固定交付件（`<RESULTS_ROOT>/`） | **按日独立**目录（`<RESULTS_ROOT>/daily/<YYYYMMDD>/`） |
| 账户口径 | 研究基准（2026-11-04 快照，29,854.67 元） | **实盘基准**（2026-11-05 快照，30,035.57 元，见 `account_state.py`） |
| LLM | 每次调 | **仅调仓节点日**才调 |

🔴 **口径隔离纪律**（铁律〇之三 + 铁律十四的延伸）：
每日流水线**绝不覆盖**研究链的交付件 ⇒ 研究链的指纹表 / 闸门 / 可复现性全部保持原样。
每日链路的账户口径写在 `account_state.py`，**不写回** `manu/etf_rotation/account.py`
（后者是研究链的历史基准，改它会让已归档的交付件与指纹表**假性失配**）。

【两个落点根（数据集 / 结果分开）】
    服务器 `huangzhe@192.168.99.40` 是**共享训练机** ⇒ 本项目在服务器上产生的
    **一切文件**只允许落在这**两个**项目专属根之下（不许再往 `/mnt/data` 根或
    `/mnt/data/siping/datasets/`、`/mnt/data/siping/runs/` 的公共目录里写）：
      * `ETF_ROTATION_OUTPUT_ROOT`  **数据集根**（默认 /mnt/data/siping/datasets/manu/etf_rotation）
        ⇒ 行情/权重/日历/qlib 数据集（`datasets/etf`、`datasets/qlib`）+ 临时工作区 `_work/`
      * `ETF_ROTATION_RESULTS_ROOT` **结果根**（默认 /mnt/data/siping/runs/etf_rotation_results）
        ⇒ 产物/快照/报告/日志（研究链 canonical、每日链 `daily/`、`snapshots/`、`logs/`）
    🔴 **所有路径都可被环境变量覆盖**（服务器上 cron 的环境极简 ⇒ 必须能注入）
    ETF_ROTATION_REPO_ROOT   工程根（默认 /tmp/pycharm_project_3b68a403）
    ETF_ROTATION_RUN_ROOT    每日产物根（默认 <RESULTS_ROOT>/daily）
    ETF_ROTATION_LOG_DIR     日志目录（默认 <RESULTS_ROOT>/logs）
    ETF_ROTATION_QL_PY       量化层解释器（默认 /home/huangzhe/anaconda3/envs/ql/bin/python）
    ETF_ROTATION_AK_PY       akshare 解释器（默认 /home/huangzhe/anaconda3/envs/ak/bin/python）
    ETF_ROTATION_LLM_PY      TradingAgents 解释器（默认 /home/huangzhe/anaconda3/envs/llm/bin/python）
    ETF_ROTATION_SMTP_SECRETS  0600 权限的 env 文件（默认 /mnt/data/siping/secrets/smtp.env）
"""
from __future__ import annotations

import importlib.util
import os
import sys
from datetime import timedelta, timezone
from pathlib import Path

# =============================================================================
# 0.0 市场时区（🔴 单一事实源：所有「今天 / 当日 / 收盘时刻」判定都锚这里）
# =============================================================================
#: A 股市场时区（东八区）。🔴 **不许**用机器本地时区代替：
#:   「15:05 收盘定型」「今天是哪一天」是**市场规则**，不是机器规则
#:   ⇒ 机器跑在 UTC 容器里时，本地时区的「今天」会落后一天、「收盘」会差 8 小时
#:   ⇒ 典型后果：`fetch_data.drop_unfinalized_bars` 在 UTC 机器上 07:00 (= 15:00 CST)
#:   仍认为「当日 bar 未定型」⇒ 丢掉**已收盘**的 bar ⇒ 行情底座比信号日差一天
#:   ⇒ 下游 `_data_freshness_guard` fail-closed ⇒ 整轮白跑（2026-11-10 实测事故）。
MARKET_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")

# =============================================================================
# 0. 路径（全部可用环境变量覆盖）
# =============================================================================
#: 🔴 **数据集落点根**（本项目的**单一事实源 · 数据集侧**）
#:    服务器 `huangzhe@192.168.99.40` 是**共享训练机** ⇒ 本项目在服务器上产生的
#:    **一切文件**只允许落在下面**两个**项目专属根之下（数据集根 + 结果根）。
#:    ⇒ 下面**所有**路径常量都由这两个根派生（不再有第三个字面量）。
#:    可被环境变量 `ETF_ROTATION_OUTPUT_ROOT` 覆盖（cron 环境极简 ⇒ 必须能注入）。
ETF_ROTATION_OUTPUT_ROOT = Path(
    os.environ.get(
        "ETF_ROTATION_OUTPUT_ROOT", "/mnt/data/siping/datasets/manu/etf_rotation"
    )
).expanduser()
#: 🔴 **结果落点根**（本项目的**单一事实源 · 结果侧**）
#:    产物 / 快照 / 报告 / 日志**留在服务器**，不再拷回 host ⇒ 全部落在这个根之下。
#:    可被环境变量 `ETF_ROTATION_RESULTS_ROOT` 覆盖。
ETF_ROTATION_RESULTS_ROOT = Path(
    os.environ.get(
        "ETF_ROTATION_RESULTS_ROOT", "/mnt/data/siping/runs/etf_rotation_results"
    )
).expanduser()
#: 工程根（服务器工作副本）
REPO_ROOT = Path(os.environ.get("ETF_ROTATION_REPO_ROOT", "/tmp/pycharm_project_3b68a403"))
#: 研究链产物根（每日链路**只读**参照，不写）
#:    落点 `<RESULTS_ROOT>`（研究链交付件 + 每日链的父目录）
RESEARCH_RUN_ROOT = ETF_ROTATION_RESULTS_ROOT
#: 每日链路的产物根（按日期分子目录）
#:    落点 `<RESULTS_ROOT>/daily`（按日期分子目录）
RUN_ROOT = Path(
    os.environ.get("ETF_ROTATION_RUN_ROOT", str(RESEARCH_RUN_ROOT / "daily"))
)
#: 日志目录（铁律二：cache 落项目落点根，**不落 /tmp**）
LOG_DIR = Path(
    os.environ.get("ETF_ROTATION_LOG_DIR", str(ETF_ROTATION_RESULTS_ROOT / "logs"))
)
#: **临时工作区**（子进程脚本 / 解压中间产物…）—— 落点 `<OUTPUT_ROOT>/_work`
WORK_ROOT = ETF_ROTATION_OUTPUT_ROOT / "_work"

#: 三个 conda 解释器（**绝对路径** ⇒ cron 不依赖 shell 初始化）
QL_PY = os.environ.get("ETF_ROTATION_QL_PY", "/home/huangzhe/anaconda3/envs/ql/bin/python")
#: akshare 环境（🔴 akshare **绝不能**装进 ql env ⇒ 只能 shell out 到这个解释器）
AK_PY = os.environ.get("ETF_ROTATION_AK_PY", "/home/huangzhe/anaconda3/envs/ak/bin/python")
#: TradingAgents 环境
LLM_PY = os.environ.get("ETF_ROTATION_LLM_PY", "/home/huangzhe/anaconda3/envs/llm/bin/python")

#: ETF 数据集目录（服务器持久盘）
#:    落点 `<OUTPUT_ROOT>/datasets/etf`
ETF_DATA_ROOT = ETF_ROTATION_OUTPUT_ROOT / "datasets" / "etf"
#: ETF 日线行情（含 ETF 收盘价）
ETF_PRICES_CSV = ETF_DATA_ROOT / "etf_prices.csv"
#: ETF 现货快照
ETF_SPOT_CSV = ETF_DATA_ROOT / "etf_spot.csv"
#: ETF 候选池
ETF_UNIVERSE_CSV = ETF_DATA_ROOT / "etf_universe.csv"
#: **W（成分股权重）缓存** —— 每日链路**只读**这个文件
ETF_HOLDINGS_CSV = ETF_DATA_ROOT / "etf_holdings.csv"
#: A 股交易日历（含未来交易日）
TRADE_CALENDAR_CSV = ETF_DATA_ROOT / "trade_calendar.csv"

#: 个股分数 S（上游产物）
STOCK_SCORES_CSV = RESEARCH_RUN_ROOT / "stock_scores.csv"
#: 🆕 **快照根**（2026-11-09 架构瘦身）：**每次运行落一个不可变快照目录**
#:    `<SNAPSHOT_ROOT>/<YYYYMMDD_HHMMSS>/` ⇒ 交付件 + 上下文 + manifest 同目录。
#: 🔴 **每日链不再写任何根目录全局文件**（canonical `stock_scores.csv` /
#:    `tradingagents_decision.*` / `rebalance_recommendation.json` 全部只读或不碰）
#:    ⇒ canonical 只在「还没有任何快照」时当**一次性只读种子**用一次。
SNAPSHOT_ROOT = Path(
    os.environ.get(
        "ETF_ROTATION_SNAPSHOT_ROOT", str(ETF_ROTATION_RESULTS_ROOT / "snapshots")
    )
)
#: qlib 二进制数据集根目录（换库时会把**整个目录**改名备份，不逐文件改）
#:    落点 `<OUTPUT_ROOT>/datasets/qlib`
QLIB_DATASET_ROOT = Path(
    os.environ.get(
        "ETF_ROTATION_QLIB_DATASET_ROOT",
        str(ETF_ROTATION_OUTPUT_ROOT / "datasets" / "qlib"),
    )
)
#: qlib 二进制数据集目录（增量写 bar 用）
QLIB_CN_DATA = QLIB_DATASET_ROOT / "cn_data"

#: TradingAgents 工作副本（llm env 侧）
TRADINGAGENTS_DIR = Path(os.environ.get("ETF_ROTATION_TA_DIR", "/tmp/pycharm_project_59a2a4f0"))

#: SMTP 授权码 env 文件（🔴 **不进仓库**；须 0600）
SMTP_SECRETS_FILE = Path(
    os.environ.get("ETF_ROTATION_SMTP_SECRETS", "/mnt/data/siping/secrets/smtp.env")
)

# =============================================================================
# 1. 调度
# =============================================================================
#: 触发时刻（每个**工作日** 15:30）
TRIGGER_TIME = "15:30"
#: cron 表达式（周一~周五；**日历门在进程内** ⇒ 非交易日进程自己静默退出 0）
CRON_EXPR = "30 15 * * 1-5"
#: cron 任务名（安装 / 卸载都用它）
CRON_TAG = "etf_rotation_daily"
#: cron 落盘位置
CRON_FILE = Path(os.environ.get("ETF_ROTATION_CRON_FILE", "/etc/cron.d/etf_rotation_daily"))
#: 单实例锁（防重入；锁文件落 <OUTPUT_ROOT>，不落 /tmp）
LOCK_FILE = Path(
    os.environ.get("ETF_ROTATION_LOCK_FILE", str(RUN_ROOT / ".lock"))
)
#: **发信专用**单实例锁（🔴 与 `LOCK_FILE` 分开）
#: 理由：15:30 的分析可能还没跑完（调仓日要跑 TradingAgents LLM），
#: 16:00 的发信进程**不能**被分析锁挡住 ⇒ 两条链各用各的锁。
LOCK_FILE_SEND = Path(
    os.environ.get(
        "ETF_ROTATION_LOCK_FILE_SEND",
        str(RUN_ROOT / ".lock.send"),
    )
)

# =============================================================================
# 2. 实盘账户（2026-12-02 用户口径；**推导值见 account_state.py**）
# =============================================================================
#: 总资产（元）= 现金 18,144.97 + 持仓市值 12,165.30
#: 🔴 2026-12-02 换口径（用户 12-02 收盘后给的平安证券**持仓页**截图，截图时刻 16:59）：
#:    **双持仓口径**（12-01 那份单持仓口径整体作废）：
#:    ① `512800` 银行ETF华宝 **7,700 股**（现价 **0.903**、成本 **0.8239**、市值 **6,953.10**、券商盈亏 **+608.92 / +9.60%**）
#:    ② `512890` 红利低波ETF华泰柏瑞 **4,200 股**（现价 **1.241**、成本 **1.2452**、市值 **5,212.20**、券商盈亏 **−17.60 / −0.34%**）
#:    ③ 证券市值 **12,165.30** ＋ 可用现金 **18,144.97** ＝ 总资产 **30,310.27**（**逐字成立**）
#:    ④ 证券仓位实算 **40.1359%**（券商显示 40.13%）
#:    🔴 **2026-11-25 / 11-30 / 12-01 三份口径整体作废**（被本份自洽快照取代，不是被抹平）。
#:    ⚠️ `512890` 可用 **0 股** ⇒ **本日新买入**（T+1 未解禁）⇒ 12-03 起才可卖。
#:    ⚠️ `512800` 持仓 7,700 股但**可用仅 5,800 股** ⇒ 余 1,900 股不可用；
#:       而**成本价 0.8239 与 12-01 口径逐字未变** ⇒ **不是今日新买** ⇒ 判为**卖出挂单未成交**被冻结
#:       （12-02 收盘 0.903 低于挂单带 0.905~0.907）⇒ **记账按持仓 7,700 股**（冻结不改变持仓数量），挂单只披露。
TOTAL_ASSETS = 30_310.27
#: 可用现金（元）
CASH = 18_144.97
#: ETF 持仓市值（元）
MARKET_VALUE = 12_165.30
#: 账户快照日（用户持仓截图日）
ACCOUNT_SNAPSHOT_DATE = "2026-12-02"
#: 底仓（`512800`）—— **MA60 急跌刹车 / 紧急避险**盯的就是它（**不是**「唯一持仓」了：12-02 起两只）
PRIMARY_HOLDING_CODE = "512800"
PRIMARY_HOLDING_NAME = "银行ETF华宝"
PRIMARY_HOLDING_SHARES = 7_700
PRIMARY_HOLDING_COST = 0.8239
#: 底仓现价（元）—— 12-02 收盘价（截图「现价」列）
PRIMARY_HOLDING_PRICE = 0.903
#: 第二持仓（`512890`）—— 12-02 新买入（红利低波；与底仓**高相关** ⇒ 分散闸门只在**披露层**提示，不被动清仓）
SECOND_HOLDING_CODE = "512890"
SECOND_HOLDING_NAME = "红利低波ETF华泰柏瑞"
SECOND_HOLDING_SHARES = 4_200
SECOND_HOLDING_COST = 1.2452
#: 第二持仓现价（元）—— 12-02 收盘价（截图「现价」列）
SECOND_HOLDING_PRICE = 1.241

# =============================================================================
# 3. 组合构造约束（用户 2026-11-05 口径）
# =============================================================================
#: 目标只数（等权 5 份）
TARGET_POSITIONS = 5
#: 🔴 2026-11-10：现金预留比例（占总资产）—— 权益上限 = 1 - 该比例 = 80%
#:    与研究链 `config.CASH_RESERVE_RATIO` **同值**（每日链独立复制，避免跨链传导）；
#:    两侧一致性由研究链 `config.py` 的断言守住。
#: 🔴 2026-11-27（用户拍板）：**本比例不再充当每日链的「现金硬性下限」**。
#:    它只是**规则层权益预算**（权益 ≤ 80%）在每日链的**镜像披露口径**；
#:    每日链真正强制执行的下限改用下面的 `EXECUTION_BUFFER_RATIO`（执行缓冲）。
#:    ⚠️ 本值**不许单边改**：研究链 `config.py` 里有
#:    `assert CASH_RESERVE_RATIO == DAILY.CASH_RESERVE_RATIO`，而研究链 `config.py`
#:    在 **V1 冻结集**里（`v2/probes/v1_frozen_md5.json`）⇒ 改本值会炸 import 且踩冻结闸门。
CASH_RESERVE_RATIO = 0.20
#: 🔴 2026-11-27（用户拍板）：**执行缓冲比例**（占总资产）—— 每日链**唯一**的现金硬性下限。
#:    语义 = **纯工程容错**（整手凑整 + T+1 尾盘跳空），**不承担风控职责**。
#:    【为什么删掉「总资产 × 20%」这条硬下限】
#:    ① **重复约束**：规则层权益上限（= 1 − 20% = 80%）已经用同一个比例限过一次 ⇒
#:       每日链再锁一次 = 同一个变量被缩放两次；
#:    ② **完全被遮蔽**：实测 11-26 轮生效权益上限 **35%**（TA 看空兜底带）⇒ 事后现金 65.3%
#:       （19,889.64 元）⇒ 旧下限 6,092.86 元**从未拦截过任何一笔**；
#:    ③ **白锁资金**：20% × 30,464.29 = 6,092.86 元被锁死 ⇒ 分摊到单只 ETF 的下单金额变小
#:       ⇒ 触发 5 元最低佣金的惩罚更重（3 万体量下单 3,400 元 ⇒ 单边 14.4 bp）。
#:    生效下限 = max(CASH_BUFFER_MIN, 总资产 × 本比例) = max(400, 1,523.21) 元。
EXECUTION_BUFFER_RATIO = 0.05
#: 单只标的**权重上限**（文档 §二.4「严格等权分配（单标的 20% 上限）」）
#:   —— 与研究链 `config.MAX_SINGLE_WEIGHT` **同值**（每日链独立复制，避免跨链传导）。
MAX_SINGLE_WEIGHT = 0.20
#: 单只标的**金额上限**（元）—— = 权重上限 × 总资产（**随账户缩放**，不再是写死的 6,000）
#:   ⇒ 与文档「单标的 20% 上限」同源；当前总资产下 = 6,092.86 元（0.20 × 30,464.29）。
MAX_POSITION_AMOUNT = round(MAX_SINGLE_WEIGHT * TOTAL_ASSETS, 2)
#: 最小交易单位（手）；**必须向下取整**到它的整数倍
LOT_SIZE = 100
#: 调仓后**必须保留**的现金缓冲下限 / 上限（元）—— **执行容错**，不是风控线
#: 🔴 2026-11-11（文档 §二.4「保留 >= 400 元现金缓冲」）：绝对下限由 200 ⇒ **400**。
#: 🔴 2026-11-27（用户拍板）：生效下限 = max(绝对下限, 比例下限=总资产×`EXECUTION_BUFFER_RATIO`=5%)
#:    ⇒ 本账户（总资产 30,464.29）下 = max(400, 1,523.21) = **1,523.21 元**。
CASH_BUFFER_MIN = 400.0
CASH_BUFFER_MAX = 400.0
#: 🔴 2026-11-18（用户目标文档 §三.2 + 审计缺陷 `no_drawdown_brake` · high 级）：
#:    **组合级急跌刹车**阈值（账户净值自历史峰值回撤 ≥ 该值 ⇒ 整个组合切防守资产）。
#:    与研究链 `config.DRAWDOWN_BRAKE_THRESHOLD` **同值**（每日链独立复制，
#:    与 `CASH_RESERVE_RATIO` 同一套「避免跨链传导」的约定）。
DRAWDOWN_BRAKE_THRESHOLD = 0.15
#: 急跌刹车开关（关掉 ⇒ 每日链**不传** `--nav` / `--nav-peak` ⇒ 刹车永不触发）。
DRAWDOWN_BRAKE_ENABLED = True
#: 🔴 净值序列状态文件（**跨日持久化** ⇒ 峰值才是真峰值，不是当日环）。
#:    落点 `<RUN_ROOT>/_state/nav_history.json`。
NAV_STATE_FILE = RUN_ROOT / "_state" / "nav_history.json"

# =============================================================================
# 4b. 🔴 V2 冻结件接缝（2026-11-18 用户目标文档第三条）
# =============================================================================
#: 🔴 **V2 五折滚动前推选出来的冠军参数 ⇒ 接入每日实盘链**（替换 V1 的 ETF 层老配置）。
#:    改造前审计结论：每日链的 ETF 层参数**全部**来自 V1 研究链常量
#:    （alpha/momentum = 0.5/0.5、E 层 EWMA alpha=0.20 window=5、MA60 入场 + MA60 强制退出）
#:    ⇒ V2 的冠军参数**压根没进每日链** ⇒ V2 ↔ 每日链**无 seam**。
#:
#:    冻结件落点（服务器）：`<RESULTS_ROOT>/v2/frozen_params_wf.json`
#:    （由 `manu/tools/v2_freeze_from_walkforward.py` 从 2019–2023 五折 OOS 产出）。
#:    ⚠️ **封存的 `frozen_params.json` 不是它**（那是 2026-11-17 单盲登记的指纹，**不许动**）。
V2_FROZEN_PARAMS_FILE = Path(
    os.environ.get(
        "ETF_ROTATION_V2_FROZEN_PARAMS",
        str(RESEARCH_RUN_ROOT / "v2" / "frozen_params_wf.json"),
    )
)
#: 接缝开关（关掉 ⇒ 每日链回落 V1 老参数；**只给紧急回退用**，默认开）。
V2_FROZEN_PARAMS_ENABLED = os.environ.get(
    "ETF_ROTATION_V2_FROZEN_PARAMS_ENABLED", "1"
) not in {"0", "false", "False"}
#: 🔴 **fail-closed**：开着接缝时冻结件读不到 ⇒ **整轮中止**（不许静默回落 V1 参数）。
#:    理由：静默回落 = 回到「V2 只是回测里的玩具」的老坑，而且**不会报错**。
V2_FROZEN_PARAMS_REQUIRED = os.environ.get(
    "ETF_ROTATION_V2_FROZEN_PARAMS_REQUIRED", "1"
) not in {"0", "false", "False"}

# =============================================================================
# 4c. 🔴 打分模型版本标签（V2 现役 / V3 研发并存 · 2026-11-26 用户要求）
# =============================================================================
#: 🔴 **打分模型版本标签**（写进 snapshot manifest / 报告口径表 / 执行卡 /
#:    分数旁挂文件 ``stock_scores.version.json``）。
#:    默认 "V2"（**现役口径**：用户原话「v2 还保留，我目前在用」）；V3 研发分支用 "V3"。
#:    ⚠️ 改它**只改标记**，不切换任何模型/参数 ⇒ **绝不等于「启用 V3」**。
#:    ⇒ 允许值（fail-closed：非法值 ⇒ **导入即报错**，不许静默回落）。
MODEL_VERSIONS = ("V1", "V2", "V3")


def validate_model_version(value: str) -> str:
    """校验打分模型版本标签（**fail-closed**：非法值 ⇒ 抛 ``ValueError``）。

    🔴 为什么**必须** fail-closed：版本标签是「这份产物是哪一版算出来的」的**唯一**凭据
       ⇒ 标签非法却被静默兜底成 "V2" ⇒ **V2 的产物被错标成 V2**（最坏情况：V3 的分数
       被当成 V2 的口径继续用）⇒ 比「直接报错」危险得多。
    """
    text = str(value or "").strip()
    if text not in MODEL_VERSIONS:
        raise ValueError(
            f"🔴 打分模型版本标签非法：{value!r}；允许取值 = {MODEL_VERSIONS}\n"
            "  ⇒ 请改环境变量 ETF_ROTATION_MODEL_VERSION（或 `--model-version`）"
            "⇒ **绝不静默回落**：错标的快照比没有标签更危险"
        )
    return text


#: 🔴 **单一事实源**：本链产出的打分**属于哪个版本**（默认 "V2" = 现役口径）。
#:    覆盖方式：环境变量 ``ETF_ROTATION_MODEL_VERSION``（每日链 cron 口径）。
MODEL_VERSION = validate_model_version(
    os.environ.get("ETF_ROTATION_MODEL_VERSION", "V2")
)

#: 佣金（万分之；买卖各算一次，**单笔最低 5 元**）—— 🔴 **实盘真实费率**（每日链执行/账户口径）
#: 🔴 2026-12-01（用户 **2026-11-30 实测券商费率** · **万 2.32**）：旧值 `0.0003`（**万 3**）
#:    **高于**用户账户的真实费率 ⇒ 每日链**高估交易摩擦**、与实盘成交**对不上账**
#:    ⇒ 按实测值改为 `0.000232`。
#: ⚠️ **研究链是另一口径**（`manu/etf_rotation/config.py:246` 的 `ETF_COMMISSION = 0.00015`
#:    ＋ `ETF_MIN_COMMISSION = 0.0`「免 5 元」现金流模型）⇒ **本值只管每日链实盘执行层**，
#:    **不许**反向改研究链（那是**回测/研究链冻结口径**，本任务**不许**动）。
COMMISSION_RATE = 0.000232
#: 🔴 **未免五**（用户 **2026-11-30** 亲口确认券商口径）⇒ **每一笔**买卖都按 **5.00 元**计收
#:    （来源同上：用户本人对**自己账户**的实测确认，日期 **2026-11-30**）。
#: 📌 起征线：5.00 ÷ 0.000232 ≈ **21,552 元** ⇒ 本账户单笔成交额 4,500~5,000 元
#:    （单只标准席）**远低于**起征线 ⇒ 比例费率**全额按 5 元计**（比例口径与实盘不符）。
MIN_COMMISSION = 5.0
#: 印花税：**0.0**（场内 ETF **买卖双向均免征**印花税）
#: 🔴 2026-11-27（P2：ETF 卖出侧印花税归零）：旧值 0.001（**卖出**单边千一）**高估了交易摩擦**，
#:    且每日链与研究链**不同源** —— 研究链 `manu/etf_rotation/config.py:245`
#:    （「场内 ETF：**免印花税**、免过户费」）与 `manu/etf_rotation/backtest.py:8`
#:    （「ETF 免印花税、免过户费」）都写明免税 ⇒ 本链改回**同源**口径。
#: ⚠️ **股票线另计**（个股卖出单边千一），但**本链只跑 ETF** ⇒ 此处不适用。
STAMP_DUTY_RATE = 0.0
#: 过户费：**0.0**（**场内 ETF 口径**）—— 🔴 2026-12-01（实盘费率固化时**补齐**缺失项）
#:    场内基金过户费名义上按成交额 **0.001%** 计（**单独**计收、**不享受** 5 元下限）。
#:    ⚠️ 但在**未免五**口径下：本账户单笔成交额 ≲ 2 万元 ⇒ 过户费 ≲ **0.2 元**
#:    ⇒ 相对 **5.00 元**最低佣金可忽略 ⇒ 执行卡费用口径
#:    （`max(额×佣金率, 5.00) + 额×0.0`）**不产生实质偏差** ⇒ 计 **0.0**。
#:    📌 **不许**因此去改研究链口径（`manu/etf_rotation/config.py`「ETF 免印花税、免过户费」）
#:    —— 那是**另一套冻结口径**；本任务只固化**每日链实盘执行层**。
TRANSFER_FEE_RATE = 0.0
#: 滑点（万分之一，估算用）
SLIPPAGE_RATE = 0.0001
#: 「**未免五**」是否适用（用户 2026-11-30 亲口确认：**单笔最低 5 元**）——
#:    建档成**常量**（而不是在档案 dict 里写字面量 `True`）⇒ 下面的档案里
#:    **不出现任何字面量**（数值与布尔都由常量派生）⇒ 「不许写死」的 AST 守卫无歧义。
MIN_COMMISSION_APPLIES = True
#: 档案**可用**标记（降级形是 `{"available": False, "note": ...}` ⇒ 两种情形**同形**
#:    ⇒ 机读友好：一个键就能判「档案在不在」）。
BROKER_FEE_PROFILE_AVAILABLE = True
#: 🔴 **实测券商费率档案**（机器可读 · **单一口径**）—— 2026-12-01 固化
#:
#: 【来源】用户 **2026-11-30** 的**交割单实测**（券商＝**平安证券**）
#:    ⇒ 佣金 **万 2.32**、**未免五**（单笔最低 **5.0 元**）——
#:    这是**实测值**（不是估计值、也不是从研究链口径抄来的）。
#: 【范围】🔴 **只管每日链实盘执行层**（`daily/` 下的费用计算与费用披露）。
#:    ⚠️ 研究链 `manu/etf_rotation/config.py` 的 `ETF_COMMISSION=0.00015` /
#:    `ETF_MIN_COMMISSION=0.0`（「免 5 元」现金流模型）是**另一套冻结口径**
#:    ⇒ **不许**反向改研究链；本档案**单向披露**两者的差额（见 `eval_pack.py`）。
#: 【不许写死】本档案的每个数值字段都**从上面的常量算出**
#:    ⇒ 改 `COMMISSION_RATE` / `MIN_COMMISSION` 等常量 ⇒ 档案**自动跟着变**
#:    （单一口径，不分叉）。
#: 【滑点口径】`slippage_rate` 是**估算值**（万分之一），**不是券商费率**
#:    ⇒ 只作复盘对照用，**不许**当成券商实际收费引用。
BROKER_FEE_PROFILE = {
    #: 券商名称（用户 2026-11-30 交割单所属券商）
    "broker": "平安证券",
    #: 实测日期（用户交割单）
    "measured_on": "2026-11-30",
    #: 实测来源（**实测** ⇒ 不是估计、不是抄研究链）
    "measured_by": "用户交割单实测",
    #: 单边佣金率（**实测**：万 2.32）—— 买卖各算一次
    "commission_rate": COMMISSION_RATE,
    #: 单笔最低佣金（**未免五**）
    "min_commission": MIN_COMMISSION,
    #: 最低佣金**是否适用**（True ＝ 适用「未免五」）
    "min_commission_applies": MIN_COMMISSION_APPLIES,
    #: 印花税（场内 ETF **买卖双向免征** ⇒ 0.0）
    "stamp_duty_rate": STAMP_DUTY_RATE,
    #: 过户费（场内 ETF 口径 0.0：名义 0.001% 在「未免五」口径下 ≲0.2 元/笔
    #:    ⇒ 相对 5.00 元最低佣金可忽略 ⇒ 被下限覆盖 ⇒ 计 0.0）
    "transfer_fee_rate": TRANSFER_FEE_RATE,
    #: 滑点（**估算值**，**不是**券商费率）
    "slippage_rate": SLIPPAGE_RATE,
    #: 🔴 **5 元下限的统治区间阈值**（元）＝ 最低佣金 ÷ 佣金率
    #:    ⇒ 单笔成交额 **<** 该值 ⇒ 佣金**恒为 5.00 元**（比例费率不生效）
    "break_even_amount": MIN_COMMISSION / COMMISSION_RATE,
    #: 档案**可用**标记（与「读不到」的降级形 `{"available": False, ...}` 同形 ⇒ 机读友好）
    "available": BROKER_FEE_PROFILE_AVAILABLE,
    "note": (
        "🔴 **实测**费率档案（来源：用户 2026-11-30 交割单；券商：平安证券）："
        "佣金 **万 2.32** ＋ **未免五**（单笔最低 **5.00 元**）"
        " ⇒ 单笔成交额低于「5.00 元 ÷ 佣金率」起征线（≈ 2.16 万元）时，"
        "**佣金恒为 5.00 元**；本账户（总资产 3.03 万、单笔 4,500~5,000 元）"
        "**每一笔都按 5.00 元计收**。"
        "印花税 0.0（场内 ETF 买卖双向免征）；"
        "过户费 0.0（名义 0.001% 在「未免五」口径下 ≲0.2 元/笔 ⇒ 被 5 元下限覆盖）；"
        "slippage_rate 为**估算值**、**非券商费率**。"
    ),
}

# =============================================================================
# 4. 均线安全带（与研究链 config 口径一致，**独立复制**以免研究链改动传导到线上）
# =============================================================================
#: 入场门槛：收盘价未站上 MA60 ⇒ **严禁**纳入新开仓推荐
#: 🔴 2026-11-11 按架构文档 §二.2 对齐（「跌破 MA60 强制一票否决」）：
#:    旧口径是 MA20 ⇒ 跌破 MA60 的新标的照样能开仓 ⇒ 与文档不符。
#:    （研究链 `config.ENTRY_MA_FILTER_WINDOW` 同步改为 60 ⇒ 两链同源。）
ENTRY_MA_WINDOW = 60
#: 持仓止损：收盘价有效跌破 MA60 ⇒ 触发紧急避险
EXIT_MA_WINDOW = 60
#: 「有效跌破」的容忍幅度（跌破超过该比例才算有效破位）
BREAK_CONFIRM_RATIO = 0.0

# =============================================================================
# 5. 调仓节点（用户锁死口径）
# =============================================================================
#: 下一正式调仓**信号日**（收盘出信号）
NEXT_SIGNAL_DATE = "2026-12-01"
#: 执行日（12-02 **开盘**）—— 🔴 研究链 `config.EXECUTION_LAG_DAYS=1` 写的是「T+1 **收盘**」
#:    ⇒ 两者差一个盘口；执行卡里**必须显式标注**这个差异，不许混称
NEXT_EXECUTION_DATE = "2026-12-02"
#: 静默防守窗口（含端点）：期间**严禁**生成任何买入指令
SILENT_DEFENSE_START = "2026-11-06"
SILENT_DEFENSE_END = "2026-11-30"
#: 信号日 → 执行日的交易日滞后（1 个交易日）
EXECUTION_LAG_DAYS = 1

# =============================================================================
# 5.5 阶段 1（qlib 数据集滚动快照换库）
# =============================================================================
#: 滚动快照的解压工作区（🔴 **必须落 <OUTPUT_ROOT>**，不许落 /tmp：tmpfiles 会清 /tmp）
STAGE1_WORK_ROOT = Path(
    os.environ.get("ETF_ROTATION_STAGE1_WORK", str(QLIB_DATASET_ROOT / "_stage1_work"))
)
#: 换库前的旧库备份目录（同一个盘 ⇒ 改名是原子操作）
STAGE1_BACKUP_DIR = Path(
    os.environ.get("ETF_ROTATION_STAGE1_BACKUP", str(QLIB_DATASET_ROOT / "_backup"))
)
#: 滚动快照下载落盘目录（复用 manu/tools/fetch_qlib_dataset.py 的 dest_dir）
STAGE1_DEST_DIR = QLIB_DATASET_ROOT
#: 🔴 **自建增量日的派生数据集目录**（上游 `cn_data` 的**派生**，铁律〇之二：只可调用/读取/
#:    派生到新目录）—— 上游快照滞后时用它兜底（见 `stage1_rolling_increment.py`）。
#:    🔴 **绝不能把自建日写进上游 `cn_data`**：那会让 `stage1_dataset.compare_calendars`
#:    的前缀闸门**永远拒绝换库**（fail-closed）。
QLIB_CN_DATA_LIVE = Path(
    os.environ.get(
        "ETF_ROTATION_QLIB_CN_DATA_LIVE", str(QLIB_DATASET_ROOT / "cn_data_live")
    )
)
#: 自建增量日的台账（JSONL：日期 / 来源 / 写入与剔除统计 / 基座与派生日历末日）
QLIB_INCREMENT_LEDGER = Path(
    os.environ.get(
        "ETF_ROTATION_QLIB_INCREMENT_LEDGER",
        str(QLIB_DATASET_ROOT / "_increment_ledger.jsonl"),
    )
)

# =============================================================================
# 5.8 报告落盘（按需分析 ⇒ 报告回窗口）
# =============================================================================
#: **报告归档目录** —— 每次分析的 Markdown 报告都落这里，
#: 文件名带**分析日期**（`report_<YYYYMMDD>.md`）⇒ 便于回看与版本化。
#: 🔴 2026-11-10 铁律十六（落点双根化）：报告**也是「结果」** ⇒ 必须落
#:    **结果根** `<RESULTS_ROOT>/reports/`，**不许**再落仓库内 `manu/report/`
#:    （服务器上那是 `/tmp/pycharm_project_3b68a403/manu/report` ⇒ 既不在项目
#:    专属根之下，又会把工程目录变成产物堆放点）。
#:    ⇒ 报告与快照 / canonical 同属结果根，**默认不回传 host**。
REPORT_DIR = Path(
    os.environ.get(
        "ETF_ROTATION_REPORT_DIR", str(ETF_ROTATION_RESULTS_ROOT / "reports")
    )
)

# =============================================================================
# 6. 邮件（🔴 **按需 opt-in**：默认不发信，报告直接回窗口）
# =============================================================================
#: 收件邮箱
MAIL_TO = os.environ.get("ETF_ROTATION_MAIL_TO", "zxthz@126.com")
#: 发件账号（默认与收件同号；126 必须用**授权码**，不能用登录密码）
MAIL_FROM = os.environ.get("ETF_ROTATION_MAIL_FROM", MAIL_TO)
#: SMTP 主机 / 端口（126）
SMTP_HOST = os.environ.get("ETF_ROTATION_SMTP_HOST", "smtp.126.com")
SMTP_PORT = int(os.environ.get("ETF_ROTATION_SMTP_PORT", "465"))
#: 是否走隐式 SSL（465 ⇒ True；587 ⇒ False + STARTTLS）
SMTP_USE_SSL = os.environ.get("ETF_ROTATION_SMTP_USE_SSL", "1") not in ("0", "false", "False")
#: 超时（秒）
SMTP_TIMEOUT = float(os.environ.get("ETF_ROTATION_SMTP_TIMEOUT", "20"))
#: 邮件里统一的免责声明（**所有模板必须带**）
DISCLAIMER = (
    "本邮件由本地自动化流水线生成，内容来自 Qlib 个股打分（E=W×S）与规则过滤，"
    "**不构成投资建议**，也不保证任何收益；历史统计不代表未来表现，"
    "下单与否请自行判断并自行承担全部风险。"
)

# =============================================================================
# 7. 数据新鲜度 / 守卫阈值
# =============================================================================
#: W（成分股权重）快照允许的最大滞后（交易日）—— 🔴 **只披露不拦**（重爬会被 IP 封禁）
HOLDINGS_STALE_DAYS_DISCLOSE = 5
#: 公司行为守卫：复权序列与现价推算的日收益差超过该阈值 ⇒ 该股**剔除**并上报
FACTOR_DIVERGENCE_THRESHOLD = 0.02
#: 单次运行最长墙钟（秒）；超时 ⇒ 中止并告警
MAX_WALL_SECONDS = float(os.environ.get("ETF_ROTATION_MAX_WALL_SECONDS", "3600"))

# =============================================================================
# 7.1 阶段 4（TradingAgents 多智能体辩论）
# =============================================================================
#: 阶段 4 的**墙钟超时**（秒）—— 🔴 2026-11-05 实测事故的直接修复项：
#:    MiniMax-M3.1-Flash + `reasoning_effort=max` 时单次 LLM 调用 **185 秒**
#:    （同一份 2484-token 上下文；high 116s / medium 91s）
#:    ⇒ 多智能体图要调十几次、后段上下文更长 ⇒ **1800 秒根本不够**
#:    （实测：阶段 4 从 15:52 跑到 16:22 被 1800 秒超时打断）。
#:    ⇒ 默认给到 **5400 秒（90 分钟）**，宁可慢也别把辩论打断在半截。
LLM_TIMEOUT = float(os.environ.get("ETF_ROTATION_LLM_TIMEOUT", "5400"))


# =============================================================================
# 8. provider 路径对账（每日链 ↔ 研究链单一事实源）
# =============================================================================
#: 研究链根（`manu/etf_rotation`）—— provider 单一事实源 `qlib_provider.py` 在这儿
_RESEARCH_ROOT = Path(__file__).resolve().parent.parent


def cross_check_provider_paths() -> dict:
    """每日链 ↔ 研究链的 **provider 路径字面量对账**（防「第二个字面量」分叉）。

    背景（2026-11-09 实测）：每日链原本**自带一份** provider 选择规则，研究链又**另写一份**
    ⇒ 两条链会挑到**不同的数据集**（研究链停在基座末日，每日链用派生）⇒ 口径分叉。
    ⇒ 规则已提到研究链层 `manu/etf_rotation/qlib_provider.py`（单一事实源）；
    但**路径字面量**仍各有各的（`daily_config.QLIB_CN_DATA` vs 个股线 config 的 `PROVIDER_URI`）
    ⇒ 本函数把两边**逐条比对**，不一致 ⇒ `ok=False`（**由探针拦**，不静默放过）。

    返回：`{"ok": bool, "items": [{"name","daily","research","ok"}], "error": str|None}`
    """
    items: list[dict] = []
    error: str | None = None
    try:
        path = _RESEARCH_ROOT / "qlib_provider.py"
        spec = importlib.util.spec_from_file_location(
            "manu_daily_config_qlib_provider", path
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"无法加载 provider 模块：{path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(spec.name, None)
            raise
        pairs = [
            ("base", QLIB_CN_DATA, module.base_dir()),
            ("live", QLIB_CN_DATA_LIVE, module.live_dir()),
        ]
        for name, daily_path, research_path in pairs:
            items.append(
                {
                    "name": name,
                    "daily": str(daily_path),
                    "research": str(research_path),
                    "ok": str(daily_path) == str(research_path),
                }
            )
    except Exception as exc:  # noqa: BLE001 —— 对账失败本身也是「不一致」
        error = f"{type(exc).__name__}: {exc}"
    return {
        "ok": bool(items) and error is None and all(item["ok"] for item in items),
        "items": items,
        "error": error,
    }


def env_flag(name: str, default: bool = False) -> bool:
    """读环境变量布尔值（`1/true/yes/on` ⇒ True）。"""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")
