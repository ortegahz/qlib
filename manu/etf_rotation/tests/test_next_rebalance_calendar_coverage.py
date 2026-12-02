"""2026-12-01 跨年回归：交易日历只覆盖到 **2026-12-31** ⇒「下一个自然月（2027-01）」在日历里
**没有交易日** ⇒ `_next_rebalance` 必须 **fail-soft（待定 ＋ 显式说明）**，
**不许抛错打挂整条流水线**，**也不许编日期**。

🔴 **实测事故（2026-12-01 17:57）**：asof=2026-12-01 的正式实盘批次在**阶段 3/8（analyze.py）**
炸掉 —— `ValueError: 交易日历里没有 2027-01 的交易日 ⇒ 无法推导下一个自然月的第一个交易日`
⇒ **无执行卡**；连带把 V2 闸门的「真跑接缝探针」一起打红。
根因 = **跨年**：官方日历（qlib ∪ akshare）目前只到 2026-12-31，2027 年日历尚未发布。

【修法口径】
* 下一调仓节点只是「下一周期」的**排期前瞻** ⇒ 日历覆盖不到时**降级为「待定」**；
* **本轮信号日/执行日不受影响**（本轮执行日由每日链的**锁死日历**给出）⇒ 不许被它打挂；
* **不许编日期**（同 `rules.md §十四.163` 日历门禁 fail-closed 的原则）⇒ 节点/执行日一律 `None` ＋ 说明；
* 日历**覆盖得到**时 ⇒ 行为**一字不变**（老口径不许被这次修复带偏）。

另附**变异反证**：把 fail-soft 分支分别改回「硬抛错」「整个删掉」⇒ 对应断言必须**转红**
（证明本测试有牙，不是断言凑绿）。
"""

from __future__ import annotations

import inspect
import pathlib
import sys

import pandas as pd
import pytest

_ETF_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(_ETF_DIR) not in sys.path:
    sys.path.insert(0, str(_ETF_DIR))

import analyze as AN  # noqa: E402

_MARKER = "        # 🔴 2026-12-01 跨年 fail-soft（标记：FAIL_SOFT_CALENDAR_COVERAGE）："


def _cal(dates: list[str]) -> list[pd.Timestamp]:
    return [pd.Timestamp(d) for d in dates]


# =============================================================================
# ① 日历不覆盖下一自然月 ⇒ fail-soft（待定 ＋ 说明），**不许抛错**
# =============================================================================
def test_日历不覆盖下一自然月_必须待定而不是抛错() -> None:
    cal = _cal(["2026-12-01", "2026-12-02", "2026-12-31"])
    out = AN._next_rebalance(cal, pd.Timestamp("2026-12-01"), 5)  # **不许抛错**

    assert out["target_date"] is None
    assert out["signal_date"] is None
    assert out["execution_date"] is None
    assert out["trading_days_until"] is None
    assert out["in_calendar_verified"] is False
    assert out["calendar_coverage_limited"] is True
    assert out["target_month"] == "2027-01"
    # 说明必须写清「哪个自然月没覆盖 / 日历到哪天 / 不许编日期 / 不影响本轮」
    note = out["execution_note"]
    assert "2027-01" in note
    assert "2026-12-31" in note
    assert "不许编日期" in note
    assert "不影响本轮" in note
    # 口径元信息不许丢
    assert out["asof"] == "2026-12-01"
    assert out["execution_lag_days"] == int(AN.C.EXECUTION_LAG_DAYS)
    assert out["calendar_last_date"] == "2026-12-31"


# =============================================================================
# ② 日历覆盖得到 ⇒ 行为**一字不变**（老口径不许被这次修复带偏）
# =============================================================================
def test_日历覆盖时_行为一字不变() -> None:
    cal = _cal(["2026-12-01", "2026-12-02", "2026-12-31", "2027-01-04", "2027-01-05"])
    out = AN._next_rebalance(cal, pd.Timestamp("2026-12-01"), 5)

    assert out["target_date"] == "2027-01-04"
    assert out["signal_date"] == "2027-01-04"
    assert out["execution_date"] == "2027-01-05"
    assert out["in_calendar_verified"] is True
    assert out.get("calendar_coverage_limited") is None
    # (asof, target] 内的交易日个数 = 12-02、12-31、2027-01-04 ⇒ 3
    assert out["trading_days_until"] == 3


# =============================================================================
# ③ 变异反证：两处变异都必须让 ① 的断言**转红**（证明本测试有牙）
# =============================================================================
def test_变异反证_fail_soft改回硬抛错_断言必须转红() -> None:
    src = inspect.getsource(AN._next_rebalance)
    mutated = src.replace(_MARKER, "        raise ValueError('MUTANT：回到旧的硬抛错')\n" + _MARKER)
    assert mutated != src, "变异没生效 ⇒ 变异反证用例本身失效"

    ns: dict = {"pd": pd, "C": AN.C}
    exec(compile(mutated, "<mutant_hard_raise>", "exec"), ns)  # noqa: S102
    with pytest.raises(ValueError):
        ns["_next_rebalance"](_cal(["2026-12-01", "2026-12-31"]), pd.Timestamp("2026-12-01"), 5)


def test_变异反证_删掉fail_soft分支_断言必须转红() -> None:
    src = inspect.getsource(AN._next_rebalance)
    mutated = src.replace("    if not month_days:\n", "    if False:\n")
    assert mutated != src, "变异没生效 ⇒ 变异反证用例本身失效"

    ns: dict = {"pd": pd, "C": AN.C}
    exec(compile(mutated, "<mutant_drop_branch>", "exec"), ns)  # noqa: S102
    with pytest.raises(Exception):  # noqa: B017 - IndexError/ValueError 都算「炸了」
        ns["_next_rebalance"](_cal(["2026-12-01", "2026-12-31"]), pd.Timestamp("2026-12-01"), 5)
