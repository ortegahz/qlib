"""🔴 2026-11-30 新增：探针 A20⑥「**被否决的动作词**」护栏回归（动作词级豁免）。

事故来源（2026-11-30 真机 full mode 快照 `snapshots/20261130_093425`，
`probe_llm_parser` A20⑥ **红灯**）：

    [FAIL] A20⑥ 决策 md 里写明「清仓/不买」的代码 ⇒ 计划里必须零目标 + 零方向（+ 部分卖出≠清仓）
            最终裁决章节：表格方向列 0 个代码｜散文子句 1 个代码｜裸卖出被「减仓/部分卖出」证据豁免 0 个｜合计 1 个：['512800']
            违例 ['512800: 原文写明零方向，但计划目标=16.0（必须 0.0）']

⇒ **产品侧是对的**：当天决策 md 的最终裁决章节里写的是
       「清仓（=Sell 语义）在本轮证据下**不成立**：512800 最终分 1.4345 排名第一、E=0.7128 …」
   ⇒ 「清仓」是**被否定的假设**（本轮真实裁决是**减仓**、目标 16%），不是「写明清仓」。
⇒ 红的是**探针口径**：探针的否定作用域 `_md_negated` **只看动作词之前**
   （`scope = text[:pos]`）⇒ 看不见**之后**的「不成立」⇒ **假红**。
⇒ 修法：**动作词级**否决豁免（只豁免那个**被否决的命中**，不豁免整句/整子句），
   词表**直接引用生产常量** `llm_final._ACTION_REFUTE_WORDS`（单一事实源
   ⇒ 探针与被测物永不走偏，同 `_MD_PARTIAL_SELL_MARKERS` 的既有做法）。

本文件钉死（自带夹具，**不依赖**服务器产物 ⇒ 原句内联）：

  ① **真夹具**：真机原句 ⇒ `512800` **不是**零方向。
  ② **同口径对照**：生产 `LLF.extract_final_decision` 对同一份原文给「减 / 16.0」
     ⇒ 探针不许判它清仓（防口径漂移）。
  ③ **护栏精确性**：把「不成立」改成「成立」（**一个字**）⇒ `512800` **必须**进零方向集合。
  ④ **真·清仓照旧**：「清仓 / 全部卖出 / 不买」⇒ **必须**进零方向集合（不许把探针改废）。
  ⑤ **否决词不许越界**：否决词落在**代码之后** ⇒ `512800` **必须**进零方向集合。
  ⑥ **变异反证**：拆掉三个承重点（词表 / 判定 helper / 调用点）⇒ ① 的断言**必须转红**。
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

_ETF_DIR = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ETF_DIR))

_PLP_PATH = _ETF_DIR / "probes" / "probe_llm_parser.py"


def _load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PLP = _load("_plp_under_test", _PLP_PATH)
LLF = PLP.LF  # noqa: N815 —— 探针自己 import 的解析器（能力侧夹具用同一个）

#: 真机最终裁决章（`snapshots/20261130_093425`）的**原句**（内联 ⇒ 不依赖服务器产物）：
#:    · Executive Summary：`512800` **减仓**、目标权重 **16%**（= 本轮真实裁决「减 / 16.0」）；
#:    · Investment Thesis：「清仓（=Sell 语义）在本轮证据下**不成立**：512800 最终分 1.4345 排名第一、E=0.7128」
#:      （**红的那一句** —— 这里的「清仓」是**被否定的假设**，不是本轮裁决）。
REAL_FINAL_SECTION = (
    "**Rating**: Underweight\n\n"
    "**Executive Summary**\n\n"
    "`512800` **减仓**，目标权重降至 **16%**（当前 23.09%），保留核心仓。\n\n"
    "**Investment Thesis**\n\n"
    "### 1. 清仓（=Sell 语义）在本轮证据下**不成立**：512800 最终分 1.4345 排名第一、E=0.7128\n\n"
    "`512800` 当前权重 23.09% 明显高于标准单槽 **16%**，银行 ETF 之间最终分差仅约 0.0015—0.0054。\n"
)


def _md(body: str) -> str:
    """拼一份带「最终交易决定」章节的决策 md（探针与解析器都靠这个标题定位章节）。"""
    return f"## 六、最终交易决定（原始输出）\n\n{body}\n"


def _zero(body: str) -> set[str]:
    """决策 md 正文 ⇒ 零方向代码集合。"""
    codes, _note = PLP._md_zero_direction_codes(_md(body))
    return codes


# --------------------------------------------------------------------- ① 真夹具
def test_refuted_clear_out_is_not_zero_direction() -> None:
    """① 真机原句：「清仓……**不成立**」⇒ 「清仓」是被否决的假设 ⇒ **不是**零方向。"""
    codes = _zero(REAL_FINAL_SECTION)
    assert "512800" not in codes, f"被否决的「清仓」又被当成零方向指令：{sorted(codes)}"


# --------------------------------------------------------------------- ② 同口径对照
def test_refuted_clear_out_matches_production_parser() -> None:
    """② 同口径：生产解析器对同一份原文给的是「减 / 16.0」⇒ 探针不许判它清仓。"""
    slot = (LLF.extract_final_decision(_md(REAL_FINAL_SECTION)).get("targets") or {}).get("512800") or {}
    assert slot.get("direction") == "减", f"解析器方向变了：{slot}"
    assert slot.get("target_pct") == 16.0, f"解析器目标变了：{slot}"
    codes = _zero(REAL_FINAL_SECTION)
    assert "512800" not in codes, f"探针与解析器口径漂移：{sorted(codes)}"


# --------------------------------------------------------------------- ③ 护栏精确性
def test_one_word_change_to_chengli_must_be_flagged() -> None:
    """③ 把「不成立」改成「成立」（**一个字**）⇒ **必须**命中零方向集合。

    🔴 这是护栏**精确性**的证明：豁免只挡「**被否决**」的动作词，不挡真·清仓。
    """
    body = REAL_FINAL_SECTION.replace("在本轮证据下**不成立**", "在本轮证据下**成立**")
    codes = _zero(body)
    assert "512800" in codes, f"真·清仓被放过（护栏过宽）：{sorted(codes)}"


# --------------------------------------------------------------------- ④ 真·清仓照旧
def test_real_clear_out_is_still_zero_direction() -> None:
    """④ 真·清仓「清仓 512800」⇒ **必须**进零方向集合（不许把探针改废）。"""
    codes = _zero("本轮决定清仓 512800，退出本轮组合。\n")
    assert "512800" in codes, f"真·清仓漏判：{sorted(codes)}"


def test_real_full_sell_is_still_zero_direction() -> None:
    """④ 真·清仓「全部卖出 512800」⇒ **必须**进零方向集合。"""
    codes = _zero("本轮决定全部卖出 512800，退出本轮组合。\n")
    assert "512800" in codes, f"真·全部卖出漏判：{sorted(codes)}"


def test_real_nobuy_is_still_zero_direction() -> None:
    """④ 真·不买「不买 512800」⇒ **必须**进零方向集合。"""
    codes = _zero("本轮决定不买 512800，不建仓。\n")
    assert "512800" in codes, f"真·不买漏判：{sorted(codes)}"


# --------------------------------------------------------------------- ⑤ 否决词不许越界
def test_refute_word_after_code_does_not_apply() -> None:
    """⑤ 否决词落在**代码之后** ⇒ 它否定的**不是**那个动作词 ⇒ 仍判零方向。

    🔴 口径是**动作词级**（见 `_md_zero_word_refuted`）：否决词只作用在
       「动作词**之后**且**首个 6 位代码之前**」那一段 ⇒ 不许越界。
    """
    codes = _zero("本轮决定清仓 512800，其论点不成立。\n")
    assert "512800" in codes, f"否决词越界 ⇒ 真·清仓被放过：{sorted(codes)}"


# --------------------------------------------------------------------- ⑥ 变异反证
def test_guard_is_load_bearing_without_refute_words(monkeypatch) -> None:
    """⑥ 拆掉**否决词表** ⇒ ① 的断言**必须转红**（护栏承重）。"""
    monkeypatch.setattr(PLP, "_MD_ZERO_REFUTE_WORDS", ())
    codes = _zero(REAL_FINAL_SECTION)
    assert "512800" in codes, "拆掉否决词表后 512800 仍未进零方向集合 ⇒ 夹具不敏感"


def test_guard_is_load_bearing_without_refute_helper(monkeypatch) -> None:
    """⑥ 拆掉**判定 helper**（让它恒返回 False）⇒ ① 的断言**必须转红**（护栏承重）。"""
    monkeypatch.setattr(PLP, "_md_zero_word_refuted", lambda *a, **k: False)
    codes = _zero(REAL_FINAL_SECTION)
    assert "512800" in codes, "拆掉判定 helper 后 512800 仍未进零方向集合 ⇒ 夹具不敏感"


def test_guard_is_load_bearing_without_zero_call_site(monkeypatch) -> None:
    """⑥ 把调用点换回 `_md_first_unnegated` ⇒ ① 的断言**必须转红**（护栏承重）。

    🔴 `_md_first_unnegated` **不许**改本体（它被 `_md_table_invariant` 用着
       ⇒ 改了会影响 A19②）⇒ 本轮是**另开**一个零方向词版函数来承接豁免。
    """
    monkeypatch.setattr(PLP, "_md_first_unnegated_zero", PLP._md_first_unnegated)
    codes = _zero(REAL_FINAL_SECTION)
    assert "512800" in codes, "换回旧调用点后 512800 仍未进零方向集合 ⇒ 夹具不敏感"


# ------------------------------------------------------- 单一事实源（词表不许手抄）
def test_refute_words_come_from_production_constant() -> None:
    """词表必须是**生产常量本体**（单一事实源 ⇒ 探针与被测物永不走偏）。"""
    assert PLP._MD_ZERO_REFUTE_WORDS == tuple(LLF._ACTION_REFUTE_WORDS), (
        "否决词表与生产常量不一致 ⇒ 口径漂移")
