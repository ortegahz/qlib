#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 2026-11-18（用户目标文档 §三.1）：**TA 喊 Sell 却没给数字上限 ⇒ 默认兜底上限**。

【钉的是什么】
V1 臂实测：TA 宏观态度 = `Sell`，但**没吐出百分比上限**
⇒ 旧口径判 `not_a_target` ⇒ `pct=None` ⇒ **完全不压降**
⇒ 顺延补位把权益从 23.43% 拉到 **70.53%**（与防守初衷完全相反）。

【本文件钉四条】
① TA **看空**（评级/动作）+ **解析不出数字** ⇒ 生效上限 = 兜底上限
   （单一事实源 = `config.MACRO_DERISK_EQUITY_CAP_MAX`，默认 35%），reason = `bearish_fallback_cap`；
② **没有** TA 决策 / 看多 ⇒ **不套兜底**（保持旧行为，不许凭关键词压降）；
   🔴 **2026-12-01（用户拍板 §二.2）取代**：本条原先还含「中性」⇒ 中性**不再**属于
   「不套兜底」那一支（中性 ⇒ 48% 中性兜底上限，见 ④ 与下方「口径变更」段）。
③ 端到端：兜底上限真的作用到计划权益合计（≤ 35%）；
④ 🔴 2026-12-01（用户拍板 §二.2）：TA **中性/持有** + **解析不出数字** ⇒ 套**中性兜底上限 48%**
   （reason = `neutral_stance_cap`）⇒ **不许**回退 `base_cap = 0.80`。

🔴 2026-12-01（用户拍板 §二.2）**口径变更**：TA **中性/持有（Hold）** 单独拎出来
   ⇒ 套**中性兜底上限 48%**（`neutral_stance_cap`）⇒ **不许**回退 `base_cap = 0.80`
   （11-30 实盘批次实测：Hold ⇒ 权益上限从 0.35 直跳 0.80 ⇒ 22.9% → 78.66%）。
   ⇒ 本文件里「看多或中性」那条断言**按新口径拆成两条**（看多仍不套兜底；中性套 48%）。
   ⇒ 中性分支的完整钉法在 `test_neutral_stance_equity_cap.py`。

🔴 2026-12-01（用户拍板 §二.2）**立场（stance）口径**（本文件一并钉住）：
   * `_resolve_ta_equity_cap()` **始终**判立场并披露（`out["stance"]` 键**始终**存在）：
     看多 = `bullish` / 看空 = `bearish` / 中性 = `neutral` / 没有决策 = `unknown`
     ⇒ 不许只在「解析不出数字」时才判立场（否则有数字时中性会被带压到 0.35）。
   * 中性 ⇒ **不参与**「宏观避险带」⇒ `_apply_macro_derisk_band(..., ta_stance="neutral")`
     ⇒ reason = `neutral_stance_kept`、`applied = False`、
     生效上限 = `min(base_cap, ta_pct, 48%)` ⇒ **不许**被压回 `MACRO_DERISK_EQUITY_CAP_MAX`（35%）。
   * 旧调用方**不传** `ta_stance`（默认 `"unknown"`）⇒ 旧行为**逐字不变**。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config as C  # noqa: E402
import final_rebalance_plan as F  # noqa: E402
import llm_final  # noqa: E402

_ASOF = "2026-11-03"
_NAMES = {"512800": "银行ETF华宝", "510300": "沪深300ETF"}
_ACTIONS = [
    {"code": "512800", "name": "银行ETF华宝", "action": "买入",
     "target_weight": 0.4, "current_weight": 0.0},
    {"code": "510300", "name": "沪深300ETF", "action": "买入",
     "target_weight": 0.4, "current_weight": 0.0},
]
_HOLDINGS = pd.DataFrame([
    {"etf_code": "512800", "stock_code": "600000", "weight_pct": 100.0},
    {"etf_code": "510300", "stock_code": "600003", "weight_pct": 100.0},
])


def _synthetic_prices() -> pd.DataFrame:
    dates = pd.bdate_range("2025-01-01", periods=260)
    rng = np.random.default_rng(3)
    rows: list[dict] = []
    for code in ("512800", "510300"):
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
                            "target_n_holdings": 2}},
        "current_holdings_diagnosis": {
            "total_assets": 30000.0, "cash": 30000.0, "available": True,
            "holdings": [],
        },
        "next_rebalance": {"target_date": "2026-12-01", "signal_date": _ASOF,
                           "execution_date": "2026-12-02", "trading_days_until": 20,
                           "rule": "月度首个交易日", "execution_lag_days": 1},
        "recommendation": {"actions": _ACTIONS,
                           "hold_buffer": 0,
                           "weights_used": {"alpha": 0.6, "momentum": 0.4}},
        "candidates": [
            {"code": "512800", "name": "银行ETF华宝", "final_score": 1.8,
             "theme_id": "银行", "selected": True, "above_ma60": True,
             "entry_ma_ok": True, "broken": False},
            {"code": "510300", "name": "沪深300ETF", "final_score": 1.7,
             "theme_id": "沪深300", "selected": True, "above_ma60": True,
             "entry_ma_ok": True, "broken": False},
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


#: TA 喊 Sell（**有**评级、**没有**数字上限）⇒ 兜底
_DECISION_SELL_NO_PCT = (
    "## 六、最终交易决定\n\n"
    "**Rating**: Sell\n\n"
    "**Action**: Sell\n\n"
    "- 组合层权益敞口应当显著降低，其余留现金。\n"
)


# ───────────────────────── ① 纯函数 ─────────────────────────
def test_看空且无数字上限_套兜底上限():
    for rating in ("Sell", "Underweight", "卖出"):
        out = F._resolve_ta_equity_cap(
            {"available": True, "post_trade": {}, "rating": rating})
        assert out["reason"] == "bearish_fallback_cap", (rating, out)
        assert abs(float(out["pct"]) - float(C.MACRO_DERISK_EQUITY_CAP_MAX)) < 1e-12, out
        assert out["evidence"], out
        # 🔴 2026-12-01：立场**始终**披露（旧口径没这个键）⇒ 看空 = bearish。
        assert out["stance"] == "bearish", (rating, out)


def test_看空但给了数字_走正常口径不套兜底():
    out = F._resolve_ta_equity_cap(
        {"available": True, "post_trade": {"equity_target_pct": 30.0},
         "rating": "Sell"})
    assert out["reason"] == "accepted", out
    assert abs(float(out["pct"]) - 0.30) < 1e-12, out
    # 🔴 2026-12-01：给了数字也**照常披露**立场（不许只在兜底分支才判立场）。
    assert out["stance"] == "bearish", out


def test_看多_不套兜底():
    """🔴 2026-12-01（用户拍板 §二.2）：**看多**仍**不套**任何兜底（口径只加中性一支）。"""
    for rating in ("Buy", "Overweight"):
        out = F._resolve_ta_equity_cap(
            {"available": True, "post_trade": {}, "rating": rating})
        assert out["reason"] == "not_a_target", (rating, out)
        assert out["pct"] is None, (rating, out)
        # 🔴 2026-12-01：立场**始终**披露 ⇒ 看多 = bullish（不套兜底 ≠ 没有立场）。
        assert out["stance"] == "bullish", (rating, out)


def test_中性且无数字上限_套中性兜底上限():
    """🔴 2026-12-01（用户拍板 §二.2）：TA **中性/持有** + **解析不出数字**
    ⇒ 套**中性兜底上限**（`neutral_stance_cap`）⇒ **不许**回退 `base_cap = 0.80`。

    11-30 实盘批次实测：TA 评级从 `Underweight` 翻成 `Hold`
    ⇒ 旧口径判 `not_a_target` ⇒ 权益上限**从 0.35 直跳 0.80**（22.9% → 78.66%）。
    """
    for rating in ("Hold", "Neutral", "持有", "中性"):
        out = F._resolve_ta_equity_cap(
            {"available": True, "post_trade": {}, "rating": rating})
        assert out["reason"] == "neutral_stance_cap", (rating, out)
        #: 单一事实源 = `final_rebalance_plan._NEUTRAL_STANCE_EQUITY_CAP`（不许写死 0.48）。
        assert abs(float(out["pct"]) - float(F._NEUTRAL_STANCE_EQUITY_CAP)) < 1e-12, (rating, out)
        assert out["stance"] == "neutral", (rating, out)
        assert out["evidence"], (rating, out)


def test_中性兜底上限_不许落回看空档或硬上限():
    """🔴 2026-12-01（用户拍板 §二.2）：中性兜底上限**独立**于看空档（35%）
    ⇒ **不许**被压回 35%（会把用户拍板的 48% 直接压掉）
    ⇒ 也**不许**回退 0.80 的陡峭跳变。
    """
    cap = float(F._NEUTRAL_STANCE_EQUITY_CAP)
    assert abs(cap - float(C.MACRO_DERISK_EQUITY_CAP_MAX)) > 1e-12, cap
    assert abs(cap - float(F._EQUITY_CAP)) > 1e-12, cap


def test_没有TA决策_不套兜底():
    out = F._resolve_ta_equity_cap({"available": False, "post_trade": {}})
    assert out["reason"] == "no_ta_advice", out
    assert out["pct"] is None, out
    # 🔴 2026-12-01：没有决策 ⇒ 立场无从判断 ⇒ `unknown`（**不套**任何兜底）。
    assert out["stance"] == "unknown", out


def test_中性且给了数字_走正常口径但立场仍披露():
    """🔴 2026-12-01（用户拍板 §二.2）：中性**给出了**数字上限 ⇒ 走**正常口径**
    （`accepted`）⇒ **不套**中性兜底；但**立场仍必须**如实披露为 `neutral`
    （否则中性会被「宏观避险带」压回 0.35）。
    """
    out = F._resolve_ta_equity_cap(
        {"available": True, "post_trade": {"equity_target_pct": 30.0},
         "rating": "Hold"})
    assert out["reason"] == "accepted", out
    assert abs(float(out["pct"]) - 0.30) < 1e-12, out
    assert out["stance"] == "neutral", out


def test_中性且数字高于规则层硬上限_走正常口径_立场仍披露():
    """🔴 2026-12-01（用户拍板 §二.2）：数字 ≥ 规则层硬上限 ⇒ `at_or_above_base_cap`
    （规则层**忽略**该建议）⇒ 理由不是兜底；但**立场仍必须**披露为 `neutral`。
    """
    out = F._resolve_ta_equity_cap(
        {"available": True, "post_trade": {"equity_target_pct": 90.0},
         "rating": "Hold"})
    assert out["reason"] == "at_or_above_base_cap", out
    assert out["stance"] == "neutral", out


def test_决策件Action行看空_也套兜底(tmp_path):
    f = Path(tmp_path) / "decision.md"
    f.write_text(_DECISION_SELL_NO_PCT, encoding="utf-8")
    out = F._resolve_ta_equity_cap(
        {"available": True, "post_trade": {}, "source_file": str(f)})
    assert out["reason"] == "bearish_fallback_cap", out
    assert abs(float(out["pct"]) - float(C.MACRO_DERISK_EQUITY_CAP_MAX)) < 1e-12, out


def test_真实决策件_抽到评级且无数字上限():
    raw = llm_final.extract_final_decision(_DECISION_SELL_NO_PCT)
    assert raw.get("available"), raw
    assert (raw.get("rating") or "").strip().lower() == "sell", raw
    out = F._resolve_ta_equity_cap(raw)
    assert out["reason"] == "bearish_fallback_cap", out


# ───────────────────────── ①b 宏观避险带层 ─────────────────────────
def test_中性立场_不参与宏观避险带():
    """🔴 2026-12-01（用户拍板 §二.2）：中性/持有 ⇒ **不参与**「宏观避险带」
    （带的语义 = 「**看空/避险时**把上限压进 25%~35%」⇒ Hold 不是避险）
    ⇒ 生效上限 = `min(base_cap, ta_pct, 48%)` ⇒ **不许**被压回 `MACRO_DERISK_EQUITY_CAP_MAX`。
    """
    base_cap = 0.80
    ta_pct = 0.50
    eff, info = F._apply_macro_derisk_band(ta_pct, base_cap, ta_stance="neutral")
    assert info["reason"] == "neutral_stance_kept", info
    assert info["applied"] is False, info
    expected = min(base_cap, ta_pct, float(F._NEUTRAL_STANCE_EQUITY_CAP))
    assert abs(float(eff) - expected) < 1e-12, (eff, info)
    #: 🔴 不许被压回看空档 35%（否则用户的 48% 拍板直接失效）。
    assert float(eff) > float(C.MACRO_DERISK_EQUITY_CAP_MAX) + 1e-12, (eff, info)


def test_中性立场_TA给得更严_保留TA的值():
    """🔴 2026-12-01（用户拍板 §二.2）：中性立场下 TA 给了**更严**的数字（< 48%）
    ⇒ **保留 TA 的值**（只许压降、绝不抬高）⇒ 生效上限 = `min(base_cap, ta_pct, 48%)`。
    """
    base_cap = 0.80
    ta_pct = 0.30
    eff, info = F._apply_macro_derisk_band(ta_pct, base_cap, ta_stance="neutral")
    assert info["reason"] == "neutral_stance_kept", info
    assert info["applied"] is False, info
    assert abs(float(eff) - ta_pct) < 1e-12, (eff, info)


def test_中性立场且无TA数字_取中性兜底上限():
    """🔴 2026-12-01（用户拍板 §二.2）：中性立场 + 没有可采纳的 TA 数字
    ⇒ 生效上限 = `min(base_cap, 48%)` ⇒ **不许**回退 `base_cap = 0.80`。
    """
    base_cap = 0.80
    eff, info = F._apply_macro_derisk_band(None, base_cap, ta_stance="neutral")
    assert info["reason"] == "neutral_stance_kept", info
    assert info["applied"] is False, info
    expected = min(base_cap, float(F._NEUTRAL_STANCE_EQUITY_CAP))
    assert abs(float(eff) - expected) < 1e-12, (eff, info)


def test_不传ta_stance_旧行为逐字不变():
    """🔴 2026-12-01（用户拍板 §二.2）：旧调用方**不传** `ta_stance`（默认 `"unknown"`）
    ⇒ 宏观避险带**照旧**把上限压进 25%~35% ⇒ 旧行为**逐字不变**。
    """
    base_cap = 0.80
    eff, info = F._apply_macro_derisk_band(0.50, base_cap)
    assert info["reason"] == "above_band_max", info
    assert info["applied"] is True, info
    assert abs(float(eff) - float(C.MACRO_DERISK_EQUITY_CAP_MAX)) < 1e-12, (eff, info)


def test_不传ta_stance且无TA数字_上限完全不变():
    """🔴 2026-12-01（用户拍板 §二.2）：旧调用方**不传** `ta_stance` 且没有 TA 数字
    ⇒ 上限**完全不变**（= `base_cap`）⇒ 旧行为**逐字不变**。
    """
    base_cap = 0.80
    eff, info = F._apply_macro_derisk_band(None, base_cap)
    assert info["reason"] == "no_ta_advice", info
    assert info["applied"] is False, info
    assert abs(float(eff) - base_cap) < 1e-12, (eff, info)


# ───────────────────────── ② 端到端 ─────────────────────────
def test_端到端_看空无数字上限_权益被压到兜底上限(tmp_path):
    plan = _plan(tmp_path, _DECISION_SELL_NO_PCT)
    scr = plan.get("ta_screening") or {}
    rec = scr.get("equity_cap_ta_recommendation") or {}
    assert rec.get("reason") == "bearish_fallback_cap", rec
    cap = float(C.MACRO_DERISK_EQUITY_CAP_MAX)
    assert abs(float(scr.get("equity_cap_effective") or 0.0) - cap) < 1e-9, scr
    total = sum(float(p.get("target_weight") or 0.0) for p in plan.get("actions") or [])
    assert total <= cap + 1e-9, f"计划权益合计 {total} 超过兜底上限 {cap}"
    assert abs(total - cap) < 1e-9, f"计划权益合计 {total}，应恰好落在 {cap}"
