"""account_state.py —— **每日流水线的实盘账户基准**（单一事实源，2026-12-02 用户口径）。

【为什么与 `manu/etf_rotation/account.py` 分开】
`manu/etf_rotation/account.py` 是**研究链**的账户基准（2026-11-04 持仓截图，29,854.67 元），
它的常量被写进了已归档的交付件（`etf_analysis_report.json` 等）与指纹表
⇒ **改它会让研究链的可复现性闸门假性失配**（铁律〇之三：只做用户交代的事，不动无关基准）。

本模块是**每日流水线**注入的实盘基准（**2026-12-02 用户口径**，已换口径）：

| 项 | 值 | 来源 |
|:--|--:|:--|
| 总资产 | **30,310.27 元** | 用户原话（12-02 收盘后平安证券**持仓页**截图，截图时刻 16:59） |
| 可用现金 | **18,144.97 元** | 用户原话（首页「可用」；「可取 0.00」是**可转出**口径，不用于记账） |
| ETF 持仓市值 | **12,165.30 元** | 用户原话（首页「证券市值」＝ 6,953.10 ＋ 5,212.20，可对账） |
| 512800 银行ETF华宝 | **7,700 股**（可用 **5,800**），现价 **0.903**，成本 **0.8239 元/股** | 用户原话（持仓行） |
| 512890 红利低波ETF华泰柏瑞 | **4,200 股**（可用 **0**），现价 **1.241**，成本 **1.2452 元/股** | 用户原话（持仓行） |
| 159929 / 512690 / 513330 / 513770 | **已清仓归零** | 沿用 11-20 口径 |

【🔴 本次口径（2026-12-02）是「双持仓」口径 ⇒ 三项金额可精确对账】
用户 2026-12-02 收盘后给了**一张**平安证券持仓页截图（截图时刻 **16:59**），**两只持仓各有自己的现价**：
- `512800`：7,700 × 0.903 = **6,953.10 元**；`512890`：4,200 × 1.241 = **5,212.20 元**
  ⇒ 合计 **12,165.30 元**（与首页「证券市值」**逐字一致**）；
- 首页「总资产」**30,310.27 元** ＝ 可用现金 **18,144.97 元** ＋ 证券市值 **12,165.30 元**（**精确成立**）；
- 证券仓位实算 **由代码算出**（40.1359%）；券商显示 **40.13%**（截断口径 ⇒ 残差**只记不抹平**）；
- 当日盈亏 **−40.70 元（−0.13%）**、12 月累计 **+30.80 元** 属**券商口径** ⇒ 本模块**不用于记账**，只留档。

【🔴 两只 ETF 的「持仓 / 可用」不一致 —— 已披露，**不建模挂单**】
- `512890` 持仓 4,200、可用 **0** ⇒ **本日新买入**（T+1 未解禁）⇒ **12-03 起才可卖**；
- `512800` 持仓 7,700、可用 **5,800** ⇒ 余 1,900 股不可用；而**成本价 0.8239 与 12-01 口径逐字未变**
  ⇒ **不是今日新买** ⇒ 判为**卖出挂单未成交**被冻结（12-02 收盘 0.903 低于挂单带 0.905~0.907）；
  挂单本身**不在截图里** ⇒ 本模块**记持仓 7,700 股**（冻结不改变持仓数量），只在 `DISCREPANCY_NOTE` 里披露。

【🔴 口径差（如实披露，不抹平）】
- 券商「持仓盈亏」合计 **+591.32 元**（608.92 − 17.60）；本模块按「股数 × 用户原话成本价」推得
  **+591.43 元** ⇒ 差 **0.11 元**；根因：券商真实成本价按**四位小数**显示（≈0.8239195 / ≈1.2451905）
  ⇒ 成本额被舍入 ⇒ **不猜、不抹平**；
- 另：用户截图「资产盈亏（12 月）+30.80 元」本模块**不用于记账**（券商月度口径，含本月已实现盈亏），只留档。

【🔴 历史口径作废】
**2026-11-25 / 11-30 / 12-01 三份「金额／现价」披露随本次换口径整体作废**
（不是被抹平，是被**新的一份自洽快照取代**）；旧口径 30,464.29 / 23,372.59 / 7,091.70、
30,319.55 / 23,374.15 / 6,945.40、30,350.69 / 23,374.49 / 6,976.20 **不再使用**。
🟡 **已清仓名单本身不作废**（沿用 11-20 口径）。

【口径纪律】
- 本模块**只读用户给的数**，不做任何行情推算（现价是用户截图「现价」列的**原话**）；
- 每日行情刷新后，**市值按新收盘价重算**（那是 `agents_rebalance.py` 的活），本模块只管**基准**；
- 四道校验（与研究链 `account.py` 同口径）：① 每行 `market_value == shares * price`；
  ② `Σmarket_value + CASH == TOTAL_ASSETS`；③ `Σmarket_value == MARKET_VALUE`；
  ④ `cost / pnl` 与 `pnl_pct` 反推自洽。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import daily_config as DC  # noqa: E402

#: 对账容差（元）
_TOLERANCE = 0.01
#: cost/pnl 反推自洽容差（元）
_DERIVED_TOLERANCE = 0.02

#: 证券市值（元）—— 用户 12-01 截图「证券市值」（＝ 7,700 股 × 0.906，逐字一致）
SEC_MARKET_VALUE = DC.MARKET_VALUE
#: 总资产（元）—— 用户 12-01 截图「总资产」
SEC_TOTAL_ASSETS = DC.TOTAL_ASSETS
#: 证券仓位实算（**代码算出，不写死**）：证券市值 ÷ 总资产
SEC_WEIGHT = SEC_MARKET_VALUE / SEC_TOTAL_ASSETS
#: 券商首页显示的证券仓位（用户截图原话，**截断口径**）
BROKER_SEC_WEIGHT_PCT = 40.13
#: 实算 − 券商显示（**百分点**；**只记不抹平** ⇒ 不许把残差抹成 0）
SEC_WEIGHT_GAP_PP = SEC_WEIGHT * 100 - BROKER_SEC_WEIGHT_PCT

#: 用户原话与本模块记账口径的差异（**如实披露，不抹平**）
DISCREPANCY_NOTE = (
    "⚠️ 账户口径披露（2026-12-02 收盘后用户平安证券**持仓页**截图，截图时刻 16:59）："
    "**双持仓口径** —— ① `512800` 银行ETF华宝 7,700 股（现价 0.903 ⇒ 市值 6,953.10 元，"
    "券商持仓盈亏 +608.92 元 / +9.60%）；② `512890` 红利低波ETF华泰柏瑞 4,200 股（现价 1.241 ⇒ 市值 5,212.20 元，"
    "券商持仓盈亏 −17.60 元 / −0.34%）。首页「证券市值」**12,165.30 元** ＝ 6,953.10 ＋ 5,212.20（逐字一致）；"
    "首页「总资产」**30,310.27 元** ＝ 可用现金 **18,144.97 元** ＋ 证券市值 **12,165.30 元**（精确成立）；"
    f"证券仓位实算 {SEC_WEIGHT * 100:.4f}%（券商显示 {BROKER_SEC_WEIGHT_PCT:.2f}%，截断口径，差 {SEC_WEIGHT_GAP_PP:.4f}pp）。"
    "本流水线取这套**可精确对账**的口径。"
    "**唯一残差**：券商「持仓盈亏」合计 +591.32 元，本模块按用户原话成本价（0.8239 / 1.2452）推得 "
    "**+591.43 元**（+5.11%），差 **0.11 元** —— 根因是券商真实成本价按四位小数显示（≈0.8239195 / ≈1.2451905），"
    "成本额被舍入。该差额**未做抹平**。"
    "🔴 **持仓/可用不一致（1,900 股）已披露、不建模挂单**：截图 `512800` 持仓 **7,700**、可用 **5,800** ⇒ 余 1,900 股不可用；"
    "而**成本价 0.8239 与 12-01 口径逐字未变** ⇒ **不是今日新买** ⇒ 判为**卖出挂单未成交**被冻结"
    "（12-02 收盘 0.903 低于挂单带 0.905~0.907）⇒ 本模块**记持仓 7,700 股**（冻结不改变持仓数量）。"
    "另：`512890` 可用 **0 股** ⇒ **本日新买入**（T+1 未解禁）⇒ 12-03 起才可卖。"
    "另：用户截图「可取 0.00 元」是**可转出**口径，与「可用」不同 ⇒ 本模块用「可用」记账。"
    "另：当日盈亏 −40.70 元（−0.13%）与 12 月累计 +30.80 元属**券商口径**，本模块**不用于记账**，只留档。"
    "⚠️ **2026-11-25 / 11-30 / 12-01 三份「金额／现价」披露随本次换口径整体作废**"
    "（被本份自洽快照取代，不是被抹平）。"
)

#: 基准持仓（已清仓标的**不列** —— 归零即不存在）
BASE_POSITIONS: tuple[dict, ...] = (
    {
        "code": DC.PRIMARY_HOLDING_CODE,
        "name": DC.PRIMARY_HOLDING_NAME,
        "shares": DC.PRIMARY_HOLDING_SHARES,
        "cost_price": DC.PRIMARY_HOLDING_COST,
        "price": DC.PRIMARY_HOLDING_PRICE,
    },
    {
        "code": DC.SECOND_HOLDING_CODE,
        "name": DC.SECOND_HOLDING_NAME,
        "shares": DC.SECOND_HOLDING_SHARES,
        "cost_price": DC.SECOND_HOLDING_COST,
        "price": DC.SECOND_HOLDING_PRICE,
    },
)

#: 已清仓归零的标的（保留名单 ⇒ 报告里能说清「这几只已经清掉了」）
CLEARED_POSITIONS: tuple[dict, ...] = (
    {"code": "159929", "name": "医药ETF"},
    {"code": "512690", "name": "酒ETF"},
    {"code": "513330", "name": "恒生互联网ETF"},
    {"code": "513770", "name": "港股互联网ETF"},
)


def derive_positions() -> pd.DataFrame:
    """按基准推导持仓表（**不联网、不读行情**）。

    返回列：`code, name, shares, price, market_value, pnl_pct, cost, pnl`。

    - `price` = `MARKET_VALUE / shares`（可对账口径 ⇒ 精确）；
    - `cost` = `shares × cost_price`（成本价是用户原话，不推算）；
    - `pnl` = `market_value − cost`；`pnl_pct` = `pnl / cost`。
    """
    rows: list[dict] = []
    for pos in BASE_POSITIONS:
        shares = float(pos["shares"])
        cost_price = float(pos["cost_price"])
        #: 🔴 2026-12-02（双持仓）：**逐笔现价**（用户截图「现价」列原话）
        #: ⇒ 旧口径「所有持仓共用一个市值 ÷ 股数」的单价格假设**已不成立** ⇒ 不再沿用。
        price = float(pos["price"])
        cost = shares * cost_price
        market_value = shares * price
        pnl = market_value - cost
        rows.append(
            {
                "code": str(pos["code"]),
                "name": str(pos["name"]),
                "shares": int(shares),
                "price": round(price, 6),
                "market_value": round(market_value, 2),
                "pnl_pct": round(pnl / cost, 6) if cost else 0.0,
                "cost": round(cost, 2),
                "pnl": round(pnl, 2),
            }
        )
    return pd.DataFrame(rows)


def validate_snapshot(df: pd.DataFrame) -> None:
    """三道校验（任一不过 ⇒ **抛异常**，不许静默通过）。"""
    if df.empty:
        raise ValueError("账户快照为空 ⇒ 实盘基准不可用，拒绝继续")
    required = ("code", "shares", "price", "market_value", "pnl_pct", "cost", "pnl")
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"账户快照缺少必需列：{missing}")

    mv_diff = (df["market_value"] - df["shares"] * df["price"]).abs()
    bad = df.loc[mv_diff >= _TOLERANCE]
    if not bad.empty:
        detail = ", ".join(
            f"{r['code']}(市值 {r['market_value']:.2f} ≠ 股数×现价 {r['shares'] * r['price']:.2f})"
            for _, r in bad.iterrows()
        )
        raise ValueError(f"账户快照市值与「股数 × 现价」不符（容差 {_TOLERANCE} 元）：{detail}")

    total_mv = float(df["market_value"].sum())
    diff = total_mv + DC.CASH - DC.TOTAL_ASSETS
    if abs(diff) >= _TOLERANCE:
        raise ValueError(
            f"账户对账失败：持仓市值合计 {total_mv:.2f} + 现金 {DC.CASH:.2f} = "
            f"{total_mv + DC.CASH:.2f}，与总资产 {DC.TOTAL_ASSETS:.2f} 偏差 {diff:+.2f} 元"
        )

    #: 🔴 2026-12-02（双持仓）：逐笔现价口径 ⇒ **各行市值之和必须等于账户基准的证券市值**
    #: （否则「逐笔现价」与「账户基准」分叉 ⇒ 卡片金额会自相矛盾）。
    mv_total = float(df["market_value"].sum())
    if abs(mv_total - DC.MARKET_VALUE) >= _TOLERANCE:
        raise ValueError(
            f"持仓市值合计 {mv_total:.2f} ≠ 账户基准证券市值 {DC.MARKET_VALUE:.2f}"
            f"（差 {mv_total - DC.MARKET_VALUE:+.2f} 元）⇒ 逐笔现价口径与账户基准不自洽"
        )

    if bool((df["pnl_pct"] <= -1.0).any()):
        raise ValueError("账户快照存在盈亏率 ≤ -100% 的行（成本为负，无意义）")
    derived_cost = df["market_value"] / (1.0 + df["pnl_pct"])
    derived_pnl = df["market_value"] - derived_cost
    bad_cost = df.loc[(df["cost"] - derived_cost).abs() >= _DERIVED_TOLERANCE]
    if not bad_cost.empty:
        detail = ", ".join(
            f"{r['code']}(CSV cost {r['cost']:.2f} ≠ 反推 {derived_cost.loc[i]:.2f})"
            for i, (_, r) in enumerate(bad_cost.iterrows())
        )
        raise ValueError(f"账户快照 cost 与「市值 / 盈亏率」不自洽：{detail}")
    bad_pnl = df.loc[(df["pnl"] - derived_pnl).abs() >= _DERIVED_TOLERANCE]
    if not bad_pnl.empty:
        detail = ", ".join(
            f"{r['code']}(CSV pnl {r['pnl']:.2f} ≠ 反推 {derived_pnl.loc[i]:.2f})"
            for i, (_, r) in enumerate(bad_pnl.iterrows())
        )
        raise ValueError(f"账户快照 pnl 与「市值 / 盈亏率」不自洽：{detail}")


def load_snapshot() -> pd.DataFrame:
    """返回已校验的实盘持仓表。"""
    df = derive_positions()
    validate_snapshot(df)
    return df


def write_snapshot_csv(path: str | Path) -> Path:
    """把实盘基准写成账户快照 CSV（供 `analyze.py --account-snapshot` /
    `final_rebalance_plan.py --account` 消费）。

    🔴 **每次运行都重新生成** ⇒ 基准只有一个真值（本模块），不会与仓库里的 CSV 分叉。
    """
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    df = load_snapshot()
    df.to_csv(out, index=False, encoding="utf-8-sig", lineterminator="\r\n")
    return out


def account_summary() -> dict:
    """实盘账户总览（数字全部来自本模块的基准 + 已校验的持仓表）。"""
    df = load_snapshot()
    market_value = float(df["market_value"].sum())
    total_cost = float(df["cost"].sum())
    total_pnl = float(df["pnl"].sum())
    return {
        "snapshot_date": DC.ACCOUNT_SNAPSHOT_DATE,
        "total_assets": DC.TOTAL_ASSETS,
        "cash": DC.CASH,
        "market_value": market_value,
        "cash_weight": DC.CASH / DC.TOTAL_ASSETS,
        "market_value_weight": market_value / DC.TOTAL_ASSETS,
        "n_positions": int(len(df)),
        "total_cost": total_cost,
        "total_pnl": total_pnl,
        "total_pnl_pct": total_pnl / total_cost if total_cost else float("nan"),
        "positions": df.to_dict(orient="records"),
        "cleared_positions": [dict(p) for p in CLEARED_POSITIONS],
        "discrepancy_note": DISCREPANCY_NOTE,
    }


def write_account_json(path: str | Path) -> Path:
    """把**实盘账户口径**导出成 JSON（阶段 4 喂给 TradingAgents 的 Portfolio Manager）。

    🔴 为什么必须有这个件（2026-11-05 正确性 bug）：
    `run_tradingagents.py` 默认读**研究链**的 `manu/etf_rotation/account.py`
    （2026-11-04 快照：现金 15,518.87 元 / 5 只持仓）
    ⇒ Portfolio Manager 拿的是**用户根本没持有的组合** ⇒ 交付件混入无源结论
    （历史实测编出过「目标 15%」「止损 0.804」这类假论据）。
    ⇒ 每日流水线在阶段 4 之前把**实盘口径**（本模块）导出成 JSON，
    再用 `--account-json` 传给 TA ⇒ TA 拿到的与巡检报告里的账户卡片**完全一致**。

    JSON 字段（**必含** 现金 / 总资产 / 持仓（代码 · 股数 · 成本））：
        `cash` / `total_assets` / `positions[{code, name, shares, cost, ...}]`
        / `cleared_positions`（已清仓名单）/ `snapshot_date` / `source`。
    """
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    summary = account_summary()
    payload = {
        "source": "manu/etf_rotation/daily/account_state.py",
        "snapshot_date": summary["snapshot_date"],
        "currency": "CNY",
        "total_assets": summary["total_assets"],
        "cash": summary["cash"],
        "market_value": summary["market_value"],
        "positions": summary["positions"],
        "cleared_positions": summary["cleared_positions"],
        "discrepancy_note": summary["discrepancy_note"],
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


if __name__ == "__main__":  # pragma: no cover - 手工自检
    print(json.dumps(account_summary(), ensure_ascii=False, indent=2))
