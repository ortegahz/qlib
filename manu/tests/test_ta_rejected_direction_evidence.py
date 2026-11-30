"""🔴 2026-11-30 新增：**否决方向**（`ta_screening.rejected[code].direction`）证据源的回归测试。

【被测对象】
`probes/probe_verify_guards.py` 里的 `find_ta_reject_mis_hits()` ——
交付件 `final_rebalance_plan.json` 的 `ta_screening.rejected` 里
**不得出现**同一份交付件里 TA 明确要买的标的（买/增持/加仓/建仓/buy）。

【背景：真机 `snapshots/20261130_093425` · G-TA1c 判红】
当天交付件的 `ta_screening.rejected` = ['563020','515650','515020','511990']，
而 `llm_final_decision.targets` 只有 {'512800','512890','512070'} ⇒ **没有 511990**；
决策 md 里对 511990 的否决是**散文**（「防守槽全部留现金，**不配置** 511990」）
⇒ 闸门**两个旧来源都拿不到** 511990 的方向证据 ⇒ 该代码进 `unjudged`
⇒ 零误伤闸门判「**不适用（≠ 通过）**」⇒ 阳性对照 G-TA1c 判红（期望 pass）。

【修法（生产侧已落 + 本文件钉死探针侧）】
  · 生产侧：`llm_final.extract_rejections` 给每条否决行落 `"direction": "不买"`
    ⇒ `final_rebalance_plan.apply_ta_screening` 把它透传进交付件
    ⇒ 「这只被否决」在交付件里**自描述**；
  · 探针侧：`_plan_directions` 认**第三个证据源** `plan.ta_screening.rejected`
    ⇒ 511990 拿到证据 ⇒ 不再 `unjudged` ⇒ 判定 na → pass。

【口径红线（本文件逐条钉死）】
  · 「不买」∈ ZERO ⇒ `_is_buy_side` 为 False ⇒ 这个来源**只会** na→pass，
    **不可能**凭空造出买侧证据 ⇒ 闸门不会被改弱（变异反证见 test_② / test_③）；
  · `unjudged ⇒ na` 的 **fail-closed** 语义**不许**动（回归护栏见 test_④）。
"""

from __future__ import annotations

import pytest

from manu.etf_rotation.probes import probe_verify_guards as P  # type: ignore  # noqa: E402

#: 真机 511990 场景的**散文**决策件（合成 · 非真实产物）：
#:   「不配置 511990」写在**普通段落**里 ⇒ 既不是表格行、也不是权威段落的列表行
#:   ⇒ 旧口径**取不到**任何 md 方向证据（散文归属正是 2026-11-11 事故的根因）。
_REAL_MACHINE_MD = "\n".join([
    "# 决策纪要（合成 · 非真实产物）",
    "",
    "## 一、仓位安排",
    "",
    "防守槽全部留现金，**不配置** 511990：其余仓位按上表执行。",
    "",
])


def _real_machine_plan(direction: str | None = "不买") -> dict:
    """真机 `20261130_093425` 交付件的**形状**（合成夹具，不含生产数值）。

    · `ta_screening.rejected` 里只有 511990 一行（**行列表**，不是字典）；
    · 511990 在 `llm_targets` / `llm_final_decision.targets` 里**都没有**方向
      （真机事实：LLM 写的是「不配置」，动作词表不认 ⇒ 没进最终裁决表）；
    · `direction` = 否决方向（生产侧 `llm_final._REJECTED_DIRECTION` ＝「不买」）；
      传 `None` ⇒ 造「**没有** direction 字段」的老形态夹具。
    """
    row = {
        "code": "511990", "name": "华宝添益",
        "reason": "防守槽全部留现金，不配置 511990",
        "source_section": "研究经理",
    }
    if direction is not None:
        row["direction"] = direction
    return {
        "ta_screening": {"enabled": True, "rejected": [row]},
        "llm_targets": {},
        "llm_final_decision": {"available": True, "targets": {}},
    }


def _legacy_na_plan() -> dict:
    """既有用例 `test_probe_ta_reject_zero_mishit.py::test_no_evidence_at_all_is_not_applicable`
    的夹具形状（合成 · 不含生产数值）：否决行**没有** `direction` 字段
    ⇒ 三个来源都取不到方向 ⇒ 必须判「不适用（≠ 通过）」。
    """
    plan = {
        "ta_screening": {
            "enabled": True,
            "rejected": [
                {"code": "515450", "name": "", "reason": "", "source_section": "研究经理"},
            ],
        },
        "llm_targets": {"515450": {"direction": "买", "target_pct": 16.0}},
        "llm_final_decision": {
            "available": True,
            "targets": {"515450": {"direction": "买", "target_pct": 16.0}},
        },
    }
    plan["llm_targets"].pop("515450")
    plan["llm_final_decision"]["targets"].pop("515450", None)
    return plan


def test_rejected_direction_is_third_evidence_source() -> None:
    """① 真机场景：否决行带 `direction="不买"` ⇒ 拿到方向证据 ⇒ 判定 **pass**、**unjudged 空**。

    🔴 这正是 511990 的场景：生产侧把「不买」随否决落进交付件
    ⇒ 闸门不再需要去 md 的散文里找证据 ⇒ 判定由「不适用」抬成「通过」。
    """
    plan = _real_machine_plan()
    verdict = P.find_ta_reject_mis_hits(plan, _REAL_MACHINE_MD)
    assert verdict["status"] == "pass", (
        f"否决行带 direction ⇒ 必须 PASS（期望 pass），实得 {verdict['status']}：{verdict['detail']}"
    )
    assert verdict["unjudged"] == [], f"不许留 unjudged：{verdict['unjudged']}"
    assert verdict["mis_hits"] == [], f"「不买」不是买侧，不许误伤：{verdict['mis_hits']}"


def test_rejected_direction_source_label_is_stable() -> None:
    """① 的补充：第三个证据源的标签固定为 `plan.ta_screening.rejected`，方向词是「不买」。"""
    evidence = P._plan_directions(_real_machine_plan(), "511990")
    assert ("plan.ta_screening.rejected", "不买") in evidence, f"证据来源标签变了：{evidence}"


def test_rejected_direction_on_buy_side_still_fails() -> None:
    """② 变异反证：同一夹具把 direction 改成买侧（"买"）⇒ 闸门必须 **FAIL**（有牙）。

    🔴 闸门不许被改弱：否决行自己写着买侧方向 ⇒ 与同层级的否决**自相矛盾**
    ⇒ 必须判误伤（买侧层级 ≥ 否决层级）。
    """
    plan = _real_machine_plan(direction="买")
    verdict = P.find_ta_reject_mis_hits(plan, _REAL_MACHINE_MD)
    assert verdict["status"] == "fail", (
        f"买侧方向必须判误伤（期望 fail），实得 {verdict['status']}：{verdict['detail']}"
    )
    assert "511990" in [hit["code"] for hit in verdict["mis_hits"]], (
        f"误伤名单里必须有 511990：{verdict['mis_hits']}"
    )


def test_without_third_evidence_source_it_falls_back_to_na(monkeypatch: pytest.MonkeyPatch) -> None:
    """③ 变异反证：把**第三个证据源**从 `_plan_directions` 里去掉 ⇒ ① 必须**转红**（回到 na）。

    🔴 这条证明「① 转绿」**确实是**第三个证据源带来的，不是别的东西顺手改对了。
    """
    def _two_source_plan_directions(plan: dict, code: str) -> list[tuple[str, str]]:
        """**去掉第三个证据源**的旧实现（变异反证用）。"""
        found: list[tuple[str, str]] = []
        for source, holder in (
            ("plan.llm_targets", plan.get("llm_targets") or {}),
            ("plan.llm_final_decision.targets",
             (plan.get("llm_final_decision") or {}).get("targets") or {}),
        ):
            row = holder.get(code)
            if not isinstance(row, dict):
                continue
            direction = P._classify_direction(row.get("direction"))
            if direction:
                found.append((source, direction))
        return found

    monkeypatch.setattr(P, "_plan_directions", _two_source_plan_directions)
    plan = _real_machine_plan()
    verdict = P.find_ta_reject_mis_hits(plan, _REAL_MACHINE_MD)
    assert verdict["status"] == "na", (
        f"去掉第三个证据源必须回到 na（fail-closed），实得 {verdict['status']}：{verdict['detail']}"
    )
    assert verdict["unjudged"] == ["511990"], f"必须回到 unjudged：{verdict['unjudged']}"


def test_rejected_row_without_direction_stays_not_applicable() -> None:
    """④ 回归护栏：否决行**没有** `direction` ⇒ 仍然必须判 **na**（老语义不许改掉）。

    🔴 fail-closed 红线：`unjudged ⇒ na`（「不适用 ≠ 通过」）**不许**被放宽。
    """
    plan = _legacy_na_plan()
    verdict = P.find_ta_reject_mis_hits(plan, "# 决策纪要（没有表格行）\n")
    assert verdict["status"] == "na", (
        f"没有方向证据必须判不适用，实得 {verdict['status']}：{verdict['detail']}"
    )
    assert verdict["unjudged"] == ["515450"], f"必须留在 unjudged：{verdict['unjudged']}"
    assert "不适用 ≠ 通过" in verdict["detail"]


def test_buy_side_is_closed_set_never_substring() -> None:
    """🔴 安全红线：买侧判定用**闭集**（`direction in LLM_DIRECTION_POS`）⇒
    「不买」**绝不能**被当成买侧（不许改成子串判断）。
    """
    assert P._classify_direction("不买") == "不买"
    assert P._is_buy_side(P._classify_direction("不买")) is False
    assert P._is_buy_side("不买") is False
    assert P._is_buy_side("买") is True
    # 第三个证据源拿到「不买」⇒ 不产生任何买侧证据
    evidence = P._plan_directions(_real_machine_plan(), "511990")
    assert not [item for item in evidence if P._is_buy_side(item[1])], (
        f"「不买」不许进买侧证据：{evidence}"
    )
