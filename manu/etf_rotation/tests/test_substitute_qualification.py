#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 2026-12-01（用户拍板）：**顺延补位**的两条资格闸门（R1 最终分及格线 / R2 高重合排除）。

【为什么要有这两条闸门（11-30 执行卡 · 快照 ``snapshots/20261130_170659``）】
用户 2026-12-01 上午**逐行审**那张执行卡后拍板两条新铁律：

  ① **顺延及格线（R1）**：TA 否决 ``515450 红利低波50ETF南方``（E=0.7401）后，
     规则层为了凑满 5 只等权席位（``top_k=5``）**一路顺延**
     ⇒ 最后抓进 ``512070 证券保险ETF易方达``，而它的**最终分是负的（-0.0937）**
     ⇒ 等于**买进负分 ETF**
     ⇒ 新口径：顺延候选的**最终分必须 > 0**；不达标 ⇒ **席位轮空、留现金**。
  ② **全局黑名单 / 高重合排除（R2）**：TA 明确否决 ``512890`` / ``563020``
     （两只红利低波），紧接着顺延逻辑只比对了「不能和消费同主题」
     ⇒ **顺手把 ``159547 红利低波ETF华夏`` 补了进来**
     —— 而卡片自己的「高重合预警表」写着 ``159547`` 与被否决者的
     **成分重叠度 96%~98%** ⇒ **前门拒掉、后门买进**（否决形同虚设）
     ⇒ 新口径：顺延候选与**任一被 TA 否决标的**的**成分重叠度必须 < 0.85**。

【本文件钉什么】
  A R1：最终分 < 0 / = 0 / **算不出来** ⇒ **不许**被顺延选中；> 0 ⇒ 允许；
  B R2：与**任一**被否决者的成分重叠度 ≥ 0.85 ⇒ 排除
     （含「**不是被替换的那一只**、而是别的被否决者」这个真实场景）；< 0.85 ⇒ 允许；
  C 既有行为不回归：同族仍跳过 / 重合度数据不可得 ⇒ **不强行补** /
     ``no_substitute_reason`` 非空 / ``substituted_for`` 指向被否决代码；
  D ``no_substitute_reason`` 的**合格条件清单**必须列出这两条新条件；
  E **变异反证 ×2**（R1 / R2 各一）：把闸门停用 ⇒ 对应用例必须**转红**；
  F 端到端：负分候选 + 高重合候选 ⇒ **席位轮空留现金**，权益不被拉满。

【口径边界（不许越界）】
  🔴 两条闸门**只作用于「顺延补位」** ⇒ 规则层**直接入选**的标的**不受**约束；
  🔴 **不许**改规则层自身的选股 / 打分 / 权重逻辑 ⇒ 本文件只测 ``apply_ta_screening``；
  🔴 阈值常量落 ``final_rebalance_plan.py``（**不许**进 ``config.py``）。

【夹具说明】
  重合度用**合成 pair 列表**喂给 ``overlap_mod.compute_overlap_pairs``
  （monkeypatch）⇒ **不依赖服务器产物、不依赖网络**，且能精确控制
  「候选 vs 被否决者」的成分重叠度（真实链路上这一步算的是 ``weight_overlap``）。
  ``rule_conflict`` 按规则层现役判据派生（重叠 ≥ 0.90）⇒ 被否决者与候选之间
  **确实是冲突对** ⇒ 正好复现「前门只比已入选集合、后门买进高重合品」的漏洞形态。
"""

from __future__ import annotations

import sys
from pathlib import Path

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
#:   ① `515450` / `515650` = 规则层**直接入选**（⇒ **不受** R1/R2 约束）；
#:   ② `512890` / `563020` = 被 TA 否决的候选（`selected=False` ⇒ 不进顺延池）；
#:   ③ `512070` = 顺延候选，**最终分是负的**（11-30 实测值 -0.0937）；
#:   ④ `159547` = 顺延候选，最终分为正，但与**被否决的 512890** 成分重叠 97%
#:      （🔴 它的 `theme_id` 与被否决者的**不同** ⇒ 旧口径的「同族替换纪律」抓不到
#:      ⇒ 只有 R2 的成分重叠度能抓 ⇒ 正是用户拍板的那个漏洞形态）；
#:   ⑤ `159915` = 顺延候选，最终分为正、重叠度低 ⇒ **合格**（正例）；
#:   ⑥ `515460` = 顺延候选，**与被替换的那一只同族**（`theme_id` 相同）
#:      ⇒ 老口径的「同族替换纪律」必须继续拦下它（既有行为不回归）。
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
    {"code": "512070", "name": "证券保险ETF易方达", "final_score": -0.0937,
     "theme_id": "证券保险", "selected": False, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    {"code": "159547", "name": "红利低波ETF华夏", "final_score": 0.62,
     "theme_id": "红利低波C", "selected": False, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    {"code": "159915", "name": "创业板ETF易方达", "final_score": 0.45,
     "theme_id": "创业板", "selected": False, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    {"code": "515460", "name": "红利低波ETF华夏", "final_score": 0.40,
     "theme_id": "红利低波50", "selected": False, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
]

#: 合成成分重叠度（``(a, b, weight_overlap)``）：**只给用得上的对**，其余查无 ⇒ 按 0 处理。
#:   🔴 `159547` vs `512890` = **0.97** ⇒ ≥ 0.85 ⇒ R2 必须排除它。
#:   🔴 `159915` vs 全体被否决者 ≤ 0.04 ⇒ R2 放行。
_OVERLAP_SPEC = [
    ("159547", "512890", 0.97),
    ("159547", "563020", 0.96),
    ("159547", "515450", 0.10),
    ("159547", "515650", 0.05),
    ("512070", "515450", 0.08),
    ("512070", "515650", 0.04),
    ("512070", "512890", 0.06),
    ("512070", "563020", 0.05),
    ("159915", "515450", 0.03),
    ("159915", "515650", 0.02),
    ("159915", "512890", 0.04),
    ("159915", "563020", 0.03),
    ("515460", "515450", 0.11),
    ("515460", "515650", 0.02),
    ("515460", "512890", 0.09),
    ("515460", "563020", 0.08),
]

#: 规则层现役冲突判据（重叠 ≥ 0.90）⇒ 合成 pair 的 `rule_conflict` 由此派生
_RULE_CONFLICT_OVERLAP = 0.90


def _fake_overlap_pairs(spec):
    """按 ``spec`` 造出 `compute_overlap_pairs` 的返回值（字段与真实实现同构）。"""
    out = []
    for a, b, ov in spec:
        out.append({
            "a": a, "b": b,
            "a_name": "", "b_name": "",
            "weight_overlap": float(ov),
            "corr120": 0.0,
            "theme_a": a, "theme_b": b,
            "same_theme": False,
            "rule_conflict": float(ov) >= _RULE_CONFLICT_OVERLAP,
            "screen_flag": False,
        })
    return out


#: 背景候选（**永远保留**）：规则层直接入选的 2 只 + 被 TA 否决的 2 只
#:    ⇒ 它们的 ``theme_id`` 是「同族替换纪律」的判据来源 ⇒ 裁剪顺延池时**不许**裁掉。
_BASE_CODES = ("515450", "515650", "512890", "563020")


def _only(*codes):
    """候选池裁剪：只留「背景候选 + 指定的顺延候选」（顺序按 `_CANDIDATES` 原序）。

    🔴 背景候选**必须保留** ⇒ 否则 `_theme_of()` 拿不到已入选 / 被否决者的族
    ⇒ 「同族替换纪律」会**假阴性**（同族候选被放行）⇒ 测的就不是真口径了。
    """
    keep = set(_BASE_CODES) | set(codes)
    return [c for c in _CANDIDATES if c["code"] in keep]


def _screen(monkeypatch, *, candidates=None, rejections=None, actions=None,
            spec=None, holdings="__object__", **kw):
    """跑一次 `apply_ta_screening`（重合度用合成 pair 喂 ⇒ 不依赖服务器产物）。

    参数
    ----
    ``candidates`` : 候选池（默认全量 `_CANDIDATES`）
    ``spec``       : 合成重叠度（默认 `_OVERLAP_SPEC`）
    ``holdings``   : ``"__object__"`` ⇒ 非 None（重合度数据**可得**）；
                     ``None`` ⇒ 重合度数据**不可得**（fail-closed 场景）
    """
    pairs = _fake_overlap_pairs(_OVERLAP_SPEC if spec is None else spec)
    monkeypatch.setattr(F.overlap_mod, "compute_overlap_pairs",
                        lambda **kw: [dict(p) for p in pairs])
    cands = _CANDIDATES if candidates is None else candidates
    acts = _ACTIONS if actions is None else actions
    rejs = _REJECTIONS if rejections is None else rejections
    hold = object() if holdings == "__object__" else holdings
    codes = {c["code"] for c in cands} | {r["code"] for r in rejs}
    names = {c["code"]: c["name"] for c in cands}
    for r in rejs:
        names.setdefault(r["code"], r.get("name", ""))
    return F.apply_ta_screening(
        actions=acts,
        candidates=cands,
        rejections=rejs,
        held_codes=[],
        current_weights={},
        holdings=hold,
        prices=None,
        asof=_ASOF,
        names=names,
        equity_cap=0.8,
        universe_codes=set(codes),
        official_names=names,
        **kw,
    )


def _subs(out):
    """顺延记录里的代码列表。"""
    return [str(s.get("code")) for s in (out["ta_screening"].get("substituted") or [])]


# ══════════════════════════════════════════════════════════════════════════
# A · R1：顺延及格线（最终分必须 > 0）
# ══════════════════════════════════════════════════════════════════════════
def test_R1_最终分为负_顺延候选不许被选中(monkeypatch):
    """11-30 实测：512070 最终分 **-0.0937** ⇒ **不许**被顺延选中（席位轮空）。"""
    out = _screen(monkeypatch, candidates=_only("512070"))
    assert _subs(out) == [], out["ta_screening"]
    assert out["ta_screening"]["no_substitute_reason"], "不补位必须写明原因"


def test_R1_最终分等于零_顺延候选不许被选中(monkeypatch):
    """最终分 **恰为 0** ⇒ 「必须严格大于 0」⇒ **不许**买。"""
    cands = [dict(c, final_score=0.0) for c in _only("512070")]
    out = _screen(monkeypatch, candidates=cands)
    assert _subs(out) == [], out["ta_screening"]


def test_R1_最终分算不出来_顺延候选不许被选中(monkeypatch):
    """``final_score`` 为 ``None``（算不出来）⇒ **fail-closed** ⇒ 不许买。"""
    cands = [dict(c, final_score=None) for c in _only("512070")]
    out = _screen(monkeypatch, candidates=cands)
    assert _subs(out) == [], out["ta_screening"]


def test_R1_最终分为正_允许被选中(monkeypatch):
    """最终分 > 0 且其余闸门都过 ⇒ 允许顺延补位（**正向对照**，不许把闸门写死）。"""
    out = _screen(monkeypatch, candidates=_only("159915"))
    assert _subs(out) == ["159915"], out["ta_screening"]


def test_R1_只作用于顺延补位_规则层直接入选的不受影响(monkeypatch):
    """🔴 边界：R1 **不许**波及规则层**直接入选**的标的（515450 最终分为正 ⇒ 不动）。"""
    out = _screen(monkeypatch, candidates=_only("512070"))
    rows = {str(a.get("code")): a for a in out["actions"]}
    assert "515450" not in rows, "被 TA 否决者不得留在动作表里"
    assert "515650" in rows, "规则层直接入选的标的必须原样保留"


# ══════════════════════════════════════════════════════════════════════════
# B · R2：全局黑名单 / 高重合排除（成分重叠度 ≥ 0.85 ⇒ 排除）
# ══════════════════════════════════════════════════════════════════════════
def test_R2_与另一只被否决标的重叠超阈值_顺延候选被排除(monkeypatch):
    """🔴 **真实场景**：159547 不是和「被替换的那一只（515450）」高重合，
    而是和**另一只被否决者（512890）** 重叠 **97%** ⇒ **必须排除**。

    ⚠️ 老口径只比对「已入选集合」⇒ 这一对**根本不会被看到** ⇒ 只能靠 R2 拦。
    """
    out = _screen(monkeypatch, candidates=_only("159547"))
    assert _subs(out) == [], out["ta_screening"]
    reason = out["ta_screening"]["no_substitute_reason"] or ""
    assert reason, "不补位必须写明原因"
    assert "512890" in reason, f"必须点名是哪只被否决者挡住了：{reason}"


def test_R2_与被替换的那一只也高重合_顺延候选被排除(monkeypatch):
    """与**被替换的那一只**（515450）重叠 ≥ 0.85 ⇒ 同样排除（全体被否决者一视同仁）。"""
    spec = [("159547", "515450", 0.90), ("159547", "512890", 0.05)]
    out = _screen(monkeypatch, candidates=_only("159547"), spec=spec)
    assert _subs(out) == [], out["ta_screening"]


def test_R2_重叠恰好等于阈值_顺延候选被排除(monkeypatch):
    """边界：重叠度 **恰好 0.85** ⇒ 「≥ 0.85 ⇒ 排除」⇒ 排除。"""
    spec = [("159547", "512890", 0.85), ("159547", "563020", 0.10)]
    out = _screen(monkeypatch, candidates=_only("159547"), spec=spec)
    assert _subs(out) == [], out["ta_screening"]


def test_R2_重叠低于阈值_允许被选中(monkeypatch):
    """重叠度 **0.80 < 0.85** ⇒ **允许**（R2 不许变成「一刀切全拦」）。"""
    spec = [("159547", "512890", 0.80), ("159547", "563020", 0.10)]
    out = _screen(monkeypatch, candidates=_only("159547"), spec=spec)
    assert _subs(out) == ["159547"], out["ta_screening"]


def test_R2_同族仍由替换纪律管_不重复实现同族判定(monkeypatch):
    """🔴 口径边界：R2 **只管成分重叠度**；**同族**由老口径的「同族替换纪律」管
    （⇒ 515460 与被替换的 515450 同族 ⇒ 被老口径拦下，重叠度再低也不行）。"""
    out = _screen(monkeypatch, candidates=_only("515460"))
    assert _subs(out) == [], out["ta_screening"]
    reason = out["ta_screening"]["no_substitute_reason"] or ""
    assert "不同族" in reason or "替换纪律" in reason, reason


# ══════════════════════════════════════════════════════════════════════════
# C · 既有行为不回归
# ══════════════════════════════════════════════════════════════════════════
def test_不回归_同族替换纪律仍然生效(monkeypatch):
    """同族 ⇒ 跳过（`max_per_theme=0` 也不放开 —— 既有口径不许被本次改动带偏）。"""
    out = _screen(monkeypatch, candidates=_only("515460"))
    assert _subs(out) == [], out["ta_screening"]


def test_不回归_重合度数据不可得不强行补(monkeypatch):
    """`holdings=None` ⇒ 重合度数据不可得 ⇒ **不强行补**（宁缺毋滥，fail-closed）。"""
    out = _screen(monkeypatch, candidates=_only("159915"), holdings=None)
    assert _subs(out) == [], out["ta_screening"]
    reason = out["ta_screening"]["no_substitute_reason"] or ""
    assert reason, "不补位必须写明原因"
    assert "成分权重数据不可得" in reason, reason


def test_不回归_no_substitute_reason非空(monkeypatch):
    """没有合格顺延者 ⇒ `no_substitute_reason` **必须非空**（不许静默留空）。"""
    out = _screen(monkeypatch, candidates=_only("512070"))
    assert not (out["ta_screening"].get("substituted") or [])
    assert out["ta_screening"]["no_substitute_reason"], out["ta_screening"]


def test_不回归_substituted_for指向被否决代码(monkeypatch):
    """顺延者 ⇒ `substituted_for` **必须**指向被否决代码（探针 A4 钉死的口径）。"""
    out = _screen(monkeypatch, candidates=_only("159915"))
    subs = out["ta_screening"]["substituted"]
    assert subs, out["ta_screening"]
    assert all(str(s.get("substituted_for")) == "515450" for s in subs), subs


def test_不回归_顺延者权重等于被否决者权重(monkeypatch):
    """顺延者的目标权重 = 被否决者的目标权重（等权口径不变）。"""
    out = _screen(monkeypatch, candidates=_only("159915"))
    rows = {str(a.get("code")): a for a in out["actions"]}
    assert "159915" in rows, out["actions"]
    assert abs(float(rows["159915"].get("target_weight") or 0.0) - 0.2) < 1e-9, rows


# ══════════════════════════════════════════════════════════════════════════
# D · 合格条件清单必须列出两条新条件
# ══════════════════════════════════════════════════════════════════════════
def test_合格条件清单必须列出R1与R2(monkeypatch):
    """`no_substitute_reason` 的「合格条件」清单必须**写明**这两条新口径
    （⇒ 审计看得见「为什么没人补位」）。"""
    out = _screen(monkeypatch, candidates=_only("512070"))
    reason = out["ta_screening"]["no_substitute_reason"] or ""
    assert "最终分" in reason, reason
    assert "及格线" in reason, reason
    assert "重叠度" in reason, reason
    assert "被 TA 否决" in reason, reason


# ══════════════════════════════════════════════════════════════════════════
# E · 变异反证（把生产代码改坏 ⇒ 对应用例必须转红）
# ══════════════════════════════════════════════════════════════════════════
def test_变异反证_去掉R1判据_负分与零分用例必须转红(monkeypatch):
    """🔴 变异：把 R1 闸门停用（``_SUBSTITUTE_MIN_FINAL_SCORE = None``）。

    ⇒ 负分（-0.0937）/ 零分 / 算不出来 三种候选**都会被选中**
    ⇒ 上面 A 组的三条用例**必须转红** ⇒ 本用例断言「变异体确实翻脸」
    （若有人把生产代码里的 R1 判据**删掉**（常量还在、判据没了），
    本用例同样转红 ⇒ 断言有牙）。
    """
    monkeypatch.setattr(F, "_SUBSTITUTE_MIN_FINAL_SCORE", None)
    neg = _screen(monkeypatch, candidates=_only("512070"))
    assert _subs(neg) == ["512070"], "R1 停用后负分候选必须会被选中（否则 R1 判据被删了）"
    zero = _screen(monkeypatch,
                   candidates=[dict(c, final_score=0.0) for c in _only("512070")])
    assert _subs(zero) == ["512070"], "R1 停用后零分候选必须会被选中"
    unknown = _screen(monkeypatch,
                       candidates=[dict(c, final_score=None) for c in _only("512070")])
    assert _subs(unknown) == ["512070"], "R1 停用后「算不出来」的候选必须会被选中"


def test_变异反证_去掉R2判据_高重合用例必须转红(monkeypatch):
    """🔴 变异：把 R2 闸门停用（``_SUBSTITUTE_REJECTED_OVERLAP_THRESH = None``）。

    ⇒ 与被否决者重叠 97% 的 159547 **会被选中**
    ⇒ B 组「高重合必须排除」那条**必须转红** ⇒ 断言有牙。
    """
    monkeypatch.setattr(F, "_SUBSTITUTE_REJECTED_OVERLAP_THRESH", None)
    out = _screen(monkeypatch, candidates=_only("159547"))
    assert _subs(out) == ["159547"], "R2 停用后高重合候选必须会被选中（否则 R2 判据被删了）"


# ══════════════════════════════════════════════════════════════════════════
# F · 端到端：负分候选 + 高重合候选 ⇒ 席位轮空、留现金、权益不被拉满
# ══════════════════════════════════════════════════════════════════════════
def test_端到端_负分与高重合候选都不可用_席位轮空留现金(monkeypatch):
    """🔴 复现 11-30 执行卡：TA 否决 515450（占 20% 席位）⇒ 缺一个替补；
    顺延池里只有「负分候选 512070」与「高重合候选 159547」⇒ **两个都不许买**
    ⇒ **席位轮空、留现金** ⇒ 权益 = 20%（**不被拉满**到 40%）。"""
    out = _screen(monkeypatch, candidates=_only("512070", "159547"))
    scr = out["ta_screening"]
    assert _subs(out) == [], scr
    assert scr["no_substitute_reason"], scr
    rows = {str(a.get("code")): a for a in out["actions"]}
    assert "515450" not in rows, "被否决者不得留在动作表里（剔除 ≠ 权重 0）"
    total = sum(float(a.get("target_weight") or 0.0) for a in out["actions"])
    assert abs(total - 0.2) < 1e-9, f"权益合计 {total}，应当只剩 1 席 20%（席位轮空）"
    assert total < 0.4 - 1e-9, f"权益合计 {total} ⇒ 权益被拉满了（顺延买进了不该买的）"
