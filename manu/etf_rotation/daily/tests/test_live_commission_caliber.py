"""🔴 2026-12-01：实盘真实费率（**万 2.32 · 未免五**）固化进**每日链执行层** ＋
「**碎单微调保护**」在每日链**真生效**的回归钉死。

【背景 · 用户 2026-11-30 亲定（已实测券商费率）】
用户查了自己账户的**实际手续费**：**万 2.32**，且**未免五**（单笔最低 5 元）
⇒ 这笔 3 万元账户上，**每一笔**买卖都按 **5.00 元**计收
（单笔成交额 4,500~5,000 元 ≪ 起征线 5 ÷ 0.000232 ≈ **21,552 元**）。

【口径分层（不许混用）】
| 层 | 文件 | 费率 | 最低佣金 | 性质 |
| --- | --- | --- | --- | --- |
| **每日链执行层** | `daily/daily_config.py` | **0.000232（万 2.32）** | **5.0（未免五）** | **实盘真实费率**（本文件钉死） |
| 研究链现金流 | `etf_rotation/config.py` | 0.00015 | 0.0（免 5 元） | **回测/研究链冻结口径**（**不许**动） |

🔴 **本文件只钉每日链执行层**；研究链那套「免 5 元」现金流模型**不在本任务范围**
⇒ 两者**并行存在**、**不许**互相改写。

【本文件钉死的三件事】
1. **实盘真实费率**：`COMMISSION_RATE=0.000232` / `MIN_COMMISSION=5.0` /
   `STAMP_DUTY_RATE=0.0` / `TRANSFER_FEE_RATE=0.0` / `SLIPPAGE_RATE=0.0001`
   ⇒ 计算口径（`_est_fee`）与披露口径（执行卡 `constraints`）**同一口径**；
2. **碎单微调保护**（「存量微调」**2,800 元**门槛）在**每日链执行卡**上**真生效**：
   已有持仓的建议微调金额 < 门槛 ⇒ **执行卡保持原股数不变**（**不产生该笔订单**）；
   ≥ 门槛 ⇒ **允许调仓**。
3. **实测费率档案**（`daily_config.BROKER_FEE_PROFILE`，2026-12-01 新增）：
   **机器可读的单一口径**（券商＝平安证券，来源＝用户 **2026-11-30 交割单实测**）⇒
   费率 / 最低佣金 / **5 元下限统治区间阈值**全部**由常量算出**（不许写死）
   ⇒ 且已接进评估包 `eval_pack.build_cost_assumption` 的**第五层 `broker_measured`**
   （复盘 / 模型评估可直接引用）。

【「碎单微调保护」在每日链的**实际生效链路**（实测，非推测）】
`manu/etf_rotation/min_trade_gate.py:237 block_row`（研究链门槛 · 单一事实源）
  └─ 把该行**就地作废**：`target_shares` 回退到 `current_shares`、`delta_shares` 归零、
     `action` 改「持有」、并留下 `min_amount_skipped=True` / `min_amount_kind="存量微调"` 披露
  └─ `manu/etf_rotation/final_rebalance_plan.py:3922`（阶段 5 · 信号日价）
     / `manu/etf_rotation/reprice_node_day.py:525`（阶段 6 · 节点日价）**共用**该模块
  └─ `manu/etf_rotation/daily/agents_rebalance.py:2200`
     （`explicit_target = _i(act.get("target_shares"))` ⇒ 执行层**以研究链股数为准**、不改写）
  └─ ⇒ `delta_shares = 0` ⇒ **不产生该笔订单** ⇒ 卖出侧现金流为空。

🔴 用户要求的「500 元」口径**已被 2,800 元覆盖**（更严）⇒ 本文件**钉死 2,800**，
   **不许**把门槛调低到 500（那会**放宽**风控）。
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import json
import sys
import textwrap
from pathlib import Path

import pytest

#: `daily/` 包目录（与 `daily/tests/conftest.py` 同一规矩：把 `daily/` 挂进 `sys.path`）
DAILY_DIR = Path(__file__).resolve().parents[1]
if str(DAILY_DIR) not in sys.path:
    sys.path.insert(0, str(DAILY_DIR))

#: 研究链根（`manu/etf_rotation/`）—— 「最小调仓门槛」的**单一事实源**住在里面
_RESEARCH_ROOT = DAILY_DIR.parent

import agents_rebalance as AR  # noqa: E402
import daily_config as DC  # noqa: E402
import eval_pack as EP  # noqa: E402


def _load_by_path(name: str, path: Path):
    """按**绝对路径**加载模块（与 `daily/agents_rebalance.py:_load_by_path` 同一规矩）。"""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"模块加载失败：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(name, None)
        raise
    return module


def _load_research_gate():
    """加载研究链 `config.py` ＋ `min_trade_gate.py`（门槛的**单一事实源**）。

    🔴 为什么不裸 `import config` / `import min_trade_gate`：
       `daily/` 在 `sys.path` 上、`manu/etf_rotation/` **不在** ⇒ 裸 import 会 ImportError；
       且 `manu/etf_rotation/config.py` 与 `manu/experiments/.../config.py` **同名**
       ⇒ 一律走 importlib **按路径**加载 ⇒ 不依赖 `sys.path` 命中顺序。
    🔴 `min_trade_gate` 内部是 `import config as C` ⇒ 必须在它 exec **之前**
       把**真**研究链 config 登记进 `sys.modules["config"]`；加载完**立刻还原**
       ⇒ 免得污染同一 pytest 会话里的别的模块（每日链刻意不用 `config` 这个名字）。
    """
    prev = sys.modules.get("config")
    cfg = _load_by_path("manu_etf_rotation_config", _RESEARCH_ROOT / "config.py")
    sys.modules["config"] = cfg
    try:
        gate = _load_by_path(
            "manu_etf_rotation_min_trade_gate", _RESEARCH_ROOT / "min_trade_gate.py")
    finally:
        if prev is None:
            sys.modules.pop("config", None)
        else:
            sys.modules["config"] = prev
    return cfg, gate


GATE_C, GATE = _load_research_gate()

# =============================================================================
# 夹具（数字取自 **2026-11-30 真机交付件**；夹具**自造**，不读服务器产物）
# =============================================================================
PRICE = 0.917               # 512800 节点日收盘价
CURRENT_SHARES = 7700       # 期初实际持仓
TOTAL_ASSETS = 30035.57
CASH = 22974.67             # = TOTAL_ASSETS − 7,700 × 0.917（**自洽**，不编数字）
MAX_AMOUNT = 6007.11        # 单只金额上限（总资产 × 20%）
LOT = 100

#: 案例 A（**被门槛拦下**）：减仓 2,500 股 ⇒ 2,292.50 元 < 2,800 元「存量微调」门槛
#:    ⇒ 数字取自 **2026-11-30 真机**（512800 的 2,292.5 元微调被拦 ⇒ 维持 7,700 股）
BLOCKED_DELTA = -2500
BLOCKED_AMOUNT = 2292.50

#: 案例 B（**放行**）：减仓 3,100 股 ⇒ 2,842.70 元 ≥ 2,800 元门槛 ⇒ 本轮照常调仓
ALLOWED_DELTA = -3100
ALLOWED_AMOUNT = 2842.70

ACCOUNT = {
    "total_assets": TOTAL_ASSETS,
    "cash": CASH,
    "positions": [
        {"code": "512800", "name": "银行ETF华宝", "shares": CURRENT_SHARES,
         "market_value": round(CURRENT_SHARES * PRICE, 2)},
    ],
}


def _row(delta: int) -> dict:
    """研究链**门槛判定前**的动作行（= `final_rebalance_plan` / `reprice_node_day` 的输入）。"""
    return {
        "code": "512800", "name": "银行ETF华宝",
        "current_shares": CURRENT_SHARES,
        "price": PRICE, "price_date": "2026-11-30",
        "target_shares": CURRENT_SHARES + delta,
        "delta_shares": delta,
        "target_weight": 0.16,
        #: 🔴 真实计划件的行形状：**目标金额 = 目标股数 × 价格**（门槛作废时由
        #:    `min_trade_gate.block_row` 改写成「当前股数 × 价格」）
        "target_amount": round((CURRENT_SHARES + delta) * PRICE, 2),
        #: 门槛判定用的**调仓金额**（= |股数差| × 价格）
        "est_amount": round(abs(delta) * PRICE, 2),
        "action": "卖出",
        "reason": "TA 超配 ⇒ 建议减仓",
    }


def _gated_row(delta: int, *, thresholds: dict | None = None, enabled: bool = True):
    """跑**研究链门槛**（单一事实源 `min_trade_gate`）⇒ 返回 (作废后的动作行, 门槛披露)。"""
    row = _row(delta)
    disp = GATE.apply_min_trade_threshold(
        [row],
        total_assets=TOTAL_ASSETS,
        commission_rate=DC.COMMISSION_RATE,
        thresholds=thresholds,
        enabled=enabled,
        price_basis="2026-11-30 收盘价（节点日价）",
    )
    return row, disp


def _card(actions: list[dict]) -> dict:
    return AR.build_execution_card(
        actions=actions,
        account=ACCOUNT,
        asof="2026-11-30",
        execution_date="2026-12-01",
        max_amount=MAX_AMOUNT,
        lot_size=LOT,
        cash_buffer_min=400.0,
        cash_buffer_max=400.0,
        live_trade=False,
        node_reprice_ok=True,
        node_reprice_error="",
    )


def _order(card: dict, code: str) -> dict:
    for item in card.get("orders") or []:
        if str(item.get("code")) == code:
            return item
    raise AssertionError(f"卡上没有 {code} 的订单行")


def _fee_source_attrs() -> set[str]:
    """抽出 `_est_fee` **源码里真正读到的配置属性名**（**只认代码，不认 docstring**）。

    为什么要走 AST 而不是 `assert "DC.X" in inspect.getsource(...)`：
    后者会被 **docstring / 注释**里的同名文字**蒙混过关**
    （⇒ 有人把 `fee += amt * DC.TRANSFER_FEE_RATE` 删了，源码里仍留着
      「过户费（`DC.TRANSFER_FEE_RATE`）并入……」这句说明 ⇒ 断言照样绿）
    ⇒ 只看 **AST 里的属性访问** ⇒ 删了代码就是红。
    """
    tree = ast.parse(textwrap.dedent(inspect.getsource(AR._est_fee)))
    return {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}


# =============================================================================
# 一、实盘真实费率（万 2.32 · 未免五）
# =============================================================================
def test_daily_config_holds_the_live_broker_rate():
    """🔴 每日链执行层的费率必须是**用户 2026-11-30 实测**的那一套。

    期望值写成**字面量**（不取被检对象自述、也不从研究链常量反推）：
      * 佣金 = **万 2.32**（`0.000232`）—— 用户实测券商费率；
      * 最低佣金 = **5.00 元**（**未免五**）—— 用户同日亲口确认；
      * 印花税 = **0.0**（场内 ETF 买卖双向免征）；
      * 过户费 = **0.0**（场内 ETF 口径：名义 0.001% 在「未免五」口径下
        ≲ 0.2 元/笔 ⇒ 已被 5 元最低佣金覆盖 ⇒ 不产生实质偏差）；
      * 滑点 = **0.0001**（估算用，本轮**不许**改）。
    """
    assert DC.COMMISSION_RATE == 0.000232
    assert DC.MIN_COMMISSION == 5.0
    assert DC.STAMP_DUTY_RATE == 0.0
    assert DC.TRANSFER_FEE_RATE == 0.0
    assert DC.SLIPPAGE_RATE == 0.0001


def test_old_commission_rates_are_not_revived():
    """🔴 **旧口径不许复活**：万 3（`0.0003`）、万 2.35（`0.000235`）、
    研究链的万 1.5（`0.00015`）**都不是**用户实盘费率。

    🔴 `0.000235` 是历史记录里出现过的「用户实盘口径」旧值 ⇒ 同样必须被替换掉。
    """
    assert DC.COMMISSION_RATE not in (0.0003, 0.000235, 0.00015)


def test_min_commission_floor_dominates_below_break_even():
    """🔴 **未免五** ⇒ **5 元下限优先**：本账户单笔成交额 ≲ 5,000 元 ⇒ 全额 5.00 元。

    起征线 = 5.00 ÷ 0.000232 ≈ **21,552 元** ⇒ 21,551 元仍走下限档、
    21,552 元开始按比例（费 = 21,552 × 0.000232 = 5.000064 元）。
    """
    assert AR._est_fee(1000.0, "buy") == pytest.approx(5.0)
    assert AR._est_fee(4500.0, "buy") == pytest.approx(5.0)
    assert AR._est_fee(5000.0, "buy") == pytest.approx(5.0)
    assert AR._est_fee(21551.0, "buy") == pytest.approx(5.0)
    assert AR._est_fee(21552.0, "buy") == pytest.approx(5.000064, abs=1e-6)
    assert AR._est_fee(100000.0, "buy") == pytest.approx(23.2)   # 100,000 × 0.000232


def test_sell_fee_equals_buy_fee_on_etf():
    """🔴 场内 ETF **买卖双向免印花税** ⇒ 同金额卖出费 == 买入费（**不许**卖出侧多收）。"""
    for amount in (1000.0, 4500.0, 100000.0):
        assert AR._est_fee(amount, "sell") == pytest.approx(AR._est_fee(amount, "buy"))
        assert AR._est_fee(amount, "sell") == pytest.approx(max(amount * 0.000232, 5.0))


def test_est_fee_reads_the_config_caliber_not_hardcoded_numbers():
    """🔴 变异反证（**源码级**）：`_est_fee` 必须**读配置**（佣金率 / 最低佣金 / 过户费）
    ⇒ 不许写死数值，否则「改了配置、行为没变」的口径分叉会复发。"""
    attrs = _fee_source_attrs()
    assert "COMMISSION_RATE" in attrs
    assert "MIN_COMMISSION" in attrs
    assert "TRANSFER_FEE_RATE" in attrs
    #: 场内 ETF 免印花税 ⇒ 卖出侧**不许**再出现印花税分支
    assert "STAMP_DUTY_RATE" not in attrs


def test_mutating_the_rate_changes_the_fee(monkeypatch):
    """🔴 变异反证（**行为级**）：把 `DC.COMMISSION_RATE` 改回万 3 ⇒ 费率档费用必须变
    ⇒ 证明上面那些断言**咬在活链行为上**，不是对手写数字的空转。"""
    monkeypatch.setattr(DC, "COMMISSION_RATE", 0.0003)
    assert AR._est_fee(100000.0, "buy") == pytest.approx(30.0)
    assert AR._est_fee(100000.0, "buy") != pytest.approx(23.2)


def test_card_constraints_disclose_the_live_caliber():
    """🔴 执行卡 `constraints` 必须披露**实盘真实费率**，且**含 `transfer_fee_rate`**。

    🔴 披露与计算必须**同一口径** ⇒ 卡上出现的每个费率都必须是 `_est_fee` 真在用的那个
    （否则就是「披露一个数、算另一个数」的口径说谎）。
    """
    row, _disp = _gated_row(BLOCKED_DELTA)
    cons = _card([row])["constraints"]
    assert cons["commission_rate"] == 0.000232
    assert cons["min_commission"] == 5.0
    assert cons["stamp_duty_rate"] == 0.0
    assert cons["transfer_fee_rate"] == 0.0
    assert cons["slippage_rate"] == 0.0001


# =============================================================================
# 二、碎单微调保护（「存量微调」2,800 元门槛）在每日链**真生效**
# =============================================================================
def test_adjust_threshold_is_the_single_source_2800():
    """🔴 「存量微调」门槛 = **2,800 元**（研究链 `config.MIN_TRADE_AMOUNT_ADJUST`）。

    🔴 用户 2026-11-30 要求的「500 元」口径**已被 2,800 元覆盖**（更严）
    ⇒ **不许**把门槛调低到 500（那会**放宽**风控）⇒ 本条钉死当前档位 ＋ 用户底线。
    """
    thresholds = GATE.resolve_thresholds()
    assert thresholds["存量微调"] == 2800.0
    assert thresholds["存量微调"] >= 500.0        # 不许低于用户口径底线
    assert GATE_C.MIN_TRADE_AMOUNT_ADJUST == 2800.0


def test_small_adjust_is_blocked_and_card_keeps_original_shares():
    """🔴 **已有持仓**的微调 2,292.50 元 < 2,800 元「存量微调」门槛
    ⇒ 执行卡**保持原股数 7,700 不变**、**不产生该笔卖单**。

    【实测生效链路】研究链门槛（`min_trade_gate.block_row`）作废该行
    ⇒ 每日链 `build_execution_card` 以动作行的 `target_shares` 为准
    ⇒ `delta_shares = 0` ⇒ 无卖单、无卖出现金流、披露原样带到卡上。
    """
    row, gate_disp = _gated_row(BLOCKED_DELTA)

    #: 前提：门槛**确实**把它拦下了（读的是门槛模块的产出，不是被检对象的自述）
    assert row["min_amount_skipped"] is True
    assert row["min_amount_kind"] == "存量微调"
    assert row["min_amount_threshold"] == 2800.0
    assert row["min_amount_skipped_amount"] == pytest.approx(BLOCKED_AMOUNT, abs=0.01)
    assert gate_disp["skipped_count"] == 1

    card = _card([row])
    order = _order(card, "512800")
    assert order["target_shares"] == CURRENT_SHARES        # 保持 7,700 股
    assert order["delta_shares"] == 0                      # **不产生该笔订单**
    assert order["action"] == "持有"
    assert order["est_amount"] == 0.0
    assert order["est_fee"] == 0.0
    assert order["capped"] is False                        # 执行层**没有**改写研究链股数
    #: 卖出侧必须**完全为空** ⇒ 这笔调仓根本没发生
    assert card["cash_flow"]["sell_proceeds"] == 0.0
    assert card["cash_flow"]["sell_fees"] == 0.0
    #: 披露不许丢：门槛作废的理由要**带到执行卡上**
    assert "存量微调门槛" in order["reason"]
    assert "本轮不调仓" in order["reason"]


def test_adjust_at_or_above_threshold_is_allowed():
    """🔴 微调 2,842.70 元 ≥ 2,800 元门槛 ⇒ **放行** ⇒ 执行卡照常调仓（卖 3,100 股）。"""
    row, gate_disp = _gated_row(ALLOWED_DELTA)
    assert row.get("min_amount_skipped") is not True
    assert gate_disp["skipped_count"] == 0

    card = _card([row])
    order = _order(card, "512800")
    assert order["delta_shares"] == ALLOWED_DELTA                       # −3,100
    assert order["target_shares"] == CURRENT_SHARES + ALLOWED_DELTA    # 4,600
    assert order["action"] == "卖出"
    assert order["est_amount"] == pytest.approx(-ALLOWED_AMOUNT, abs=0.01)
    #: 2,842.70 × 0.000232 = 0.66 元 < 5 元下限 ⇒ 费 = **5.00 元**（未免五）
    assert order["est_fee"] == pytest.approx(5.0)
    assert card["cash_flow"]["sell_proceeds"] == pytest.approx(ALLOWED_AMOUNT, abs=0.01)
    assert card["cash_flow"]["sell_fees"] == pytest.approx(5.0)


def test_without_the_gate_the_card_would_have_sold():
    """🔴 **对照组（证明门槛有牙）**：**绕过**门槛（门槛前那一行直接进执行卡）
    ⇒ 执行卡**会**卖出 2,500 股 ⇒ 反证上面「保持 7,700 股」**确实是门槛拦下的**，
    不是执行卡碰巧算成 0。"""
    card = _card([_row(BLOCKED_DELTA)])
    order = _order(card, "512800")
    assert order["delta_shares"] == BLOCKED_DELTA            # −2,500
    assert order["action"] == "卖出"
    assert card["cash_flow"]["sell_proceeds"] == pytest.approx(BLOCKED_AMOUNT, abs=0.01)


def test_relaxing_the_threshold_reopens_the_blocked_adjust(monkeypatch):
    """🔴 变异反证（**行为级**）：把「存量微调」门槛**放宽**到 1,000 元
    ⇒ 2,292.50 元的那笔微调**不再被拦** ⇒ 执行卡会卖出 2,500 股。

    ⇒ 证明「保持 7,700 股」这条断言**真的咬在门槛判定上**（不是空转）。
    """
    relaxed = GATE.resolve_thresholds({"存量微调": 1000.0})
    row, gate_disp = _gated_row(BLOCKED_DELTA, thresholds=relaxed)
    assert row.get("min_amount_skipped") is not True
    assert gate_disp["skipped_count"] == 0
    card = _card([row])
    order = _order(card, "512800")
    assert order["delta_shares"] == BLOCKED_DELTA
    assert order["action"] == "卖出"


def test_disabling_the_gate_reopens_the_blocked_adjust():
    """🔴 变异反证（**行为级 · 总开关**）：把门槛**整个关掉**
    ⇒ 2,292.50 元的那笔微调**不再被拦** ⇒ 执行卡会卖出 2,500 股。"""
    row, gate_disp = _gated_row(BLOCKED_DELTA, enabled=False)
    assert row.get("min_amount_skipped") is not True
    assert gate_disp["skipped_count"] == 0
    card = _card([row])
    order = _order(card, "512800")
    assert order["delta_shares"] == BLOCKED_DELTA
    assert order["action"] == "卖出"


# =============================================================================
# 二、🔴 2026-12-01：**实测券商费率档案**（`BROKER_FEE_PROFILE`）＝ 机器可读单一口径
# =============================================================================
#: 档案里**必须与每日链常量同源**的字段（改常量 ⇒ 档案必须跟着变）
_PROFILE_SAME_SOURCE_FIELDS: dict[str, str] = {
    "commission_rate": "COMMISSION_RATE",
    "min_commission": "MIN_COMMISSION",
    "stamp_duty_rate": "STAMP_DUTY_RATE",
    "transfer_fee_rate": "TRANSFER_FEE_RATE",
    "slippage_rate": "SLIPPAGE_RATE",
}


def _daily_config_source() -> str:
    """读 `daily_config.py` 源码（**只认代码，不认 docstring**）。"""
    return Path(DC.__file__).read_text(encoding="utf-8")


def _profile_dict_node(src: str) -> ast.Dict:
    """抽出 `BROKER_FEE_PROFILE = {...}` 的 **dict 字面量节点**。"""
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if "BROKER_FEE_PROFILE" not in targets:
            continue
        if isinstance(node.value, ast.Dict):
            return node.value
        raise AssertionError(f"BROKER_FEE_PROFILE 不是字面量 dict：{ast.dump(node.value)}")
    raise AssertionError("源码里找不到 BROKER_FEE_PROFILE 的赋值")


def _profile_hardcoded_numbers(dict_node: ast.Dict) -> list[str]:
    """列出档案里**写死的数值字面量**（AST 级 ⇒ 注释 / docstring 里的同名字样不算）。

    🔴 为什么走 AST 而不是 `assert "0.000232" not in inspect.getsource(...)`：
       后者会被**注释里的数字**蒙混过关 ⇒ 只看 **AST 的常量节点** ⇒ 删改即报红。
    """
    bad: list[str] = []
    for key, value in zip(dict_node.keys, dict_node.values):
        name = getattr(key, "value", None)
        for node in ast.walk(value):
            if (isinstance(node, ast.Constant)
                    and isinstance(node.value, (int, float))
                    and not isinstance(node.value, bool)):
                bad.append(f"{name}={node.value!r}")
    return bad


def _cost_card() -> dict:
    """一份**最小**执行卡（费用口径齐全 ⇒ 评估包算得出逐单费用）。"""
    return {
        "asof": "2026-11-30",
        "execution_date": "2026-12-01",
        "orders": [
            {"code": "512800", "name": "银行ETF华宝", "action": "卖出", "delta_shares": -3100,
             "price": PRICE, "est_amount": ALLOWED_AMOUNT, "est_fee": 5.0,
             "est_slippage": 2.8427, "reason": "TA 超配 ⇒ 建议减仓"},
        ],
        "cash_flow": {"buy_fees": 5.0, "sell_fees": 5.0, "cash_end": 22974.67},
        "constraints": {
            "commission_rate": DC.COMMISSION_RATE,
            "min_commission": DC.MIN_COMMISSION,
            "slippage_rate": DC.SLIPPAGE_RATE,
            "stamp_duty_rate": DC.STAMP_DUTY_RATE,
            "transfer_fee_rate": DC.TRANSFER_FEE_RATE,
        },
        "post_trade": {"positions": [{"code": "512800", "shares": 4600}]},
    }


def _cost_node() -> dict:
    """节点重算件（**直算口径**：无 5 元下限 ⇒ 与执行卡不一致 ⇒ 缺口必须被披露）。"""
    return {"cash_flow": {"buy_fees": 0.8847, "sell_fees": 0.6595, "cash_end": 22979.87}}


def _cost_payload(**kwargs) -> dict:
    """跑一次 `build_cost_assumption`（默认 asof=2026-11-30）。"""
    return EP.build_cost_assumption(
        _cost_card(), _cost_node(), asof="2026-11-30", plan={"actions": []}, **kwargs
    )


# --------------------------------------------------------------- 档案本体
def test_broker_fee_profile_is_the_measured_single_caliber():
    """🔴 档案必须是**用户 2026-11-30 交割单实测**的那一套（不是估计、不是抄研究链）。"""
    profile = DC.BROKER_FEE_PROFILE
    assert profile["broker"] == "平安证券"
    assert profile["measured_on"] == "2026-11-30"
    assert profile["measured_by"] == "用户交割单实测"
    assert profile["min_commission_applies"] is True
    #: 🔴 **同源**：每个费率字段都必须等于每日链执行层的常量
    for field, const in _PROFILE_SAME_SOURCE_FIELDS.items():
        assert profile[field] == getattr(DC, const), f"{field} 与 {const} 不同源"
    #: 🔴 **5 元下限统治区间阈值** = 最低佣金 ÷ 佣金率 ≈ 21,551.72 元
    assert profile["break_even_amount"] == pytest.approx(21551.72, abs=0.01)
    assert profile["break_even_amount"] == pytest.approx(
        DC.MIN_COMMISSION / DC.COMMISSION_RATE, rel=1e-12
    )
    #: note 必须写清「未免五」＋「本账户每笔恒 5.00 元」
    note = str(profile["note"])
    assert "未免五" in note
    assert "5.00 元" in note


def test_broker_fee_profile_follows_the_constant_when_it_changes(tmp_path: Path):
    """🔴 **同源反证（行为级）**：把 `COMMISSION_RATE` / `MIN_COMMISSION` 改成别的值
    ⇒ 档案的费率、最低佣金、起征线**必须全部跟着变**（不许档案里写死一份）。

    🔴 只改**临时目录里的副本** ⇒ **绝不碰**真源码（`daily_config.py` 导入无副作用）。
    """
    src = _daily_config_source()
    mutated = src.replace("COMMISSION_RATE = 0.000232", "COMMISSION_RATE = 0.0003")
    mutated = mutated.replace("MIN_COMMISSION = 5.0", "MIN_COMMISSION = 3.0")
    assert mutated != src, "变异未生效（源码结构变了？）"
    tmp_src = tmp_path / "daily_config_mutated.py"
    tmp_src.write_text(mutated, encoding="utf-8")
    mod = _load_by_path("manu_daily_config_mutated", tmp_src)
    try:
        profile = mod.BROKER_FEE_PROFILE
        assert profile["commission_rate"] == 0.0003
        assert profile["min_commission"] == 3.0
        assert profile["break_even_amount"] == pytest.approx(3.0 / 0.0003)
    finally:
        sys.modules.pop("manu_daily_config_mutated", None)


def test_broker_fee_profile_has_no_hardcoded_numbers():
    """🔴 **AST 守卫**：档案里**不许出现任何数值字面量** ⇒ 费率只能来自常量。"""
    dict_node = _profile_dict_node(_daily_config_source())
    bad = _profile_hardcoded_numbers(dict_node)
    assert not bad, f"档案里写死了数值：{bad}"
    #: 🔴 起征线必须是「最低佣金 ÷ 佣金率」的**表达式**，不是算好的数字
    values = dict(zip([k.value for k in dict_node.keys], dict_node.values))
    expr = values["break_even_amount"]
    assert isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div)
    names = {n.id for n in ast.walk(expr) if isinstance(n, ast.Name)}
    assert names == {"MIN_COMMISSION", "COMMISSION_RATE"}


def test_broker_fee_profile_ast_guard_has_teeth():
    """🔴 **变异反证**：把档案里的费率改成**字面量** ⇒ 上面那条守卫**必须报红**。"""
    src = _daily_config_source()
    mutated = src.replace(
        '"commission_rate": COMMISSION_RATE,', '"commission_rate": 0.000232,'
    )
    assert mutated != src, "变异未生效（源码结构变了？）"
    bad = _profile_hardcoded_numbers(_profile_dict_node(mutated))
    assert bad, "🔴 守卫失效：写死的费率竟然没被抓到"
    assert any("commission_rate" in item for item in bad)


# --------------------------------------------------------------- 评估包接入
def test_cost_assumption_exposes_the_broker_measured_layer():
    """🔴 评估包必须有**第五层** `broker_measured`，且其值 == `BROKER_FEE_PROFILE`。"""
    payload = _cost_payload()
    layers = payload["layers"]
    assert "broker_measured" in layers
    assert layers["broker_measured"] == DC.BROKER_FEE_PROFILE
    #: 🔴 四层旧口径**不许**被改（字段与语义原样保留）
    assert set(layers) == {
        "research_backtest", "execution_card", "node_reprice",
        "final_plan_actions", "broker_measured",
    }
    assert layers["execution_card"]["min_commission"] == 5.0
    assert layers["execution_card"]["commission_rate"] == DC.COMMISSION_RATE


def test_cost_assumption_layer_follows_a_mutated_profile(monkeypatch):
    """🔴 **变异反证（行为级）**：把档案的费率改成别的值 ⇒ 评估包那一层**必须跟着变**
    ⇒ 证明 `eval_pack` 是**读档案**、不是自己又写死一份。"""
    mutated = dict(DC.BROKER_FEE_PROFILE)
    mutated["commission_rate"] = 0.0003
    mutated["break_even_amount"] = DC.MIN_COMMISSION / 0.0003
    monkeypatch.setattr(DC, "BROKER_FEE_PROFILE", mutated)
    payload = _cost_payload()
    assert payload["layers"]["broker_measured"]["commission_rate"] == 0.0003
    #: 缺口量化也必须跟着变（否则披露的是**旧口径的差额**）
    gap = [d for d in payload["disagreements"] if "实测口径 vs 研究链口径" in d]
    assert gap, "缺「实测 vs 研究链」的缺口条目"
    assert "0.0003" in gap[0]


def test_cost_assumption_reports_a_missing_profile_without_inventing(monkeypatch):
    """🔴 档案**读不到** ⇒ 必须如实说读不到（`available=False` ＋ note）：
    **不许编**一个费率出来、**不许**静默少一层。"""
    monkeypatch.delattr(DC, "BROKER_FEE_PROFILE", raising=False)
    payload = _cost_payload()
    layer = payload["layers"]["broker_measured"]
    assert layer["available"] is False
    assert layer["note"]
    assert "commission_rate" not in layer
    assert "0.000232" not in json.dumps(layer, ensure_ascii=False)


def test_cost_assumption_discloses_the_measured_vs_research_gap():
    """🔴 必须**量化**「实测口径 vs 研究链口径」的差额（**只披露**，不改既有件的费用计算）。"""
    payload = _cost_payload()
    gap = [d for d in payload["disagreements"] if "实测口径 vs 研究链口径" in d]
    assert len(gap) == 1, f"缺口条目应恰好 1 条：{gap}"
    text = gap[0]
    research = EP._research_chain_costs()
    assert research["available"], "研究链口径读不到 ⇒ 缺口无法量化（环境问题）"
    assert str(research["commission_one_side"]) in text      # ETF_COMMISSION=0.00015
    assert str(DC.COMMISSION_RATE) in text                    # 实测 0.000232
    assert f"ETF_MIN_COMMISSION={research['min_commission_cashflow']}" in text
    #: 🔴 既有四层的**费用数值**不许被本件改动
    assert payload["layers"]["execution_card"]["min_commission"] == 5.0
    assert payload["per_order"][0]["execution_card_fee"] == 5.0


def test_eval_pack_manifest_lists_the_broker_measured_layer(tmp_path: Path):
    """🔴 manifest 的 `cost_assumption.json` 条目必须列全**五层**（含 `broker_measured`），
    且 `purpose` 文案与实际层数一致（**不许**还写「三档」）。"""
    root = tmp_path / "snap"
    root.mkdir()
    (root / "etf_analysis_report.json").write_text(
        json.dumps({"candidates": []}, ensure_ascii=False), encoding="utf-8")
    EP.write_eval_pack(root, asof="2026-11-30")
    manifest = json.loads((root / "eval_pack_manifest.json").read_text(encoding="utf-8"))
    entry = manifest["files"]["cost_assumption.json"]
    assert "broker_measured" in entry["layers"]
    assert len(entry["layers"]) == 5
    assert "五层" in entry["purpose"]
    assert "三档" not in entry["purpose"]
