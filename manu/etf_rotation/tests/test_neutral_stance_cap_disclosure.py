#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 2026-12-01（披露缺陷修复）：**中性立场的执行卡不许把 48% 说成「上限不变」**。

【病根（卡片自相矛盾 32pp）】
用户 2026-12-01 拍板：TA 评级 **Hold/中性** 且**没给数字上限** ⇒ 兜底 **48%** 权益上限
（`final_rebalance_plan._NEUTRAL_STANCE_EQUITY_CAP`），且中性**不参与**「宏观避险带」
（`macro_band_reason = "neutral_stance_kept"`）。

但 `_resolve_ta_equity_cap` 在 **TA 给了数字且 ≥ 硬上限 80%** 时判
`reason = "at_or_above_base_cap"`（**即使立场是中性**）⇒ `render_markdown` 的披露分支
（`reason in ("accepted", "bearish_fallback_cap", "neutral_stance_cap")`）**选不中**
⇒ 落进「不采纳 ⇒ **本轮生效上限不变**」那一支。

🔴 于是机器可读的那一侧 `equity_cap_ta_recommendation.effective_cap = 0.48`
（`_apply_macro_derisk_band` ⇒ min(硬上限 0.80, TA 0.85, 中性兜底 0.48)），
人读的那一侧却写着「上限不变」（读作 80%）⇒ **32pp 自相矛盾**
⇒ 而这个数**直接决定能填几个席位**（3 席 × 16% = 48%）。

【本文件钉什么】
  ① 中性立场 + TA 数字 ≥ 硬上限 ⇒ 卡片**必须**写出真正生效的上限（48.0%）
     且**不许**出现「上限不变」；
  ② 卡片写出的生效上限 **必须等于** `equity_cap_ta_recommendation.effective_cap`
     （人读的那一侧与机器可读的那一侧不许打架）；
  ③ **非中性立场**（看空 / 看多 / 判不出立场 / 没有 TA 决策）的披露**逐字不变**
     （用**修复前抓下来的原文**对照 ⇒ 不靠「读一遍觉得对」）；
  ④ **变异反证**：把判别键（`stance` / `macro_band_reason`）抹掉
     （= 修复前的**老产物**根本没有这两个键）⇒ 卡片**必须**退回「上限不变」的老口径
     ⇒ 证明新披露分支**确实**由这两个键驱动。

【口径边界（不许越界）】
  🔴 **只改披露**（分支选择 + 文案）⇒ `_resolve_ta_equity_cap` /
     `_apply_macro_derisk_band` 的**数值**一律不许动（中性 48% / 看空 35% / 看多·未知 80%）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import final_rebalance_plan as F  # noqa: E402

_ASOF = "2026-11-03"
#: 🔴 中性兜底上限的**期望值**（用户拍板 48%；写**字面量** ⇒ 生产常量被改时本测试转红）
_EXPECT_NEUTRAL_CAP = 0.48

_TOTAL_ASSETS, _CASH = 30319.55, 23374.15
_NAMES = {
    "512800": "银行ETF华宝",
    "515650": "消费电子ETF",
    "159547": "半导体设备ETF",
    "563020": "券商ETF",
    "512070": "证券保险ETF",
}
_ACTIONS = [
    {"code": c, "name": n, "action": "买入", "target_weight": 0.16,
     "current_weight": 0.0}
    for c, n in _NAMES.items()
]
_SCORES = {"512800": 1.80, "515650": 1.70, "159547": 1.60,
           "563020": 1.50, "512070": 1.40}
_HOLDINGS = pd.DataFrame([
    {"etf_code": "512800", "stock_code": "600000", "weight_pct": 100.0},
    {"etf_code": "515650", "stock_code": "600003", "weight_pct": 100.0},
])

#: 🔴 中性立场 + TA 给了 **85%**（≥ 硬上限 80%）⇒ 落到 `at_or_above_base_cap`
_DECISION_HOLD_PCT85 = (
    "## 六、最终交易决定\n\n"
    "**Rating**: Hold\n\n"
    "**Action**: Hold\n\n"
    "- 组合层权益敞口上限控制在约 **85%**，其余留现金。\n"
)

#: 🔴 **非中性**（看空）+ TA 给了 30% ⇒ 走 `accepted` ⇒ 披露逐字不变（回归对照）
_DECISION_SELL_PCT30 = (
    "## 六、最终交易决定\n\n"
    "**Rating**: Sell\n\n"
    "**Action**: Sell\n\n"
    "- 组合层权益敞口由 48.02% 适度降至约 **30%**，现金提高至约 **70%**。\n"
)

#: 🔴 中性立场 + **没给数字** ⇒ 走 `neutral_stance_cap`（既有分支，逐字不变）
_DECISION_HOLD_NO_PCT = (
    "## 六、最终交易决定\n\n"
    "**Rating**: Hold\n\n"
    "**Action**: Hold\n\n"
    "- 组合层权益敞口维持中性，其余留现金。\n"
)

#: 🔴 **修复前**（2026-12-01 抓取）的非中性披露原文 ⇒ 逐字对照用
_EXPECTED_BEARISH_BLOCK = [
    "**Beta 避险（TA 建议压降组合权益上限）**：TA 建议本轮权益上限 **30.0%** ⇒ "
    "本轮**生效上限 = 30.0%**（规则层硬上限 80.0% = 1 − 现金预留比例；"
    "**只许压降、不许抬高**）⇒ 席位目标权重**等比缩放**（系数 0.3750），差额**留现金**。",
    "",
    "> TA 原文证据：- 组合层权益敞口由 48.02% 适度降至约 **30%**，现金提高至约 **70%**",
    "",
    "**宏观降仓（权益上限带）**：权益上限**带 = 25.0%~35.0%** ⇒ 落在带内 ⇒ 原样采纳 ⇒ "
    "本轮生效上限 **30.0%**（TA 比带**更严** ⇒ **保留 TA 的值**、**绝不抬高**；"
    "**没有** TA 压降建议 ⇒ 上限完全不变）。",
]

#: 卡片里「本轮生效上限 = X%」的取数（中性分支与既有分支**同款**写法）
_EFFECTIVE_CAP_RE = re.compile(r"本轮\*\*生效上限 = ([0-9.]+)%\*\*")


def _synthetic_prices() -> pd.DataFrame:
    dates = pd.bdate_range("2025-01-01", periods=260)
    rng = np.random.default_rng(11)
    rows: list[dict] = []
    for code in _NAMES:
        px = np.cumprod(1 + rng.normal(0.0, 0.01, len(dates)))
        for d, p in zip(dates, px):
            rows.append({"date": d.strftime("%Y-%m-%d"), "code": code,
                         "open": p, "high": p, "low": p, "close": p,
                         "volume": 1e6, "amount": 1e8})
    return pd.DataFrame(rows)


def _plan(tmp_path: Path, decision_md: str) -> dict:
    tmp = Path(tmp_path)
    tmp.mkdir(parents=True, exist_ok=True)
    _synthetic_prices().to_csv(tmp / "etf_prices.csv", index=False)
    pd.DataFrame([{"code": c, "name": n, "last_price": 1.0,
                   "last_price_date": _ASOF} for c, n in _NAMES.items()]
                 ).to_csv(tmp / "etf_universe.csv", index=False)
    pd.DataFrame([{"code": "512800", "name": "银行ETF华宝",
                   "shares": 0, "price": 1.0, "market_value": 0.0}]
                 ).to_csv(tmp / "account.csv", index=False)
    (tmp / "decision.md").write_text(decision_md, encoding="utf-8")
    report = {
        "meta": {"asof": _ASOF,
                 "params": {"commission_bp": 1.5, "slippage_bp": 5.0,
                            "target_n_holdings": 5}},
        "current_holdings_diagnosis": {
            "total_assets": _TOTAL_ASSETS, "cash": _CASH, "available": True,
            "holdings": [],
        },
        "next_rebalance": {"target_date": "2026-12-01", "signal_date": _ASOF,
                           "execution_date": "2026-12-02", "trading_days_until": 20,
                           "rule": "月度首个交易日", "execution_lag_days": 1},
        "recommendation": {"actions": _ACTIONS,
                           "hold_buffer": 0,
                           "weights_used": {"alpha": 0.6, "momentum": 0.4}},
        "candidates": [
            {"code": c, "name": n, "final_score": _SCORES[c],
             "theme_id": c, "selected": True, "above_ma60": True,
             "entry_ma_ok": True, "broken": False}
            for c, n in _NAMES.items()
        ],
        "risk_disclosure": [],
    }
    (tmp / "report.json").write_text(json.dumps(report, ensure_ascii=False),
                                     encoding="utf-8")
    args = argparse.Namespace(
        report=str(tmp / "report.json"), decision=str(tmp / "decision.md"),
        prices=str(tmp / "etf_prices.csv"), universe=str(tmp / "etf_universe.csv"),
        account=str(tmp / "account.csv"), out_dir=str(tmp),
    )
    original = F.overlap_mod.load_overlap_inputs
    F.overlap_mod.load_overlap_inputs = lambda **kw: (_HOLDINGS, _synthetic_prices())
    try:
        return F.build_plan(args)
    finally:
        F.overlap_mod.load_overlap_inputs = original


def _cap_rec(plan: dict) -> dict:
    return (plan.get("ta_screening") or {}).get("equity_cap_ta_recommendation") or {}


def _cap_block(md: str) -> list[str]:
    """抽出卡片里「权益上限披露」那一段（从首个「**Beta 避险」/「**中性兜底」到空行段尾）。"""
    lines = md.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if ln.startswith("**Beta 避险") or ln.startswith("**中性兜底"):
            start = i
            break
    assert start is not None, "卡片里找不到权益上限披露段（渲染口径变了 ⇒ 本用例失效）"
    block = []
    for ln in lines[start:]:
        if ln.startswith("本轮 TA ") or ln.startswith("**高重合预警对**"):
            break
        block.append(ln)
    while block and block[-1] == "":
        block.pop()
    return block


# ───────────────────────── ① 中性 + TA 数字 ≥ 硬上限 ─────────────────────────
def test_中性立场且TA数字高于硬上限_卡片必须写出生效上限且不许说未变(tmp_path):
    """🔴 本次修复的**主用例**：TA 评级 Hold + 给了 85%（≥ 硬上限 80%）。

    ⇒ 生效上限 = min(0.80, 0.85, 中性兜底 0.48) = **48%**
    ⇒ 卡片**必须**写 48.0%，且**不许**出现「上限不变」。
    """
    plan = _plan(tmp_path / "case", _DECISION_HOLD_PCT85)
    rec = _cap_rec(plan)
    assert rec.get("reason") == "at_or_above_base_cap", rec
    assert rec.get("stance") == "neutral", rec
    assert abs(float(rec.get("effective_cap") or 0.0) - _EXPECT_NEUTRAL_CAP) < 1e-9, rec

    md = F.render_markdown(plan)
    assert "上限不变" not in md, (
        "🔴 中性立场下卡片绝不许出现「上限不变」"
        "（生效上限明明是 48%，说「不变」= 读作 80% ⇒ 32pp 自相矛盾）")
    assert "中性兜底" in md, "必须换成中性兜底的披露口径"
    assert f"{_EXPECT_NEUTRAL_CAP * 100:.1f}%" in md, md


def test_中性立场_卡片写的上限必须等于effective_cap(tmp_path):
    """🔴 人读的那一侧与机器可读的那一侧**不许打架**：
    卡片里「本轮生效上限 = X%」的 X **必须** = `effective_cap`。"""
    plan = _plan(tmp_path / "case", _DECISION_HOLD_PCT85)
    md = F.render_markdown(plan)
    rec = _cap_rec(plan)
    m = _EFFECTIVE_CAP_RE.search(md)
    assert m, f"卡片里找不到「本轮生效上限 = X%」：{md[:200]}"
    shown = float(m.group(1)) / 100.0
    assert abs(shown - float(rec.get("effective_cap") or 0.0)) < 1e-9, (
        f"卡片写 {shown}，机器可读的是 {rec.get('effective_cap')} ⇒ 两侧自相矛盾")


# ───────────────────────── ③ 非中性立场 ⇒ 披露逐字不变 ─────────────────────────
def test_非中性立场_披露逐字不变(tmp_path):
    """🔴 回归钉：看空 + 30%（`accepted`）⇒ 披露**逐字**等于修复前抓下来的原文。"""
    plan = _plan(tmp_path / "case", _DECISION_SELL_PCT30)
    rec = _cap_rec(plan)
    assert rec.get("reason") == "accepted", rec
    assert rec.get("stance") == "bearish", rec
    md = F.render_markdown(plan)
    assert _cap_block(md) == _EXPECTED_BEARISH_BLOCK, _cap_block(md)


def test_中性兜底分支_披露逐字不变(tmp_path):
    """🔴 回归钉：中性 + **没给数字**（`neutral_stance_cap`）⇒ 既有披露**逐字**不变。"""
    plan = _plan(tmp_path / "case", _DECISION_HOLD_NO_PCT)
    rec = _cap_rec(plan)
    assert rec.get("reason") == "neutral_stance_cap", rec
    md = F.render_markdown(plan)
    block = _cap_block(md)
    assert block[0].startswith("**中性兜底（TA 评级 Hold/中性但未给数字上限"), block
    assert f"{_EXPECT_NEUTRAL_CAP * 100:.1f}%" in block[0], block
    assert "上限不变" not in md, md


# ───────────────────────── ④ 变异反证 ─────────────────────────
def test_变异反证_抹掉立场判别键_老口径未变字样必须回来(tmp_path):
    """🔴 变异：把记录里的 `stance` / `macro_band_reason` 两个判别键**抹掉**
    （= 修复前的**老产物**根本没有这两个键）⇒ 卡片**必须**退回
    「不采纳 ⇒ **本轮生效上限不变**」的老口径
    ⇒ 证明新披露分支**确实**由这两个键驱动（不是碰巧改到的）。

    （同时钉住：**老产物照旧渲染** ⇒ 向后兼容，不许把老卡片的披露改坏。）
    """
    plan = _plan(tmp_path / "case", _DECISION_HOLD_PCT85)
    rec = dict(_cap_rec(plan))
    rec.pop("stance", None)
    rec["macro_band_reason"] = ""
    plan["ta_screening"]["equity_cap_ta_recommendation"] = rec
    md = F.render_markdown(plan)
    assert "上限不变" in md, (
        "判别键被抹掉后必须退回老口径（否则说明新分支不是靠这两个键驱动的）")


def test_变异反证_只看带的理由也必须走中性分支(tmp_path):
    """🔴 变异：只留 `macro_band_reason = "neutral_stance_kept"`（`stance` 抹掉）
    ⇒ 仍必须走中性披露分支 ⇒ 证明判别条件是「立场 **或** 带的理由」。"""
    plan = _plan(tmp_path / "case", _DECISION_HOLD_PCT85)
    rec = dict(_cap_rec(plan))
    rec.pop("stance", None)
    plan["ta_screening"]["equity_cap_ta_recommendation"] = rec
    md = F.render_markdown(plan)
    assert "上限不变" not in md, md
    assert "中性兜底" in md, md
