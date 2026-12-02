#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 2026-12-01（用户拍板 §三 · 铁律）：**派生件重生成工具的日历门禁**（fail-closed）。

【背景（真缺陷 · 与 2026-11-30 实盘批次同类）】
``manu/tools/regen_snapshot_derived.py`` 旧口径：

    exec_date = (node.get("meta") or {}).get("execution_date") or card.get("execution_date")

执行日来自**节点日重算产物**（＝ 节点日 + 1 交易日）⇒ 那是**自造**的日期
⇒ 用该工具重生成一个 live 快照时，**非信号日也能产出 ``order_enabled=True`` 的卡**
⇒ 与 2026-11-30「凭空造出一张 12-01 执行卡」**同类事故**。
同时 ``silent_defense`` 没传（默认 False）⇒ 静默防守窗口**完全失效**。

【本文件钉五条】
① **非信号日**（``asof`` 不是锁死日历里的信号日）⇒ 重生成出来的卡
   ``order_enabled`` **必为 False**；
② **节点产物里带 ``meta.execution_date``** ⇒ **不许**被当成执行日；
③ **信号日（2026-12-01）** ⇒ 执行日 = **2026-12-02** 且 ``order_enabled=True``
   （前提 ``live_trade=True`` 且不在静默防守窗口）；
④ **静默防守窗口内** ⇒ ``order_enabled=False``（且**必须**如实标出「静默防守窗口」，
   不许靠「没有执行日」蒙混过关 ⇒ 证明窗口标记**真的透传**了）；
⑤ **变异反证**：把工具改回「执行日取节点产物」⇒ 用例 ②③ **必须转红**。

【口径来源（单一事实源 · 工具只**调用**，不许复制一份实现）】
* 执行日 = ``agents_rebalance._resolve_execution_date(asof)``
  （``DC.NEXT_SIGNAL_DATE`` ⇒ ``DC.NEXT_EXECUTION_DATE``；其余 ``None``）；
* 静默防守 = ``calendar_gate.describe_day(asof)["is_silent_defense"]``
  （与 ``daily/main.py`` 生产链**同源**）；
* ``order_enabled`` 判据 = ``agents_rebalance.build_execution_card``
  （``live_trade AND 有合法执行日 AND 不在静默防守窗口``）。

【镜像纪律】
本文件必须**逐字节**镜像到 ``manu/tests/test_regen_snapshot_derived_gate.py``
⇒ 路径解析用「向上找仓库根」⇒ 两处落点都能跑同一份源码。
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest


def _find_repo_root() -> Path:
    """向上找**仓库根**（含 ``manu/tools/regen_snapshot_derived.py`` 的那一层）。

    🔴 为什么不用 ``parents[n]``：本文件有**两份镜像**
       （``manu/etf_rotation/tests/`` 与 ``manu/tests/``）⇒ 深度差一层
       ⇒ 固定层数会让其中一份直接指错目录。
    """
    for parent in Path(__file__).resolve().parents:
        if (parent / "manu" / "tools" / "regen_snapshot_derived.py").is_file():
            return parent
    raise AssertionError("🔴 找不到仓库根（manu/tools/regen_snapshot_derived.py）")


#: 仓库根
_REPO_ROOT = _find_repo_root()
#: 被守卫的工具（**生产用**那一份；不许另写一份实现）
TOOL = _REPO_ROOT / "manu" / "tools" / "regen_snapshot_derived.py"

#: 🔴 锁死日历（单一事实源 = ``daily/daily_config.py``；这里只作**期望值**用）
_SIGNAL_DATE = "2026-12-01"
_EXECUTION_DATE = "2026-12-02"
#: 静默防守窗口内的一天（``daily_config.SILENT_DEFENSE_START/END`` = 11-06 ~ 11-30）
_SILENT_DAY = "2026-11-20"
#: 非信号日、且**不在**静默防守窗口内的一天
_NON_SIGNAL_DAY = "2026-12-03"

#: 真实账户口径（11-30 实盘快照）：512800 7700 股 + 现金 23,374.15 元
_ACCOUNT = {
    "total_assets": 30319.55,
    "cash": 23374.15,
    "market_value": 6944.63,
    "positions": [{"code": "512800", "name": "银行ETF华宝", "shares": 7700,
                   "price": 0.9019, "market_value": 6944.63}],
}


def _load_tool(src: str) -> types.ModuleType:
    """按**给定源码**加载工具模块（⇒ 变异反证可以喂「改坏的副本」）。

    🔴 ``__file__`` 必须是**真路径**（工具靠它算 ``daily/`` 与研究链根的落点）
       ⇒ 变异副本也留在原地加载，不写到临时目录。
    🔴 加载完**还原** ``sys.path``（工具自己会往里插路径）⇒ 不留副作用。
    """
    name = "regen_snapshot_derived_under_test"
    module = types.ModuleType(name)
    module.__file__ = str(TOOL)
    module.__name__ = name
    _saved_path = list(sys.path)
    try:
        exec(compile(src, str(TOOL), "exec"), module.__dict__)
    finally:
        sys.path[:] = _saved_path
    return module


@pytest.fixture(scope="module")
def tool() -> types.ModuleType:
    """**生产那份**工具模块（按源码加载 ⇒ 测的是真代码）。"""
    assert TOOL.is_file(), f"🔴 被守卫的工具不存在：{TOOL}（守卫失效 ⇒ 必须报红）"
    return _load_tool(TOOL.read_text(encoding="utf-8"))


def _node(execution_date: str | None = None) -> dict:
    """节点日重算产物（``meta.execution_date`` ＝ **自造**的执行日，可选）。"""
    node: dict = {"actions": [], "meta": {}}
    if execution_date is not None:
        node["meta"]["execution_date"] = execution_date
    return node


def _card(tool: types.ModuleType, *, asof: str, node: dict,
          live_trade: bool = True) -> dict:
    """走**工具真代码**（``_build_execution_card``）⇒ 产出执行卡。"""
    card, _note = tool._build_execution_card(
        asof=asof, node=node, plan={}, account=_ACCOUNT, old_card={},
        live_trade=live_trade,
    )
    return card


# ───────────────────────── ① 非信号日 ─────────────────────────
def test_非信号日_重生成出来的卡必须不可下单(tool) -> None:
    """🔴 非信号日 ⇒ **没有**合法执行日 ⇒ 执行卡**不许**可下单。

    🔴 这是 2026-11-30 事故的**同一类**：非信号日凭空造出一张可下单的执行卡。
    """
    card = _card(tool, asof=_NON_SIGNAL_DAY, node=_node())
    assert card.get("order_enabled") is False, card
    assert card.get("execution_date_present") is False, card
    assert card.get("execution_date") is None, card
    assert card.get("calendar_gate", {}).get("reason") == "非锁死信号日 ⇒ 无合法执行日", card


# ───────────────────────── ② 节点产物不许当执行日 ─────────────────────────
def test_节点产物里的执行日不许被当成执行日(tool) -> None:
    """🔴 节点日重算产物**自带**的执行日（节点日 + 1 交易日）**不许**被采信。

    🔴 旧口径 ``node.meta.execution_date or card.execution_date`` ⇒ 自造执行日
       ⇒ 非信号日也能产出 ``order_enabled=True`` 的卡。
    """
    node = _node(execution_date="2026-12-01")
    card = _card(tool, asof=_NON_SIGNAL_DAY, node=node)
    assert card.get("execution_date") is None, card
    assert card.get("order_enabled") is False, card


def test_信号日_节点产物自带别的执行日也不许被采信(tool) -> None:
    """🔴 即使是**信号日**，执行日也**只认锁死日历**（节点产物那个不许覆盖它）。"""
    node = _node(execution_date="2026-12-05")
    card = _card(tool, asof=_SIGNAL_DATE, node=node)
    assert card.get("execution_date") == _EXECUTION_DATE, card


# ───────────────────────── ③ 信号日 ─────────────────────────
def test_信号日_执行日必须是1202且可下单(tool) -> None:
    """🔴 信号日 2026-12-01 ⇒ 执行日 = **2026-12-02** 且 ``order_enabled=True``。"""
    card = _card(tool, asof=_SIGNAL_DATE, node=_node(), live_trade=True)
    assert card.get("execution_date") == _EXECUTION_DATE, card
    assert card.get("execution_date_present") is True, card
    assert card.get("order_enabled") is True, card
    assert card.get("silent_defense") is False, card


def test_信号日但观察态_不许可下单(tool) -> None:
    """🔴 ``live_trade=False``（观察态）⇒ **不可下单**（判据三条件之一不成立）。"""
    card = _card(tool, asof=_SIGNAL_DATE, node=_node(), live_trade=False)
    assert card.get("order_enabled") is False, card


# ───────────────────────── ④ 静默防守窗口 ─────────────────────────
def test_静默防守窗口内_必须不可下单(tool) -> None:
    """🔴 静默防守窗口内 ⇒ **严禁任何买入指令** ⇒ ``order_enabled=False``。

    🔴 还必须**如实标出**是「静默防守窗口」⇒ 不许靠「没有执行日」蒙混过关
       （否则「``silent_defense`` 没传（默认 False）」这个真缺陷就抓不住）。
    """
    card = _card(tool, asof=_SILENT_DAY, node=_node(), live_trade=True)
    assert card.get("silent_defense") is True, card
    assert card.get("order_enabled") is False, card
    assert card.get("calendar_gate", {}).get("reason") == "静默防守窗口", card


# ───────────────────────── ⑤ 变异反证 ─────────────────────────
def test_变异反证_执行日改回节点产物_用例2和3必须转红() -> None:
    """🔴 把工具改回「执行日取节点产物」⇒ 用例 ②③ **必须转红**。

    🔴 变异构造：把 ``_resolve_calendar_gate`` 里的
       ``exec_date = AR._resolve_execution_date(asof)``
       换成旧口径
       ``exec_date = (node.get("meta") or {}).get("execution_date") or card.get("execution_date")``
       ⇒ 节点日重算**自造**执行日 ⇒ 非信号日也能产出可下单的卡。
    """
    src = TOOL.read_text(encoding="utf-8")
    anchor = "        exec_date = AR._resolve_execution_date(asof)"
    broken = src.replace(
        anchor,
        '        exec_date = ((node or {}).get("meta") or {}).get("execution_date")'
        ' or (card or {}).get("execution_date")',
        1)
    assert broken != src, "🔴 变异构造失败（源码形态变了 ⇒ 本反证失效）"
    bad = _load_tool(broken)

    # ② 变异后：非信号日 + 节点产物自带执行日 ⇒ **凭空造出可下单的卡**
    #    ⇒ 正向用例 ② 的 ``order_enabled is False`` 断言**转红**。
    bad_card = _card(bad, asof=_NON_SIGNAL_DAY,
                     node=_node(execution_date="2026-12-01"), live_trade=True)
    assert bad_card.get("order_enabled") is True, (
        "🔴 变异反证失效：改回节点产物后，非信号日竟仍不可下单"
        "（⇒ 正向用例 ② 咬不住这次变异）")
    assert bad_card.get("execution_date") == "2026-12-01", (
        "🔴 变异反证失效：改回节点产物后，执行日竟仍为空"
        "（⇒ 正向用例 ② 咬不住这次变异）")

    # ③ 变异后：信号日 ⇒ 执行日被节点产物覆盖 ⇒ 不再是锁死日历的 2026-12-02
    #    ⇒ 正向用例 ③ 的 ``execution_date == 2026-12-02`` 断言**转红**。
    bad_card2 = _card(bad, asof=_SIGNAL_DATE,
                      node=_node(execution_date="2026-12-05"), live_trade=True)
    assert bad_card2.get("execution_date") != _EXECUTION_DATE, (
        "🔴 变异反证失效：改回节点产物后，执行日竟仍是锁死日历的值"
        "（⇒ 正向用例 ③ 咬不住这次变异）")
