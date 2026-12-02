#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 2026-12-01（用户拍板）：**R2 高重合排除必须 fail-closed**（成分数据缺失 ⇒ 不许买）。

【病根（真实漏洞 · 「前门拒掉、后门买进」）】
规则层铁律 §十四.164 铁律二：**重合度数据不可得 ⇒ 必须 fail-closed（不许买）**。
但 R2 闸门（`final_rebalance_plan._sub_rejected_overlap_ok`）原先只读
`rejected_overlap[(候选, 被否决者)]`，而那个值来自
`overlap.compute_overlap_pairs` ⇒ `engine.filters._weight_overlap` 在**任一侧权重图为空**时
**返回 `0.0`** ⇒ 「**查不到**」与「**真的不重合**」**不可区分**
⇒ R2 看到 `0.0 < 0.85` ⇒ **放行** ⇒ 候选被买进来。

🔴 `overlap_ready` 只看**整份快照**在不在 ⇒ **察觉不到「某一只 ETF 没有成分行」**
⇒ 这就是「R2 明明在岗、却把查不到当成不重合」的漏网形态
（真例 11-30：159547 与 512890/563020 实测 96%~98% 重合，
  但只要 159547 在成分快照里没有成分行 ⇒ 重合度被算成 0.0 ⇒ 顺延把它买了进来）。

【修法（单一事实源 = `overlap.py`）】
`overlap.compute_overlap_pairs` 每对多给一个 `weight_overlap_ready`
（两侧成分行**齐不齐**）⇒ 规则层据此 **fail-closed**：
**成分数据缺失 ⇒ 重合度核验不了 ⇒ 明确拒（不许买）**，理由写「成分数据缺失」，
**不许**写成「重合度 0」。

【本文件钉什么】
  ① 候选**自己**没有成分行 ⇒ **不许**被顺延买进（真实漏洞形态）；
  ② 被 TA 否决的**对方**没有成分行 ⇒ **不许**被顺延买进；
  ③ **真**高重合（两侧成分齐全、重叠 96%）⇒ 仍按**既有理由**排除（不许回归）；
  ④ **真**低重合（两侧成分齐全、重叠 0%）⇒ 仍**允许**顺延（R2 不许变成「一刀切」）；
  ⑤ **整份快照缺失** ⇒ 行为**逐字不变**（既有的「不强行补」闸门照旧生效）；
  ⑥ `overlap.py` 的就绪标记本身（缺 ⇒ False / 齐 ⇒ True / 老返回键一个不许少）；
  ⑦ **变异反证 ×2**：把就绪标记抹掉（= 修复前的行为）⇒ 缺口**必须重新打开**；
     把权重图整个清空 ⇒ **所有**候选都不许买（fail-closed）。

【口径边界（不许越界）】
  🔴 **只测**「顺延补位」这条路径（R2）；规则层自身的选股 / 打分 / 权重逻辑**不许动**；
  🔴 重合度公式、阈值（0.85）、规则层冲突对语义**一律不许改**；
  🔴 阈值常量落在 `final_rebalance_plan.py`（**不许**进 `config.py`）。

【夹具说明】
  与 `test_substitute_qualification.py` **同一套宇宙**（同样的代码、同样的角色），
  差别只有一个：**重合度用真实的 `compute_overlap_pairs` + 合成成分权重表算**
  （而不是喂合成 pair 列表）⇒ 才能真正暴露「某一只 ETF 没有成分行」这个洞。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import final_rebalance_plan as F  # noqa: E402

_ASOF = "2026-12-01"

#: 规则层席位（合成）：2 席各 20%（权益合计 40%）
_ACTIONS = [
    {"code": "515450", "name": "红利低波50ETF南方", "action": "买入",
     "target_weight": 0.2, "current_weight": 0.0},
    {"code": "515650", "name": "消费50ETF富国", "action": "买入",
     "target_weight": 0.2, "current_weight": 0.0},
]

#: TA 一票否决（合成）：
#:   ① `515450` = **被替换的那一只**（占着 20% 席位 ⇒ 缺一个替补）；
#:   ② `512890` / `563020` = 两只红利低波（**只被否决、没占席位** ⇒ 不进顺延池，
#:      但**必须**进 R2 的「被否决全体」）。
_REJECTIONS = [
    {"code": "515450", "name": "红利低波50ETF南方",
     "reason": "红利低波拥挤", "source_section": "六、最终交易决定"},
    {"code": "512890", "name": "红利低波ETF华泰柏瑞",
     "reason": "与已选红利低波高度同质", "source_section": "六、最终交易决定"},
    {"code": "563020", "name": "红利低波ETF易方达",
     "reason": "与已选红利低波高度同质", "source_section": "六、最终交易决定"},
]

#: 候选池（合成）：
#:   ① `515450` / `515650` = 规则层**直接入选**（⇒ **不受** R2 约束）；
#:   ② `512890` / `563020` = 被 TA 否决的候选（`selected=False` ⇒ 不进顺延池）；
#:   ③ `159547` = 顺延候选，最终分为正，与**被否决的 512890/563020** 成分重叠 **96%**
#:      （🔴 它的 `theme_id` 与被否决者的**不同** ⇒ 「同族替换纪律」抓不到
#:      ⇒ 只有 R2 的成分重叠度能抓）；
#:   ④ `159915` = 顺延候选，最终分为正、与全体被否决者**不重合** ⇒ **合格**（正例）。
_CANDIDATES = [
    {"code": "515450", "name": "红利低波50ETF南方", "final_score": 0.7401,
     "theme_id": "红利低波50", "selected": True, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    {"code": "515650", "name": "消费50ETF富国", "final_score": 0.51,
     "theme_id": "消费", "selected": True, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    {"code": "512890", "name": "红利低波ETF华泰柏瑞", "final_score": 0.30,
     "theme_id": "红利低波A", "selected": False, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    {"code": "563020", "name": "红利低波ETF易方达", "final_score": 0.28,
     "theme_id": "红利低波B", "selected": False, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    {"code": "159547", "name": "红利低波ETF华夏", "final_score": 0.62,
     "theme_id": "红利低波C", "selected": False, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    {"code": "159915", "name": "创业板ETF易方达", "final_score": 0.45,
     "theme_id": "创业板", "selected": False, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
]

#: 🔴 合成成分权重表（**真实**喂给 `compute_overlap_pairs` ⇒ 重合度是真算出来的）：
#:   * `512890` / `563020` = 同一篮子（600010/600011/600012）；
#:   * `159547` = 同一篮子 + 一只小仓位（600013）⇒ 与它俩的重合度 = **96%**（≥ 0.85 ⇒ R2 排除）；
#:   * `159915` = 完全另一篮子 ⇒ 与谁都不重合；
#:   * `515450` / `515650` = 已入选的两只 ⇒ 与顺延候选**不重合**（不触发规则层冲突对）。
_HOLDINGS_ROWS = [
    {"etf_code": "515450", "stock_code": "600000", "weight_pct": 50.0},
    {"etf_code": "515450", "stock_code": "600001", "weight_pct": 50.0},
    {"etf_code": "515650", "stock_code": "600002", "weight_pct": 100.0},
    {"etf_code": "512890", "stock_code": "600010", "weight_pct": 50.0},
    {"etf_code": "512890", "stock_code": "600011", "weight_pct": 30.0},
    {"etf_code": "512890", "stock_code": "600012", "weight_pct": 20.0},
    {"etf_code": "563020", "stock_code": "600010", "weight_pct": 50.0},
    {"etf_code": "563020", "stock_code": "600011", "weight_pct": 30.0},
    {"etf_code": "563020", "stock_code": "600012", "weight_pct": 20.0},
    {"etf_code": "159547", "stock_code": "600010", "weight_pct": 48.0},
    {"etf_code": "159547", "stock_code": "600011", "weight_pct": 30.0},
    {"etf_code": "159547", "stock_code": "600012", "weight_pct": 18.0},
    {"etf_code": "159547", "stock_code": "600013", "weight_pct": 4.0},
    {"etf_code": "159915", "stock_code": "600020", "weight_pct": 100.0},
]

#: 背景候选（**永远保留**）：规则层直接入选的 2 只 + 被 TA 否决的 2 只
#:    ⇒ 它们的 ``theme_id`` 是「同族替换纪律」的判据来源 ⇒ 裁剪顺延池时**不许**裁掉。
_BASE_CODES = ("515450", "515650", "512890", "563020")


def _holdings(*drop_codes: str) -> pd.DataFrame:
    """合成成分权重表；``drop_codes`` 里的 ETF **没有成分行**（= 成分数据缺失）。"""
    rows = [r for r in _HOLDINGS_ROWS if r["etf_code"] not in set(drop_codes)]
    return pd.DataFrame(rows, columns=["etf_code", "stock_code", "weight_pct"])


def _only(*codes):
    """候选池裁剪：只留「背景候选 + 指定的顺延候选」（顺序按 `_CANDIDATES` 原序）。"""
    keep = set(_BASE_CODES) | set(codes)
    return [c for c in _CANDIDATES if c["code"] in keep]


def _screen(candidates=None, holdings="__default__"):
    """跑一次 `apply_ta_screening`（**用真实的 `compute_overlap_pairs`**）。"""
    cands = _CANDIDATES if candidates is None else candidates
    hold = _holdings() if isinstance(holdings, str) else holdings
    codes = {c["code"] for c in cands} | {r["code"] for r in _REJECTIONS}
    names = {c["code"]: c["name"] for c in cands}
    for r in _REJECTIONS:
        names.setdefault(r["code"], r.get("name", ""))
    return F.apply_ta_screening(
        actions=[dict(a) for a in _ACTIONS],
        candidates=[dict(c) for c in cands],
        rejections=[dict(r) for r in _REJECTIONS],
        held_codes=[],
        current_weights={},
        holdings=hold,
        prices=None,
        asof=_ASOF,
        names=names,
        equity_cap=0.8,
        universe_codes=set(codes),
        official_names=names,
    )


def _subs(out):
    """顺延记录里的代码列表。"""
    return [str(s.get("code")) for s in (out["ta_screening"].get("substituted") or [])]


def _reason(out):
    """不补位的原因（合格条件清单 + 被闸门挡下的候选）。"""
    return out["ta_screening"].get("no_substitute_reason") or ""


# ══════════════════════════════════════════════════════════════════════════
# ① 候选**自己**没有成分行 ⇒ 不许被顺延买进（真实漏洞形态）
# ══════════════════════════════════════════════════════════════════════════
def test_候选自己成分数据缺失_不许被顺延买进():
    """🔴 真实漏洞：`159547` 在成分快照里**没有成分行**
    ⇒ 与被否决者的重合度算出来是 `0.0` ⇒ 老口径以为「不重合」⇒ **把它买了进来**
    ⇒ 现在必须 **fail-closed**：核验不了 ⇒ **不许买**。"""
    out = _screen(candidates=_only("159547"), holdings=_holdings("159547"))
    assert _subs(out) == [], out["ta_screening"]
    reason = _reason(out)
    assert reason, "不补位必须写明原因"
    assert "159547" in reason, reason
    assert "成分数据缺失" in reason, reason
    assert "无法核验" in reason, reason
    #: 🔴 理由**不许**写成「重合度 0」（那是老口径的病根：把「查不到」说成「不重合」）
    assert "重叠度 0%" not in reason, reason


# ══════════════════════════════════════════════════════════════════════════
# ② 被否决的**对方**没有成分行 ⇒ 不许被顺延买进
# ══════════════════════════════════════════════════════════════════════════
def test_被否决者成分数据缺失_不许被顺延买进():
    """🔴 反过来的形态：候选 `159547` 成分齐全，但被 TA 否决的 `512890`/`563020`
    **没有成分行** ⇒ 这一对的重合度**核验不了** ⇒ 同样必须 fail-closed。"""
    out = _screen(candidates=_only("159547"),
                  holdings=_holdings("512890", "563020"))
    assert _subs(out) == [], out["ta_screening"]
    reason = _reason(out)
    assert "成分数据缺失" in reason, reason
    assert "无法核验" in reason, reason
    assert "512890" in reason, f"必须点名是哪只被否决者挡住了：{reason}"


# ══════════════════════════════════════════════════════════════════════════
# ③ 真高重合 ⇒ 仍按**既有理由**排除（不许回归）
# ══════════════════════════════════════════════════════════════════════════
def test_真实高重合_仍被R2排除且理由不变():
    """两侧成分齐全、重合度 **96%** ≥ 0.85 ⇒ 排除
    ⇒ 理由必须仍是**既有口径**（「成分重叠度 96% ≥ 85%」）
    ⇒ **不许**被新分支改写成「成分数据缺失」（数据是齐的）。"""
    out = _screen(candidates=_only("159547"))
    assert _subs(out) == [], out["ta_screening"]
    reason = _reason(out)
    assert "成分重叠度 96%" in reason, reason
    assert "高重合排除" in reason, reason
    assert "成分数据缺失" not in reason, reason


# ══════════════════════════════════════════════════════════════════════════
# ④ 真低重合 ⇒ 仍允许（R2 不许变成「一刀切全拦」）
# ══════════════════════════════════════════════════════════════════════════
def test_真实低重合_仍被允许顺延():
    """`159915` 与全体被否决者**不重合**（两侧成分齐全）⇒ 允许顺延补位。"""
    out = _screen(candidates=_only("159915"))
    assert _subs(out) == ["159915"], out["ta_screening"]


# ══════════════════════════════════════════════════════════════════════════
# ⑤ 整份快照缺失 ⇒ 既有行为逐字不变
# ══════════════════════════════════════════════════════════════════════════
def test_整份快照缺失_行为不变():
    """🔴 既有闸门（`overlap_ready=False` ⇒ 不强行补）**照旧生效**
    ⇒ 顺延池里一只都补不进来（宁缺毋滥）。"""
    out = _screen(candidates=_only("159547"), holdings=None)
    assert _subs(out) == [], out["ta_screening"]
    reason = _reason(out)
    assert "成分权重数据不可得" in reason, reason
    assert "无法核验冲突对" in reason, reason


# ══════════════════════════════════════════════════════════════════════════
# ⑥ `overlap.py` 的就绪标记本身
# ══════════════════════════════════════════════════════════════════════════
def _pair(a: str, b: str, holdings: pd.DataFrame) -> dict:
    pairs = F.overlap_mod.compute_overlap_pairs(
        holdings=holdings, prices=None, codes=[a, b], asof=_ASOF,
        names={a: "", b: ""},
    )
    assert pairs, (a, b)
    return pairs[0]


def test_成分齐全的对_就绪标记为真且重合度真算出来():
    pair = _pair("159547", "512890", _holdings())
    assert pair["weight_overlap_ready"] is True, pair
    assert abs(float(pair["weight_overlap"]) - 0.96) < 1e-9, pair


def test_成分缺失的对_就绪标记为假但重合度仍是零():
    """🔴 老口径看到的那个 `0.0`（「查不到」被当成「不重合」）必须**留在原地**当作证据
    ⇒ 靠 `weight_overlap_ready=False` 把它区分开。"""
    pair = _pair("159547", "512890", _holdings("159547"))
    assert pair["weight_overlap_ready"] is False, pair
    assert float(pair["weight_overlap"]) == 0.0, pair


def test_老返回键一个不许少():
    """🔴 既有返回键必须**原样保留**（别的调用方不许被这次修复打破）。"""
    pair = _pair("159547", "512890", _holdings())
    for key in ("a", "b", "a_name", "b_name", "weight_overlap", "corr120",
                "theme_a", "theme_b", "same_theme", "rule_conflict", "screen_flag"):
        assert key in pair, f"老返回键 {key} 不见了：{sorted(pair)}"


# ══════════════════════════════════════════════════════════════════════════
# ⑦ 变异反证（把闸门改坏 ⇒ 对应用例必须转红）
# ══════════════════════════════════════════════════════════════════════════
def test_变异反证_抹掉就绪标记_缺口必须重新打开(monkeypatch):
    """🔴 变异：把 `weight_overlap_ready` 从每对里**抹掉**（= 修复前的实现）
    ⇒ 规则层拿不到就绪标记 ⇒ 老口径复活 ⇒ **成分数据缺失的候选会被买进来**
    ⇒ 断言「变异体确实翻脸」⇒ 证明 ① 那条闸门**有牙**。"""
    _real = F.overlap_mod.compute_overlap_pairs

    def _mutated(**kw):
        return [{k: v for k, v in p.items() if k != "weight_overlap_ready"}
                for p in _real(**kw)]

    monkeypatch.setattr(F.overlap_mod, "compute_overlap_pairs", _mutated)
    out = _screen(candidates=_only("159547"), holdings=_holdings("159547"))
    assert _subs(out) == ["159547"], (
        "就绪标记被抹掉后，成分数据缺失的候选**必须**会被买进来"
        "（否则说明 ① 那条闸门没有真的起作用）")


def test_变异反证_权重图整个清空_所有候选都不许买(monkeypatch):
    """🔴 变异：把 `build_weight_map` 打成空 ⇒ 每一对都**没有成分数据**
    ⇒ 就绪标记必须全为 False ⇒ **所有**顺延候选都不许买（fail-closed）。"""
    monkeypatch.setattr(F.overlap_mod, "build_weight_map", lambda h: {})
    out = _screen(candidates=_only("159915"))
    assert _subs(out) == [], (
        "权重图空了 ⇒ 每一对都核验不了 ⇒ 必须一只都不许买（否则闸门放行了不可核验的对）")
    assert "成分数据缺失" in _reason(out), _reason(out)
