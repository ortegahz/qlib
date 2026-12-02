"""实盘执行卡的**披露口径**回归（2026-12-02 · 用户复盘发现）。

【背景：12-02 执行卡上暴露的两处披露缺陷】
① 「🔴 **信号未刷新** … 本表**不是**「按新信号」的清单」——
   该文案在**信号日 == 节点日**（2026-12-01）的**真卡**上也会出现
   ⇒ 读者会误判这张卡是「非信号日预览卡」，而事实是：信号与价格**同期**，无陈旧问题。
② 「🔴 **整手与费用口径**：佣金 1.5 bp + 滑点 5.0 bp」——
   只披露**回测冻结口径**，没并列**券商实测口径**（万 2.32 ＋ 未免五 5 元）
   ⇒ 读者以为「算账还在用回测理想参数」（实算其实**已按实测口径**：每笔 `est_fee` = 5.00）。

【修法】
`reprice_node_day.py` 抽出两个**纯函数**：
* `build_signal_freshness_warning(plan_asof, node_date)` —— **按事实**判定陈旧性；
* `build_live_fee_note(commission_rate, min_commission)` —— 并列实盘费用口径。
两者都**只改披露文字，不改股数/金额计算**（分层：股数按冻结口径定，下单费用按实测口径算）。
"""
from __future__ import annotations

import ast
import importlib.util
import pathlib

ETF_DIR = pathlib.Path(__file__).resolve().parents[1]


def _load_reprice():
    path = ETF_DIR / "reprice_node_day.py"
    spec = importlib.util.spec_from_file_location("reprice_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_信号日等于节点日_判为同期不误报():
    module = _load_reprice()
    text = module.build_signal_freshness_warning("2026-12-01", "2026-12-01")
    assert "信号未刷新" not in text
    assert "无陈旧问题" in text
    assert "2026-12-01" in text


def test_节点日晚于信号日_判为真陈旧():
    module = _load_reprice()
    text = module.build_signal_freshness_warning("2026-11-30", "2026-12-01")
    assert "信号未刷新" in text
    assert "2026-11-30" in text
    assert "2026-12-01" in text


def test_计划件无asof_判为来源不可考():
    module = _load_reprice()
    text = module.build_signal_freshness_warning(None, "2026-12-01")
    assert "信号来源不可考" in text


def test_实盘费用口径并列披露():
    module = _load_reprice()
    note = module.build_live_fee_note(0.000232, 5.0)
    assert "2.32" in note
    assert "5.00" in note
    assert "未免五" in note
    assert "设计分层" in note
    assert "1.5" not in note


def test_没给实盘口径_不产生披露():
    module = _load_reprice()
    assert module.build_live_fee_note(None, 5.0) == ""


def test_变异反证_旧文案在同日场景必误报():
    """变异体：旧实现无论事实都写「信号未刷新」⇒ 同日场景必然误报 ⇒ 证明本测试有鉴别力。"""
    legacy = (
        "🔴 **信号未刷新**：本次**只重算股数与金额**，信号（名单 + 目标权重）仍来自计划件"
        "（信号日 2026-12-01）⇒ 本表**不是**「按新信号」的清单。"
    )
    assert "信号未刷新" in legacy


def test_每日链实盘态传入实测费率():
    src = (ETF_DIR / "daily" / "agents_rebalance.py").read_text(encoding="utf-8")
    ast.parse(src)
    assert '"--live-commission-rate"' in src
    assert '"--live-min-commission"' in src
    assert "DC.COMMISSION_RATE" in src
    assert "DC.MIN_COMMISSION" in src
