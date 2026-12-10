"""Exp-3 组合优化器的**方向与口径**回归单测。

🔴 隔离纪律：本文件**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`。

背景（必须长期守住）：优化器目标里 `z` 的系数是 **+1**（分数越高权重越大）。
历史缺陷把梯度写成 `w − lr·(z − λ·sign(...))`（＝对目标做**下降**）⇒ 组合被推向**低分**标的，
实测费前年化 0.69% / MDD −41.9%，与 Exp-1/Exp-2（27.9% / 27.3%）完全反向。
本文件的第一组用例就是为「不许再反向」设的闸。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.backtest.portfolio import build_target_weights  # noqa: E402


def _monotone_scores(n: int = 60) -> pd.Series:
    """分数严格递减：S000 最高、S(n-1) 最低（确定性，无随机数）。"""
    idx = [f"S{i:03d}" for i in range(n)]
    return pd.Series(np.linspace(1.0, 0.0, n), index=idx, dtype=float)


# ------------------------------------------------------------------ 方向（反信号回归）
def test_optimizer_tilts_toward_high_scores():
    scores = _monotone_scores(60)
    pf = build_target_weights(scores, mode="optimized", top_k=25, strict=False)
    w = pf.weights
    assert len(w) == 25
    top25 = scores.sort_values(ascending=False).index[:25]
    eq_mean = float(scores[top25].mean())
    w_mean = float((w * scores.reindex(w.index)).sum())
    # 分数倾斜必须**正向**：加权平均分 > top-25 等权平均分
    assert w_mean > eq_mean
    # 最优标的权重 > top-25 内最差标的权重
    assert float(w["S000"]) > float(w["S024"])
    # 权重与分数在持仓内正相关（Spearman > 0）
    rho = float(pd.Series(w.values).corr(pd.Series(scores.reindex(w.index).values), method="spearman"))
    assert rho > 0.5


def test_optimizer_does_not_invert_signal():
    """把分数取反 ⇒ 组合的原始加权平均分必须**下降**（对称性自证）。"""
    scores = _monotone_scores(60)
    pf_pos = build_target_weights(scores, mode="optimized", top_k=25, strict=False)
    pf_neg = build_target_weights(-scores, mode="optimized", top_k=25, strict=False)
    mean_pos = float((pf_pos.weights * scores.reindex(pf_pos.weights.index)).sum())
    mean_neg = float((pf_neg.weights * scores.reindex(pf_neg.weights.index)).sum())
    assert mean_pos > mean_neg
    # 反向组合绝不能拿到最高分标的
    assert "S000" not in set(pf_neg.weights.index)


# ------------------------------------------------------------------ 分散化 / 满仓
def test_weights_sum_to_one_without_industry_map():
    scores = _monotone_scores(60)
    pf = build_target_weights(scores, mode="optimized", top_k=25, strict=False)
    assert abs(float(pf.weights.sum()) - 1.0) < 1e-9
    assert pf.attrs["cash_weight"] < 1e-9


def test_optimizer_keeps_diversification():
    scores = _monotone_scores(60)
    pf = build_target_weights(scores, mode="optimized", top_k=25, strict=False)
    w = pf.weights
    assert len(w) >= 20  # 不许塌成角点解
    assert float(w.max()) <= 2.5 / 25.0
    assert float(w.min()) > 0.0


def test_large_gamma_recovers_equal_weight():
    scores = _monotone_scores(60)
    pf = build_target_weights(
        scores, mode="optimized", top_k=25, strict=False, diversification_gamma=1e6
    )
    assert len(pf.weights) == 25
    assert float(np.max(np.abs(pf.weights.values - 1.0 / 25.0))) < 1e-6


# ------------------------------------------------------------------ 换手惩罚
def test_turnover_penalty_reduces_turnover():
    scores = _monotone_scores(60)
    held = pd.Series(1.0 / 25.0, index=scores.index[:25], dtype=float)
    # 新信号：把原来的后 5 名换成 5 个新标的（分数整体小幅上移）
    new_scores = scores.copy()
    new_scores.iloc[:25] = np.linspace(1.0, 0.6, 25)
    new_scores.iloc[25:30] = np.linspace(0.59, 0.55, 5)
    pf_free = build_target_weights(
        new_scores, held, mode="optimized", top_k=25, strict=False, turnover_penalty=0.0
    )
    pf_pen = build_target_weights(
        new_scores, held, mode="optimized", top_k=25, strict=False, turnover_penalty=5.0
    )
    assert pf_pen.attrs["one_way_turnover"] <= pf_free.attrs["one_way_turnover"] + 1e-12
    assert pf_pen.attrs["n_held_kept"] >= pf_free.attrs["n_held_kept"]


# ------------------------------------------------------------------ 行业上限 / 确定性 / 参数校验
def test_industry_cap_still_binding_with_new_solver():
    scores = _monotone_scores(30)
    industry_map = {f"S{i:03d}": f"IND{i % 4}" for i in range(30)}
    pf = build_target_weights(
        scores,
        mode="optimized",
        top_k=10,
        industry_map=industry_map,
        industry_max_weight=0.20,
    )
    assert pf.attrs["industry_constraint_applied"] is True
    assert pf.attrs["max_industry_exposure"] <= 0.20 + 1e-9
    for expo in pf.attrs["industry_exposure"].values():
        assert float(expo) <= 0.20 + 1e-9
    assert float(pf.weights.sum()) <= 1.0 + 1e-9
    assert float(pf.weights.sum()) > 0.0


def test_solver_is_deterministic():
    scores = _monotone_scores(60)
    a = build_target_weights(scores, mode="optimized", top_k=25, strict=False)
    b = build_target_weights(scores, mode="optimized", top_k=25, strict=False)
    assert a.weights.equals(b.weights)
    assert a.attrs["converged"] is True


def test_invalid_parameters_rejected():
    scores = _monotone_scores(30)
    with pytest.raises(ValueError):
        build_target_weights(scores, mode="optimized", top_k=10, strict=False, diversification_gamma=0.0)
    with pytest.raises(ValueError):
        build_target_weights(scores, mode="optimized", top_k=10, strict=False, turnover_penalty=-1.0)


def test_strict_still_fail_closed_without_industry_map():
    scores = _monotone_scores(30)
    with pytest.raises(Exception):
        build_target_weights(scores, mode="optimized", top_k=10, strict=True)


def test_strict_fail_closed_when_new_selection_lacks_industry():
    """**本轮新选**（top_sel）缺行业标签 ⇒ 必须 fail-closed（不许悄悄买进行业不明的标的）。"""
    scores = _monotone_scores(30)
    imap = {f"S{i:03d}": f"IND{i % 3}" for i in range(30)}
    imap.pop("S000")  # 最高分标的缺行业
    with pytest.raises(Exception):
        build_target_weights(scores, mode="optimized", top_k=10, industry_map=imap, strict=True)


def test_strict_allows_unknown_industry_legacy_holding():
    """**存续持仓**缺行业（如已退市 / 停牌导致当日无外部数据行）⇒ 不阻断调仓，
    但必须归入 `__UNKNOWN__` 桶并同样受 ≤20% 上限约束，且写进 attrs 披露。"""
    scores = _monotone_scores(30)
    imap = {f"S{i:03d}": f"IND{i % 3}" for i in range(30)}
    imap.pop("S029")  # 最低分 ⇒ 不在 top_sel，但它是存续持仓
    holdings = pd.Series({"S029": 0.50})
    pf = build_target_weights(
        scores, holdings=holdings, mode="optimized", top_k=10, industry_map=imap, strict=True
    )
    assert "S029" in pf.attrs["unknown_industry_holdings"]
    assert pf.attrs["industry_constraint_applied"] is True
    assert pf.attrs["max_industry_exposure"] <= 0.20 + 1e-9
