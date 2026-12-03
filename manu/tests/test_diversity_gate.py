#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 2026-12-02（用户拍板）：**分散闸门**（`manu/etf_rotation/diversity.py`）单元测试。

【被测对象】
  ① `manu/etf_rotation/diversity.py` —— 分散闸门的**唯一事实源**
     （`compute_diversity_pairs()` / `apply_diversity_gate()`）；
  ② `manu/etf_rotation/final_rebalance_plan.py::apply_ta_screening()` 里的**接线段**
     （2026-12-02 新接：闸门剔除 ⇒ `ta_screening["diversity_gate"]` 如实披露）。

【为什么要有这个闸门】
实盘卡出现「`512800` 银行ETF ＋ `512890` 红利低波ETF」**同时入选**：
两者底层是同一批银行股 ⇒ 组合对银行板块的真实敞口**翻倍** ⇒「买 5 只 ETF」形同虚设。
现役三层都拦不住：规则层冲突对（0.90 / 0.95）太松、静态同族靠**名称关键词**、
冻结件不设同族上限 ⇒ 只能拿**实测**（穿透成分重叠度 ＋ 滚动相关性）当判据。

【口径（逐条钉死，测试名与本节一一对应）】
  ① **重叠度** = `engine.filters._weight_overlap`
     （= `Σ_i min(w_A,i, w_B,i)` / `min(Σw_A, Σw_B)`）
     ⇒ 阈值 `DIVERSITY_OVERLAP_THRESHOLD = 0.20`；
  ② **相关性** = `engine.features.compute_corr_matrix` 的 `corr{DIVERSITY_CORR_WINDOW=60}`
     ⇒ 阈值 `DIVERSITY_CORR_THRESHOLD = 0.75`；
  ③ **只约束新买入**：**已在持仓的那只永远保留**（持仓优先、不被动清仓）
     ⇒ 被剔除的永远是**新开仓候选**；
  ④ **不可核验 ≠ 不冲突**：成分权重查不到（`weight_overlap_ready=False`）**且**
     相关性算不出来 ⇒ 新开仓候选 **fail-closed**（不许买）；已在持仓的**只披露**；
  ⑤ **无未来函数**：相关性只用到 `asof`（含）为止 ⇒ `asof` 之后的价格**一律不参与**；
  ⑥ **阈值单一事实源**：`config.DIVERSITY_*` 与 `diversity.DEFAULT_*` 必须一致。
  ⑦ **贪心按最终分降序**（2026-12-02 缺陷修正）：最高分的候选**先占席**，
     不许被低分候选反过来挤掉（缺陷实现是**升序** ⇒ 最高分反被剔）；
  ⑧ **输出沿用调用方顺序**：闸门只决定「**谁占席**」，**不改交付件的行序**。

【夹具说明】
全部**合成数据**（pandas DataFrame）⇒ 本地直接能跑，**不依赖** `/mnt/data` 的真实数据。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd


def _find_etf_dir() -> Path:
    """定位 `manu/etf_rotation/`（**含** `diversity.py` / `config.py`）。

    🔴 本文件有**两个镜像位置**（`manu/etf_rotation/tests/` 与 `manu/tests/`）
    ⇒ **不许**用固定的 `parents[N]` 定位 ⇒ 改成向上搜索。
    """
    here = Path(__file__).resolve()
    for parent in here.parents:
        if parent.name == "etf_rotation" and (parent / "diversity.py").is_file():
            return parent
        candidate = parent / "etf_rotation"
        if (candidate / "diversity.py").is_file():
            return candidate
    raise AssertionError("找不到 manu/etf_rotation/（内含 diversity.py）")


#: `manu/etf_rotation/` 目录
ETF_DIR = _find_etf_dir()

#: 🔴 `manu/etf_rotation/` 必须排在 `sys.path` **最前**
#:    ⇒ 两个镜像位置都命中**同一套实现**（`config` / `overlap` / `diversity` / `final_rebalance_plan`）。
if str(ETF_DIR) in sys.path:
    sys.path.remove(str(ETF_DIR))
sys.path.insert(0, str(ETF_DIR))


def _bind_config(etf_dir: Path):
    """保证 `sys.modules["config"]` 带着**分散闸门口径**（`DIVERSITY_*`）。

    🔴 **为什么必须显式管**：`manu/tests/`（镜像侧）的 `sys.path[0]` 是 `manu/`
    ⇒ `import config` 会命中 **V1** 的 `manu/config.py`
    （**没有** `DIVERSITY_*` ⇒ `diversity.py` / `final_rebalance_plan.py` 里的
    `C.DIVERSITY_*` 直接 AttributeError）⇒ 阈值口径会绑到错的模块上。

    🔴 **但已经带着口径的就绝不许换对象**：仓库里有测试用 `模块.C is 测试里的 C`
    钉「模块与测试读**同一份** config」⇒ 换对象会把它们全弄红
    ⇒ 判据取「**有没有** `DIVERSITY_*`」而不是「是不是同一个路径」
    （镜像侧将来把 `manu/config.py` 同步好之后，两份是逐字节一致的 ⇒ 同源同值）。
    """
    cached = sys.modules.get("config")
    if cached is not None and hasattr(cached, "DIVERSITY_GATE_ENABLED"):
        return cached          # 🔴 已经带着闸门口径 ⇒ 原样复用（不许换对象）
    wanted = (etf_dir / "config.py").resolve()
    spec = importlib.util.spec_from_file_location("config", wanted)
    if spec is None or spec.loader is None:
        raise AssertionError(f"无法加载 config：{wanted}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["config"] = module
    spec.loader.exec_module(module)
    return module


C = _bind_config(ETF_DIR)

import diversity as D  # noqa: E402  （被测对象：分散闸门）
import final_rebalance_plan as F  # noqa: E402  （被测对象：接线段）

#: 🔴 **信号日**（相关性只用到该日（含）为止 ⇒ 无未来函数）
_ASOF = pd.Timestamp("2026-12-01")

#: 🔴 合成成分权重表（列：`etf_code` / `instrument` / `weight_pct`）
#:    * `512800` 银行ETF       = SH600000 60% + SH600001 40%；
#:    * `512890` 红利低波ETF   = SH600000 40% + SH600002 60%
#:      ⇒ 与 `512800` 的重叠度 = `min(60, 40)` / `min(100, 100)` = **0.40**（> 0.20 ⇒ 必拦）；
#:    * `159915` 创业板ETF     = SZ300001 100% ⇒ 与谁都**不**重合（正例夹具）。
_HOLDINGS_ROWS = [
    {"etf_code": "512800", "instrument": "SH600000", "weight_pct": 60.0},
    {"etf_code": "512800", "instrument": "SH600001", "weight_pct": 40.0},
    {"etf_code": "512890", "instrument": "SH600000", "weight_pct": 40.0},
    {"etf_code": "512890", "instrument": "SH600002", "weight_pct": 60.0},
    {"etf_code": "159915", "instrument": "SZ300001", "weight_pct": 100.0},
]

#: 🔴 **成分完全不重叠**的两只（相关性闸门的专用夹具）：
#:    `512800` = SH600000 100%；`512890` = SH600900 100%
#:    ⇒ 重叠度 = **0.0** ⇒ 只可能被**相关性**拦下。
_DISJOINT_HOLDINGS_ROWS = [
    {"etf_code": "512800", "instrument": "SH600000", "weight_pct": 100.0},
    {"etf_code": "512890", "instrument": "SH600900", "weight_pct": 100.0},
]

#: 名称表（披露用）
_NAMES = {
    "512800": "银行ETF华宝",
    "512890": "红利低波ETF华泰柏瑞",
    "159915": "创业板ETF易方达",
}


def _holdings(rows=None) -> pd.DataFrame:
    """合成成分权重表；`rows=None` ⇒ 默认那套（512800 × 512890 重叠 0.40）。"""
    return pd.DataFrame(
        list(_HOLDINGS_ROWS if rows is None else rows),
        columns=["etf_code", "instrument", "weight_pct"],
    )


def _synthetic_prices(
    codes: list[str],
    *,
    n_days: int = 120,
    seed: int = 20261202,
    common_factor: bool = False,
) -> pd.DataFrame:
    """合成日线（列：`date` / `code` / `close`）⇒ **本地可跑**，不依赖真实数据。

    - `common_factor=False` ⇒ 每只 ETF 各走各的随机游走 ⇒ 两两**不相关**；
    - `common_factor=True`  ⇒ 所有代码共享**同一个随机游走因子**（各自只叠极小的噪声）
      ⇒ 日收益**高度相关**（实测 corr ≈ 0.998）⇒ 只可能被**相关性**闸门拦下。
    """
    rng = np.random.default_rng(seed)
    #: 120 个交易日（2026-06-01 起）⇒ **全部 ≤ asof**（末端 2026-11-13）
    dates = pd.bdate_range("2026-06-01", periods=n_days)
    factor = rng.standard_normal(n_days) * 0.01 if common_factor else None
    rows: list[dict] = []
    for code in codes:
        if factor is not None:
            returns = factor + rng.standard_normal(n_days) * 0.0005
        else:
            returns = rng.standard_normal(n_days) * 0.01
        close = 10.0 * np.cumprod(1.0 + returns)
        for date, price in zip(dates, close):
            rows.append({"date": date, "code": code, "close": float(price)})
    return pd.DataFrame(rows, columns=["date", "code", "close"])


def _future_prices(codes: list[str], base: pd.DataFrame) -> pd.DataFrame:
    """`asof` **之后**的干扰价格（若被误用 ⇒ 相关性窗口口径立刻变形）。

    🔴 故意造得「极端」：一只**暴涨**、一只**暴跌**且**恒定**
    ⇒ 一旦越过 `asof` 进入窗口 ⇒ 收益率方差为 0 ⇒ 相关性直接塌成 0.0
    ⇒ 用例 ⑦ 只要转红就说明**未来函数**漏进来了。
    """
    dates = pd.bdate_range("2026-12-02", periods=40)
    rows: list[dict] = []
    for index, code in enumerate(codes):
        last = float(base.loc[base["code"] == code, "close"].iloc[-1])
        factor = 1.02 if index == 0 else 0.98
        for date in dates:
            rows.append({"date": date, "code": code, "close": last * factor})
    return pd.DataFrame(rows, columns=["date", "code", "close"])


def _seats() -> list[dict]:
    """席位行（`code` / `name` / `final_score`）。

    🔴 `512890`（**新开仓候选**）的 `final_score` **高于**已在持仓的 `512800`
    ⇒ 用来钉死「**持仓优先**」：分数再高也不能把持仓席顶掉。
    """
    return [
        {"code": "512890", "name": _NAMES["512890"], "final_score": 1.45},
        {"code": "512800", "name": _NAMES["512800"], "final_score": 1.20},
    ]


def _pair(pairs: list[dict], a: str, b: str) -> dict:
    """从 `compute_diversity_pairs()` 的返回里取出 `(a, b)` 那一对。"""
    for p in pairs:
        if {p["a"], p["b"]} == {a, b}:
            return p
    raise AssertionError(f"pairs 里没有 ({a}, {b})：{pairs}")


def _codes(seats: list[dict]) -> list[str]:
    return [str(s["code"]) for s in seats]


# ══════════════════════════════════════════════════════════════════════════
# ① 重叠度互斥
# ══════════════════════════════════════════════════════════════════════════
def test_重叠度超阈值_新买入的那只被剔除():
    """🔴 口径 ①：**穿透成分重叠度 0.40 > 0.20** ⇒ 与已入选者互斥。

    `512800`（持仓）与 `512890`（新开仓候选）共享 SH600000
    ⇒ 重叠度 = `min(60, 40)` / `min(100, 100)` = 0.40
    ⇒ **新买入的那只（512890）被剔除**，理由里必须出现「分散闸门」。
    """
    seats = _seats()
    prices = _synthetic_prices(["512800", "512890"])
    pairs = D.compute_diversity_pairs(
        holdings=_holdings(), prices=prices, codes=_codes(seats), asof=_ASOF, names=_NAMES,
    )
    pair = _pair(pairs, "512800", "512890")
    assert pair["weight_overlap_ready"] is True, pair
    assert pair["weight_overlap"] > C.DIVERSITY_OVERLAP_THRESHOLD, pair
    assert pair["conflict"] is True, pair
    #: 🔴 触发原因必须**只有**重叠度（相关性是独立的另一条腿 ⇒ 不许混用）
    assert "重叠度" in pair["conflict_reason"], pair
    assert "相关性" not in pair["conflict_reason"], pair

    result = D.apply_diversity_gate(
        seats=seats, holdings=_holdings(), prices=prices, asof=_ASOF,
        names=_NAMES, held_codes={"512800"},
    )
    dropped = {d["code"]: d for d in result["dropped"]}
    assert "512890" in dropped, result
    assert "512800" not in dropped, result
    assert "分散闸门" in dropped["512890"]["reason"], dropped["512890"]
    assert dropped["512890"]["kind"] == "conflict", dropped["512890"]
    assert dropped["512890"]["conflict_with"] == "512800", dropped["512890"]


# ══════════════════════════════════════════════════════════════════════════
# ② 持仓优先
# ══════════════════════════════════════════════════════════════════════════
def test_持仓优先_已在持仓的那只永远保留():
    """🔴 口径 ③：**已在持仓的那只永远保留**（哪怕新候选的 `final_score` 更高）。

    🔴 理由（同仓既有纪律）：清仓换买另一只同质 ETF ⇒ 敞口几乎不变、却要付**两笔最低佣金**
    ⇒ 纯摩擦 ⇒ 闸门的净效果是「**新建仓不再叠加高相关的同质 ETF**」。
    """
    seats = _seats()
    new_score = next(s["final_score"] for s in seats if s["code"] == "512890")
    held_score = next(s["final_score"] for s in seats if s["code"] == "512800")
    assert new_score > held_score, "本用例的前提就是「新候选分数更高」"

    result = D.apply_diversity_gate(
        seats=seats, holdings=_holdings(), prices=None, asof=_ASOF,
        names=_NAMES, held_codes={"512800"},
    )
    kept_codes = {s["code"] for s in result["kept"]}
    dropped_codes = {d["code"] for d in result["dropped"]}
    assert "512800" in kept_codes, result
    assert "512890" not in kept_codes, result
    assert dropped_codes == {"512890"}, result


# ══════════════════════════════════════════════════════════════════════════
# ③ 相关性互斥
# ══════════════════════════════════════════════════════════════════════════
def test_相关性超阈值_成分不重叠也照样剔除():
    """🔴 口径 ②：**成分完全不重叠**（重叠度 = 0.0）但 `corr60 > 0.75` ⇒ 照样互斥。

    🔴 这条是「静态同族标签 ⇒ 假分散」的正面反证：名称不同族、成分不重合，
    但价格同涨同跌 ⇒ **买两只 = 买一只** ⇒ 闸门必须拦。
    """
    seats = _seats()
    prices = _synthetic_prices(["512800", "512890"], common_factor=True)
    pairs = D.compute_diversity_pairs(
        holdings=_holdings(_DISJOINT_HOLDINGS_ROWS), prices=prices,
        codes=_codes(seats), asof=_ASOF, names=_NAMES,
    )
    pair = _pair(pairs, "512800", "512890")
    assert pair["weight_overlap"] == 0.0, pair
    assert pair["corr"] is not None, pair
    assert pair["corr"] > C.DIVERSITY_CORR_THRESHOLD, pair
    assert pair["conflict"] is True, pair
    assert "相关性" in pair["conflict_reason"], pair

    result = D.apply_diversity_gate(
        seats=seats, holdings=_holdings(_DISJOINT_HOLDINGS_ROWS), prices=prices,
        asof=_ASOF, names=_NAMES, held_codes={"512800"},
    )
    dropped = {d["code"]: d for d in result["dropped"]}
    assert "512890" in dropped, result
    assert dropped["512890"]["kind"] == "conflict", dropped["512890"]


# ══════════════════════════════════════════════════════════════════════════
# ④ 不可核验 ⇒ fail-closed
# ══════════════════════════════════════════════════════════════════════════
def test_成分查不到且相关性算不出_新开仓候选_fail_closed():
    """🔴 口径 ④：**不可核验 ≠ 不冲突** ⇒ 新开仓候选 **fail-closed**（不许买）。

    `512890` 在成分权重表里**查不到**（`weight_overlap_ready=False`）
    **且**价格表不可用 ⇒ 相关性**算不出来**（`corr is None`）
    ⇒ 这一对**核验不了** ⇒ `512890`（新开仓）**不许买** ⇒ 被剔除（`kind="unverifiable"`）。

    🔴 反过来：**已在持仓的 `512800` 不许被动清仓**（只披露）⇒ 它必须留在 `kept` 里。
    """
    seats = _seats()
    #: 只留 `512800` 的成分行 ⇒ `512890` 在成分快照里**查不到**
    holdings = _holdings([r for r in _HOLDINGS_ROWS if r["etf_code"] != "512890"])
    #: 🔴 `prices=None` ⇒ `compute_corr_matrix` 不可用 ⇒ 相关性**算不出来**
    result = D.apply_diversity_gate(
        seats=seats, holdings=holdings, prices=None, asof=_ASOF,
        names=_NAMES, held_codes={"512800"},
    )
    pairs = result["pairs"]
    pair = _pair(pairs, "512800", "512890")
    assert pair["weight_overlap_ready"] is False, pair
    assert pair["corr"] is None, pair
    assert pair["unverifiable"] is True, pair

    dropped = {d["code"]: d for d in result["dropped"]}
    assert "512890" in dropped, result
    assert dropped["512890"]["kind"] == "unverifiable", dropped["512890"]
    assert "分散闸门" in dropped["512890"]["reason"], dropped["512890"]
    assert "fail-closed" in dropped["512890"]["reason"], dropped["512890"]
    #: 🔴 已在持仓的**不许被动清仓**（持仓优先 ⇒ 只披露）
    assert {s["code"] for s in result["kept"]} == {"512800"}, result


# ══════════════════════════════════════════════════════════════════════════
# ⑤ 无冲突时全留
# ══════════════════════════════════════════════════════════════════════════
def test_无冲突时两只都保留():
    """🔴 口径 ⑤：**不相关**的两只（成分不重合 ＋ 价格不相关）⇒ **都保留**。

    🔴 反向纪律：闸门不许变成「一刀切」⇒ 真不冲突的组合必须**一只都不许误杀**。
    """
    seats = [
        {"code": "512800", "name": _NAMES["512800"], "final_score": 1.20},
        {"code": "159915", "name": _NAMES["159915"], "final_score": 0.90},
    ]
    prices = _synthetic_prices(["512800", "159915"])
    pairs = D.compute_diversity_pairs(
        holdings=_holdings(), prices=prices, codes=_codes(seats), asof=_ASOF, names=_NAMES,
    )
    pair = _pair(pairs, "512800", "159915")
    assert pair["weight_overlap"] == 0.0, pair
    assert pair["conflict"] is False, pair

    result = D.apply_diversity_gate(
        seats=seats, holdings=_holdings(), prices=prices, asof=_ASOF,
        names=_NAMES, held_codes={"512800"},
    )
    assert result["dropped"] == [], result
    assert {s["code"] for s in result["kept"]} == {"512800", "159915"}, result


# ══════════════════════════════════════════════════════════════════════════
# ⑥ 阈值单一事实源
# ══════════════════════════════════════════════════════════════════════════
def test_阈值单一事实源_config与DEFAULT常量一致():
    """🔴 口径 ⑥：**阈值只此一处** ⇒ `config.DIVERSITY_*` 与 `diversity.DEFAULT_*` 必须一致。

    🔴 两边分叉 ⇒ 报告/披露/实际判定会各说各话 ⇒ 单一事实源被打断。
    """
    assert C.DIVERSITY_OVERLAP_THRESHOLD == D.DEFAULT_OVERLAP_THRESHOLD
    assert C.DIVERSITY_CORR_THRESHOLD == D.DEFAULT_CORR_THRESHOLD
    assert C.DIVERSITY_CORR_WINDOW == D.DEFAULT_CORR_WINDOW
    #: 🔴 顺手把**数值**也钉死（用户文档建议值：0.20 / 0.75 / 60）
    assert C.DIVERSITY_OVERLAP_THRESHOLD == 0.20
    assert C.DIVERSITY_CORR_THRESHOLD == 0.75
    assert C.DIVERSITY_CORR_WINDOW == 60
    #: 🔴 闸门默认开着（接线段靠 `DIVERSITY_GATE_ENABLED` 决定走不走）
    assert C.DIVERSITY_GATE_ENABLED is True


# ══════════════════════════════════════════════════════════════════════════
# ⑦ 无未来函数
# ══════════════════════════════════════════════════════════════════════════
def test_无未来函数_asof之后的价格不影响结果():
    """🔴 口径 ⑤：**相关性只用到 `asof` 为止** ⇒ `asof` 之后的价格**一律不参与**。

    🔴 做法：把 `asof` 之后的极端价格（一只暴涨、一只暴跌且恒定）塞进同一张价格表
    ⇒ 结果必须**一字不变** ⇒ 一旦变了就是**未来函数**漏进来了。
    """
    seats = _seats()
    prices = _synthetic_prices(["512800", "512890"], common_factor=True)
    future = _future_prices(["512800", "512890"], prices)

    before = D.compute_diversity_pairs(
        holdings=_holdings(_DISJOINT_HOLDINGS_ROWS), prices=prices,
        codes=_codes(seats), asof=_ASOF, names=_NAMES,
    )
    after = D.compute_diversity_pairs(
        holdings=_holdings(_DISJOINT_HOLDINGS_ROWS),
        prices=pd.concat([prices, future], ignore_index=True),
        codes=_codes(seats), asof=_ASOF, names=_NAMES,
    )
    assert before == after, f"asof 之后的价格改变了结果 ⇒ 未来函数：\n{before}\n{after}"

    #: 🔴 顺带钉住：窗口内的**真实**相关性仍高于阈值（否则本用例会「因为本来就 0」而假绿）
    pair = _pair(after, "512800", "512890")
    assert pair["corr"] is not None and pair["corr"] > C.DIVERSITY_CORR_THRESHOLD, pair
    assert pair["corr_window"] == C.DIVERSITY_CORR_WINDOW, pair


# ══════════════════════════════════════════════════════════════════════════
# ⑧ 接线测试：`apply_ta_screening()` 里闸门真的生效 ＋ 如实披露
# ══════════════════════════════════════════════════════════════════════════
def test_接线_apply_ta_screening_高重叠的一对不许同时出现在actions():
    """🔴 接线段（2026-12-02 新接）：`apply_ta_screening()` 里闸门**真的生效**。

    合成夹具：候选里有一对**高重叠**的 ETF（`512800` / `512890`，重叠 0.40），
    其中 **`512800` 在 `held_codes` 里** ⇒ 闸门必须：

    - 把**新开仓**的 `512890` 从 `actions` 里剔掉 ⇒ `actions` **不得同时出现**这两只；
    - 在 `ta_screening["diversity_gate"]["dropped"]` 里**如实披露**（不许静默丢弃）；
    - 在 `ta_screening["diversity_gate"]["thresholds"]` 里披露**三个**阈值键
      （`overlap` / `corr` / `corr_window`）。
    """
    actions = [
        {"code": "512800", "name": _NAMES["512800"], "action": "维持",
         "target_weight": 0.2, "current_weight": 0.2, "final_score": 1.20},
        {"code": "512890", "name": _NAMES["512890"], "action": "买入",
         "target_weight": 0.2, "current_weight": 0.0, "final_score": 1.45},
    ]
    candidates = [
        {"code": "512800", "name": _NAMES["512800"], "final_score": 1.20,
         "theme_id": "银行", "selected": True, "above_ma60": True,
         "entry_ma_ok": True, "broken": False},
        {"code": "512890", "name": _NAMES["512890"], "final_score": 1.45,
         "theme_id": "红利低波", "selected": True, "above_ma60": True,
         "entry_ma_ok": True, "broken": False},
    ]
    out = F.apply_ta_screening(
        actions=[dict(a) for a in actions],
        candidates=[dict(c) for c in candidates],
        rejections=[],
        held_codes=["512800"],
        current_weights={"512800": 0.2},
        holdings=_holdings(),
        prices=None,
        asof=str(_ASOF.date()),
        names=_NAMES,
        equity_cap=0.8,
        universe_codes={"512800", "512890"},
        official_names=_NAMES,
    )
    action_codes = {str(a.get("code") or "") for a in out["actions"]}
    assert not ({"512800", "512890"} <= action_codes), out["actions"]
    assert "512890" not in action_codes, out["actions"]
    assert "512800" in action_codes, out["actions"]

    gate = out["ta_screening"]["diversity_gate"]
    assert gate["enabled"] is True, gate
    assert gate["dropped"], gate
    assert gate["dropped"][0]["code"] == "512890", gate
    assert "分散闸门" in gate["dropped"][0]["reason"], gate
    thresholds = gate["thresholds"]
    for key in ("overlap", "corr", "corr_window"):
        assert key in thresholds, thresholds
    assert thresholds["overlap"] == C.DIVERSITY_OVERLAP_THRESHOLD, thresholds
    assert thresholds["corr"] == C.DIVERSITY_CORR_THRESHOLD, thresholds
    assert thresholds["corr_window"] == C.DIVERSITY_CORR_WINDOW, thresholds


# ══════════════════════════════════════════════════════════════════════════
# ⑨ 变异反证（证明 ① 那条闸门**有牙**，不是被别的条件误打误撞拦下的）
# ══════════════════════════════════════════════════════════════════════════
def test_变异反证_把重叠阈值放大_冲突就不再触发(monkeypatch):
    """🔴 变异：把 `diversity.DEFAULT_OVERLAP_THRESHOLD` 改成 0.99
    ⇒ 0.40 的重叠度不再超阈值 ⇒ 这一对**不再互斥**。

    🔴 意义：证明用例 ① 的剔除**确实由重叠度阈值驱动**（闸门有牙），
    而不是被别的条件（相关性 / 不可核验）误打误撞拦下来的。
    """
    monkeypatch.setattr(D, "DEFAULT_OVERLAP_THRESHOLD", 0.99)
    result = D.apply_diversity_gate(
        seats=_seats(), holdings=_holdings(), prices=None, asof=_ASOF,
        names=_NAMES, held_codes={"512800"},
    )
    assert result["dropped"] == [], (
        "阈值放大到 0.99 后这一对本不该再互斥 ⇒ 却仍被剔除 ⇒ 用例 ① 的闸门没有牙")


# ══════════════════════════════════════════════════════════════════════════
# ⑩ 贪心方向 ＋ 输出行序（2026-12-02 缺陷修正的**回归钉子**）
# ══════════════════════════════════════════════════════════════════════════
def test_贪心按最终分降序_最高分候选先占席不被挤掉():
    """🔴 口径 ⑦：**贪心必须按最终分降序**（最高分先占席）。

    🔴 缺陷背景（2026-12-02）：原实现是 ``sorted(seats, key=_score)``（**升序**）
    ⇒ **最低分的候选先占席** ⇒ 高分候选反过来被低分候选的冲突判据挤掉
    ⇒ 与用户文档「**按穿透 S 分数从高到低贪心选取**」**正好相反**。

    🔴 判别性夹具（`prices=None` ⇒ 只有**重叠度**一条腿生效 ⇒ 排除相关性干扰）：
      * `512890` 红利低波ETF  **1.00**（与 `512800` 重叠 0.40）
      * `512800` 银行ETF      **0.90**（与 `512890` 重叠 0.40）
      * `159915` 创业板ETF    **0.50**（与谁都**不**重合）
    ⇒ **降序**（正确）：`512890`(1.00) 先占席 ⇒ `512800`(0.90) 撞上它 ⇒ **剔的是 0.90**；
    ⇒ **升序**（缺陷）：`159915`(0.50) 先占席 ⇒ `512800`(0.90) 占席
      ⇒ `512890`(1.00) 最后撞上 `512800` ⇒ **剔的是最高分 1.00**。
    """
    seats = [
        {"code": "512890", "name": _NAMES["512890"], "final_score": 1.00},
        {"code": "512800", "name": _NAMES["512800"], "final_score": 0.90},
        {"code": "159915", "name": _NAMES["159915"], "final_score": 0.50},
    ]
    result = D.apply_diversity_gate(
        seats=seats, holdings=_holdings(), prices=None, asof=_ASOF,
        names=_NAMES, held_codes=set(),
    )
    kept_codes = [s["code"] for s in result["kept"]]
    dropped_codes = [d["code"] for d in result["dropped"]]

    #: 🔴 最高分的候选**必须占席**（缺陷实现下它反而被剔）
    assert "512890" in kept_codes, f"最高分 1.00 被剔 ⇒ 贪心方向反了：{result}"
    assert "512890" not in dropped_codes, f"最高分 1.00 被剔 ⇒ 贪心方向反了：{result}"
    #: 🔴 被剔的必须是**撞上高分的那只**（0.90），不是最高分自己
    assert "512800" in dropped_codes, f"该剔的是 0.90 那只：{result}"
    #: 🔴 不冲突的**低分**候选必须留下（闸门不许误杀真不冲突的）
    assert "159915" in kept_codes, result
    assert dropped_codes == ["512800"], result


def test_席位输出顺序沿用调用方顺序_不改交付件行序():
    """🔴 口径 ⑧：闸门只决定「**谁占席**」，**不改交付件的行序**。

    🔴 规则层喂进来的席位**本来就是 final_score 降序**；闸门内部为了贪心**重排过**
    ⇒ 输出时必须**还原成调用方给定的顺序** ⇒ 否则交付件的行序会被悄悄改掉。

    🔴 判别性夹具：调用方顺序 = `[159915(0.50), 512890(1.00), 512800(0.90)]`
    （**故意不是**分数降序 ⇒ 于是「按分数重排」与「沿用调用方顺序」可区分）
    ⇒ 降序贪心 ⇒ 留 `512890`(1.00) 与 `159915`(0.50)、剔 `512800`(0.90)
    ⇒ 输出必须是调用方顺序 `[159915, 512890]`
    ⇒ 若按分数**降序**重排 ⇒ 变成 `[512890, 159915]` ⇒ 行序被改 ⇒ 用例转红；
    ⇒ 若按分数**升序**贪心 ⇒ `512890`(1.00) 反被剔 ⇒ 留 `[159915, 512800]` ⇒ 同样转红。
    """
    seats = [
        {"code": "159915", "name": _NAMES["159915"], "final_score": 0.50},
        {"code": "512890", "name": _NAMES["512890"], "final_score": 1.00},
        {"code": "512800", "name": _NAMES["512800"], "final_score": 0.90},
    ]
    result = D.apply_diversity_gate(
        seats=seats, holdings=_holdings(), prices=None, asof=_ASOF,
        names=_NAMES, held_codes=set(),
    )
    kept_codes = [s["code"] for s in result["kept"]]
    dropped_codes = [d["code"] for d in result["dropped"]]
    assert kept_codes == ["159915", "512890"], (
        f"输出行序必须沿用调用方顺序 [159915, 512890]，实得 {kept_codes}：{result}")
    assert dropped_codes == ["512800"], result


# ══════════════════════════════════════════════════════════════════════════
# ⑨ 相关性**样本不足** ⇒ 不可核验 ⇒ 新开仓 fail-closed（2026-12-02 缺陷修正）
# ══════════════════════════════════════════════════════════════════════════
def test_相关性样本不足_算不出相关性_新开仓候选_fail_closed():
    """🔴 口径 ④ 的**补漏**：相关性**根本算不出来** ⇒ 不许当「不冲突」放行。

    🔴 缺陷背景（2026-12-02）：`engine.features.compute_corr_matrix` 默认把
    **NaN 填成 0.0**（样本不足 / 收益率方差为 0）⇒
    「**算不出相关性**」被伪装成「**相关性 = 0 ⇒ 不相关**」
    ⇒ 闸门把**查不到**的标的**静默放行**（fail-open）。
    🔴 修正：闸门用 `fillna=False` ⇒ **NaN 保留** ⇒ 该对记为**不可核验**
    ⇒ 新开仓候选 **fail-closed**（不许买查不到的东西）。

    夹具：① `512890` **没有成分行**（`weight_overlap_ready=False`）；
          ② `512890` 的日线**只有 10 个交易日**（< `window//2 = 30`）
          ⇒ 相关性**算不出来** ⇒ 两条腿都不可核验 ⇒ 必须 fail-closed。
    """
    #: 只有 `512800` 有成分 ⇒ `512890` 在成分快照里**查不到**
    holdings = pd.DataFrame(
        [{"etf_code": "512800", "instrument": "SH600000", "weight_pct": 100.0}],
        columns=["etf_code", "instrument", "weight_pct"],
    )
    #: `512890` 只有 10 天历史 ⇒ 相关性**样本不足** ⇒ 算不出来
    prices = pd.concat(
        [
            _synthetic_prices(["512800"], n_days=120),
            _synthetic_prices(["512890"], n_days=10),
        ],
        ignore_index=True,
    )
    #: 🔴 **贪心是按最终分降序** ⇒ 分数**低**的那只**后**被评估
    #:    ⇒ 这时它要面对的是**已经占席**的 `512800` ⇒ 不可核验才会生效。
    seats = [
        {"code": "512800", "name": _NAMES["512800"], "final_score": 1.45},
        {"code": "512890", "name": _NAMES["512890"], "final_score": 1.00},
    ]
    result = D.apply_diversity_gate(
        seats=seats, holdings=holdings, prices=prices, asof=_ASOF,
        names=_NAMES, held_codes=set(),
    )
    kept_codes = [s["code"] for s in result["kept"]]
    dropped_codes = [d["code"] for d in result["dropped"]]

    #: 🔴 `512890` 既查不到成分、又算不出相关性 ⇒ **必须被挡**
    assert "512890" not in kept_codes, (
        f"查不到成分 + 算不出相关性 ⇒ 不可核验 ⇒ 必须 fail-closed：{result}")
    assert "512890" in dropped_codes, f"必须记为不可核验剔除：{result}"
    assert result["dropped"][0]["kind"] == "unverifiable", result["dropped"][0]
    #: 🔴 理由必须说清是「**不可核验**」，不许写成「相关性 0」
    assert "不可核验" in result["dropped"][0]["reason"], result["dropped"][0]["reason"]


def test_成分查得到时_相关性算不出也不误杀_重叠度说了算():
    """🔴 **对照用例**：相关性算不出来，但**成分查得到** ⇒ **不许**当成不可核验。

    🔴 口径：`unverifiable = (成分查不到) 且 (相关性算不出)` ⇒ 两条腿**都**断才算。
    🔴 否则会把「只有一条腿断了」的标的**全拦掉** ⇒ 闸门变成一刀切。
    """
    holdings = _holdings()          # 512800 × 512890 重叠 0.40（**查得到**）
    prices = pd.concat(
        [
            _synthetic_prices(["512800"], n_days=120),
            _synthetic_prices(["512890"], n_days=10),
        ],
        ignore_index=True,
    )
    seats = [
        {"code": "512800", "name": _NAMES["512800"], "final_score": 1.45},
        {"code": "512890", "name": _NAMES["512890"], "final_score": 1.00},
    ]
    result = D.apply_diversity_gate(
        seats=seats, holdings=holdings, prices=prices, asof=_ASOF,
        names=_NAMES, held_codes=set(),
    )
    dropped = result["dropped"]
    #: 🔴 512890（分数低 ⇒ 后评估）撞上重叠度 ⇒ 被剔；
    #:    但**理由必须是重叠度**，不是「不可核验」（成分查得到 ⇒ 这一腿没断）
    assert [d["code"] for d in dropped] == ["512890"], result
    assert dropped[0]["kind"] == "conflict", dropped[0]
    assert "重叠度" in dropped[0]["reason"], dropped[0]["reason"]


# ══════════════════════════════════════════════════════════════════════════
# ⑩ 伪成分「None」必须剔除（境外/商品成分归一失败）（2026-12-02 缺陷修正）
# ══════════════════════════════════════════════════════════════════════════
def test_归一不出的成分不配成伪成分_跨境ETF之间不误判冲突():
    """🔴 境外/商品成分（`AAPL` 之类）**归一不出 qlib instrument**。

    🔴 缺陷背景（2026-12-02）：`_normalize_holdings` 里的 `astype(str)`
    把归一失败的 `NaN` 变成**字面量 `"None"`** ⇒ **33 只跨境/商品 ETF 共享
    同一个伪成分** ⇒ 两两 `min(w)` 相加 ⇒ **凭空造出 1.0 的重叠度**
    （实测 159501 × 159502 伪重叠 = 1.0000，真实 = 0.0000）
    ⇒ 闸门会把**毫不相干**的两只跨境 ETF 判成「同一票」⇒ **误杀**。

    🔴 修正：归一失败的行**剔掉** ⇒ 重叠度只由**真实可比成分**构成。
    """
    #: 🔴 故意**不给** `instrument` 列 ⇒ 走 `stock_code` 归一路径
    #:    ⇒ `AAPL` 归一失败 ⇒ 正是缺陷的触发条件。
    holdings = pd.DataFrame(
        [
            {"etf_code": "159501", "stock_code": "AAPL", "weight_pct": 40.0},
            {"etf_code": "159501", "stock_code": "600000", "weight_pct": 60.0},
            {"etf_code": "159502", "stock_code": "AAPL", "weight_pct": 40.0},
            {"etf_code": "159502", "stock_code": "000001", "weight_pct": 60.0},
        ],
        columns=["etf_code", "stock_code", "weight_pct"],
    )
    names = {"159501": "跨境ETF-1", "159502": "跨境ETF-2"}
    pairs = D.compute_diversity_pairs(
        holdings=holdings, prices=None, codes=list(names), asof=_ASOF, names=names,
    )
    pair = _pair(pairs, "159501", "159502")

    #: 🔴 真实重叠 = 0（成分完全不同；共有的只有那个**归一不出的**伪成分）
    assert pair["weight_overlap"] == 0.0, f"伪成分造成了重叠：{pair}"
    #: 🔴 且**不许**被判成冲突
    assert not pair["conflict"], f"伪成分造成了误判冲突：{pair}"

    seats = [
        {"code": "159501", "name": names["159501"], "final_score": 1.20},
        {"code": "159502", "name": names["159502"], "final_score": 1.10},
    ]
    result = D.apply_diversity_gate(
        seats=seats, holdings=holdings, prices=None, asof=_ASOF,
        names=names, held_codes=set(),
    )
    assert [s["code"] for s in result["kept"]] == ["159501", "159502"], result
    assert result["dropped"] == [], result


# ══════════════════════════════════════════════════════════════════════════
# ⑪ 顺延补位路径：补位者**也不许**与已入选集合高相关（2026-12-02 补测）
# ══════════════════════════════════════════════════════════════════════════
#: 🔴 顺延补位场景的成分表：
#:    `512800` 银行ETF（**已在持仓**）× `563020` 红利低波（补位候选）
#:    ⇒ 重叠度 = min(60, 40) / 100 = **0.40** ⇒ > 0.20 ⇒ **闸门必须拦**
#:    （但 < 0.90 ⇒ **规则层不拦** ⇒ 拦它的**只有**分散闸门 ⇒ 用例有牙）
#:    `512890`（被 TA 否决的那只）与 `563020` **不重合** ⇒ R2 高重合排除**不拦**
#:    ⇒ 也不会被别的条件误打误撞地拦下。
_BACKFILL_HOLDINGS_ROWS = [
    {"etf_code": "512800", "instrument": "SH600000", "weight_pct": 60.0},
    {"etf_code": "512800", "instrument": "SH600001", "weight_pct": 40.0},
    {"etf_code": "512890", "instrument": "SH600900", "weight_pct": 100.0},
    {"etf_code": "563020", "instrument": "SH600000", "weight_pct": 40.0},
    {"etf_code": "563020", "instrument": "SH600002", "weight_pct": 60.0},
    {"etf_code": "159915", "instrument": "SH600003", "weight_pct": 100.0},
]

_BACKFILL_ACTIONS = [
    {"code": "512800", "name": "银行ETF华宝", "action": "维持",
     "target_weight": 0.2, "current_weight": 0.2, "final_score": 1.20},
    {"code": "512890", "name": "红利低波ETF华泰柏瑞", "action": "买入",
     "target_weight": 0.2, "current_weight": 0.0, "final_score": 1.45},
]

_BACKFILL_REJECTIONS = [
    {"code": "512890", "name": "红利低波ETF华泰柏瑞",
     "reason": "与银行 ETF 同源", "source_section": "六、最终交易决定"},
]

_BACKFILL_CANDIDATES = [
    {"code": "512800", "name": "银行ETF华宝", "final_score": 1.20,
     "theme_id": "银行", "selected": True, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    {"code": "512890", "name": "红利低波ETF华泰柏瑞", "final_score": 1.45,
     "theme_id": "红利低波A", "selected": True, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    #: 🔴 **补位候选**：与**已在持仓**的 `512800` 重叠 0.40 ⇒ 闸门必须拒
    {"code": "563020", "name": "红利低波ETF易方达", "final_score": 0.62,
     "theme_id": "红利低波B", "selected": False, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
    #: 🔴 **干净候选**：与谁都**不**重合 ⇒ 闸门放行 ⇒ 它补上这个席位
    {"code": "159915", "name": "创业板ETF易方达", "final_score": 0.45,
     "theme_id": "创业板", "selected": False, "above_ma60": True,
     "entry_ma_ok": True, "broken": False},
]


def _backfill_screen() -> dict:
    """跑一次 `apply_ta_screening`（成分用**真实合成表** ⇒ 闸门自己算重叠度）。"""
    names = {c["code"]: c["name"] for c in _BACKFILL_CANDIDATES}
    names.setdefault("512890", "红利低波ETF华泰柏瑞")
    codes = set(names)
    return F.apply_ta_screening(
        actions=[dict(a) for a in _BACKFILL_ACTIONS],
        candidates=[dict(c) for c in _BACKFILL_CANDIDATES],
        rejections=[dict(r) for r in _BACKFILL_REJECTIONS],
        held_codes=["512800"],
        current_weights={"512800": 0.2},
        holdings=_holdings(_BACKFILL_HOLDINGS_ROWS),
        prices=None,
        asof=str(_ASOF.date()),
        names=names,
        equity_cap=0.8,
        universe_codes=codes,
        official_names=names,
    )


def test_顺延补位_补位者与已入选高相关_不许补位():
    """🔴 顺延补位**也必须过分散闸门**（否则「前门剔掉、后门买进」）。

    🔴 真实漏洞形态：前门把 `512890` 剔了，顺延逻辑却把**同样高相关的**
    `563020`（红利低波，与持仓的 `512800` 银行 ETF 重叠 **0.40**）补进来
    ⇒ 组合照样是「银行 + 红利」⇒ **闸门形同虚设**。
    🔴 夹具保证：`563020` 的重叠度 0.40 **低于**规则层拦截线 0.90
    ⇒ 规则层**不会**拦它 ⇒ 拦它的**只有**分散闸门 ⇒ 用例有牙。
    """
    out = _backfill_screen()
    action_codes = {str(a.get("code") or "") for a in out["actions"]}
    substituted = [str(s.get("code")) for s in (out["ta_screening"].get("substituted") or [])]

    #: 🔴 高相关的补位候选**不许**被选中
    assert "563020" not in action_codes, f"高相关补位者被选进来了：{out['actions']}"
    assert "563020" not in substituted, f"高相关补位者被补位了：{out['ta_screening']}"
    #: 🔴 干净的候选**应当**补上这个席位（闸门不许一刀切 ⇒ 全拦）
    assert "159915" in action_codes, f"干净候选没补上 ⇒ 闸门误杀：{out['actions']}"


def test_顺延补位_把分散闸门关掉_高相关补位者就会被补进来(monkeypatch):
    """🔴 **变异反证**：把 `DIVERSITY_GATE_ENABLED` 置 False
    ⇒ 上一条用例的 `563020` **就会被补进来** ⇒ 证明那条闸门**真的在起作用**。

    🔴 意义：防止「用例 ⑪ 其实是被别的条件（规则层冲突对 / R2 高重合排除）
    误打误撞拦下的」这种**假绿**。
    """
    monkeypatch.setattr(F.C, "DIVERSITY_GATE_ENABLED", False)
    out = _backfill_screen()
    action_codes = {str(a.get("code") or "") for a in out["actions"]}
    assert "563020" in action_codes, (
        "闸门关掉后 563020 应当能被补进来（否则说明用例 ⑪ 的拦截来自别的条件）"
        f"：{out['actions']}")


# ══════════════════════════════════════════════════════════════════════════
# ⑫ 拦路虎口径：**正在卖出**的持仓**不拦路**（2026-12-02 缺陷修正的回归钉子）
# ══════════════════════════════════════════════════════════════════════════
def test_正在卖出的持仓不拦路_正常换仓不被闸门取消():
    """🔴 口径 ⑨：**正在卖出**的持仓（`target_weight <= 0`）**不拦路**。

    🔴 缺陷背景（2026-12-02）：闸门把「**账户里有的代码**」一律当拦路虎
    ⇒ 规则层「卖旧买新」的**正常换仓**被闸门**无理由取消**（20% 资金落现金）。
    ⇒ 但**卖掉的仓位调仓后并不持有** ⇒ 不存在重复敞口 ⇒ 它**不该拦路**。

    🔴 判别性夹具：`512800`（账户里有）× `512890`（新买入）＝ 重叠度 **0.40**
    ⇒ 这一对**本该互斥**；
    ⇒ 但 `512800` 的 `target_weight = 0.0`（**正在卖出**）⇒ 调仓后**不持有**
    ⇒ **不该拦路** ⇒ `512890` **必须保留**。

    🔴 反向对照（同一对）：`512800` 的 `target_weight = 0.2`（**继续持有**）
    ⇒ 它**就是**拦路虎 ⇒ `512890` **必须被剔除**。
    """
    def _run(held_tw: float) -> dict:
        seats = [
            {"code": "512800", "name": _NAMES["512800"],
             "final_score": 1.00, "target_weight": held_tw},
            {"code": "512890", "name": _NAMES["512890"],
             "final_score": 0.90, "target_weight": 0.20},
        ]
        return D.apply_diversity_gate(
            seats=seats, holdings=_holdings(), prices=None, asof=_ASOF,
            names=_NAMES, held_codes={"512800"},
        )

    #: 🔴 ① 正在卖出（tw=0）⇒ **不拦路** ⇒ 新候选必须留下
    selling = _run(0.0)
    kept_codes = [s["code"] for s in selling["kept"]]
    dropped_codes = [d["code"] for d in selling["dropped"]]
    assert "512890" in kept_codes, (
        f"正在卖出的 512800 不该拦路 ⇒ 512890 必须保留，实得 {kept_codes}：{selling}")
    assert "512890" not in dropped_codes, (
        f"正在卖出的 512800 不该拦路 ⇒ 512890 不该被剔：{selling}")
    #: 🔴 卖出行**永不**因闸门被剔（「不被动清仓」不受影响）
    assert "512800" not in dropped_codes, selling

    #: 🔴 ② 继续持有（tw=0.2）⇒ **是**拦路虎 ⇒ 新候选必须被剔
    holding = _run(0.2)
    assert "512890" in [d["code"] for d in holding["dropped"]], (
        f"继续持有的 512800 必须拦路 ⇒ 512890 该被剔：{holding}")
    assert "512800" not in [d["code"] for d in holding["dropped"]], holding
