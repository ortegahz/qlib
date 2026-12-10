"""v8 硬约束 · 单一事实源（用户需求书逐条编码）。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

口径优先级：需求书里的**分项数字**优先于「双边摩擦合计约 0.18%」这类约数
（分项实算 = 买 0.076% + 卖 0.126% = **0.202%**）。
"""

from __future__ import annotations

# ---------------------------------------------------------------- 1. 资金与持仓粒度
INITIAL_CAPITAL: float = 1_000_000.00
TOP_K: int = 25                # 目标持仓只数（需求书 25~30；默认 25）
TOP_K_MIN: int = 25
TOP_K_MAX: int = 30
HOLD_BUFFER_RANK: int = 45     # 已持仓标的只要排名未跌出前 45 就继续持有

# ---------------------------------------------------------------- 2. 交易单位
LOT_SIZE: int = 100            # 买入按 100 股（1 手）向下取整；卖出可零股一次性清仓

# ---------------------------------------------------------------- 3. 费税与滑点
COMMISSION_RATE: float = 0.00025    # 佣金 万分之 2.5（双边）
COMMISSION_MIN: float = 5.0          # 单笔最低佣金（元）
TRANSFER_FEE_RATE: float = 0.00001  # 过户费 十万分之一（双边）
STAMP_DUTY_RATE: float = 0.0005      # 印花税 千分之 0.5（**仅卖出**）
SLIPPAGE_RATE: float = 0.0005        # 滑点 5 bps（双边）

BUY_FRICTION_RATE: float = COMMISSION_RATE + TRANSFER_FEE_RATE + SLIPPAGE_RATE            # 0.076%
SELL_FRICTION_RATE: float = COMMISSION_RATE + STAMP_DUTY_RATE + TRANSFER_FEE_RATE + SLIPPAGE_RATE  # 0.126%
ROUND_TRIP_FRICTION_RATE: float = BUY_FRICTION_RATE + SELL_FRICTION_RATE                  # 0.202%

# ---------------------------------------------------------------- 4. 调仓周期 / 标签
H_DAYS: int = 5                # 需求书「一、4」写默认 H=5；标题写 3~5 ⇒ 默认 5，可配 3~5
H_DAYS_MIN: int = 3
H_DAYS_MAX: int = 5

# ---------------------------------------------------------------- 5. A 股微观交易制度
T_PLUS_1: bool = True           # T 日买入最早 T+1 日才允许卖出
LIMIT_PCT: dict[str, float] = {
    "main": 0.10,      # 主板
    "chinext": 0.20,   # 创业板
    "star": 0.20,      # 科创板
    "bse": 0.30,       # 北交所（需求书未提，按制度补齐）
}
ST_LIMIT_PCT: float = 0.05      # ⚠️ 无 ST 状态源 ⇒ 本轮**无法施加**，必须显式披露
LIMIT_TOLERANCE: float = 1e-6   # 判定 open >= prev_close*(1+limit) 的容差
MIN_LISTED_DAYS: int = 60       # 上市不满 60 个交易日的次新股剔除

# ---------------------------------------------------------------- 6. 滚动前向验证
TRAIN_DAYS: int = 504
PREDICT_DAYS: int = 63
EMBARGO_DAYS: int = H_DAYS + 2  # = 7，训练/测试之间的强制隔离带

# ---------------------------------------------------------------- 7. 数据口径（Phase 1 实测取证 2026-12-10）
# cn_data 实测结论（服务器 `/mnt/data/.../datasets/qlib/cn_data`）：
#   $close/$open/$high/$low/$vwap = **后复权**（上市首日归一为 1.0）
#   $factor = close / 未复权价            ⇒ 未复权价 = close / factor
#   $change = **未复权**涨跌幅（含除权跳空）⇒ 禁止用于收益率 / 涨跌停判定
#   $volume = 手（100 股，未复权）
#   $amount = 千元且被 factor 缩放          ⇒ 真实成交额(千元) = amount / factor
#   实测恒等式：amount / volume == 0.1 * close
#   $adjclose = close * 每只常数（冗余）    ⇒ **v8 禁用**
#   停牌表示：**行存在但 OHLC 全 NaN**（实测 1/213 ~ 1/566）；
#     **缺行只出现在未上市 / 已退市区间**（上市区间内缺行实测 = 0）⇒ 两种表示都判不可交易（见第 8 节）
PRICE_SPACE: str = "backward_adjusted"
RAW_PRICE_EXPR: str = "close / factor"
TURNOVER_KYUAN_EXPR: str = "amount / factor"
VOLUME_UNIT: str = "lot_100_shares"
AMOUNT_OVER_VOLUME_EQ: str = "0.1 * close"
ADJCLOSE_FORBIDDEN: bool = True
CHANGE_FIELD_FORBIDDEN: bool = True

# ---------------------------------------------------------------- 8. 数据缺口（必须显式披露，不得假装已处理）
INDUSTRY_MAP_AVAILABLE: bool = False        # 无「个股 → 行业」映射（只有申万行业**指数**日线）
SHARES_OUTSTANDING_AVAILABLE: bool = False  # 无股本 ⇒ 无市值 / 真实换手率 / 对数市值中性化
ST_STATUS_AVAILABLE: bool = False           # 无 ST / *ST / 退市整理期状态

# 停牌表示（**实测口径**，2026-12-10，取证见 probes/probe_cn_data.py + reports/phase1_data_probe.md §2.3）：
#   * 停牌 = **行存在但 OHLC 全 NaN**：实测 1/213（2024-01-02~2026-12-01）、1/566（2020 全年）
#   * **缺行 = 未上市 / 已退市**：上市区间内缺行实测 = **0**（两个窗口各 60 只标的）
#   * 两种表示**都判不可交易**（可交易口径不变；变的只是「停牌」这个标签挂在哪个码上）
SUSPENSION_REPRESENTATION: str = "nan_ohlc_row"  # 停牌的真实表示（"nan_ohlc_row" / "missing_row"）
SUSPENSION_IS_MISSING_ROW: bool = False  # 实测：上市区间内缺行 = 0 ⇒ 停牌**不是**缺行（名字保留，向后兼容）
NAN_OHLC_ROWS_TREATED_AS_UNTRADABLE: bool = True  # 停牌行（OHLC 全 NaN）⇒ 不可交易


# ---------------------------------------------------------------- 工具函数
def board_of(symbol: str) -> str:
    """按代码判板块：main / chinext / star / bse。"""
    s = str(symbol).upper()
    if s.startswith("BJ"):
        return "bse"
    code = s[2:] if s[:2] in ("SH", "SZ") else s
    if code[:2] in ("43", "83", "87", "88", "92"):
        return "bse"
    if s.startswith(("SH688", "SH689")):
        return "star"
    if s.startswith(("SZ300", "SZ301")):
        return "chinext"
    return "main"


def limit_pct(symbol: str, is_st: bool = False) -> float:
    """该标的的涨跌停幅度；`is_st=True` ⇒ ST / *ST / 退市整理期 5%（`ST_LIMIT_PCT`）。

    🔴 无 ST 状态源时调用方**不会**传 `is_st=True`（`ST_STATUS_AVAILABLE is False`）⇒
    此时 ST 5% **未施加**，必须显式披露；一旦有了状态表，同一条判定链自动按 5% 执行。
    """
    if is_st:
        return ST_LIMIT_PCT
    return LIMIT_PCT[board_of(symbol)]


def buy_cost(amount: float) -> float:
    """买入摩擦（元）＝佣金（最低 5 元）+ 过户费 + 滑点。"""
    commission = max(COMMISSION_MIN, amount * COMMISSION_RATE)
    return commission + amount * (TRANSFER_FEE_RATE + SLIPPAGE_RATE)


def sell_cost(amount: float) -> float:
    """卖出摩擦（元）＝佣金（最低 5 元）+ 印花税 + 过户费 + 滑点。"""
    commission = max(COMMISSION_MIN, amount * COMMISSION_RATE)
    return commission + amount * (STAMP_DUTY_RATE + TRANSFER_FEE_RATE + SLIPPAGE_RATE)


def round_down_lots(shares: float) -> int:
    """买入股数按 100 股向下取整（零头留现金）。"""
    return int(shares // LOT_SIZE) * LOT_SIZE


def is_limit_up(open_price: float, prev_close: float, symbol: str, is_st: bool = False) -> bool:
    """开盘一字涨停判定：open >= prev_close * (1 + limit) - 容差。

    🔴 口径：prev_close 与 open 必须取**同一价格空间**（后复权序列即可，
    后复权的前收天然等于除权参考价）。禁止用 `$change`（未复权涨跌幅）。
    """
    return float(open_price) >= float(prev_close) * (1.0 + limit_pct(symbol, is_st)) - LIMIT_TOLERANCE


def is_limit_down(open_price: float, prev_close: float, symbol: str, is_st: bool = False) -> bool:
    """开盘一字跌停判定：open <= prev_close * (1 - limit) + 容差。"""
    return float(open_price) <= float(prev_close) * (1.0 - limit_pct(symbol, is_st)) + LIMIT_TOLERANCE
