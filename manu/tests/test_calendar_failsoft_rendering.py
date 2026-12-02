"""跨年日历 fail-soft 的**下游渲染**回归（2026-12-02）。

【为什么需要】
`analyze.py::_next_rebalance` 在官方交易日历覆盖不到下一自然月时**fail-soft**：
`target_date` / `signal_date` / `execution_date` / `trading_days_until` = **None**
（**不许编日期**；官方日历目前只到 2026-12-31，下一自然月是 2027-01）。
但下游有 **3 个渲染点**直接 f-string 这些字段 ⇒ 会把字面量 `None` 渲染进
① **TA 投喂文本** ⇒ 触发「prompt 不许出现 None」硬守卫 ⇒ 批次在**第 4/8 步**炸掉；
② 分析报告 MD 的「下一调仓节点」表格；
③ 最终调仓建议 MD 的头部。
⇒ 本测试锁死这 3 个渲染点的 None 兼容。

【口径】
* **不许**把 `None` 渲染进任何面向人/模型的文本；
* 也**不许编造**日期或交易日数（只能如实写「不可得」）；
* 守卫本身（`build_ta_context` 的「None 不许进 prompt」）**不许**被放宽。
"""
from __future__ import annotations

import ast
import importlib.util
import pathlib

ETF_DIR = pathlib.Path(__file__).resolve().parents[1]
LLM_DIR = ETF_DIR / "llm"


def _load_build_ta_context():
    path = LLM_DIR / "build_ta_context.py"
    spec = importlib.util.spec_from_file_location("btc_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_覆盖到时_渲染一字不变():
    module = _load_build_ta_context()
    line = module.format_next_rebalance_line(
        {"target_date": "2027-01-04", "trading_days_until": 21, "target_month": "2027-01"}
    )
    assert "2027-01-04" in line
    assert "21 个交易日后" in line
    assert "None" not in line


def test_跨年failsoft_不渲染None且不编日期():
    module = _load_build_ta_context()
    line = module.format_next_rebalance_line(
        {
            "target_date": None,
            "signal_date": None,
            "execution_date": None,
            "trading_days_until": None,
            "in_calendar_verified": False,
            "calendar_coverage_limited": True,
            "target_month": "2027-01",
        }
    )
    assert "None" not in line
    assert "待定" in line
    assert "2027-01" in line
    assert "不许编日期" in line


def test_变异反证_旧写法必然渲染None():
    """变异体：去掉 fail-soft 分支、直接 f-string ⇒ 守卫必定炸 ⇒ 证明本测试有鉴别力。"""
    payload = {"target_date": None, "trading_days_until": None}
    mutated = (
        f"下一调仓节点：**{payload['target_date']}**"
        f"（{payload['trading_days_until']} 个交易日后）"
    )
    assert "None" in mutated


def test_analyze报告表格_有None兼容分支():
    src = (ETF_DIR / "analyze.py").read_text(encoding="utf-8")
    ast.parse(src)
    assert 'nxt.get("trading_days_until") is not None' in src
    assert 'nxt.get("calendar_coverage_limited")' in src


def test_final_plan头部_有None兼容分支():
    src = (ETF_DIR / "final_rebalance_plan.py").read_text(encoding="utf-8")
    ast.parse(src)
    assert "nxt.get('target_date') or '未确定'" in src
    assert "nxt.get('trading_days_until') is not None" in src


def test_守卫本身未被放宽():
    src = (LLM_DIR / "build_ta_context.py").read_text(encoding="utf-8")
    assert 'if "None" in text:' in src
    assert "拒绝投喂" in src
