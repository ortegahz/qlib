"""🔴 2026-12-01（reviewer IMPORTANT-1）：**观察态卡不许渲染成「挂单清单」**。

【缺陷】
``daily/report.py`` 的两处渲染分支**只看 `live_trade`**、不看卡上的 ``order_enabled``：
* 「本轮状态」行：实盘态一律写「实盘态（可下单 · 可发信）」；
* 执行卡段落：实盘态一律渲染「## 挂单清单（次日开盘人工执行）」＋「按本表在券商 App 手工挂单」。

⇒ **实盘态但日历门禁未放行**（``order_enabled=False`` / 缺键）时，
报告**标题**说「可下单」、**正文**在教人挂单，
而同页「下单权限」行却写着「❌ 不可下单」⇒ **自相矛盾**，
且违反 2026-11-06 事故留下的规则「观察态不许长成挂单清单」。

【本文件钉死】
① 「可下单」＝ **实盘态 且** 卡上 ``order_enabled`` 为真（缺键 ⇒ 不可下单 ⇒ fail-closed）；
② 不可下单 ⇒ 不许出现「挂单清单（次日开盘人工执行）」/「按本表在券商 App 手工挂单」；
③ **「可下单」与「可发信」分离** ⇒ 发信口径**只**由 ``live_trade`` 决定（实盘态 ⇒ 照发信）；
④ 观察态（``live_trade=False``）的渲染**零回归**；
⑤ 任务 B：账户披露里的证券仓位百分比**由代码算出**（不许写死）。

【🔴 变异反证】
本文件末尾的 ``test_变异反证_*``：把渲染判据改回老口径（只看 ``live_trade``）
⇒ 用例 ②③ 必转红 ⇒ 证明这些断言**真的压在判据上**（不是恒真）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

DAILY_DIR = Path(__file__).resolve().parents[1]
if str(DAILY_DIR) not in sys.path:
    sys.path.insert(0, str(DAILY_DIR))

import report  # noqa: E402

#: 挂单清单标题（**只在真能下单时**才允许出现）
ORDER_LIST_HEADER = "## 挂单清单（次日开盘人工执行）"
#: 教人下单的正文（**只在真能下单时**才允许出现）
ORDER_INSTRUCTION = "按本表在券商 App 手工挂单"


# =============================================================================
# 合成数据（自足 ⇒ 不依赖别的测试文件的私有夹具）
# =============================================================================
def _card(**extra: object) -> dict:
    """一张最小可渲染的执行卡（2026-12-01 锁死日历口径）。"""
    card = {
        "asof": "2026-12-01",
        "execution_date": "2026-12-02",
        "execution_basis": "信号日 T 收盘出信号 → 执行日 T+1 开盘执行",
        "price_basis_note": "节点日收盘价 ≠ 执行日成交价",
        "account": {
            "total_assets": 30319.55,
            "cash": 23374.15,
            "market_value": 6945.40,
        },
        "orders": [
            {
                "code": "512800", "name": "银行ETF华宝", "action": "卖出",
                "current_shares": 7700, "price": 0.9020, "price_date": "2026-12-01",
                "target_shares": 6800, "delta_shares": -900, "target_amount": 5943.20,
                "est_amount": -786.60, "est_fee": 5.79, "est_slippage": 0.08,
                "capped": False, "cap_note": "", "reason": "个股穿透景气度转负 ⇒ 减仓",
            },
            {
                "code": "563020", "name": "红利低波ETF", "action": "买入",
                "current_shares": 0, "price": 1.2110, "price_date": "2026-12-01",
                "target_shares": 4900, "delta_shares": 4900, "target_amount": 5933.90,
                "est_amount": 5933.90, "est_fee": 5.00, "est_slippage": 0.59,
                "capped": False, "cap_note": "", "reason": "站上 MA20 且景气度排第一",
            },
        ],
        "post_trade": {"cash": 18215.70},
        "cash_flow": {"feasible": True},
        "warnings": [],
        "disclaimer": "本报告由本地流水线生成，不构成投资建议。",
    }
    card.update(extra)
    return card


def _result(live_trade: bool = True, **card_extra: object) -> dict:
    """流水线结果 dict（``card_extra`` 用来增删卡上字段）。"""
    return {
        "live_trade": live_trade,
        "asof": "2026-12-01",
        "card": _card(**card_extra),
        "snapshot": {"path": "/mnt/data/siping/runs/etf_rotation_results/snapshots/20261201_160000"},
    }


def _title(text: str) -> str:
    """报告 H1 标题行。"""
    for line in text.splitlines():
        if line.startswith("# "):
            return line
    raise AssertionError("报告里没有 H1 标题")


def _state_row(text: str) -> str:
    """「快照与运行口径」表里的「本轮状态」行（运行态口径的唯一披露位）。"""
    for line in text.splitlines():
        if line.startswith("| 本轮状态"):
            return line
    raise AssertionError("报告里没有「本轮状态」行")


def _permission_row(text: str) -> str:
    """「下单权限」披露行（与运行态口径**不许**自相矛盾）。"""
    for line in text.splitlines():
        if line.startswith("| 下单权限"):
            return line
    raise AssertionError("报告里没有「下单权限」行")


# =============================================================================
# ① 实盘态 **且** 门禁放行 ⇒ 照旧渲染挂单清单
# =============================================================================
def test_实盘态且门禁放行_渲染挂单清单() -> None:
    text = report.render_report(_result(True, order_enabled=True), live_trade=True)
    assert ORDER_LIST_HEADER in text
    assert ORDER_INSTRUCTION in text
    assert "观察清单" not in text
    state = _state_row(text)
    assert "可下单" in state
    assert "可发信" in state


# =============================================================================
# ② 实盘态但门禁未放行 ⇒ **不许**长成挂单清单（reviewer IMPORTANT-1）
# =============================================================================
def test_实盘态但门禁未放行_不许渲染成挂单清单() -> None:
    text = report.render_report(_result(True, order_enabled=False), live_trade=True)
    assert ORDER_LIST_HEADER not in text
    assert ORDER_INSTRUCTION not in text
    assert "挂单清单" not in text
    # 标题 / 运行态口径**不许**出现「可下单」字样
    assert "可下单" not in _title(text)
    assert "可下单" not in _state_row(text)
    # 降级成观察清单口径（标题、正文提示、每行状态列三处都写明禁用）
    assert "观察清单" in text
    assert "不可下单" in text
    assert "🔴 禁用" in text
    # 与同页「下单权限」披露**不再自相矛盾**
    assert "不可下单" in _permission_row(text)


# =============================================================================
# ③ 卡上**缺** ``order_enabled`` 键 ⇒ 按不可下单处理（fail-closed）
# =============================================================================
def test_卡上缺order_enabled键_按不可下单处理() -> None:
    text = report.render_report(_result(True), live_trade=True)  # 卡上没有 order_enabled
    assert ORDER_LIST_HEADER not in text
    assert ORDER_INSTRUCTION not in text
    assert "可下单" not in _title(text)
    assert "可下单" not in _state_row(text)
    assert "观察清单" in text


# =============================================================================
# ④ 观察态（``live_trade=False``）⇒ 渲染**零回归**
# =============================================================================
def test_观察态_保持原有观察渲染() -> None:
    text = report.render_report(_result(False, order_enabled=False), live_trade=False)
    assert "观察态" in text
    assert "挂单禁用" in text
    assert "挂单清单" not in text
    assert ORDER_INSTRUCTION not in text
    assert "观察清单" in text
    assert "不可下单" in text
    assert "🔴 禁用" in text
    state = _state_row(text)
    assert "不发信" in state


# =============================================================================
# ⑤ 「可下单」与「可发信」**分离**：发信口径只由 ``live_trade`` 决定
# =============================================================================
def test_发信口径只由live_trade决定_门禁未放行仍标可发信() -> None:
    """🔴 铁律：门禁未放行只降「可下单」，**不许**把「不发信」也写上。"""
    live_text = report.render_report(_result(True, order_enabled=False), live_trade=True)
    state = _state_row(live_text)
    assert "可发信" in state
    assert "不发信" not in state
    assert "未发信" not in state

    obs_text = report.render_report(_result(False, order_enabled=False), live_trade=False)
    obs_state = _state_row(obs_text)
    assert "不发信" in obs_state
    assert "可发信" not in obs_state


# =============================================================================
# ⑥ 🔴 变异反证：把判据改回「只看 ``live_trade``」⇒ 用例 ②③ 必转红
# =============================================================================
def test_变异反证_去掉order_enabled判据_用例2必转红(monkeypatch: pytest.MonkeyPatch) -> None:
    """🔴 变异：``may_order = live_trade``（老口径）⇒ 门禁未放行的卡**又**长成挂单清单。

    ⇒ 用例 ②（``test_实盘态但门禁未放行_不许渲染成挂单清单``）与
    用例 ③（``test_卡上缺order_enabled键_按不可下单处理``）必转红
    ⇒ 证明那两条断言**真的压在判据上**（不是恒真断言）。
    """
    monkeypatch.setattr(
        report, "_may_place_orders", lambda card, live_trade: bool(live_trade)
    )
    text = report.render_report(_result(True, order_enabled=False), live_trade=True)
    assert ORDER_LIST_HEADER in text, "变异没生效 ⇒ 变异反证用例本身失效"
    assert ORDER_INSTRUCTION in text


def test_变异反证_判据恒假_用例1必转红(monkeypatch: pytest.MonkeyPatch) -> None:
    """🔴 变异：判据恒假（卡上 `order_enabled` 一律不算数）⇒ 连放行的实盘卡也不许长挂单清单。

    ⇒ 用例 ①（``test_实盘态且门禁放行_渲染挂单清单``）必转红。
    """
    monkeypatch.setattr(report, "_may_place_orders", lambda card, live_trade: False)
    text = report.render_report(_result(True, order_enabled=True), live_trade=True)
    assert ORDER_LIST_HEADER not in text, "变异没生效 ⇒ 变异反证用例本身失效"
    assert "观察清单" in text


# =============================================================================
# ⑦ 任务 B：账户披露里的证券仓位百分比**由代码算出**（不许写死）
# =============================================================================
def test_账户披露_证券仓位百分比由代码算出_不是写死() -> None:
    """🔴 2026-12-01（reviewer NIT）：6976.20 / 30350.69 ＝ **22.9853%**（差 **0.0053pp**）。

    老口径把 **22.9054% / 0.0054pp** 写死在文档与披露串里 ⇒ 与实算不符。
    ⇒ 现在由代码算出；本条把**算出来的口径**钉死。
    🔴 2026-12-01 收盘换口径（用户 17:03 截图：现价 0.906 / 市值 6,976.20 / 可用 23,374.49 /
    总资产 30,350.69 / 券商仓位 22.98%）⇒ 期望值随**用户新口径**同步换版（不是放宽断言）。
    🔴 **2026-12-02 再次换口径**（用户 16:59 持仓页截图 · **双持仓**）：`512800` 7,700 股 ＋
    `512890` 4,200 股 ⇒ 证券市值 **12,165.30** / 可用现金 **18,144.97** / 总资产 **30,310.27**
    / 券商仓位 **40.13%** ⇒ 实算 **40.1359%**（差 **0.0059pp**）。
    ⇒ 12-01 那份口径（6,976.20 / 30,350.69 / 22.9853%）**整体作废**，不许复活。
    """
    try:
        import pandas  # noqa: F401
    except ImportError:  # pragma: no cover —— 本机缺 pandas ⇒ 跳过（服务器上有）
        pytest.skip("本机缺 pandas ⇒ 跳过 account_state 口径断言")

    import account_state  # noqa: PLC0415 —— 延迟导入（account_state 依赖 pandas）

    # 输入（用户 12-02 收盘持仓页截图原话）不许漂移
    assert account_state.SEC_MARKET_VALUE == 12165.30
    assert account_state.SEC_TOTAL_ASSETS == 30310.27
    # 实算口径：40.1359%；与券商显示 40.13% 的残差：0.0059pp（**只记不抹平**）
    assert f"{account_state.SEC_WEIGHT * 100:.4f}%" == "40.1359%"
    assert f"{account_state.SEC_WEIGHT_GAP_PP:.4f}" == "0.0059"

    note = account_state.DISCREPANCY_NOTE
    assert "40.1359%" in note
    assert "0.0059pp" in note
    assert "40.13%" in note
    assert "截断口径" in note
    # 老口径（写死的错值）不许复活
    assert "22.9054" not in note
    assert "0.0054pp" not in note
    assert "22.9054" not in (account_state.__doc__ or "")
    # 🔴 12-01 那份口径随 12-02 换版整体作废（不是被抹平，是被新的一份自洽快照取代）
    assert "22.9853" not in note
    assert "0.0053pp" not in note
    assert "6976.20" not in note
    assert "30350.69" not in note
