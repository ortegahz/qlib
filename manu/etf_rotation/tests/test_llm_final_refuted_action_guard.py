"""🔴 2026-11-30 新增：生产解析器的「**被否决的动作词**」豁免回归（动作词级）。

事故来源（2026-11-30 真机 full mode 快照 `snapshots/20261130_093425`，6 阶段闸门复跑）：

    真机 Trader 最终裁决 · Investment Thesis 段（**原句**，一字不改）：

        「清仓（=Sell 语义）在本轮证据下**不成立**：512800 最终分 1.4345 排名第一、E=0.7128 …」

    ⇒ 「清仓」是**被否定的假设**（本轮真实裁决是**减仓**、目标权重 **16%**），
      **不是**「写明清仓」；
    ⇒ 旧口径（`llm_final._negated` 只看动作词**之前**）看不见**之后**的「不成立」
      ⇒ 真·清仓被当成**写明的零方向指令** ⇒ 方向「卖」+ 目标权重 0%；
    ⇒ 真机那轮旧解析器**只是碰巧判对**（Executive Summary 的「减仓」**先到先得**）
      ⇒ 把两句**调换顺序**就翻成「卖 / 0.0」（真·清仓写进计划）。
    ⇒ 修法（生产侧）：**动作词级**否决豁免
      （`llm_final._ACTION_REFUTE_WORDS` + `llm_final._action_word_refuted`）
      —— 只豁免那个**被否决的命中**，**不豁免整句/整子句**。

本文件钉死（自带夹具 ⇒ **不依赖服务器产物**、不联网）：

  ① **真机原句** ⇒ `512800` ＝「减 / 16.0」（**不许**判成「卖 / 0.0」）；
  ② **句序不变性**（核心护栏）：两句调换顺序 ⇒ 判定必须**仍是**「减 / 16.0」；
  ③ **真·清仓照旧**：「清仓 512800」⇒ 必须仍是「卖 / 0.0」（不许把解析器改废）；
  ④ **护栏精确性**：「不成立」改成「成立」（**一个字**）⇒ 必须变回「卖 / 0.0」
     （证明豁免**精确**，不是无条件放行）；
  ⑤ **否决词不许越界**：否决词落在**代码之后** ⇒ 必须仍是「卖 / 0.0」；
  ⑥⑦ **变异反证**：拆掉判定 helper（⑥）/ 否决词表（⑦）⇒ ① 的断言**必须转红**。

🔴 **为什么 ① 用「裁决句在前」的句序**（别当成抄错）：
    真机那轮的**原始句序**是 Executive Summary 在前（先到先得 ⇒ 旧口径碰巧判对）
    ⇒ 那一组在旧实现下**也通过** ⇒ 守不住缺陷。
    ⇒ ① 故意把**同一段原文**的裁决句提到前面（**只换位置、不换一个字**）
    ⇒ 旧实现必翻成「卖 / 0.0」⇒ ① 才是**缺陷的可复现形态**，
      也是 ⑥⑦ 两个变异反证的**锚点**；
    ⇒ ② 再把「两种句序必须一致」单独钉死 ⇒ **句序不再决定判定**。
"""

from __future__ import annotations

import importlib.util
import pathlib

import pytest

_ETF_DIR = pathlib.Path(__file__).resolve().parents[1]


def _load_llm_final():
    """从**本文件所在的那棵树**加载生产解析器。

    🔴 不用 `sys.modules` 缓存 ⇒ `manu/tests/` 与 `manu/etf_rotation/tests/`
       两份镜像副本各自加载**自己那棵树**的解析器 ⇒ 互不串味。
    """
    path = _ETF_DIR / "llm_final.py"
    spec = importlib.util.spec_from_file_location("_llf_refute_guard_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LLF = _load_llm_final()


# ---------------------------------------------------------------- 夹具（真机原句）

#: 真机最终裁决章的**原句**（内联 ⇒ 不依赖服务器产物）：
#:    · Executive Summary：`512800` **减仓**、目标权重降至 **16%**（本轮真实裁决「减 / 16.0」）；
#:    · Investment Thesis：「清仓（=Sell 语义）在本轮证据下**不成立**：512800 最终分 1.4345
#:      排名第一、E=0.7128」（**出事的那一句** —— 这里的「清仓」是**被否定的假设**）。
_SUMMARY_BLOCK = (
    "**Executive Summary**\n\n"
    "`512800` **减仓**，目标权重降至 **16%**（当前 23.09%），保留核心仓。\n\n"
)
_VERDICT_BLOCK = (
    "**Investment Thesis**\n\n"
    "### 1. 清仓（=Sell 语义）在本轮证据下**不成立**：512800 最终分 1.4345 排名第一、E=0.7128\n\n"
    "`512800` 当前权重 23.09% 明显高于标准单槽 **16%**，银行 ETF 之间最终分差仅约 0.0015—0.0054。\n\n"
)
_PRICE_TARGET_BLOCK = "**Price Target**: 0.921\n\n"
_HEAD = "## 六、最终交易决定（原始输出）\n\n**Rating**: Underweight\n\n"


def _md(summary_first: bool) -> str:
    """拼一份带「最终交易决定」章节的决策 md（**两句的先后可切换** ⇒ 句序实验）。"""
    body = (
        _SUMMARY_BLOCK + _PRICE_TARGET_BLOCK + _VERDICT_BLOCK
        if summary_first
        else _VERDICT_BLOCK + _SUMMARY_BLOCK + _PRICE_TARGET_BLOCK
    )
    return _HEAD + body


#: ① 的锚点句序：**裁决句在前**（旧口径在这里必翻车 ⇒ 缺陷可复现 + 变异反证的锚）。
_MD_VERDICT_FIRST = _md(summary_first=False)
#: 真机那轮的**原始句序**：Executive Summary 在前（旧口径在这里「碰巧判对」）。
_MD_SUMMARY_FIRST = _md(summary_first=True)

#: ③ 真·清仓（「清仓 512800」）：动作词的直接对象就是代码 ⇒ 豁免**管不到**它。
_MD_REAL_LIQUIDATION = (
    _HEAD
    + "**Executive Summary**: 本轮决定清仓 512800，退出本轮组合。\n\n"
    + _PRICE_TARGET_BLOCK
)

#: ⑤ 否决词落在**代码之后**（两个写法：拆子句 / 不拆子句 ⇒ 边界是「代码位置」）。
_MD_REFUTE_AFTER_CODE = (
    _HEAD
    + "**Executive Summary**: 本轮决定清仓 512800，其论点不成立：最终分 1.4345 排名第一，"
      "清仓决定照旧执行。\n\n"
    + _PRICE_TARGET_BLOCK
)
_MD_REFUTE_AFTER_CODE_NO_COMMA = (
    _HEAD
    + "**Executive Summary**: 本轮决定清仓 512800 其论点不成立：最终分 1.4345 排名第一，"
      "清仓决定照旧执行。\n\n"
    + _PRICE_TARGET_BLOCK
)


# ---------------------------------------------------------------- 断言助手

def _slot(text: str, code: str = "512800") -> dict:
    """解析结果里该代码的槽位。"""
    return (LLF.extract_final_decision(text).get("targets") or {}).get(code) or {}


def _assert_reduce_16(text: str) -> None:
    """「减 / 16.0」断言（① 与 ⑥⑦ 共用 ⇒ 变异反证锚在**同一个断言**上）。"""
    slot = _slot(text)
    assert slot.get("direction") == "减", f"方向必须是「减」，实得 {slot!r}"
    assert slot.get("target_pct") == 16.0, f"目标权重必须是 16.0，实得 {slot!r}"


def _assert_sell_zero(text: str) -> None:
    """「卖 / 0.0」断言（③④⑤ 共用）。"""
    slot = _slot(text)
    assert slot.get("direction") == "卖", f"方向必须是「卖」，实得 {slot!r}"
    assert slot.get("target_pct") == 0.0, f"目标权重必须是 0.0，实得 {slot!r}"


# ---------------------------------------------------------------- ① 真机原句

def test_真机原句_被否决的清仓不得判成清零() -> None:
    """① 真机原句 ⇒ `512800` ＝「减 / 16.0」（**不许**判成「卖 / 0.0」）。"""
    _assert_reduce_16(_MD_VERDICT_FIRST)
    _assert_reduce_16(_MD_SUMMARY_FIRST)


# ---------------------------------------------------------------- ② 句序不变性

def test_句序不变性_两句调换顺序判定必须一致() -> None:
    """② **句序不变性**（核心护栏）：两句调换顺序 ⇒ 判定必须**仍是**「减 / 16.0」。

    🔴 旧实现的判定是**先到先得**（`_set` / `slot["direction"] is None`）
       ⇒ 裁决句在前 ⇒ 「清仓」抢走方向 ⇒ 翻成「卖 / 0.0」⇒ 真·清仓写进计划。
    ⇒ 豁免修好后：**两种句序必须给出同一个判定**。
    """
    verdict_first = _slot(_MD_VERDICT_FIRST)
    summary_first = _slot(_MD_SUMMARY_FIRST)
    _assert_reduce_16(_MD_VERDICT_FIRST)
    _assert_reduce_16(_MD_SUMMARY_FIRST)
    assert verdict_first.get("direction") == summary_first.get("direction"), (
        f"句序不许改变方向：{verdict_first!r} vs {summary_first!r}")
    assert verdict_first.get("target_pct") == summary_first.get("target_pct"), (
        f"句序不许改变目标权重：{verdict_first!r} vs {summary_first!r}")


# ---------------------------------------------------------------- ③ 真·清仓照旧

def test_真清仓照旧_清仓512800仍是卖0() -> None:
    """③ 真·清仓（「清仓 512800」）照旧判「卖 / 0.0」（**不许**把解析器改废）。"""
    _assert_sell_zero(_MD_REAL_LIQUIDATION)


# ---------------------------------------------------------------- ④ 护栏精确性

def test_护栏精确性_不成立改成成立必须变回卖0() -> None:
    """④ 「不成立」改成「成立」（**一个字**）⇒ 必须变回「卖 / 0.0」。

    🔴 这是豁免**精确性**的证明：豁免只挡「**被否决**」的动作词，
       **不挡**真·清仓（不许把护栏做成「无条件放行」）。
    """
    _assert_sell_zero(_MD_VERDICT_FIRST.replace("在本轮证据下**不成立**",
                                                 "在本轮证据下**成立**"))


# ---------------------------------------------------------------- ⑤ 否决词不许越界

def test_否决词不许越界_落在代码之后仍是卖0() -> None:
    """⑤ 否决词落在**代码之后** ⇒ 它否定的**不是**那个动作词 ⇒ 仍是「卖 / 0.0」。

    🔴 豁免口径是**动作词级**：否决词只作用在「动作词**之后**且
       **首个 6 位代码之前**」那一段 ⇒ 不许越界到代码之后。
    """
    _assert_sell_zero(_MD_REFUTE_AFTER_CODE)
    _assert_sell_zero(_MD_REFUTE_AFTER_CODE_NO_COMMA)


# ---------------------------------------------------------------- ⑥⑦ 变异反证

def test_变异反证_拆掉判定helper_必须转红(monkeypatch) -> None:
    """⑥ 拆掉**判定 helper**（恒返回 False）⇒ ① 的断言**必须转红**（护栏承重）。"""
    monkeypatch.setattr(LLF, "_action_word_refuted", lambda *a, **k: False)
    with pytest.raises(AssertionError):
        _assert_reduce_16(_MD_VERDICT_FIRST)


def test_变异反证_拆掉否决词表_必须转红(monkeypatch) -> None:
    """⑦ 拆掉**否决词表**（空表）⇒ ① 的断言**必须转红**（护栏承重）。"""
    monkeypatch.setattr(LLF, "_ACTION_REFUTE_WORDS", ())
    with pytest.raises(AssertionError):
        _assert_reduce_16(_MD_VERDICT_FIRST)
