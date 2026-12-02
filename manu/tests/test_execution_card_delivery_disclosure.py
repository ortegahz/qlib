"""执行卡**交付面披露**回归（2026-12-02 续十三 · 用户复盘发现）。

【背景：09:39 那张《2026-12-02 实盘执行卡》的两处交付面缺陷】
① **限价参考区间放大约 100 倍** ⇒ 下单不可用：
   旧交付面把**金额口径**的 ``est_slippage``（**元**）直接当**每股价格**加减
   ⇒ 512890（现价 1.246、单笔 5233.2 元 ⇒ est_slippage 0.52332 元）
   区间被算成 ``0.7227 ~ 1.7693``；512800（0.906 / est_slippage 0.17214 元）
   被算成 ``0.7339 ~ 1.0781`` ⇒ **两个都是错的**（每股口径的正解是 ±1 个价位）。
② **生效权益上限没上卡**：``constraints`` 里只有费率/现金缓冲类约束，
   没有「本轮生效的权益上限」⇒ 读者看到「目标 5 只、只建 2 只」却**无从判红**
   （用户 12-01 就被「上限跳到 80%」坑过一次）。

【修法】
* ``_limit_price_band()`` —— **每股**口径：参考价 ± 滑点率，且**至少 1 个最小价位**（ETF 0.001）
  ⇒ 卡上每笔带 ``limit_price_low`` / ``limit_price_high``；
* ``build_execution_card()`` —— 把**生效权益上限 + 立场 + 口径**如实上卡
  （``constraints.equity_cap_*`` ＋ 顶层 ``equity_cap_ta_recommendation`` ＋ 一条披露）。

【为什么要有这组测试】
上一轮「代码已改完、回归也过了」≠ **修复被真正执行过**：
调用点 bug（对 str 调 ``.isoformat()``）直到**真跑一次批次**才暴露
⇒ 交付面修复必须有「函数级 ＋ **调用点**」两层验证。
"""
from __future__ import annotations

import importlib.util
import pathlib

DAILY_DIR = pathlib.Path(__file__).resolve().parents[1] / "daily"


def _load_ar():
    path = DAILY_DIR / "agents_rebalance.py"
    spec = importlib.util.spec_from_file_location("agents_rebalance_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _card(module, *, plan_json=None, actions=None):
    account = {
        "total_assets": 30350.69,
        "cash": 23374.49,
        "positions": [
            {"code": "512800", "name": "银行ETF华宝", "shares": 7700, "market_value": 6976.20},
        ],
    }
    acts = actions if actions is not None else [
        {
            "code": "512890", "name": "红利低波ETF华泰柏瑞",
            "price": 1.246, "price_date": "2026-12-01",
            "target_shares": 4200, "delta_shares": 4200, "reason": "入选本期组合",
        },
    ]
    return module.build_execution_card(
        actions=acts,
        account=account,
        asof="2026-12-01",
        execution_date="2026-12-02",
        node_json={"actions": acts, "meta": {}},
        plan_json=plan_json,
        live_trade=True,
        node_reprice_ok=True,
        silent_defense=False,
    )


def test_限价区间是每股口径_不是金额口径():
    module = _load_ar()
    low, high = module._limit_price_band(1.246, 0.0001)
    assert (low, high) == (1.245, 1.247)
    # 🔴 旧口径（金额滑点当每股价）⇒ 区间被放大 ~100 倍 ⇒ 必须与正解不同
    legacy = (1.246 - 0.52332, 1.246 + 0.52332)
    assert (low, high) != legacy


def test_限价区间至少跨一个最小价位():
    module = _load_ar()
    low, high = module._limit_price_band(0.906, 0.0001)
    assert high - low >= 0.001 - 1e-9
    assert low <= 0.906 <= high


def test_执行卡每笔带每股口径限价区间():
    module = _load_ar()
    card = _card(module)
    order = (card.get("orders") or [])[0]
    assert order.get("limit_price_low") == 1.245
    assert order.get("limit_price_high") == 1.247


def test_执行卡披露生效权益上限与立场():
    module = _load_ar()
    plan = {
        "ta_screening": {
            "equity_cap": 0.8,
            "equity_cap_effective": 0.35,
            "equity_cap_breach": 0.0,
            "equity_cap_ta_recommendation": {
                "stance": "bearish", "reason": "bearish_fallback_cap", "effective_cap": 0.35,
            },
        },
    }
    card = _card(module, plan_json=plan)
    cs = card.get("constraints") or {}
    assert cs.get("equity_cap_effective") == 0.35
    assert cs.get("equity_cap_base") == 0.8
    assert cs.get("equity_cap_stance") == "bearish"
    assert cs.get("equity_cap_reason") == "bearish_fallback_cap"
    rec = card.get("equity_cap_ta_recommendation") or {}
    assert rec.get("stance") == "bearish"
    assert rec.get("effective_cap") == 0.35
    blob = "\n".join(str(w) for w in (card.get("warnings") or []))
    assert "生效权益上限" in blob
    assert "35%" in blob


def test_计划件没有上限时卡不编上限():
    module = _load_ar()
    card = _card(module, plan_json={"ta_screening": {}})
    cs = card.get("constraints") or {}
    assert cs.get("equity_cap_effective") is None
    blob = "\n".join(str(w) for w in (card.get("warnings") or []))
    assert "生效权益上限" not in blob


def test_变异反证_金额口径限价必被排除():
    """变异体：旧交付面用 ``price ± est_slippage``（金额口径）⇒ 区间被放大约 100 倍
    ⇒ 正解必须与之不等 ⇒ 证明本组测试有鉴别力。"""
    px, est_slippage_amount = 1.246, 0.52332
    legacy_band = (px - est_slippage_amount, px + est_slippage_amount)
    assert legacy_band[0] < 1.0 < 1.246          # 旧口径下沿跌破 1 元 ⇒ 明显不可用
    module = _load_ar()
    assert module._limit_price_band(px, 0.0001) != legacy_band
