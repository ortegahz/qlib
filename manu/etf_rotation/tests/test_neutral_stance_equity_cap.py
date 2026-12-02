#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 2026-12-01（用户拍板 §二.2）：**TA 中性/持有（Hold）⇒ 兜底 48% 权益上限**。

【背景（11-30 实盘批次实测的真缺陷）】
TA 宏观评级 11-26 = `Underweight`（看空）⇒ 规则层兜底上限 **35%**；
11-30 翻成 `Hold`（中性）⇒ 旧口径判 `not_a_target` ⇒ **不套任何兜底**
⇒ 权益上限**从 35% 直跳 80%**（实盘仓位 22.9% → 78.66%）⇒ 陡峭跳变。

【本文件钉四条】
① **中性立场**（`Rating: Hold` / `Neutral`）+ **解析不出数字上限**
   ⇒ reason = `neutral_stance_cap`，pct = **48%**
   （单一事实源 = `final_rebalance_plan._NEUTRAL_STANCE_EQUITY_CAP`）；
② **中性立场不参与「宏观避险带」**（带的语义 = 看空/避险时压降 ⇒ Hold 不是避险）
   ⇒ `_apply_macro_derisk_band(..., ta_stance="neutral")` ⇒ 生效上限 = 48%（**不是** 35%）；
③ **端到端**：生效上限 = 48% ⇒ 席位 **3 槽 × 16%**（阈值数学自然给出，**不新增公式**）
   ⇒ 权益合计 48%，**不许**落回 80%；
④ **变异反证**：改中性兜底常量 ⇒ 端到端**必须跟着变**（单一事实源）；
   把立场判成 `unknown` ⇒ 中性映射**必须失效**（证明是**立场驱动**的）。
⑤ **披露不许自指**（2026-12-01 披露缺陷修复）：看空 / 中性分支的 evidence 里
   「原判定」必须 ∈ {`not_a_target`, `out_of_range`}
   ⇒ **不许**出现 `bearish_fallback_cap` / `neutral_stance_cap` 这类**自指**值；
⑥ **看空 ⇒ 生效上限仍为 35%（逐字不变）**；**中性 ⇒ 48%（只压不抬）**；
⑦ **md 文案必须跟常量走**（不许把 48% 写死成字面量）⇒ 常量一改文案必须跟着改；
⑧ **变异反证（披露自指）**：把生产改成「先覆写 `out["reason"]` 再读它拼 evidence」
   ⇒ ⑤ 的断言**必须转红**。

【不变式】
* **看多**仍不套兜底（口径只加中性一支）⇒ `test_bearish_equity_cap_fallback.py` 钉；
* **看空**分支**逐字不变**（35% 兜底 + 参与避险带）⇒ 同上文件钉；
* **立场判不出来**（`unknown`）⇒ **完全保持原行为**（base_cap 0.80）⇒ 本文件钉。
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config as C  # noqa: E402
import final_rebalance_plan as F  # noqa: E402

_ASOF = "2026-11-03"
#: 🔴 2026-12-01：中性兜底上限的**期望值**（用户拍板 48%）。
#:    ⚠️ 这里写**字面量**（不是引用生产常量）⇒ 生产常量被改时本测试**必须转红**。
_EXPECT_NEUTRAL_CAP = 0.48

#: 真实账户口径（11-30 实盘快照）：512800 7700 股 + 现金 23,374.15 元。
_TOTAL_ASSETS = 30319.55
_CASH = 23374.15

_NAMES = {
    "512800": "银行ETF华宝",
    "515650": "消费电子ETF",
    "159547": "半导体设备ETF",
    "563020": "券商ETF",
    "512070": "证券保险ETF",
}
#: 规则层席位权重 = 0.80 / 5 = 0.16（生产口径：`engine/portfolio.py` 等权）
_ACTIONS = [
    {"code": c, "name": n, "action": "买入", "target_weight": 0.16,
     "current_weight": 0.0}
    for c, n in _NAMES.items()
]
#: 规则层最终分降序 ⇒ 槽位挑选（`_defensive_effective_slots` 按 final_score 降序）取前 3。
_SCORES = {"512800": 1.80, "515650": 1.70, "159547": 1.60,
           "563020": 1.50, "512070": 1.40}


def _synthetic_prices() -> pd.DataFrame:
    dates = pd.bdate_range("2025-01-01", periods=260)
    rng = np.random.default_rng(11)
    rows: list[dict] = []
    for code in _NAMES:
        rets = rng.normal(0.0, 0.01, len(dates))
        px = 1.0 * np.cumprod(1 + rets)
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
    F.overlap_mod.load_overlap_inputs = lambda **kw: (pd.DataFrame([]), _synthetic_prices())
    try:
        return F.build_plan(args)
    finally:
        F.overlap_mod.load_overlap_inputs = original


#: TA 喊 Hold（**有**评级、**没有**数字上限）⇒ 中性兜底（`neutral_stance_cap`）
_DECISION_HOLD_NO_PCT = (
    "## 六、最终交易决定\n\n"
    "**Rating**: Hold\n\n"
    "**Action**: Hold\n\n"
    "- 组合层权益敞口维持中性，其余留现金。\n"
)

#: TA 喊 Hold **且给了数字上限 48%** ⇒ 走正常口径（`accepted`）
#:    ⇒ 但**立场仍是中性** ⇒ **不参与避险带** ⇒ 生效上限还是 48%（**不是** 35%）。
_DECISION_HOLD_PCT48 = (
    "## 六、最终交易决定\n\n"
    "**Rating**: Hold\n\n"
    "**Action**: Hold\n\n"
    "- 组合层权益敞口建议控制在 48% 左右，其余留现金。\n"
)


def _sum_target_weight(plan: dict) -> float:
    return sum(float(p.get("target_weight") or 0.0)
               for p in plan.get("actions") or [])


# ───────────────────────── ① 纯函数 ─────────────────────────
def test_中性且无数字上限_套中性兜底上限48():
    for rating in ("Hold", "Neutral"):
        out = F._resolve_ta_equity_cap(
            {"available": True, "post_trade": {}, "rating": rating})
        assert out["reason"] == "neutral_stance_cap", (rating, out)
        assert abs(float(out["pct"]) - _EXPECT_NEUTRAL_CAP) < 1e-12, (rating, out)
        assert out["stance"] == "neutral", (rating, out)
        assert out["evidence"], out


def test_中性兜底常量_就是48():
    """单一事实源 = `final_rebalance_plan._NEUTRAL_STANCE_EQUITY_CAP`（用户拍板 48%）。"""
    assert abs(float(F._NEUTRAL_STANCE_EQUITY_CAP) - _EXPECT_NEUTRAL_CAP) < 1e-12


def test_中性立场_不参与宏观避险带():
    """🔴 带（25%~35%）的语义 = 看空/避险时压降 ⇒ Hold 不是避险 ⇒ 不许把 48% 压回 35%。"""
    eff, info = F._apply_macro_derisk_band(
        _EXPECT_NEUTRAL_CAP, F._EQUITY_CAP, ta_stance="neutral")
    assert abs(float(eff) - _EXPECT_NEUTRAL_CAP) < 1e-12, info
    assert info["reason"] == "neutral_stance_kept", info
    assert bool(info["applied"]) is False, info


def test_立场判不出来_完全保持原行为():
    """🔴 `unknown` ⇒ **不许**套中性兜底（保持旧行为：base_cap 0.80，产物逐字节不变）。"""
    out = F._resolve_ta_equity_cap(
        {"available": True, "post_trade": {}, "summary": "市场结构分化，个股差异显著。"})
    assert out["reason"] == "not_a_target", out
    assert out["pct"] is None, out
    assert out["stance"] == "unknown", out
    eff, info = F._apply_macro_derisk_band(None, F._EQUITY_CAP, ta_stance="unknown")
    assert abs(float(eff) - float(F._EQUITY_CAP)) < 1e-12, info


def test_看空分支_逐字不变():
    """🔴 看空兜底（35%）**逐字不变** ⇒ 老的防守口径不许被中性分支带偏。"""
    out = F._resolve_ta_equity_cap(
        {"available": True, "post_trade": {}, "rating": "Sell"})
    assert out["reason"] == "bearish_fallback_cap", out
    assert abs(float(out["pct"]) - float(C.MACRO_DERISK_EQUITY_CAP_MAX)) < 1e-12, out
    eff, _info = F._apply_macro_derisk_band(
        float(out["pct"]), F._EQUITY_CAP, ta_stance="bearish")
    assert abs(float(eff) - float(C.MACRO_DERISK_EQUITY_CAP_MAX)) < 1e-12


# ───────────────────────── ② 端到端 ─────────────────────────
def test_端到端_中性决策_生效上限48且三槽16(tmp_path):
    plan = _plan(tmp_path, _DECISION_HOLD_NO_PCT)
    scr = plan.get("ta_screening") or {}
    rec = scr.get("equity_cap_ta_recommendation") or {}
    assert rec.get("reason") == "neutral_stance_cap", rec
    assert rec.get("stance") == "neutral", rec
    assert abs(float(scr.get("equity_cap_effective") or 0.0) - _EXPECT_NEUTRAL_CAP) < 1e-9, scr
    # 🔴 槽位数由**阈值数学**自然给出（floor(总资产 × 上限 / 3,800)）⇒ 不新增公式
    es = plan.get("meta", {}).get("effective_slots") or {}
    assert int(es.get("n_slots") or 0) == 3, es
    assert abs(float(es.get("slot_weight") or 0.0) - 0.16) < 1e-6, es
    total = _sum_target_weight(plan)
    assert abs(total - _EXPECT_NEUTRAL_CAP) < 1e-6, (
        f"计划权益合计 {total}，应恰好落在 {_EXPECT_NEUTRAL_CAP}")


def test_端到端_中性且给了48_避险带不许压成35(tmp_path):
    """🔴 回归钉（关键）：TA 中性 + **给了数字 48%** ⇒ 走 `accepted` 口径
    ⇒ 但**立场仍是中性** ⇒ **不参与「宏观避险带」** ⇒ 生效上限 **48%**（**不是** 35%）。

    【为什么单独钉这一条】避险带（25%~35%）的语义 = 看空/避险时压降
    ⇒ 若让它对中性立场也生效 ⇒ 用户的 48% 拍板会被**静默压回 35%**（= 权益 35%）。
    """
    plan = _plan(tmp_path, _DECISION_HOLD_PCT48)
    scr = plan.get("ta_screening") or {}
    rec = scr.get("equity_cap_ta_recommendation") or {}
    assert rec.get("reason") == "accepted", rec
    assert rec.get("stance") == "neutral", rec
    assert abs(float(rec.get("pct") or 0.0) - _EXPECT_NEUTRAL_CAP) < 1e-9, rec
    assert rec.get("macro_band_reason") == "neutral_stance_kept", rec
    assert abs(float(scr.get("equity_cap_effective") or 0.0) - _EXPECT_NEUTRAL_CAP) < 1e-9, scr


def test_端到端_中性决策_不许落回硬上限80(tmp_path):
    """🔴 回归钉：11-30 的真缺陷就是「Hold ⇒ 落回 0.80」⇒ 这里必须钉住不许复发。"""
    plan = _plan(tmp_path, _DECISION_HOLD_NO_PCT)
    total = _sum_target_weight(plan)
    assert total < float(F._EQUITY_CAP) - 1e-9, (
        f"中性立场权益合计 {total} 落回硬上限 {F._EQUITY_CAP} ⇒ 11-30 缺陷复发")
    assert total <= _EXPECT_NEUTRAL_CAP + 1e-9, total


# ───────────────────────── ③ 变异反证 ─────────────────────────
def test_变异反证_改中性兜底常量_端到端必须跟着变(tmp_path, monkeypatch):
    """🔴 变异反证：把中性兜底常量改成 60% ⇒ 端到端生效上限**必须**跟着变成 60%
    ⇒ 证明 48% 真的**走那个单一事实源**（不是别处写死的字面量）。"""
    monkeypatch.setattr(F, "_NEUTRAL_STANCE_EQUITY_CAP", 0.60)
    plan = _plan(tmp_path, _DECISION_HOLD_NO_PCT)
    scr = plan.get("ta_screening") or {}
    assert abs(float(scr.get("equity_cap_effective") or 0.0) - 0.60) < 1e-9, scr


def test_变异反证_立场判成unknown_中性映射必须失效(tmp_path, monkeypatch):
    """🔴 变异反证：把立场判定打成 `unknown` ⇒ 中性兜底**必须失效**
    ⇒ 生效上限回落 base_cap 0.80 ⇒ 证明「中性 ⇒ 48%」是**立场驱动**的，不是无条件压降。"""
    monkeypatch.setattr(
        F, "_ta_macro_stance",
        lambda llm_raw: {"stance": "unknown", "evidence": "", "source": ""})
    plan = _plan(tmp_path, _DECISION_HOLD_NO_PCT)
    scr = plan.get("ta_screening") or {}
    assert abs(float(scr.get("equity_cap_effective") or 0.0) - float(F._EQUITY_CAP)) < 1e-9, scr


def test_变异反证_避险带照旧_中性上限必须被压到35(tmp_path, monkeypatch):
    """🔴 变异反证：把带改回「照旧压到 35%」⇒ 中性 48% **必须**被压成 35%
    ⇒ 证明「中性不参与避险带」这条**真的在起作用**（否则改了也没区别）。"""
    monkeypatch.setattr(
        F, "_apply_macro_derisk_band",
        lambda ta_pct, base_cap, *, ta_stance="unknown": (
            float(base_cap) if ta_pct is None
            else min(float(base_cap), float(ta_pct), float(C.MACRO_DERISK_EQUITY_CAP_MAX)),
            {"band_enabled": True, "band_min": float(C.MACRO_DERISK_EQUITY_CAP_MIN),
             "band_max": float(C.MACRO_DERISK_EQUITY_CAP_MAX), "applied": True,
             "reason": "in_band"}))
    plan = _plan(tmp_path, _DECISION_HOLD_NO_PCT)
    scr = plan.get("ta_screening") or {}
    eff = float(scr.get("equity_cap_effective") or 0.0)
    assert abs(eff - float(C.MACRO_DERISK_EQUITY_CAP_MAX)) < 1e-9, (
        f"变异后生效上限 {eff}，应为 0.35（带照旧 ⇒ 48% 被压掉）")


# ───────────────────────── ④ 披露不许自指（2026-12-01 披露缺陷修复） ─────────────────────────
#: 🔴 「原判定」**允许**的取值 ＝ 兜底**之前**的 reason
#:    （`not_a_target` / `out_of_range`；铁律：**不许**自指）。
_ALLOWED_ORIG_REASONS = ("not_a_target", "out_of_range")
#: 🔴 **自指**的 reason ＝ 兜底**之后**的 reason
#:    （一旦出现在「原判定」里 ⇒ 披露在自指 ⇒ 审计看不懂「本来判的是什么」）。
_SELF_REF_REASONS = ("bearish_fallback_cap", "neutral_stance_cap")
#: 从 evidence 里抠出「原判定 <值>」
_ORIG_REASON_RE = re.compile(r"原判定\s*([A-Za-z_]+)")


def _orig_reason_of(evidence: str) -> str:
    """从 evidence 里抠出「原判定」的值（抠不到 ⇒ **直接报错**，不许当作通过）。"""
    match = _ORIG_REASON_RE.search(str(evidence or ""))
    assert match, f"🔴 evidence 里找不到「原判定」：{evidence!r}"
    return match.group(1)


def test_看空分支_披露的原判定不许自指():
    """🔴 看空分支的 evidence 里「原判定」必须 ∈ {not_a_target, out_of_range}。

    🔴 旧口径（披露缺陷）：**先覆写** ``out["reason"]`` **再读它**拼 evidence
       ⇒ 「原判定」变成**自指**的 `bearish_fallback_cap` ⇒ 审计看不懂
       「本来判的是什么、为什么改判」。
    """
    for raw, want in (
        ({"available": True, "post_trade": {}, "rating": "Sell"}, "not_a_target"),
        ({"available": True, "post_trade": {"equity_target_pct": 150.0},
          "rating": "Sell"}, "out_of_range"),
    ):
        out = F._resolve_ta_equity_cap(raw)
        assert out["reason"] == "bearish_fallback_cap", out
        got = _orig_reason_of(out["evidence"])
        assert got == want, (got, out["evidence"])
        assert got in _ALLOWED_ORIG_REASONS, out["evidence"]
        for bad in _SELF_REF_REASONS:
            assert bad not in out["evidence"], out["evidence"]


def test_中性分支_披露的原判定不许自指():
    """🔴 中性分支同理：「原判定」不许是**自指**的 `neutral_stance_cap`。"""
    for raw, want in (
        ({"available": True, "post_trade": {}, "rating": "Hold"}, "not_a_target"),
        ({"available": True, "post_trade": {"equity_target_pct": 150.0},
          "rating": "Hold"}, "out_of_range"),
    ):
        out = F._resolve_ta_equity_cap(raw)
        assert out["reason"] == "neutral_stance_cap", out
        got = _orig_reason_of(out["evidence"])
        assert got == want, (got, out["evidence"])
        assert got in _ALLOWED_ORIG_REASONS, out["evidence"]
        for bad in _SELF_REF_REASONS:
            assert bad not in out["evidence"], out["evidence"]


# ───────────────────────── ⑤ 生效上限逐字不变 ─────────────────────────
def test_看空与中性的生效上限逐字不变():
    """🔴 **看空 ⇒ 生效上限仍为 35%**（逐字不变）；**中性 ⇒ 48%**（**只压不抬**）。"""
    bearish = F._resolve_ta_equity_cap(
        {"available": True, "post_trade": {}, "rating": "Sell"})
    eff_bear, info_bear = F._apply_macro_derisk_band(
        float(bearish["pct"]), F._EQUITY_CAP, ta_stance="bearish")
    assert abs(float(eff_bear) - 0.35) < 1e-12, (eff_bear, info_bear)
    assert abs(float(eff_bear) - float(C.MACRO_DERISK_EQUITY_CAP_MAX)) < 1e-12, info_bear

    neutral = F._resolve_ta_equity_cap(
        {"available": True, "post_trade": {}, "rating": "Hold"})
    eff_neutral, info_neutral = F._apply_macro_derisk_band(
        float(neutral["pct"]), F._EQUITY_CAP, ta_stance="neutral")
    assert abs(float(eff_neutral) - _EXPECT_NEUTRAL_CAP) < 1e-12, info_neutral
    #: **只压不抬**：生效上限必须**严格低于**规则层硬上限（不许穿透回 0.80）
    assert float(eff_neutral) < float(F._EQUITY_CAP) - 1e-12, info_neutral
    assert float(eff_neutral) <= float(F._EQUITY_CAP) + 1e-12, info_neutral


# ───────────────────────── ⑥ md 文案必须跟常量走 ─────────────────────────
def test_md文案的中性上限必须跟常量走(tmp_path, monkeypatch):
    """🔴 md 里的「中性兜底 48%」必须**跟常量走**（不许写死字面量）。

    🔴 变异反证：把常量改成 60% ⇒ md 文案**必须**跟着变成 60%
       ⇒ 证明文案真的取自 ``_NEUTRAL_STANCE_EQUITY_CAP``（不是别处的字面量）。
    """
    plan = _plan(tmp_path, _DECISION_HOLD_NO_PCT)
    md = F.render_markdown(plan)
    neutral_lines = [ln for ln in md.splitlines() if "中性" in ln]
    assert neutral_lines, "🔴 md 里找不到中性相关披露行（渲染口径变了 ⇒ 本用例失效）"
    assert any(f"{_EXPECT_NEUTRAL_CAP * 100:.0f}%" in ln for ln in neutral_lines), (
        neutral_lines)

    monkeypatch.setattr(F, "_NEUTRAL_STANCE_EQUITY_CAP", 0.60)
    plan2 = _plan(tmp_path, _DECISION_HOLD_NO_PCT)
    md2 = F.render_markdown(plan2)
    neutral_lines2 = [ln for ln in md2.splitlines() if "中性" in ln]
    assert any("60%" in ln for ln in neutral_lines2), neutral_lines2
    #: 🔴 文案里**不许**再残留写死的 48%（那才是「文案与数字自相矛盾」的病根）
    assert not any("48%" in ln for ln in neutral_lines2), neutral_lines2


# ───────────────────────── ⑦ 变异反证：披露自指 ─────────────────────────
def _fn_source(src: str, name: str) -> str:
    """从源码里抠出某个函数的**完整源码**（⇒ 变异副本可以单独执行）。"""
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            segment = ast.get_source_segment(src, node)
            assert segment, f"🔴 抠不出函数 {name} 的源码"
            return segment
    raise AssertionError(f"🔴 源码里找不到函数 {name}")


def _mutate_capture_after_overwrite(src: str) -> str:
    """变异：把「原判定」的捕获挪到**覆写** ``out["reason"]`` **之后**（⇒ 披露自指）。"""
    out = src
    for reason in _SELF_REF_REASONS:
        anchor = f'        out["reason"] = "{reason}"\n'
        assert anchor in out, f"🔴 变异构造失败：源码里找不到 {anchor!r}"
        out = out.replace(
            anchor,
            anchor + '        _orig_reason = str(out.get("reason") or "")\n',
            1)
    return out


def test_变异反证_先覆写reason再读它拼evidence_披露断言必须转红():
    """🔴 把生产改成「先覆写 ``out["reason"]`` 再读它拼 evidence」⇒ ④ 的断言**必须转红**。

    🔴 变异构造：``_stance_fallback_cap`` 里在 ``out["reason"] = "bearish_fallback_cap"``
       （以及 ``"neutral_stance_cap"``）**之后**补一行「重新读取 ``out["reason"]``」
       ⇒ evidence 的「原判定」变成**自指**的 ``*_fallback_cap``。
    """
    src = Path(F.__file__).read_text(encoding="utf-8")
    mutated = _mutate_capture_after_overwrite(src)
    assert mutated != src, "🔴 变异构造失败（源码形态变了 ⇒ 本反证失效）"
    namespace = {
        "C": C,
        "_NEUTRAL_STANCE_EQUITY_CAP": F._NEUTRAL_STANCE_EQUITY_CAP,
        "_ta_macro_stance": F._ta_macro_stance,
    }
    exec(compile(_fn_source(mutated, "_stance_fallback_cap"),
                 "<mutated>", "exec"), namespace)
    mutated_fn = namespace["_stance_fallback_cap"]
    for rating, self_ref in (("Sell", "bearish_fallback_cap"),
                              ("Hold", "neutral_stance_cap")):
        out = {"pct": None, "evidence": "", "reason": "not_a_target",
               "stance": "unknown"}
        mutated_fn(out, {"available": True, "post_trade": {}, "rating": rating})
        got = _orig_reason_of(out["evidence"])
        assert got == self_ref, (rating, got, out["evidence"])
        assert got not in _ALLOWED_ORIG_REASONS, (rating, out["evidence"])
