#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 3 · TA 输出端的**严格 JSON 契约**（校验 ＋ 钳位 ＋ 安全降级）。

🔴 **本模块要解决的那个病根**
    V2 实盘：TA 在 `12-01` 卡上明明给了 `48%` 的仓位上限，规则层却因为「输出是散文」
    解析失败而触发了 `35%` 的保守兜底 ⇒ **TA 的一票否决与仓位上限都「落地失真」**。
    V5 的解法：TA **只许输出 JSON** ⇒ 规则层**解析失败即安全降级并落日志**
    （降级是显式事件，不是静默兜底）。

🔴 **三类结果必须分清（本模块的核心）**
    ① **校验失败** ⇒ `degraded=True` ⇒ 走**确定性规则兜底**（退回纯量化 arm3 的目标权重
       与 `config_v5.NORMAL_EQUITY_CAP`），并把 `degrade_reason` 落进快照 manifest。
    ② **硬边界钳位** ⇒ **不降级**，只把越界值夹回区间并记 `clamped`（规范 §2.3 原文：
       「规则层设置硬边界钳位（如 `equity_cap` 强制限制在 `[0.0, 0.80]` 区间）」）。
    ③ **语义丢弃** ⇒ 否决名单里出现**不在 Top-8 候选**里的代码 ⇒ 丢弃该条否决并记 warning
       （不降级：这不是 JSON 非法，只是这条否决在本轮没有意义）。

🔴 **校验器实现口径**
    主校验器 = **手写严格校验器**（无第三方依赖 ⇒ host / server 行为**逐位一致**，
    不会因 `jsonschema` 版本漂移而改变判定）；
    `jsonschema`（若装了）作为**旁路交叉校验** ⇒ 自测里证明「手写判定 == 标准判定」。
    ⇒ **绝不宽松通过**：任何类型 / 枚举 / 必填不符都判红。
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402

#: TA 输出 JSON 的**权威结构**（逐字对齐 `manu/docs/V5_DESIGN_SPEC.md` §2.3）
TA_JSON_SCHEMA: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "V5 TA decision",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "asof_date",
        "market_regime",
        "equity_cap",
        "defensive_allocation",
        "veto_list",
        "rationale",
    ],
    "properties": {
        "asof_date": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"},
        "market_regime": {"type": "string", "enum": list(C.TA_REGIMES)},
        # 🔴 schema 层允许 [-1, 1]（只管「是不是数」）；**规则层**再钳到 [0.0, 0.80]
        #    ⇒ 「钳位」与「校验失败」是**两件不同的事**（见模块 docstring）。
        "equity_cap": {"type": "number", "minimum": -1.0, "maximum": 1.0},
        "defensive_allocation": {"type": "string", "enum": list(C.TA_DEFENSIVE_ALLOCATIONS)},
        "veto_list": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["code", "reason_type", "summary"],
                "properties": {
                    "code": {"type": "string", "pattern": r"^\d{6}$"},
                    "reason_type": {"type": "string", "enum": list(C.TA_REASON_TYPES)},
                    "summary": {"type": "string", "minLength": 1, "maxLength": 200},
                },
            },
        },
        # 🔴 rationale 的长度由**规则层截断**（不判红）⇒ schema 不写 maxLength
        "rationale": {"type": "string", "minLength": 1},
    },
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CODE_RE = re.compile(r"^\d{6}$")


@dataclass
class TaDecision:
    """一次 TA 决策的**契约化结果**（成功、降级、钳位都从这里读）。"""

    ok: bool = False
    degraded: bool = False
    degrade_reason: str = ""
    asof_date: str = ""
    market_regime: str = ""
    equity_cap: float = float(C.TA_EQUITY_CAP_MIN)
    equity_cap_raw: Optional[float] = None
    equity_cap_clamped: bool = False
    defensive_allocation: str = ""
    veto_codes: list = field(default_factory=list)
    veto_details: list = field(default_factory=list)
    rationale: str = ""
    rationale_truncated: bool = False
    warnings: list = field(default_factory=list)
    raw_text: str = ""
    raw_json: Optional[dict] = None

    def as_dict(self) -> dict:
        return {
            "ok": bool(self.ok),
            "degraded": bool(self.degraded),
            "degrade_reason": self.degrade_reason,
            "asof_date": self.asof_date,
            "market_regime": self.market_regime,
            "equity_cap": float(self.equity_cap),
            "equity_cap_raw": self.equity_cap_raw,
            "equity_cap_clamped": bool(self.equity_cap_clamped),
            "defensive_allocation": self.defensive_allocation,
            "veto_codes": list(self.veto_codes),
            "veto_details": list(self.veto_details),
            "rationale": self.rationale,
            "rationale_truncated": bool(self.rationale_truncated),
            "warnings": list(self.warnings),
        }


def _fail(reason: str, raw_text: str = "", raw_json: Optional[dict] = None) -> TaDecision:
    """构造一个**降级**决策（🔴 降级必须是显式事件，绝不静默）。"""
    return TaDecision(
        ok=False,
        degraded=True,
        degrade_reason=reason,
        raw_text=raw_text,
        raw_json=raw_json,
    )


def _strict_validate(doc: Any) -> Optional[str]:
    """手写严格校验器：返回 **None**（通过）或**错误描述**（判红）。

    🔴 判红条件（**只这些**，其余一律不许宽松通过）：
      * 顶层不是 object / 缺必填字段 / 多余字段
      * 字段类型不符（`equity_cap` 必须是 number 且不是 bool；`veto_list` 必须是 list……）
      * 枚举越界（`market_regime` / `defensive_allocation` / `reason_type`）
      * 格式错（`asof_date` 不是 `YYYY-MM-DD`；`code` 不是 6 位数字）
      * `rationale` 为空串
    """
    if not isinstance(doc, dict):
        return "顶层不是 object"
    req = TA_JSON_SCHEMA["required"]
    missing = [k for k in req if k not in doc]
    if missing:
        return "缺必填字段：%s" % ",".join(missing)
    extra = [k for k in doc if k not in TA_JSON_SCHEMA["properties"]]
    if extra:
        return "出现未定义字段：%s" % ",".join(sorted(extra))

    if not isinstance(doc["asof_date"], str) or not _DATE_RE.match(doc["asof_date"]):
        return "asof_date 格式非法（须 YYYY-MM-DD）"
    if doc["market_regime"] not in C.TA_REGIMES:
        return "market_regime 非法：%r" % (doc["market_regime"],)
    if doc["defensive_allocation"] not in C.TA_DEFENSIVE_ALLOCATIONS:
        return "defensive_allocation 非法：%r" % (doc["defensive_allocation"],)

    cap = doc["equity_cap"]
    if isinstance(cap, bool) or not isinstance(cap, (int, float)):
        return "equity_cap 类型非法（须 number）"
    if not (-1.0 <= float(cap) <= 1.0):
        return "equity_cap 越出 [-1, 1]"

    if not isinstance(doc["veto_list"], list):
        return "veto_list 类型非法（须 array）"
    for i, item in enumerate(doc["veto_list"]):
        if not isinstance(item, dict):
            return "veto_list[%d] 不是 object" % i
        for k in ("code", "reason_type", "summary"):
            if k not in item:
                return "veto_list[%d] 缺字段 %s" % (i, k)
        extra_i = [k for k in item if k not in ("code", "reason_type", "summary")]
        if extra_i:
            return "veto_list[%d] 出现未定义字段：%s" % (i, ",".join(sorted(extra_i)))
        if not isinstance(item["code"], str) or not _CODE_RE.match(item["code"]):
            return "veto_list[%d].code 格式非法（须 6 位数字）" % i
        if item["reason_type"] not in C.TA_REASON_TYPES:
            return "veto_list[%d].reason_type 非法：%r" % (i, item["reason_type"])
        if not isinstance(item["summary"], str) or not item["summary"].strip():
            return "veto_list[%d].summary 为空" % i
        if len(item["summary"]) > 200:
            return "veto_list[%d].summary 超长（>200）" % i

    if not isinstance(doc["rationale"], str) or not doc["rationale"].strip():
        return "rationale 为空或类型非法"
    return None


def jsonschema_crosscheck(doc: Any) -> Optional[str]:
    """若装了 `jsonschema`，用标准实现**旁路交叉校验**（返回错误描述或 None）。

    🔴 只作**交叉验证**用（自测里证明手写判定 == 标准判定）；
    **不装也不影响主流程**（主判定永远是手写严格校验器）。
    """
    try:
        import jsonschema  # type: ignore
    except Exception:
        return None
    try:
        jsonschema.validate(instance=doc, schema=TA_JSON_SCHEMA)
    except Exception as exc:
        msg = str(exc)
        return msg.splitlines()[0] if msg else type(exc).__name__
    return None


def clamp_equity_cap(value: float) -> tuple:
    """规则层硬边界钳位：把 `equity_cap` 夹进 `[TA_EQUITY_CAP_MIN, TA_EQUITY_CAP_MAX]`。

    返回 ``(clamped_value, was_clamped)``。
    """
    v = float(value)
    lo = float(C.TA_EQUITY_CAP_MIN)
    hi = float(C.TA_EQUITY_CAP_MAX)
    cv = min(max(v, lo), hi)
    return cv, (cv != v)


def validate_ta_json(
    raw: Any,
    *,
    signal_date: str,
    candidate_codes: Optional[list] = None,
) -> TaDecision:
    """校验 + 钳位 + 降级 —— **TA 输出的唯一入口**。

    参数
    ----
    raw            : TA 的原始输出（字符串或已解析的 dict）
    signal_date    : 信号日（`asof_date` 必须与之相等 ⇒ 否则判红降级）
    candidate_codes: Top-8 候选代码；用于「否决名单里出现非候选代码」的语义丢弃

    返回
    ----
    :class:`TaDecision`（`ok` / `degraded` / 钳位痕迹 / 警告全在里面）
    """
    raw_text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
    doc: Any
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return _fail("TA 输出为空", raw_text=raw_text)
        # 🔴 TA 有时会裹 markdown 代码块 ⇒ 先剥围栏（**只剥围栏，不做任何内容修补**）
        if text.startswith("```"):
            lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
            text = "\n".join(lines).strip()
        try:
            doc = json.loads(text)
        except Exception as exc:
            return _fail("TA 输出不是合法 JSON（%s）" % type(exc).__name__, raw_text=raw_text)
    else:
        doc = raw

    err = _strict_validate(doc)
    if err is not None:
        return _fail("JSON Schema 校验失败：%s" % err, raw_text=raw_text,
                     raw_json=doc if isinstance(doc, dict) else None)

    dec = TaDecision(
        ok=True,
        degraded=False,
        asof_date=str(doc["asof_date"]),
        market_regime=str(doc["market_regime"]),
        defensive_allocation=str(doc["defensive_allocation"]),
        rationale=str(doc["rationale"]),
        raw_text=raw_text,
        raw_json=doc,
    )

    # ---- 语义检查 ①：asof_date 必须等于信号日（因果）----
    if dec.asof_date != str(signal_date):
        return _fail("asof_date(%s) 与信号日(%s) 不一致 ⇒ 因果违规" % (dec.asof_date, signal_date),
                     raw_text=raw_text, raw_json=doc)

    # ---- 硬边界钳位：equity_cap → [0.0, 0.80]（**不降级**，只记钳位痕迹）----
    raw_cap = float(doc["equity_cap"])
    capped, was_clamped = clamp_equity_cap(raw_cap)
    dec.equity_cap_raw = raw_cap
    dec.equity_cap = capped
    dec.equity_cap_clamped = was_clamped
    if was_clamped:
        dec.warnings.append(
            "equity_cap 越出 [%.2f, %.2f] ⇒ 已钳位：%.4f → %.4f"
            % (C.TA_EQUITY_CAP_MIN, C.TA_EQUITY_CAP_MAX, raw_cap, capped)
        )

    # ---- 硬边界钳位：rationale 超长 ⇒ 截断（**不降级**）----
    if len(dec.rationale) > int(C.TA_RATIONALE_MAX_CHARS):
        dec.rationale = dec.rationale[: int(C.TA_RATIONALE_MAX_CHARS)]
        dec.rationale_truncated = True
        dec.warnings.append("rationale 超长 ⇒ 已截断到 %d 字" % int(C.TA_RATIONALE_MAX_CHARS))

    # ---- 语义丢弃：否决名单里的非候选代码（**不降级**，只记 warning）----
    cand = {str(c) for c in (candidate_codes or [])}
    kept_codes: list = []
    kept_details: list = []
    for item in doc["veto_list"]:
        code = str(item["code"])
        if cand and code not in cand:
            dec.warnings.append("否决代码 %s 不在 Top-%d 候选内 ⇒ 丢弃该条否决"
                                % (code, len(cand)))
            continue
        kept_codes.append(code)
        kept_details.append({
            "code": code,
            "reason_type": str(item["reason_type"]),
            "summary": str(item["summary"]),
        })
    dec.veto_codes = kept_codes
    dec.veto_details = kept_details
    return dec


def build_prompt(payload: dict) -> str:
    """TA 的提示词模板：**只吃蒸馏后的 5 维摘要**，**只许输出 JSON**。

    🔴 提示词里明确三件事（对应 V2 的三个病根）：
      ① 只依据给定的 5 维摘要与政策情报判断，**不要编造未给出的数据**；
      ② **只输出一个 JSON 对象**，不要任何解释性散文；
      ③ `equity_cap` 是**精确数字**（不是「大概 48%」这种散文）。
    """
    return (
        "你是一个 ETF 组合的宏观裁决者。你会收到**一个信号日**的候选摘要 JSON。\n"
        "规则：\n"
        "1) 只能使用输入 JSON 里的数据，不得编造任何未给出的数字或事实；\n"
        "2) 只输出**一个 JSON 对象**，不要输出任何解释性文字、不要用 markdown 代码块；\n"
        "3) equity_cap 必须是 0 到 1 之间的精确数字；\n"
        "4) 否决必须写进 veto_list，每条给出 code / reason_type / summary；\n"
        "5) rationale 不超过 %d 字。\n"
        "输出 JSON 必须严格符合以下结构：\n%s\n"
        "输入 JSON：\n%s\n"
        % (int(C.TA_RATIONALE_MAX_CHARS),
           json.dumps(TA_JSON_SCHEMA, ensure_ascii=False, indent=2),
           json.dumps(payload, ensure_ascii=False, indent=2))
    )
