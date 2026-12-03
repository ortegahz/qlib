# -*- coding: utf-8 -*-
"""🔴 2026-12-02：**分散闸门的处置结果必须披露到执行卡的 warnings 上**。

【事故（用户读卡发现）】
规则层（`final_rebalance_plan.py`）把「分散闸门剔除 512890 红利低波ETF」如实写进
`final_rebalance_plan.json` 的 `ta_screening["diversity_gate"]["dropped"]`，
但**实盘执行卡上只字未提 512890、也只字未提分散闸门**
⇒ 用户读卡时看到「红利 ETF 消失了」却**看不到原因** ⇒ 交付件自相矛盾。

【本文件钉死的口径（只测**披露层**，不碰任何决策与数值）】
  ① **无闸门**（`plan_json` 里没有 `diversity_gate`）⇒ **不许**出现闸门文字；
  ② **有闸门但 `dropped` 为空** ⇒ **不许**出现闸门文字（**不许恒定套话**，
     例如「本轮无标的被闸门剔除」）；
  ③ **有剔除** ⇒ 追加**一条** warning，且必须同时包含：
     代码 / 名称 / 冲突对象（`conflict_with`）/ 判定依据与阈值 / 闸门边界；
  ④ `kind == "unverifiable"` ⇒ 必须点名「不可核验 ⇒ 新开仓候选不放行」；
  ⑤ **容错**：闸门块缺失 / `None` / 结构异常 ⇒ **不抛错、不伪造**；
  ⑥ **决策与数值字段零变化**：`orders / post_trade / cash_flow / account`
     在「有闸门」与「无闸门」两张卡上必须**逐字段相同**（只加 warnings 文本）。

【为什么放在这里（不在 `manu/daily/tests/`）】
`manu/daily/` 是**已登记过期副本**（`manu/tools/check_mirror_pairs.py` 的豁免目录）
⇒ 本文件**只放活链一侧**（`manu/etf_rotation/daily/tests/`），不复制到过期副本。
"""
from __future__ import annotations

import sys
from pathlib import Path

DAILY_DIR = Path(__file__).resolve().parents[1]
if str(DAILY_DIR) not in sys.path:
    sys.path.insert(0, str(DAILY_DIR))

import agents_rebalance  # noqa: E402

#: 真机口径（**12-02 上午那版卡**的账户口径）：账户总资产 / 现金 / 持仓
#:    ⚠️ 与 12-02 **收盘**口径（30,310.27 / 18,144.97 / 12,165.30 / 双持仓）**不是同一份快照**
#:    ⇒ 本文件只作**形状**夹具（分散披露字段），**不作账户口径断言**（口径断言见 test_report_order_permission.py）。
ACCOUNT = {
    "total_assets": 30035.57,
    "cash": 23367.37,
    "market_value": 6668.20,
    "positions": [
        {"code": "512800", "name": "银行ETF华宝", "shares": 7700, "market_value": 6668.20},
    ],
}

#: 🔴 **真机产物**（`final_rebalance_plan.json` → `ta_screening["diversity_gate"]`）
#:    逐字照抄交付件 ⇒ 测试不靠"自造形状"糊弄。
REAL_DIVERSITY_GATE = {
    "enabled": True,
    "thresholds": {"overlap": 0.2, "corr": 0.75, "corr_window": 60},
    "dropped": [
        {
            "code": "512890",
            "name": "红利低波ETF华泰柏瑞",
            "reason": (
                "🔴 分散闸门：与已入选的 512800 银行ETF华宝 "
                "穿透成分重叠度 38.96% > 20%；60 日相关性 0.837 > 0.75 "
                "⇒ **不许同时持有**（穿透成分重叠度 > 20% 或 60 日相关性 > 0.75）"
            ),
            "conflict_with": "512800",
            "kind": "conflict",
        }
    ],
    "held_conflicts": [],
    "n_pairs": 231,
    "note": (
        "🔴 分散闸门（2026-12-02 用户拍板）：穿透成分重叠度 > 20% **或** "
        "corr60 > 0.75 ⇒ **高相关的两只 ETF 不许同时入选**"
        "（只约束新买入；持仓席优先、不被动清仓）"
    ),
}


def _hold_row() -> dict:
    """研究链对 `512800` 的结论：**维持 7700 股**。"""
    return {
        "code": "512800", "name": "银行ETF华宝", "action": "持有",
        "current_shares": 7700, "price": 0.917, "price_date": "2026-12-01",
        "target_shares": 7700, "delta_shares": 0,
        "target_weight": 0.16, "target_amount": 7060.90,
        "reason": "入选本期组合",
    }


def _card(plan_json: dict | None = None, **kwargs) -> dict:
    params = {
        "actions": [_hold_row()],
        "account": ACCOUNT,
        "asof": "2026-12-01",
        "execution_date": "2026-12-02",
        "max_amount": 6007.11,
        "lot_size": 100,
        "cash_buffer_min": 400.0,
        "cash_buffer_max": 400.0,
        "live_trade": False,
        "node_reprice_ok": True,
        "node_reprice_error": "",
    }
    if plan_json is not None:
        params["plan_json"] = plan_json
    params.update(kwargs)
    return agents_rebalance.build_execution_card(**params)


def _gate_warnings(card: dict) -> list[str]:
    """卡上**与分散闸门有关**的 warning（同一层多处文字都算）。"""
    return [w for w in (card.get("warnings") or []) if "分散闸门" in str(w)]


# --------------------------------------------------------------------------- #
# 分支 ①：无闸门 ⇒ 不许出现闸门文字
# --------------------------------------------------------------------------- #
def test_no_gate_means_no_diversity_warning() -> None:
    """`plan_json` 里没有 `diversity_gate` ⇒ 卡上**不许**提分散闸门。"""
    card = _card({"ta_screening": {"rejected": []}})
    assert not _gate_warnings(card), f"无闸门却凭空披露了闸门：{_gate_warnings(card)}"
    assert not _gate_warnings(_card(None))


# --------------------------------------------------------------------------- #
# 分支 ②：有闸门但没人被剔除 ⇒ 不许恒定套话
# --------------------------------------------------------------------------- #
def test_empty_dropped_must_not_emit_constant_boilerplate() -> None:
    """`dropped` 为空 ⇒ **不许**出现「本轮无人被剔除」之类的恒定套话。"""
    gate = {
        "enabled": True,
        "thresholds": {"overlap": 0.2, "corr": 0.75, "corr_window": 60},
        "dropped": [],
        "held_conflicts": [],
        "n_pairs": 231,
        "note": REAL_DIVERSITY_GATE["note"],
    }
    card = _card({"ta_screening": {"diversity_gate": gate}})
    assert not _gate_warnings(card), (
        f"闸门无人剔除却恒定套话：{_gate_warnings(card)}"
    )


# --------------------------------------------------------------------------- #
# 分支 ③：有剔除 ⇒ 一条 warning，点名代码/名称/冲突对象/依据/阈值/边界
# --------------------------------------------------------------------------- #
def test_dropped_is_disclosed_with_conflict_reason_thresholds_and_boundary() -> None:
    """被剔除标的 ⇒ 卡上必须**一条** warning 说清「谁、跟谁、凭什么、边界是什么」。"""
    card = _card({"ta_screening": {"diversity_gate": REAL_DIVERSITY_GATE}})
    hits = _gate_warnings(card)
    assert len(hits) == 1, f"闸门 warning 必须**恰好一条**，实得 {len(hits)} 条：{hits}"
    text = hits[0]

    # ① 点名被剔除标的：代码 + 名称
    assert "512890" in text, text
    assert "红利低波ETF华泰柏瑞" in text, text
    # ② 点名冲突对象（`conflict_with`）
    assert "512800" in text, text
    # ③ 判定依据的数值与阈值（来自 `reason` 与 `thresholds`，不许自己编）
    assert "38.96%" in text, text
    assert "0.837" in text, text
    assert "20%" in text, text
    assert "0.75" in text, text
    assert "60" in text, text
    # ④ 闸门边界：只约束新买入；持仓席优先、不被动清仓
    assert "只约束新买入" in text, text
    assert "持仓席优先" in text, text
    assert "不被动清仓" in text, text


def test_unverifiable_drop_is_named_as_not_releasable() -> None:
    """`kind == "unverifiable"`（成分查不到且相关性算不出）⇒ 必须点名「不可核验 ⇒ 不放行」。"""
    gate = {
        "enabled": True,
        "thresholds": {"overlap": 0.2, "corr": 0.75, "corr_window": 60},
        "dropped": [
            {
                "code": "512890",
                "name": "红利低波ETF华泰柏瑞",
                "reason": (
                    "🔴 分散闸门：与 512800 的**成分权重/相关性都查不到**"
                    " ⇒ 重合度**不可核验** ⇒ 新开仓候选 **fail-closed**（不许买）"
                ),
                "conflict_with": "512800",
                "kind": "unverifiable",
            }
        ],
    }
    hits = _gate_warnings(_card({"ta_screening": {"diversity_gate": gate}}))
    assert len(hits) == 1, hits
    text = hits[0]
    assert "不可核验" in text, text
    assert "新开仓候选" in text, text
    assert "不放行" in text, text


# --------------------------------------------------------------------------- #
# 容错：缺失 / None / 结构异常 ⇒ 不抛错、不伪造
# --------------------------------------------------------------------------- #
def test_malformed_gate_blocks_are_tolerated() -> None:
    """闸门块缺失 / None / 结构异常 ⇒ **不抛错**，也**不许**伪造披露。"""
    broken_plans = [
        {"ta_screening": {"diversity_gate": None}},
        {"ta_screening": {"diversity_gate": "not-a-dict"}},
        {"ta_screening": {"diversity_gate": {"thresholds": {"overlap": 0.2}}}},
        {"ta_screening": {"diversity_gate": {"dropped": None, "thresholds": None}}},
        {"ta_screening": {"diversity_gate": {"dropped": "512890", "thresholds": "x"}}},
        {"ta_screening": {"diversity_gate": {"dropped": ["512890"], "thresholds": {}}}},
        {"ta_screening": {"diversity_gate": {"dropped": [None, 7], "thresholds": {}}}},
        {"ta_screening": None},
        {},
    ]
    for plan in broken_plans:
        card = _card(plan)                      # 不许抛错
        assert not _gate_warnings(card), f"结构异常却伪造了披露：{plan} ⇒ {_gate_warnings(card)}"


def test_partial_drop_entry_names_the_gaps_instead_of_inventing_them() -> None:
    """条目字段残缺 ⇒ **点名缺什么**（不许编造名称/冲突对象/阈值）。"""
    gate = {"thresholds": {}, "dropped": [{"code": "512890"}]}
    hits = _gate_warnings(_card({"ta_screening": {"diversity_gate": gate}}))
    assert len(hits) == 1, hits
    text = hits[0]
    assert "512890" in text, text
    assert "（名称缺失）" in text, text
    assert "（闸门未点名冲突对象）" in text, text
    assert "红利" not in text, f"编造了闸门没给的名称：{text}"
    assert "20%" not in text, f"编造了闸门没给的阈值：{text}"


def test_decision_fields_are_untouched_by_the_disclosure() -> None:
    """**只加 warnings 文本** ⇒ `orders / post_trade / cash_flow / account` 逐字段不变。"""
    plain = _card({"ta_screening": {"rejected": []}})
    gated = _card({"ta_screening": {"diversity_gate": REAL_DIVERSITY_GATE}})
    for key in ("orders", "post_trade", "cash_flow", "account"):
        assert plain[key] == gated[key], f"披露层越权改了决策/数值字段：{key}"


def test_mirror_exemption_stays_registered_and_visible() -> None:
    """🔴 2026-12-03：`manu/daily/` 是**已登记过期副本**（`check_mirror_pairs.py` 的豁免目录）
    ⇒「活链与镜像逐字节一致」**不是**本项目的纪律（📏 `rules.md §十四.125` 铁律五
    ＋ `manu/etf_rotation/tests/test_mirror_pairs_guard.py::M6`：「`manu/daily/` 两侧
    **确实不一致** ⇒ 必须**零误伤**」⇒ 两侧**允许**不一致；`rules.md` 11-23 复核条目
    亦明写「`manu/daily/`（已登记过期副本）⇒ **一条都不动**」）。
    ⇒ 本条改钉**真正生效**的两条纪律（不许让豁免变成逃逸口）：
      ① 豁免目录**必须仍然存在**（不许把过期副本删掉来「消掉豁免」）；
      ② 豁免**必须仍然显式登记**（不许偷偷把过期副本改造成活链镜像）。
    🔴 变异反证：删掉豁免目录 ⇒ ① 红；删掉 `EXEMPT_REL_DIRS` 里的 `"daily/"` ⇒ ② 红。
    """
    live = Path(__file__).resolve().parents[1] / "agents_rebalance.py"
    mirror = live.parents[2] / "daily" / "agents_rebalance.py"
    assert live.is_file(), f"找不到活链文件：{live}"
    assert mirror.is_file(), f"豁免目录里的过期副本被删了：{mirror}（豁免不许变成逃逸口）"
    tool = live.parents[2] / "tools" / "check_mirror_pairs.py"
    assert tool.is_file(), f"找不到镜像纪律闸门：{tool}"
    text = tool.read_text(encoding="utf-8")
    assert "EXEMPT_REL_DIRS" in text, "镜像纪律闸门里没有豁免清单 ⇒ 过期副本会被当成活链镜像"
    assert '"daily/"' in text, "豁免清单里没有 manu/daily/ ⇒ 已登记过期副本失去豁免身份"
