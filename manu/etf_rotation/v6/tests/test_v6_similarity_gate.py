#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V6 相似度闸门守卫测试（pytest）—— 破规矩就在这里变红。

🔴 只做验证：不改生产代码、不改 v5/、不 commit / push。
🔴 每条关键守卫都配「变异反证」：故意破坏不变量 ⇒ 判据必须能抓住（否则断言恒真＝无牙）。

运行（服务器端，env ql —— host 无 pandas）：
    cd /tmp/pycharm_project_3b68a403
    /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest manu/etf_rotation/v6/tests -q
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

V6_DIR = Path(__file__).resolve().parents[1]
V5_DIR = V6_DIR.parent / "v5"
for _p in (str(V6_DIR), str(V5_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config_v6 as C6  # noqa: E402
import v6_select as S  # noqa: E402
from arms.walkforward import GatePolicy, select_targets  # noqa: E402
from v6_select import SimilarityPolicy, select_targets_v6  # noqa: E402
from v6_similarity import SimilarityProvider, weight_overlap  # noqa: E402

DATES = [d.strftime("%Y-%m-%d") for d in pd.date_range("2020-01-01", periods=45, freq="B")]
BASE_R = np.array([0.010 * np.sin(0.7 * i) + 0.002 * ((i % 3) - 1) for i in range(len(DATES))])
ALT_R = np.array([0.004 * ((i % 5) - 2) for i in range(len(DATES))])


def _prices(r: np.ndarray) -> np.ndarray:
    return 1.0 * np.cumprod(1.0 + r)


def _same(a, b) -> bool:
    """NaN 安全的深比较（审计字典里 park_lot_cost_yuan 等是 NaN，nan != nan）。"""
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            return False
        return all(_same(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, float) and isinstance(b, float) and np.isnan(a) and np.isnan(b):
        return True
    try:
        return bool(a == b)
    except Exception:  # noqa: BLE001
        return False


def _feat(codes_scores: dict, *, defensive=(), short_history=(), above_ma60=True) -> pd.DataFrame:
    rows = []
    for i, d in enumerate(DATES):
        for code in codes_scores:
            #: 短历史标的**只在最后 5 个交易日有行**（⇒ 调仓日有行，但 corr 样本不足）
            if code in short_history and i < len(DATES) - 5:
                continue
            if code in ("A", "B"):
                px = float(_prices(BASE_R)[i])
            elif code == "C":
                px = float(_prices(-BASE_R)[i])
            elif code == "Y":
                #: Y 与 X（ALT_R）**价格不相关** ⇒ 冲突只能来自穿透成分重叠度
                px = float(_prices(-ALT_R)[i])
            else:
                px = float(_prices(ALT_R)[i])
            rows.append({
                "date": d, "code": code, "close": px,
                "pit_eligible": True,
                "is_defensive": code in defensive,
                "above_ma60": bool(above_ma60),
                "is_qdii": False, "prem_used": 0.0,
            })
    return pd.DataFrame(rows)


def _scores(codes_scores: dict) -> pd.DataFrame:
    rows = []
    for d in DATES:
        for code, sc in codes_scores.items():
            rows.append({"date": d, "code": code, "score": float(sc)})
    return pd.DataFrame(rows)


def _gate(feat, d, sc, hist=None):
    return {"equity_cap": 0.8, "hold_buffer": 2, "low_snr": False,
            "ma_gate_enabled": False, "breadth": 1.0, "pool_size": 10}


def _gate_low_snr(feat, d, sc, hist=None):
    return {"equity_cap": 0.2, "hold_buffer": 4, "low_snr": True,
            "ma_gate_enabled": False, "breadth": 0.1, "pool_size": 10}


def _policy(**kw):
    base = dict(name="t", ma60=False, low_snr=False, qdii=False, parking=False,
                cash_parking="off")
    base.update(kw)
    return GatePolicy(**base)


def _holdings_csv(tmp_path: Path) -> Path:
    p = tmp_path / "etf_holdings.csv"
    p.write_text(
        "etf_code,etf_name,stock_code,stock_name,weight_pct,source,fetch_date,stock_exchange,holding_type\n"
        "X,XETF,S1,甲,60.0,tx,2026-11-04,SH,stock\n"
        "X,XETF,S2,乙,40.0,tx,2026-11-04,SH,stock\n"
        "Y,YETF,S1,甲,50.0,tx,2026-11-04,SH,stock\n"
        "Y,YETF,S3,丙,50.0,tx,2026-11-04,SH,stock\n"
        "W,WETF,,空键,100.0,tx,2026-11-04,SH,stock\n"
        "V,VETF,,空键,100.0,tx,2026-11-04,SH,stock\n",
        encoding="utf-8")
    return p


def _provider(feat: pd.DataFrame, tmp_path: Path) -> SimilarityProvider:
    return SimilarityProvider(feat, holdings_path=_holdings_csv(tmp_path))


# --------------------------------------------------------------------------- #
def test_gate_off_is_bit_identical_to_v5(tmp_path):
    cs = {"A": 0.9, "B": 0.8, "C": 0.7, "X": 0.6, "Y": 0.5}
    feat = _feat(cs)
    scores = _scores(cs)
    prov = _provider(feat, tmp_path)
    d = DATES[-1]
    t5, a5 = select_targets(feat, scores, [d], {}, _gate, 3, policy=_policy())
    t6, a6 = select_targets_v6(feat, scores, [d], {}, _gate, 3, policy=_policy(),
                               sim_provider=prov, sim_policy=None)
    pd.testing.assert_frame_equal(t5, t6)
    if not _same(a5, a6):
        diff = {k: (a5[k], a6[k]) for k in a5 if a5.get(k) != a6.get(k)}
        raise AssertionError("闸门关 ⇒ 审计字典必须与 V5 逐位一致；差异键：%r" % diff)
    #: 变异反证：闸门真开 ⇒ 结果**必须**变（否则「关闸门」这条守卫没牙）
    t7, _ = select_targets_v6(feat, scores, [d], {}, _gate, 3, policy=_policy(),
                              sim_provider=prov, sim_policy=SimilarityPolicy())
    assert list(t7["code"]) != list(t5["code"])


def test_enabled_gate_without_provider_is_fail_closed(tmp_path):
    cs = {"A": 0.9, "C": 0.7}
    feat = _feat(cs)
    scores = _scores(cs)
    with pytest.raises(ValueError):
        select_targets_v6(feat, scores, [DATES[-1]], {}, _gate, 2, policy=_policy(),
                          sim_provider=None, sim_policy=SimilarityPolicy())


def test_descending_greedy_keeps_highest_score(tmp_path, monkeypatch):
    cs = {"A": 0.9, "B": 0.8, "C": 0.7}
    feat = _feat(cs)
    scores = _scores(cs)
    prov = _provider(feat, tmp_path)
    d = DATES[-1]
    t, a = select_targets_v6(feat, scores, [d], {}, _gate, 2, policy=_policy(),
                             sim_provider=prov, sim_policy=SimilarityPolicy())
    assert list(t["code"]) == ["A", "C"], "降序贪心：最高分 A 必须占席，B 与 A 冲突被拦，C 补位"
    assert a[d]["sim_blocked"] == 1

    #: 变异反证：把候选顺序改成**升序**（缺陷 A）⇒ 结果必须变
    orig = S._eligible_candidates

    def _asc(day, sc):
        c = orig(day, sc)
        return c.sort_values("score", ascending=True)

    monkeypatch.setattr(S, "_eligible_candidates", _asc)
    t_mut, _ = select_targets_v6(feat, scores, [d], {}, _gate, 2, policy=_policy(),
                                 sim_provider=prov, sim_policy=SimilarityPolicy())
    assert list(t_mut["code"]) != ["A", "C"], "变异后必须被抓住"


def test_unverifiable_pair_is_fail_closed(tmp_path):
    cs = {"Z": 0.9, "A": 0.8, "C": 0.7}
    feat = _feat(cs, short_history=("Z",))
    scores = _scores(cs)
    prov = _provider(feat, tmp_path)
    d = DATES[-1]
    t, a = select_targets_v6(feat, scores, [d], {"A": 0.4}, _gate, 2, policy=_policy(),
                             sim_provider=prov, sim_policy=SimilarityPolicy())
    assert "Z" not in list(t["code"]), "Z 与 A 不可核验 ⇒ 新开仓 fail-closed"
    assert a[d]["sim_unverifiable_blocked"] == 1
    #: 变异反证：fail-open ⇒ Z 被买进
    t2, _ = select_targets_v6(feat, scores, [d], {"A": 0.4}, _gate, 2, policy=_policy(),
                              sim_provider=prov,
                              sim_policy=SimilarityPolicy(fail_closed_new=False))
    assert "Z" in list(t2["code"])


def test_held_conflict_force_sell_and_v2_caliber(tmp_path):
    cs = {"A": 0.9, "B": 0.8, "C": 0.7}
    feat = _feat(cs)
    scores = _scores(cs)
    prov = _provider(feat, tmp_path)
    d = DATES[-1]
    t, a = select_targets_v6(feat, scores, [d], {"A": 0.4, "B": 0.4}, _gate, 3,
                             policy=_policy(),
                             sim_provider=prov,
                             sim_policy=SimilarityPolicy(force_sell_held_conflict=True))
    assert "B" not in list(t["code"])
    assert a[d]["sim_held_conflict_sold"] == 1
    #: V2 口径（不被动清仓）作敏感性：两只都留，但冲突对必须被披露
    t2, a2 = select_targets_v6(feat, scores, [d], {"A": 0.4, "B": 0.4}, _gate, 3,
                               policy=_policy(),
                               sim_provider=prov,
                               sim_policy=SimilarityPolicy(force_sell_held_conflict=False))
    assert "A" in list(t2["code"]) and "B" in list(t2["code"])
    assert a2[d]["sim_selected_n_conflict_pairs"] >= 1


def test_holding_being_sold_is_not_a_blocker(tmp_path):
    """"正在卖出的持仓不拦路"：A 掉出 keep_zone（本轮卖出）⇒ B 虽与 A 高相关也**不该**被拦；
    对照：A 留在 keep_zone（留存）⇒ B 必须被拦。"""
    d = DATES[-1]
    gate = lambda f, dd, sc, hist=None: {"equity_cap": 0.8, "hold_buffer": 1, "low_snr": False,
                                         "ma_gate_enabled": False, "breadth": 1.0, "pool_size": 10}
    #: 🔴 policy.low_snr=True ⇒ hold_buffer 才取门控给的 1（否则回落到 NORMAL_HOLD_BUFFER=2）
    pol = _policy(low_snr=True)
    #: A 排名垫底（keep_zone = top_k + hb = 3 + 1 = 4）⇒ 不留存 ⇒ 本轮卖出
    cs = {"C": 0.9, "X": 0.8, "Y": 0.7, "B": 0.6, "A": 0.5, "D": 0.4}
    feat = _feat(cs)
    scores = _scores(cs)
    prov = _provider(feat, tmp_path)
    t, a = select_targets_v6(feat, scores, [d], {"A": 0.4}, gate, 3, policy=pol,
                             sim_provider=prov, sim_policy=SimilarityPolicy())
    assert a[d]["retained"] == [], "A 掉出 keep_zone ⇒ 不留存"
    assert "A" not in list(t["code"])
    assert "B" in list(t["code"]), "正在卖出的持仓不拦路"
    #: 对照：A 排名进 keep_zone ⇒ 留存 ⇒ B（与 A 高相关）必须被拦
    cs2 = {"C": 0.9, "A": 0.75, "B": 0.7, "X": 0.6, "Y": 0.5, "D": 0.4}
    feat2 = _feat(cs2)
    scores2 = _scores(cs2)
    prov2 = _provider(feat2, tmp_path)
    t2, a2 = select_targets_v6(feat2, scores2, [d], {"A": 0.4}, gate, 3, policy=pol,
                               sim_provider=prov2, sim_policy=SimilarityPolicy())
    assert a2[d]["retained"] == ["A"]
    assert "B" not in list(t2["code"]), "留存席 A 拦路 ⇒ B 不许进"
    assert a2[d]["sim_blocked"] >= 1


def test_overlap_formula_and_no_pseudo_constituent(tmp_path):
    assert abs(weight_overlap({"S1": 60.0, "S2": 40.0}, {"S1": 50.0, "S3": 50.0}) - 0.5) < 1e-12
    assert weight_overlap({}, {"S1": 1.0}) == 0.0
    assert weight_overlap({"A": 1.0}, {"B": 1.0}) == 0.0
    cs = {"W": 0.9, "V": 0.8, "C": 0.7}
    feat = _feat(cs)
    prov = _provider(feat, tmp_path)
    ov, ready = prov.overlap_pair("W", "V")
    assert ov == 0.0, "空 stock_code 行必须被丢弃 ⇒ 不得造出伪重叠 1.0"
    assert ready is False, "两腿都没有有效成分 ⇒ 重叠度不可核验（不得当成「不重合」）"
    #: corr 腿仍可核验（W/V 同收益序列）⇒ 该对仍被判冲突
    p = prov.pair("W", "V", DATES[-1], overlap_thresh=0.20, corr_thresh=0.75)
    assert p["conflict"] is True and p["unverifiable"] is False


def test_corr_is_point_in_time(tmp_path):
    cs = {"A": 0.9, "B": 0.8}
    feat = _feat(cs)
    prov = _provider(feat, tmp_path)
    asof = DATES[30]
    p1 = prov.pair("A", "B", asof, overlap_thresh=0.20, corr_thresh=0.75)
    feat2 = feat.copy()
    fut = feat2["date"] > asof
    feat2.loc[fut, "close"] = feat2.loc[fut, "close"] * 3.7 + 11.0
    prov2 = _provider(feat2, tmp_path)
    p2 = prov2.pair("A", "B", asof, overlap_thresh=0.20, corr_thresh=0.75)
    assert p1["corr"] == p2["corr"], "未来价格不得影响 asof 的相关性"
    assert p1["conflict"] is True and abs(float(p1["corr"]) - 1.0) < 1e-9


def test_defensive_rotation_is_gated(tmp_path):
    cs = {"A": 0.9, "C": 0.8, "D1": 0.7, "D2": 0.6}
    feat = _feat(cs, defensive=("D1", "D2"))
    #: D1/D2 与 A/B 同源收益 ⇒ 互相高相关
    scores = _scores(cs)
    prov = _provider(feat, tmp_path)
    d = DATES[-1]
    pol = _policy(low_snr=True)
    t, a = select_targets_v6(feat, scores, [d], {}, _gate_low_snr, 2, policy=pol,
                             sim_provider=prov, sim_policy=SimilarityPolicy())
    codes = list(t["code"])
    assert "D1" in codes and "D2" not in codes, "避险承接同样过闸门：只留不冲突的一只"
    assert a[d]["sim_defensive_blocked"] == 1


def test_thresholds_single_source():
    sp = SimilarityPolicy()
    assert sp.overlap_threshold == C6.SIMILARITY_OVERLAP_THRESHOLD
    assert sp.corr_threshold == C6.SIMILARITY_CORR_THRESHOLD
    assert sp.fail_closed_new == C6.SIMILARITY_FAIL_CLOSED_NEW
    assert sp.force_sell_held_conflict == C6.SIMILARITY_FORCE_SELL_HELD_CONFLICT
    assert C6.SIMILARITY_CORR_WINDOW == 60
