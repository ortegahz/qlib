"""TA 一票否决解析：**条件性不认可**不得当成「一票否决」（2026-12-02 续十三 · 真机实证）。

【真机证据 · `snapshots/20261202_085904` 的研究经理段，逐字】
    「3) 515650 —— 买入,标准 16% 槽位,但因放量 1.83 倍、池内分位 100%（全池最拥挤）:
      分 2 笔、限价、避开开盘与尾盘放量时段;
      **若**当日折溢价明显高于历史中位 0.08%,**宁可不买**、当日留现金,等回落再补,权重口径不变。」
    同一份决策件里 TA 明写「认可名单只留 512800、512890、**515650** 三只」、
    「**保留** 512890 …与 **515650**」
    ⇒ 515650 是**真认可**，**不是**否决 ⇒ 旧口径判成否决 ⇒ **误伤真认可**
    ⇒ 目标组合少建一只、权益被压到 34.56%（上限 35% 已用满）。

【口径】**「条件词 ＋ 弱化词 ＋ 否决动词」**同单元 ⇒ 条件性表态 ⇒ 命中作废。
    ⚠️ 只摘「条件性」的假否决，**不许漏真否决**（见反向用例）。
"""
from __future__ import annotations

import importlib.util
import pathlib

ETF_DIR = pathlib.Path(__file__).resolve().parents[1]


def _load_llm_final():
    path = ETF_DIR / "llm_final.py"
    spec = importlib.util.spec_from_file_location("llm_final_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _codes(module, text: str) -> set[str]:
    return {str(r.get("code")) for r in module.extract_rejections(text)}


#: 真机原句（研究经理段第 3 条），逐字
_REAL = (
    "3) 515650 —— 买入,标准 16% 槽位,但因放量 1.83 倍、池内分位 100%（全池最拥挤）:"
    "分 2 笔、限价、避开开盘与尾盘放量时段;"
    "若当日折溢价明显高于历史中位 0.08%,宁可不买、当日留现金,等回落再补,权重口径不变。"
)


def test_真机原句_条件性不买不算一票否决():
    module = _load_llm_final()
    assert "515650" not in _codes(module, _REAL)


def test_真机原句_同一句里的真否决仍被抓住():
    module = _load_llm_final()
    codes = _codes(module, _REAL + " 四、否决与认可。否决 515450(与 512890 相关 0.917)、否决 159307。")
    assert "515450" in codes
    assert "159307" in codes


def test_反向_带后果标记的若则句仍是真否决():
    """「若 X **则**不买 515650」⇒ 后果句 ⇒ 真裁决 ⇒ 不许豁免。

    🔴 这是本次修复**最关键的反向用例**：修复只摘「弱化词 ＋ 无后果标记」的条件性表态；
       一旦出现后果标记（则/便/将/就/那么），条件从句里的否决动词**必须**算数。
    """
    module = _load_llm_final()
    assert "515650" in _codes(
        module,
        "3) 515650 —— 买入,标准 16% 槽位;若当日折溢价明显高于历史中位 0.08%,则不买、当日留现金。",
    )


def test_反向_没有前置条件词的宁可不买仍按裁决处理():
    """「515650 —— 宁可不买」⇒ 裸偏好 ⇒ 仍判否决（方向保守：宁缺毋滥）。"""
    module = _load_llm_final()
    assert "515650" in _codes(module, "515650 —— 宁可不买、当日留现金。")


def test_反向_正式一票否决不受影响():
    module = _load_llm_final()
    codes = _codes(module, "正式一票否决 515450 与 159307。")
    assert {"515450", "159307"} <= codes


def test_变异反证_去掉若条件后必被判成否决():
    """变异体：把「若 X 宁可不买」改成「不买」⇒ 515650 必须回到否决集
    ⇒ 证明本组测试有鉴别力（不是恒绿）。"""
    module = _load_llm_final()
    mutated = _REAL.replace("若当日折溢价明显高于历史中位 0.08%,宁可不买", "不买")
    assert "515650" in _codes(module, mutated)
