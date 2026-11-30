"""🔴 2026-11-30 新增：**否决方向**落进交付件（`extract_rejections` → `apply_ta_screening`）回归。

事故来源（2026-11-30 真机 full mode 快照 `snapshots/20261130_093425`，G-TA1c 判红）：

    真机 LLM 在**权威段落**里写「**不配置** 511990」
    ⇒ 否决侧词表（`llm_final._REJECT_VERBS` 认「不配置」）⇒ 511990 进 `ta_screening.rejected`；
    ⇒ 但**动作词表**（`llm_final._ACTION_RULES`）**不认**「不配置」
      ⇒ `llm_final_decision.targets` 里**没有** 511990 的方向；
    ⇒ 守卫 `find_ta_reject_mis_hits` 两个方向来源都取不到证据
      ⇒ 判定降级成「**不适用（≠ 通过）**」⇒ 阳性对照 **G-TA1c 判红**（期望 pass）。
    ⇒ 修法（生产侧）：**否决方向**随否决一起落进交付件
      （`llm_final._REJECTED_DIRECTION` ＝「不买」⇒ `extract_rejections` 每行多一个
       `"direction"` 键 ⇒ `final_rebalance_plan.apply_ta_screening` 原样**透传**）
      ⇒ 交付件对「这只被否决」**自描述**。

🔴 **语义红线（不许被顺手放宽）**：本字段只表示「这一只是**被否决** ⇒ **非买侧**」，
   **不是**「目标权重 = 0%」（**否决 ≠ 卖出**；持仓中的被否决者走「**维持**」）。

本文件钉死（自带夹具 ⇒ **不依赖服务器产物**、不联网）：

  ⑧ 权威段落里的「不配置 511990」⇒ 否决行必须带 `direction == "不买"`；
  ⑨ `apply_ta_screening` 产出的 `ta_screening["rejected"]` **每行都带 `direction`**
     （且值属守卫的方向闭集 `verify_artifacts.LLM_DIRECTION_ALL`）；
  ⑩ **语义红线**：被否决的代码**不得**因此被写成「目标权重 0%」
     （不在持仓 ⇒ 直接剔除；在持仓 ⇒ 走「维持」）；
  ⑪ **变异反证**：把 `_REJECTED_DIRECTION` 置空（⑪a）/ 去掉交付件透传（⑪b）
     ⇒ ⑧/⑨ 的断言**必须转红**。
"""

from __future__ import annotations

import pathlib
import sys

import pytest

_ETF_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(_ETF_DIR) not in sys.path:
    sys.path.insert(0, str(_ETF_DIR))

import final_rebalance_plan as F  # noqa: E402
import llm_final as LLF  # noqa: E402
import verify_artifacts as VA  # noqa: E402

_ASOF = "2026-11-30"

#: 真机权威段落（「最终交易决定」章）里的**否决**原文（内联 ⇒ 不依赖服务器产物）：
#:    · `511990`：**不在持仓** ⇒ 被否决 ⇒ 直接剔除（连行动行都不许有）；
#:    · `515650`：**在持仓** ⇒ 被否决 ⇒ 走「维持」（目标权重 = 当前权重，**不是 0%**）。
_MD_REJECT = (
    "## 六、最终交易决定（原始输出）\n\n"
    "**Rating**: Underweight\n\n"
    "**Executive Summary**: 本轮不配置 511990；515650 同样不配置，维持现仓不卖出。\n\n"
    "**Price Target**: 0.921\n\n"
)

#: 规则层行动行（合成）：三席各 16%（`515650` 已持有 ⇒ current_weight 非 0）。
_ACTIONS = [
    {"code": "511990", "name": "黄金ETF", "action": "买入",
     "target_weight": 0.16, "current_weight": 0.0},
    {"code": "515650", "name": "消费电子ETF", "action": "买入",
     "target_weight": 0.16, "current_weight": 0.08},
    {"code": "512800", "name": "银行ETF华宝", "action": "买入",
     "target_weight": 0.16, "current_weight": 0.2343},
]

#: 候选池：三只已入选（`511990` / `515650` 会被 TA 否决 ⇒ 剔除）。
_CANDIDATES = [
    {"code": "511990", "name": "黄金ETF", "final_score": 1.90,
     "theme_id": "黄金", "selected": True, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    {"code": "515650", "name": "消费电子ETF", "final_score": 1.80,
     "theme_id": "消费电子", "selected": True, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    {"code": "512800", "name": "银行ETF华宝", "final_score": 1.70,
     "theme_id": "银行", "selected": True, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
]

_NAMES = {c["code"]: c["name"] for c in _CANDIDATES}


# ---------------------------------------------------------------- 助手

def _rejections() -> list[dict]:
    """生产侧入口：从权威段落抽出的否决条目。"""
    return LLF.extract_rejections(_MD_REJECT)


def _screening(monkeypatch, rejections: list[dict]) -> dict:
    """跑一次 `apply_ta_screening`（重合度算不出来 ⇒ 视作「无冲突对」，不编数据）。

    🔴 调用姿势照抄 `tests/test_final_theme_guard.py` 的既有写法。
    """
    monkeypatch.setattr(F.overlap_mod, "compute_overlap_pairs", lambda **kw: [])
    return F.apply_ta_screening(
        actions=_ACTIONS,
        candidates=_CANDIDATES,
        rejections=rejections,
        held_codes=["515650", "512800"],
        current_weights={"515650": 0.08, "512800": 0.2343},
        holdings=object(),          # 非 None ⇒ 走「重合度数据可用」分支
        prices=None,
        asof=_ASOF,
        names=_NAMES,
        equity_cap=0.8,
        universe_codes=set(_NAMES),
        official_names=_NAMES,
    )


def _assert_rejected_direction(rows: list[dict]) -> None:
    """⑧ 的断言：权威段落里的「不配置 511990」必须带 `direction == "不买"`。"""
    hit = [r for r in rows if str(r.get("code")) == "511990"]
    assert hit, f"权威段落的「不配置 511990」必须进否决名单：{rows!r}"
    assert "最终交易决定" in str(hit[0].get("source_section") or ""), (
        f"否决必须出自权威段落：{hit[0]!r}")
    assert hit[0].get("direction") == "不买", (
        f"否决方向必须是「不买」，实得 {hit[0]!r}")


def _assert_screening_rows_have_direction(res: dict) -> None:
    """⑨ 的断言：`ta_screening["rejected"]` 每行都带 `direction`（且属守卫词表）。"""
    rows = res["ta_screening"]["rejected"]
    assert rows, "否决名单不许为空（夹具失效）"
    for row in rows:
        assert "direction" in row, f"否决行必须带 direction：{row!r}"
        assert row["direction"] in VA.LLM_DIRECTION_ALL, (
            f"否决方向 {row['direction']!r} 不在守卫的方向闭集 "
            f"{sorted(VA.LLM_DIRECTION_ALL)} 里 ⇒ 守卫会误判 FAIL")


# ---------------------------------------------------------------- ⑧ 解析侧

def test_否决条目必须带否决方向() -> None:
    """⑧ 权威段落的「不配置 511990」⇒ 否决行带 `direction == "不买"`。"""
    _assert_rejected_direction(_rejections())


# ---------------------------------------------------------------- ⑨ 交付件侧

def test_交付件否决行每行都带方向(monkeypatch) -> None:
    """⑨ `ta_screening["rejected"]` 每行都带 `direction`（且属守卫的方向闭集）。"""
    _assert_screening_rows_have_direction(_screening(monkeypatch, _rejections()))


# ---------------------------------------------------------------- ⑩ 语义红线

def test_语义红线_被否决的代码不得被写成目标权重0(monkeypatch) -> None:
    """⑩ **否决 ≠ 卖出**：被否决的代码不得因此被写成「目标权重 0%」。

    · 不在持仓的被否决者（`511990`）⇒ **直接剔除**（连行动行都不许有）；
    · 在持仓的被否决者（`515650`）⇒ 走「**维持**」（目标权重 = **当前权重**，不是 0%）。
    """
    res = _screening(monkeypatch, _rejections())
    screening = res["ta_screening"]
    rejected_codes = {str(r.get("code")) for r in screening["rejected"]}
    assert rejected_codes == {"511990", "515650"}, f"否决名单不对：{rejected_codes}"
    for action in res["actions"]:
        assert str(action.get("code")) not in rejected_codes, (
            f"被否决的代码不许留在行动行里：{action!r}")
        assert float(action.get("target_weight") or 0.0) != 0.0, (
            f"行动行不许写「目标权重 0%」：{action!r}")
    orphans = {str(r.get("code")): r for r in screening["orphaned_holding_rows"]}
    held_rejected = orphans.get("515650")
    assert held_rejected is not None, f"在持仓的被否决者必须落成「维持」行：{orphans!r}"
    assert float(held_rejected.get("target_weight") or 0.0) == 0.08, (
        f"在持仓的被否决者目标权重 = 当前权重（不是 0%）：{held_rejected!r}")
    assert float(held_rejected.get("target_weight") or 0.0) != 0.0, (
        f"在持仓的被否决者不许写成「目标权重 0%」：{held_rejected!r}")


# ---------------------------------------------------------------- ⑪ 变异反证

def test_变异反证_否决方向置空_必须转红(monkeypatch) -> None:
    """⑪a 把 `_REJECTED_DIRECTION` 置空 ⇒ ⑧/⑨ 的断言**必须转红**（方向字段承重）。"""
    monkeypatch.setattr(LLF, "_REJECTED_DIRECTION", "")
    with pytest.raises(AssertionError):
        _assert_rejected_direction(_rejections())
    with pytest.raises(AssertionError):
        _assert_screening_rows_have_direction(_screening(monkeypatch, _rejections()))


def test_变异反证_去掉交付件透传_必须转红(monkeypatch) -> None:
    """⑪b 把 `apply_ta_screening` 的 `direction` **透传**去掉 ⇒ ⑨ 的断言**必须转红**。

    🔴 透传在生产代码里是**内联**的一行 ⇒ 不许改生产文件来造变异
       ⇒ 这里用**等价模拟**：上游（`extract_rejections`）**不带** `direction` 键
       ⇒ 交付件那行必然是空串 ⇒ ⑨ 必须转红。
    """
    stripped = [{k: v for k, v in row.items() if k != "direction"}
                for row in _rejections()]
    with pytest.raises(AssertionError):
        _assert_screening_rows_have_direction(_screening(monkeypatch, stripped))
