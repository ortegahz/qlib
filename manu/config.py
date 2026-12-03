"""ETF 轮动线（人工低频调仓）统一配置。

【与个股线的关系 —— qlib 基本假设不变】
本线**不替代** `manu/experiments/ashare_topk_selection/` 的个股建模：
- 个股层仍是 **Alpha158 + CSRankNorm(VWAP) 标签 + LightGBM**，股票池扩到 **全市场**；
- 超参、处理器、切分**全部从个股线 config 复用**（`from ... import config as STOCK`），
  本文件**不重复定义任何 qlib 建模参数** ⇒ 「不破坏 qlib 基本假设」；
- ETF 层是**下游**：把个股分数 S 经权重矩阵 W 映射成 ETF 分数 E = W × S，
  再做过滤 / 动量 / 防守 / 权重分配。

【用户实际约束（本线设计前提）】
- 持仓 **3~5 只 ETF**，**人工下单**（无交易 API，资金量不支持）；
- **不可能高频** ⇒ 调仓周期固定 **每 10 个交易日（双周）**；
- 只考虑 **ETF**，不选个股；
- 成本口径与个股线**不同**：ETF **免印花税**、佣金约**万 1~万 5**（个股线用万 3 + 印花税）。

【口径六项（rules.md §12.1）】
见本文件各节显式声明；引用任何回测数字必须同时给出：区间 / 标的池 / 成本 / 组合约束 /
基准 / 资金，以及 region。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

# 复用个股线 config：qlib 建模参数一律不在这里重复定义（铁律：单一事实源）
# 🔴 必须用 importlib 按**路径**加载：两个 config.py 同名，
#    若用 `import config` 会命中本文件自己（circular import）。
_STOCK_DIR = Path(__file__).resolve().parent.parent / "experiments" / "ashare_topk_selection"
_STOCK_CFG_PATH = _STOCK_DIR / "config.py"
_spec = importlib.util.spec_from_file_location("manu_stock_line_config", _STOCK_CFG_PATH)
if _spec is None or _spec.loader is None:
    raise ImportError(f"无法加载个股线 config：{_STOCK_CFG_PATH}")
STOCK = importlib.util.module_from_spec(_spec)
# 🔴 必须先登记进 sys.modules 再 exec_module（见下方注释）
sys.modules[_spec.name] = STOCK
try:
    _spec.loader.exec_module(STOCK)
except Exception:
    sys.modules.pop(_spec.name, None)
    raise

# ---------------------------------------------------------------- qlib 侧（继承个股线）
# 🔴 **落点根的唯一事实源** = `manu/etf_rotation/daily/daily_config.py`
#    （服务器 `huangzhe@192.168.99.40` 是**共享训练机** ⇒ 本项目在服务器上产生的
#    **一切文件**只允许落在这一棵产物树下 ⇒ 研究链与每日链必须同根）。
#    这里按**路径**加载它（而不是再写一份字面量）：两个 config.py 同名 ⇒ 不能 `import`。
_DAILY_CFG_PATH = Path(__file__).resolve().parent / "daily" / "daily_config.py"
_daily_spec = importlib.util.spec_from_file_location(
    "manu_daily_line_config", _DAILY_CFG_PATH
)
if _daily_spec is None or _daily_spec.loader is None:
    raise ImportError(f"无法加载每日链 config：{_DAILY_CFG_PATH}")
DAILY = importlib.util.module_from_spec(_daily_spec)
sys.modules[_daily_spec.name] = DAILY
try:
    _daily_spec.loader.exec_module(DAILY)
except Exception:
    sys.modules.pop(_daily_spec.name, None)
    raise

#: 🔴 **数据集落点根**（可被环境变量 `ETF_ROTATION_OUTPUT_ROOT` 覆盖 ⇒ 服务器上可整体搬家）
#:    单一事实源 = `manu/etf_rotation/daily/daily_config.py` 的同名常量（这里**不写第二份字面量**）。
ETF_ROTATION_OUTPUT_ROOT = DAILY.ETF_ROTATION_OUTPUT_ROOT
#: 🔴 **结果落点根**（可被环境变量 `ETF_ROTATION_RESULTS_ROOT` 覆盖）
#:    产物 / 快照 / 报告 / 日志**留在服务器** ⇒ 全部落在这个根之下（不再拷回 host）。
ETF_ROTATION_RESULTS_ROOT = DAILY.ETF_ROTATION_RESULTS_ROOT
#: 🔴 **临时工作区**（探针 scratch / 子进程中间产物；不落 /tmp ⇒ tmpfiles 会清 /tmp）
#:    落点 `<数据集根>/_work`（与 `daily_config.WORK_ROOT` 同源）
WORK_ROOT = DAILY.WORK_ROOT

PROVIDER_URI = STOCK.PROVIDER_URI
REGION = STOCK.REGION
#: 个股建模参数全部沿用个股线（单一事实源，此处只做断言，防止口径漂移）
assert STOCK.LABEL_EXPRESSIONS == ["Ref($vwap, -2)/Ref($vwap, -1) - 1"]
assert STOCK.LGB_PARAMS["random_state"] == 42

#: 🔴 个股打分池：**全市场**（6174 只，含北交所）—— ETF 成分股可能落在 csi300 之外
FULL_UNIVERSE = "all"
#: 打分用的 handler 时间窗：只需覆盖 [首个调仓日 - 预热期, 最后交易日]
#: 预热期 = 80 个交易日（Alpha158 最长回看 60 日，config.py 注释已核）
SCORE_START_TIME = "2023-06-01"
SCORE_END_TIME = "2026-11-03"
#: qlib 股票池在 akshare 里的映射：SH/SZ/BJ
QLIB_EXCHANGE_BY_AK_MARKET = {"101": "SH", "102": "SZ"}

# ---------------------------------------------------------------- ETF 数据（服务器持久盘）
#: 落点 `<OUTPUT_ROOT>/datasets/etf`（与每日链 `daily_config.ETF_DATA_ROOT` 同源）
ETF_DATA_ROOT = ETF_ROTATION_OUTPUT_ROOT / "datasets" / "etf"
ETF_SPOT_CSV = ETF_DATA_ROOT / "etf_spot.csv"
ETF_UNIVERSE_CSV = ETF_DATA_ROOT / "etf_universe.csv"
ETF_HOLDINGS_CSV = ETF_DATA_ROOT / "etf_holdings.csv"
ETF_PRICES_CSV = ETF_DATA_ROOT / "etf_prices.csv"
ETF_HOLDINGS_MANIFEST = ETF_DATA_ROOT / "etf_holdings_manifest.json"
ETF_PRICES_MANIFEST = ETF_DATA_ROOT / "etf_prices_manifest.json"

# ---------------------------------------------------------------- 产物落盘
#: 落点 `<RESULTS_ROOT>`（与每日链 `daily_config.RESEARCH_RUN_ROOT` 同源）
ETF_RUN_ROOT = ETF_ROTATION_RESULTS_ROOT
#: 个股分数（上游 S）落盘位置
STOCK_SCORES_CSV = ETF_RUN_ROOT / "stock_scores.csv"
#: 权重矩阵 W（ETF → 成分股 → 权重）
ETF_WEIGHTS_CSV = ETF_RUN_ROOT / "etf_weights.csv"
#: 每次调仓建议（JSON + CSV）
RECOMMEND_JSON = ETF_RUN_ROOT / "rebalance_recommendation.json"
RECOMMEND_CSV = ETF_RUN_ROOT / "rebalance_recommendation.csv"
#: ETF 策略回测报告
BACKTEST_JSON = ETF_RUN_ROOT / "etf_rotation_backtest.json"

# ---------------------------------------------------------------- 调仓节奏（人工低频）
#: 每 N 个交易日调仓一次 ⇒ N=10 ≈ 双周（用户明确要求「每周/两周」）
REBALANCE_EVERY_N_DAYS = 10
#: 部署节奏倍数（2026-11-04 夜实测网格定档，铁律 14.9）：10 日网格全负、20 日最优、60 日也负
#: ⇒ 部署用 20 个交易日（月频）。REBALANCE_EVERY_N_DAYS 只是信号日基础步长，
#: 回测的 --rebalance-every N 是它的倍数（N=2 ⇒ 20 个交易日）。
REBALANCE_STRIDE_MULTIPLIER = 2
#: 对外披露口径：实际部署的调仓周期 = 20 个交易日（月频）
DEPLOYED_REBALANCE_EVERY_N_DAYS = REBALANCE_EVERY_N_DAYS * REBALANCE_STRIDE_MULTIPLIER
#: 信号日 → 执行日：**信号用 T 日收盘后数据，执行在 T+1 日收盘**（不引入未来函数）
#:   qlib 的个股分数在 T 日收盘后才能算出；T+1 收盘执行 ⇒ 手工在 T+1 收盘前挂单
EXECUTION_LAG_DAYS = 1

# ---------------------------------------------------------------- 过滤网（doc2 三道 + doc1 动量）
#: 过滤网 1 · 流动性：近 20 个交易日日均成交额下限（元）
MIN_AVG_AMOUNT_20D = 50_000_000.0
#: 过滤网 1 · 规模：ETF 流通市值下限（元）
MIN_FLOAT_MCAP = 200_000_000.0
#: 过滤网 1 · 上市时长：至少多少个交易日历史（供 120 日动量）
MIN_HISTORY_DAYS = 120
#: 过滤网 2 · 同指数去重：同一「跟踪主题」的 ETF 只保留成交额最大的一只
#:   主题由 holdings 成分重合度 + ETF 名称归一化共同判定
DEDUP_OVERLAP_THRESHOLD = 0.90
#: 过滤网 3 · 行业/风格多样性：同一大类最多入选几只
MAX_PER_THEME = 1
#: 组合规模
TARGET_N_HOLDINGS = 5
MIN_N_HOLDINGS = 3
#: 🔴 2026-11-10：现金预留比例（占总资产）—— 权益上限 = 1 - 该比例 = 80%
#:    依据：「AI 操盘手」架构评审（Qlib 算 / TA 审 / 规则锁）—— 规则层必须留现金缓冲
CASH_RESERVE_RATIO = 0.20
#: 🔴 每日链（`daily/daily_config.py`）是**另一份**事实源 ⇒ 两边必须同值，
#:    不一致直接炸（不许静默分叉出两套现金口径）。
assert CASH_RESERVE_RATIO == DAILY.CASH_RESERVE_RATIO
#: 🔴 2026-11-18（用户目标文档 §三.2「宏观降仓」）：**压到 25%~35% 权益上限**。
#:    含义 = 宏观避险时，组合**权益仓位上限**压到 25%~35%（其余是现金），
#:    **不是**「降仓 25~35 个百分点」。
MACRO_DERISK_EQUITY_CAP_MIN = 0.25
MACRO_DERISK_EQUITY_CAP_MAX = 0.35
#: 开关（便于审计时切回旧口径）；**不许**在生产里关掉。
MACRO_DERISK_BAND_ENABLED = True
#: 🔴 2026-11-11（新增；审计缺陷 C）：`analyze.py --top-n` 的**单一事实源**
#:    = 报告 JSON 里 `candidates` 的条数 = **顺延池**（TA 合规筛选的补位来源）。
#:    🔴 **为什么不能太小**：`analyze.py` 的 `--top-n` 默认 **15**，而
#:    `analyze.py::_build_candidates` 只写 `ordered.head(top_n)` ⇒ 池内第 16 名以后
#:    **根本不在报告里** ⇒ 顺延池看不见 ⇒ 会误报「候选池里没有合格的顺延者」。
#:    🔴 **为什么 100 是安全的**：
#:      - ETF 全宇宙 ≈ 300 只，而**过滤后**的候选池实测 15~31 只 ⇒ 100 有 3 倍以上冗余；
#:      - `--top-n` 只影响**报告展示条数**（候选表 / 微观结构采样），
#:        **不影响**候选池构成与入选结果（那由 `engine/portfolio.py` 决定）；
#:      - 报告的 `filter_stats.n_candidate_pool` 会把**真实池大小**一并写出 ⇒
#:        若池子真超过本值，`final_rebalance_plan.py` 会**就此发警告**（不静默）。
#:    ⚠️ **所有调用 analyze.py 的入口必须用这个值**（每日链 / 研究链 / repro 重跑段），
#:    否则各链产出的报告不可比（repro 段会报差异）。
ANALYZE_TOP_N = 100

# ---------------------------------------------------------------- 动量 / 趋势特征（doc1）
MOMENTUM_WINDOWS = (20, 60, 120)   # 日动量回看窗口（交易日）
#: 趋势过滤均线（价格在其上方才算「多头」）
MA_TREND_WINDOW = 60
#: 波动率窗口（已实现波动率，用于剔除过山车板块）
VOL_WINDOW = 20
#: 相对强弱基准（ETF 相对该指数的超额）
RS_BENCHMARK = "510300"            # 沪深300ETF
#: 动量权重（横截面打分的动量部分）
MOMENTUM_WEIGHTS = {20: 0.2, 60: 0.5, 120: 0.3}

# ---------------------------------------------------------------- 双重动量防守（doc1）
#: 权益类 ETF 的绝对动量门槛（60 日收益低于此值 ⇒ 视为空头）
ABSOLUTE_MOMENTUM_THRESHOLD = 0.0
#: 防守资产（无 A 股成分 ⇒ 不参与 W×S 映射，只参与动量/防守逻辑）
#: 🔴 **判定必须数据驱动，不能靠名字关键词**（2026-11-04 实测踩坑）：
#:    「黄金**股**ETF」（159562/517520/159321…）是 **A 股权益 ETF**（黄金矿业股），
#:    fund_type_bucket = equity_cn；若按名字含「黄金」判成防守资产，
#:    它会**绕过绝对动量过滤**，于是 mom120 = -32.5% 的标的照样被选进组合。
DEFENSIVE_CODES = ("518880", "511010", "511090", "511260", "511020")
#: 防守资产判定：① fund_type_bucket ∈ DEFENSIVE_BUCKETS（货币/现金替代）
DEFENSIVE_BUCKETS = ("money_market",)
#: ② 实物黄金（commodity 桶里名字含这些的才是**现货金**，才是防守资产）
SPOT_GOLD_KEYWORDS = ("黄金ETF", "金ETF", "上海金")
#: ③ 商品**期货** ETF（有色/豆粕/能源化工…）是**风险资产**，不算防守资产
COMMODITY_FUTURES_KEYWORDS = ("有色", "豆粕", "能源化工", "商品", "原油", "煤炭", "白银", "股指")
#: 旧的名字关键词表（保留仅供日志对照，**不再用于判定**）
DEFENSIVE_NAME_KEYWORDS = ("黄金", "国债", "债", "货币", "现金")

# ---------------------------------------------------------------- 个股分数 → ETF 分数 的融合权重
#: E = W × S 得到的「个股 alpha 暴露分」，与 ETF 自身动量分如何合成
ALPHA_SCORE_WEIGHT = 0.5      # 个股映射分（doc2）
MOMENTUM_SCORE_WEIGHT = 0.5    # ETF 自身动量分（doc1）
#: 个股分数的横截面归一化方式（在每个调仓日，对全市场个股打分做 z-score）
STOCK_SCORE_NORMALIZE = "zscore"

# ---------------------------------------------------------------- 穿透分时间平滑（EWMA / 滚动均值）
#: 背景：E = W × S 是**单日截面快照** ⇒ 截面密集区（z_alpha 咬得很紧）的 ETF 排名
#:    **逐日洗牌** ⇒ 大量「虚警」与高频换仓假象。
#:    ⇒ 排序前先对穿透分做**时间维度滤波**，只认有持续性（persistence）的 Alpha。
#:    注意：本组参数的**单一事实源就是本文件**；每日链不另复制一份（避免两份实现分叉）。
ENABLE_SCORE_SMOOTHING = True
#: 平滑方法："ewma"（指数加权移动平均）或 "rolling"（滑动窗口平均）
SMOOTHING_METHOD = "ewma"
#: 滚动窗口（**交易日**）—— "rolling" 模式下的硬窗口；"ewma" 模式下用于「稳定性」统计跨度
SMOOTHING_WINDOW = 5
#: EWMA 系数 alpha —— 🔴 2026-11-11 **按架构文档 §二.2 对齐**：`alpha = 0.20`
#:   ⇒ **半衰期 ≈ 3.10 个交易日**（ln(0.5)/ln(0.80)=3.106）
#:   ⇒ 落在文档要求的「3~5 个交易日」区间内（旧的 0.35 ⇒ 1.61 天 ⇒ 偏离文档）
#:   🔴 **本文件是唯一事实源**：别处（`score_smoothing.DEFAULT_SMOOTHING_ALPHA`、
#:   `daily/agents_rebalance.py` 的 argparse 默认值）**必须绑定到这里**，不许再写字面量副本。
SMOOTHING_ALPHA = 0.20
#: EWMA 预热历史跨度（**交易日**）—— 取这么多个交易日的观测做递推起点
#:   ⇒ 保证结果与「无限历史」一致（EWMA 收敛后更早的点权重可忽略）
SMOOTHING_HISTORY_SPAN_DAYS = 30

# ---------------------------------------------------------------- 换手口径（2026-11-18 正名）
#: 🔴 **换手口径约定**（与 Top-K 线**同源**）：
#:    ``manu/memory/ashare_topk_20261104.md``「单边换手定义」行 = ``0.5 × Σ|Δw|``
#:    ⇒ **Σ|Δw| 是双边**（= 总成交额 / 组合净值），**单边 = 0.5 × 双边**。
#:    ⚠️ 历史错标：``backtest.py`` 的 ``annualized_one_way_turnover`` 装的是
#:       ``Σ|Δw| / 年`` ⇒ **值是双边**、键名却说单边（数字被低估/高估 2 倍）。
#:       ⇒ 新读法一律用**带口径后缀**的键；旧键保留仅为兼容。
TURNOVER_ONE_WAY_FACTOR = 0.5
#: **双边 → 单边**换算（唯一实现；V2 侧同名实现见 ``v2/config_v2.one_way_turnover``）
def one_way_turnover(turnover: float) -> float:
    """双边换手 → 单边换手（单边 = 0.5 × 双边；**不编数字**，只做口径换算）。"""
    return float(turnover) * TURNOVER_ONE_WAY_FACTOR


# ---------------------------------------------------------------- 换手控制（迟滞）
#: 已持有的标的，只要排名还在「目标只数 + 缓冲区」之内就**继续持有**（不换手）
#:   ⇒ 把「每期全换」变成「只在明显掉出前列时才换」，是人工低频策略能落地的关键
HOLD_BUFFER = 2
#: 缓冲区内允许的最大持有只数（= 目标只数 + 缓冲）
MAX_N_HOLDINGS_BUFFERED = TARGET_N_HOLDINGS + HOLD_BUFFER

# ---------------------------------------------------------------- ETF 成本口径（与个股线不同！）
#: 场内 ETF：**免印花税**、免过户费，佣金按券商实际（万 1 ~ 万 5）
ETF_COMMISSION = 0.00015        # 单边佣金 1.5bp（万 1.5），取区间中值
ETF_MIN_COMMISSION = 0.0        # 多数券商 ETF 免最低 5 元
#: 🔴 **5 元最低佣金下限口径**（方案一门槛披露专用）。
#:    ⚠️ 与上面的 `ETF_MIN_COMMISSION = 0.0` **不是同一口径，勿混用**：
#:    · `ETF_MIN_COMMISSION = 0.0` = 研究链**现金流**用的费用模型（「免 5 元」）
#:    · `ETF_MIN_COMMISSION_STRICT = 5.0` = **门槛披露**用的「有 5 元下限」口径
#:      （折合费率 bp / 省下的最低佣金）⇒ 用来判断「这一单值不值得为 5 块钱手续费去做」
ETF_MIN_COMMISSION_STRICT = 5.0
#: 冲击/滑点基准（人工下单在收盘集合竞价，成交价贴近收盘价，但小资金仍有滑点）
ETF_SLIPPAGE = 0.0005           # 单边 5bp
#: 压力情景（用于敏感性分析）：佣金万 5 + 滑点 20bp
ETF_COMMISSION_STRESS = 0.0005
ETF_SLIPPAGE_STRESS = 0.0020
#: 基准：沪深300ETF（风险资产基准；防守策略的超额要相对它算才有意义）
ETF_BENCHMARK = "510300"
#: 初始资金
#: 🔴 2026-11-04 已按**用户真实账户**更新：总资产 29,854.67 元、现金 15,518.87 元
#:    （真实账户口径的**单一事实源**见 `manu/etf_rotation/account.py`）
ETF_ACCOUNT = 29_854.67         # 个人量级（小资金，人工下单）

# ---------------------------------------------------------------- 最小调仓门槛（方案一：按交易性质拆口径）
#: 🔴 2026-11-13（方案一 · 用户 3 万本金口径）：「最小调仓门槛」**不许用单一金额一刀切**。
#:
#:    **死锁推导**（这就是为什么单一 5,000 元门槛是错的）：
#:      3 万本金、5 只等权 ⇒ 单只标准席 ≈ 30,035 × 16% ≈ **4,805 元**
#:      ⇒ 门槛若硬设 **5,000 元**：4,805 < 5,000 ⇒ **所有「新开仓」被全部拦死**
#:      ⇒ 以后**再也买不进任何新 ETF**（数学死锁，不是风控）。
#:
#:    **5 元最低佣金在单边成交额上的真实磨损**（费率 = 5 / 成交额）：
#:      1,000 元 → **50.0 bp**（极亏，必须拦）
#:      2,000 元 → **25.0 bp**（较亏：纯属仓位微调，不值这 5 块）
#:      4,800 元 → **10.4 bp**（可接受：月频持有，日内波动就 100+ bp）
#:      6,000~8,000 元 → **6.2~8.3 bp**（很划算，接近大资金费率）
#:
#:    ⇒ **三档口径**（清仓无条件 / 新开仓 3,800 / 存量微调 2,800）：
#:      ① **清仓止损 / 跌破 MA60 强制退出** ⇒ 门槛 **0 元**
#:         （风控永远优先于省手续费；这是**唯一**不许被门槛拦的动作）
#:      ② **全新建仓**（当前 0 股 → 买到目标权重）⇒ 门槛 **3,800 元**
#:         （< 标准单席 4,805 ⇒ **不会死锁**；取值区间 3,500~4,000 的中上）
#:      ③ **存量仓位微调**（加仓或减仓）⇒ 门槛 **2,800 元**
#:         （取值区间 2,500~3,000 的中值；正好拦掉「涨多了修剪回目标权重」这类碎单）
#:
#:    ⚠️ 口径基于「**单边 5 元最低佣金**」。若券商**免 5 元**
#:    （研究链 `ETF_MIN_COMMISSION = 0.0` 即该口径）⇒ 用 CLI `--no-min-amount-gate`
#:    关掉这道门槛（回退/对比用）；⚠️ 关掉后**碎单手续费会按比例口径估**（会低估真实成本）。
MIN_TRADE_AMOUNT_LIQUIDATE = 0.0      # 清仓 / 止损 / 跌破 MA60 强制退出 ⇒ 无条件执行
MIN_TRADE_AMOUNT_NEW = 3800.0          # 全新建仓（当前 0 股 → 目标权重）
MIN_TRADE_AMOUNT_ADJUST = 2800.0       # 存量仓位微调（加仓 / 减仓）
#: 🔴 2026-11-19 小资金兜底（用户拍板 ·「保留 3 万元账户规模」）：
#:    **不动 TA 的宏观风控判断**，只在**门槛层**（阶段 5 / 阶段 6 共用）加一条兜底：
#:    当**剩余权益额度不足以均分跨过「新开仓」门槛**时
#:    ⇒ 允许把**单笔建仓下限放宽**到 1,500 元
#:    ⇒ 并**集中额度优先买入候选排名 #1**（`final_score` 最高者）。
#:    ⚠️ 只放宽**本轮「新开仓」档**；清仓止损 / 存量微调两档**不动**。
#:    ⚠️ **只降不升**（`min(常规门槛, 1,500)`）⇒ 绝不把门槛抬高。
MIN_TRADE_AMOUNT_NEW_SMALL_ACCOUNT = 1500.0   # 小资金兜底下的新开仓单笔下限（元）
#: 小资金兜底总开关（默认开）⇒ 可用 CLI `--no-small-account-fallback` 临时关掉。
SMALL_ACCOUNT_FALLBACK_ENABLED = True
#: 🔴 门槛总开关（默认开）⇒ 可用 CLI `--no-min-amount-gate` 临时关掉。
MIN_AMOUNT_GATE_ENABLED = True

# ================================================================
# v2 参数（2026-11-04 晚 · 依据「带刹车版本」复盘）
#   背景：v1 回测 MDD -39.31%、当前 -35.96% 回撤中、绝对动量(mom120>0)在急跌里
#         一次都不触发 ⇒ 没有刹车；且同质化去重漏掉「红利 vs 红利低波」。
# ================================================================

# ---------------------------------------------------------------- 1. 标的池属性规范化
#: 标的池模式：
#:   "e_covered" —— 只允许**有 A 股成分且覆盖率达标**的 ETF 入池
#                   ⇒ 保证**每只持仓都真的过了 E=W×S 穿透**（v1 的商品/跨境 ETF
#                      coverage=0 ⇒ E 算不出来，等于绕过了整个个股建模机制）
#:   "all"       —— v1 行为（商品/跨境/货币也能入池，只能靠自身动量入选）
POOL_MODE = "e_covered"
#: E 的最低覆盖率（低于此值 ⇒ E 不可信 ⇒ 不入池；对应 map_scores_to_etfs 的 min_coverage）
MIN_E_COVERAGE = 0.5
#: 🔴 **「防守资产旁路」开关（2026-11-06 新增，默认 False = 严格口径）**
#:
#: 背景（用户 2026-11-06 的类比：**「没参加考试的考生」不能和「按真实卷面打分」同榜排名**）：
#:   候选池里混着**不投 A 股**的 ETF（美股 / 港股 / 黄金 / 商品 / 货币）：
#:   它们的 A 股 coverage ≈ 0 ⇒ **E = W×S 算不出来** ⇒ 兜底逻辑改用**自身动量**打分
#:   ⇒ 于是「严肃考试卷面总分」与「看身姿长相给的分」被放进**同一张榜单**排序。
#:
#: 🔴 **True（v1 旧行为）**：coverage 不足但**属防守资产**的 ETF 仍可入池（靠动量入选）。
#: 🔴 **False（当前默认，严格口径）**：**coverage < MIN_E_COVERAGE 一律剔除**，
#:    不论是否防守资产 ⇒ 池内**每只**标的的分数都来自真实的 E=W×S 穿透 ⇒ 口径 100% 自洽。
#:    ⇒ 代价：候选池从 31 只缩到 ~15~20 只（商品/跨境/货币被剔）⇒ **回测与交付数字会变**
#:    （必须重跑回测，不许沿用旧数字）。
POOL_ALLOW_DEFENSIVE_BYPASS = False
#: 「宏观袖套」最多占几席（无 A 股成分的 ETF：商品 / 跨境 / 货币）。
#:   仅在 POOL_MODE="all" 时生效；0 = 不限。
MACRO_SLEEVE_MAX_POSITIONS = 2

# ---------------------------------------------------------------- 2. 同质化去重升级
#: 主题聚类的相关性口径：近 N 个交易日的**日收益相关性** ≥ 阈值 ⇒ 同一主题。
#:   实测：红利低波(易方达) vs 红利低波(华泰柏瑞) corr120=0.983；
#         红利ETF(华泰柏瑞) vs 红利ETF(易方达) corr120=0.971 —— 这两组**持仓重叠都 <0.90**
#         ⇒ 光靠重叠判据完全漏掉 ⇒ 必须加相关性。
THEME_CORR_WINDOW = 120
#: 🔴 阈值不能太低：实测 A 股板块 ETF 之间 corr120 普遍 0.6~0.88
#:    （红利低波 563020 vs 银行 515020 = **0.875**）⇒ 阈值 0.80 会把「红利低波」和「银行」
#:    误并成同主题 ⇒ MAX_PER_THEME=1 时组合被压成 1 只。
#:    0.95 只抓「真重复」：红利ETF华泰柏瑞 vs 红利ETF易方达 = 0.971、
#:    红利低波易方达 vs 红利低波华泰柏瑞 = 0.983；
#:    而「红利 vs 红利低波」(0.787) 由**名称族**规则兜住。
THEME_CORR_THRESHOLD = 0.95

# ----------------------------------------------------------------- 分散闸门（2026-12-02 用户拍板）
#: 🔴 **问题**：实盘卡出现「银行ETF ＋ 红利低波ETF」**同时入选** ——
#:    两者底层是同一批银行股（红利指数银行权重 20%~35%）⇒ 组合对银行的真实敞口**翻倍**
#:    ⇒ 「买 5 只 ETF」的分散化**形同虚设**（静态同族标签把银行/红利判成两类资产 = 假分散）。
#: 🔴 **现役三层都拦不住**：规则层冲突对判据太松（重叠 ≥ 0.90 或 corr120 ≥ 0.95）
#:    ｜静态同族靠**名称关键词**（银行族 ≠ 红利族）｜V2 冻结件 `allow_theme_cap=false`（同族上限不限）。
#: 🔴 **修法（只改 E 层组合构建，不动 S 层）**：按**最终分贪心选取**时，
#:    与**已入选**者满足 `穿透成分重叠度 > 阈值` **或** `corr{窗口} > 阈值` ⇒ **直接跳过**
#:    ⇒ 强制把名额让给低相关板块。
#:    阈值取用户文档建议值；实测 512800(银行) × 512890(红利低波) 重叠度 = **0.3896** ⇒ 必拦。
DIVERSITY_GATE_ENABLED = True
#: 🔴 穿透成分重叠度硬互斥阈值（`Σ_i min(w_A,i, w_B,i)`；**唯一事实源** = `diversity.py` 也从这里取）
DIVERSITY_OVERLAP_THRESHOLD = 0.20
#: 🔴 滚动相关性窗口（交易日）—— 用户文档建议 ρ60
DIVERSITY_CORR_WINDOW = 60
#: 🔴 滚动相关性硬互斥阈值 —— 用户文档建议 0.75
#:    （注：`THEME_CORR_THRESHOLD=0.95` 是**同族聚类**用的严线；这里是**分散闸门**用的宽线，
#:     两者用途不同、**不许混用**。实测 A 股板块 ETF 之间 corr60/120 普遍 0.6~0.88。）
DIVERSITY_CORR_THRESHOLD = 0.75
#: 🔴 **同族内「已持有品种优先」**（2026-11-04 晚新增，可 A/B 关闭）
#:   同一族里的两只 ETF 暴露几乎相同（例：512800 银行ETF华宝 vs 515020 银行ETF华夏，
#:   同跟踪中证银行指数）⇒ 在同族内部按分数换手**不改变组合暴露，只增加摩擦成本**。
#:   实测：2026-11-03 截面里 515020 最终分 1.6219 略高于 512800 的 1.6027
#:   ⇒ 原逻辑会把用户持有的 512800 换成 515020（同族内无意义换手 + 交易成本）。
#:   打开后：同族占位者若不是已持有品种，而同族存在已持有品种 ⇒ 让位给已持有的。
#:   ⚠️ 只影响**同族内部**的取舍，不改变入选只数、不改变族结构。
THEME_PREFER_HELD = True
#: 名称族互斥：同一「族」的 ETF 最多入选 1 只（MAX_PER_THEME 仍为 1）。
#:   🔴 为什么必须加这条：红利ETF(510880) vs 红利低波(563020) —— 持仓重叠 0.325、
#      corr120 0.787 ⇒ **两种数据判据都抓不到**，但二者本质都是「红利风格」，
#      同时满仓等于把 40% 押在同一个风格上。
#:   规则：ETF 名称命中任一关键词 ⇒ 归入该族；两 ETF 的族集合**有交集** ⇒ 同一主题。
THEME_FAMILY_KEYWORDS = {
    "红利": ("红利",),
    "银行": ("银行",),
    "券商": ("券商", "证券"),
    "医药": ("医药", "创新药", "医疗", "生物医药"),
    "半导体": ("半导体", "芯片"),
    "军工": ("军工", "国防"),
    "新能源": ("光伏", "电池", "新能源"),
    "资源": ("有色", "稀土", "煤炭", "钢铁", "资源"),
    "地产": ("地产", "房地产"),
    "消费": ("食品", "白酒", "消费"),
    "通信": ("通信", "云计算", "人工智能"),
    "机器人": ("机器人",),
    "电力": ("电力", "公用", "基建"),
    "农业": ("农业", "养殖"),
    "港股": ("港股",),
    "纳指": ("纳指",),
    "标普": ("标普",),
    "日经": ("日经",),
}

# ---------------------------------------------------------------- 3. 风控刹车（v2 核心）
#: 入场硬过滤：ETF 收盘价必须站上该均线，否则**不得入选**（0 = 关闭该过滤）。
#:   v1 只有「跌破 MA60 ⇒ 动量分打 0.5 折」的软惩罚 ⇒ 急跌里照样买进破位标的。
#: 🔴 2026-11-11 **按架构文档 §二.2 对齐**：「趋势过滤（**跌破 MA60 强制一票否决**）」
#:   ⇒ 入场硬闸门改成 **MA60**（旧的 MA20 只挡住短期破位 ⇒ 跌破 MA60 的新标的照样能入选）。
ENTRY_MA_FILTER_WINDOW = 60          # 60 日线破位 ⇒ 不许新开仓（文档口径）
#: **报告口径**的趋势均线（仅用于「持仓诊断表」展示 MA20 状态，**不再是入场闸门**）
#:   ⇒ 闸门 = MA60（上面那个）；MA20 仍作为**参考信号**如实披露，不删信息。
TREND_MA_REPORT_WINDOW = 20
#: **持仓**破位强制退出：已持仓的 ETF 跌破该均线 ⇒ 在下次调仓无条件卖出（不看排名）
EXIT_MA_FILTER_WINDOW = 60           # 60 日线破位 ⇒ 无条件换掉
#: 🔴 单只标的**权重上限**（文档 §二.4「严格等权分配（单标的 20% 上限）」）
#:   —— 旧口径是 40%（行内字面量）⇒ 现在提为**显式常量**，规则层与每日链都读它。
MAX_SINGLE_WEIGHT = 0.20
# ---------------------------------------------------------------- 拥挤度（文档 §三.2）
#: 🔴 2026-11-11（文档 §三.2「检查行业重叠度与**拥挤度**」）：拥挤度此前**未实现**。
#:   口径 = **放量倍数**：近 20 日日均成交额 ÷ 基期 120 日日均成交额（>1 = 放量 = 拥挤上升）。
CROWDING_RECENT_WINDOW = 20
CROWDING_BASE_WINDOW = 120
#: 放量倍数阈值（≥ ⇒ 判「拥挤」）
CROWDING_RATIO_THRESHOLD = 1.5
#: 池内分位阈值（≥ ⇒ 判「拥挤」）
CROWDING_PERCENTILE_THRESHOLD = 0.80
#: 组合级回撤刹车：组合净值自**历史峰值**回撤 ≥ 阈值 ⇒ 整个组合切到防守资产
#:   （黄金 ETF / 货币 ETF），而不是继续在权益里挨打。
DRAWDOWN_BRAKE_THRESHOLD = 0.15      # 回撤 15% ⇒ 触发
#: 🔴 2026-11-18：每日链（`daily/daily_config.py`）是**另一份**事实源 ⇒ 两边必须同值，
#:    不一致直接炸（不许静默分叉出两套刹车口径；与 `CASH_RESERVE_RATIO` 同款守卫）。
assert DRAWDOWN_BRAKE_THRESHOLD == DAILY.DRAWDOWN_BRAKE_THRESHOLD
#: 刹车触发后至少保持防守的调仓期数（冷静期，防止刚触发就又被打回权益）
DRAWDOWN_BRAKE_COOLDOWN = 1
#: 解除条件：净值回到「峰值 × (1 - 该值)」以内才允许恢复权益（默认离峰值 5%）
DRAWDOWN_BRAKE_RELEASE = 0.05
