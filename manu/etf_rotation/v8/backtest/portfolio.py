"""v8 Phase 3 组合构建：topk / hold_buffer / optimized 三种模式。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

输入 = 某个信号日 `T` 收盘后的截面 score（Series，index=symbol）+ 当前持仓；
输出 = 目标权重（+ 目标股数，见 `plan_target_shares`）。

三种模式的口径
--------------
* **Exp-1 `topk`**：直接取分数前 `TOP_K` 只，**等权**。
* **Exp-2 `hold_buffer`**：已持仓标的只要排名**未跌出前 `HOLD_BUFFER_RANK`(45)** 就继续持有，
  其余名额用新标的补足到 `TOP_K`；最终组合仍为**等权**。
  🔴 排名在 score 缺失（NaN）时**不可判** ⇒ 一律按「跌出缓冲区」处理（不静默保留）。
  🔴 被缓冲区剔掉的持仓**本轮不再买回**（否则等于悄悄撤销缓冲区）。
* **Exp-3 `optimized`**：组合优化器 = **单行业暴露上限 ≤ 20%** + **换手率惩罚项**。
  🔴 **无「个股 → 行业」映射**（`config_v8.INDUSTRY_MAP_AVAILABLE is False`）⇒
  `industry_map=None` 时：
    - `strict=True` ⇒ **fail-closed 抛错** `IndustryMapMissingError`（不静默降级）；
    - `strict=False`（degraded）⇒ 放弃行业上限、**只保留换手惩罚**，并在**三处披露**：
      ① 返回值 `attrs` ② `warnings.warn` ③ `logger.warning`（**不许静默跳过**）。

优化器是**确定性凹规划**（目标凹 + 凸可行域 ⇒ 全局最优，无随机数）：
    目标（**最大化**）J(w) = Σ wᵢzᵢ − λ·Σ|wᵢ − w_prevᵢ| − γ·Σ(wᵢ − w_eqᵢ)²
    约束：w ≥ 0、Σw = 1；`w_eq` = 前 `TOP_K` 等权；`γ` = 分散化系数
    （γ → ∞ 退化为 top-K 等权，γ → 0 退化为角点解）
    解法：近端梯度上升（梯度步 → L1 软阈值 → 欧氏单纯形投影），步长 ≤ 0.9/(2γ) 保证收敛
    → 行业上限**硬修复**（超额行业按比例缩到上限，释放的权重按各行业剩余额度分配）
    → 名额裁剪到 `TOP_K`（裁剪后若**无**行业上限约束则重新归一到 Σw = 1，避免人为现金拖累）
    ⇒ 全程无随机数、同输入必得同输出。
🔴 **方向纪律**：`z` 在目标里的系数是 **+1**（分数越高权重越大）。
    历史缺陷：梯度曾写成 `w − lr·(z − λ·sign(...))`（＝对目标做**下降**）⇒ 组合被推向**低分**标的
    （实测费前年化 0.69%、MDD −41.9%，与 Exp-1/Exp-2 的 27.9%/27.3% 完全反向）。
    已修，并加回归单测 `tests/test_portfolio_optimizer.py`。
行业上限修复后若行业总容量不足 1，剩余部分**留现金**（引擎侧不计息）。
"""

from __future__ import annotations

import logging
import warnings
from dataclasses import dataclass, field
from typing import Mapping

import numpy as np
import pandas as pd

from ..config_v8 import HOLD_BUFFER_RANK, LOT_SIZE, TOP_K

__all__ = [
    "IndustryMapMissingError",
    "TargetPortfolio",
    "build_target_weights",
    "plan_target_shares",
]

LOGGER = logging.getLogger(__name__)

MODE_TOPK = "topk"
MODE_HOLD_BUFFER = "hold_buffer"
MODE_OPTIMIZED = "optimized"
MODES: tuple[str, ...] = (MODE_TOPK, MODE_HOLD_BUFFER, MODE_OPTIMIZED)

#: Exp-3 单行业暴露上限（需求口径 20%）
DEFAULT_INDUSTRY_MAX_WEIGHT: float = 0.20
#: Exp-3 换手惩罚系数 λ（相对 z-score 的无量纲权重）
DEFAULT_TURNOVER_PENALTY: float = 0.5
#: 分散化系数 γ（把权重拉回 top-K 等权；γ → ∞ 退化为等权，γ → 0 退化为角点解）
DEFAULT_DIVERSIFICATION_GAMMA: float = 50.0
#: 近端梯度迭代上限（确定性，收敛即止）
DEFAULT_MAX_ITER: int = 20000
#: 步长上界（实际步长 = min(learning_rate, 0.9 / (2γ))，保证近端梯度收敛）
DEFAULT_LEARNING_RATE: float = 0.01
#: 收敛判据（相邻两次迭代的 max|Δw|）
DEFAULT_TOL: float = 1e-12


class IndustryMapMissingError(ValueError):
    """`optimized` 模式缺少行业映射且 `strict=True` ⇒ fail-closed 抛错。"""


@dataclass(frozen=True)
class TargetPortfolio:
    """目标组合（权重 + 模式 + 披露 attrs）。"""

    weights: pd.Series
    mode: str
    attrs: dict = field(default_factory=dict)

    @property
    def cash_weight(self) -> float:
        """留现金的比例（1 − Σ权重；不为负）。"""
        return float(max(0.0, 1.0 - float(self.weights.sum())))


def _as_score_series(scores) -> pd.Series:
    """把 score 规整成干净的 float Series（去 NaN、去重 index、转 float）。"""
    if isinstance(scores, pd.Series):
        s = scores.astype(float)
    elif isinstance(scores, Mapping):
        s = pd.Series(dict(scores), dtype=float)
    else:
        raise TypeError(f"scores 必须是 Series 或 Mapping，实际 {type(scores)!r}")
    s = s.dropna()
    if s.index.has_duplicates:
        s = s[~s.index.duplicated(keep="first")]
    return s


def _as_weight_series(holdings) -> pd.Series:
    """把当前持仓规整成「symbol → 权重」的 Series（负权重丢弃）。"""
    if holdings is None:
        return pd.Series(dtype=float)
    if isinstance(holdings, pd.Series):
        w = holdings.astype(float)
    elif isinstance(holdings, Mapping):
        w = pd.Series(dict(holdings), dtype=float)
    else:
        raise TypeError(f"holdings 必须是 Series 或 Mapping，实际 {type(holdings)!r}")
    w = w.replace([np.inf, -np.inf], np.nan).dropna()
    if w.index.has_duplicates:
        w = w.groupby(level=0).sum()
    return w[w > 0.0]


def _ranked_symbols(scores: pd.Series) -> list[str]:
    """按分数降序给出 symbol 列表（同分按 symbol 升序 ⇒ 完全确定性）。"""
    s = scores.sort_index(kind="mergesort")
    ordered = s.sort_values(ascending=False, kind="mergesort")
    return [str(x) for x in ordered.index.tolist()]


def _equal_weights(symbols: list[str]) -> pd.Series:
    if not symbols:
        return pd.Series(dtype=float, name="weight")
    w = pd.Series(1.0 / len(symbols), index=pd.Index(symbols, name="symbol"), dtype=float)
    w.name = "weight"
    return w


def _industry_ids(symbols: list[str], industry_map: Mapping[str, str]) -> list[str]:
    """每个 symbol 的行业 id（映射缺失 ⇒ 归到 `__UNKNOWN__` 桶）。"""
    return [str(industry_map.get(sym, "__UNKNOWN__")) for sym in symbols]


def _repair_industry_cap(
    w: np.ndarray,
    ind_ids: list[str],
    cap: float,
    max_rounds: int = 20,
) -> np.ndarray:
    """把行业暴露硬修复到 ≤ cap（超额行业按比例缩到上限，释放权重按剩余额度再分配）。"""
    w = w.copy()
    for _ in range(max_rounds):
        expo: dict[str, float] = {}
        for i, ind in enumerate(ind_ids):
            expo[ind] = expo.get(ind, 0.0) + float(w[i])
        violating = {ind: e for ind, e in expo.items() if e > cap + 1e-12}
        if not violating:
            break
        freed = 0.0
        for ind, e in violating.items():
            idx = [i for i, x in enumerate(ind_ids) if x == ind]
            scale = cap / e if e > 0 else 0.0
            for i in idx:
                freed += float(w[i]) * (1.0 - scale)
                w[i] *= scale
        headroom = {ind: cap - e for ind, e in expo.items() if ind not in violating}
        total_headroom = sum(max(0.0, v) for v in headroom.values())
        if total_headroom <= 0.0 or freed <= 0.0:
            break
        for ind, room in headroom.items():
            room = max(0.0, room)
            if room <= 0.0:
                continue
            idx = [i for i, x in enumerate(ind_ids) if x == ind]
            if not idx:
                continue
            add = freed * room / total_headroom
            base = sum(float(w[i]) for i in idx)
            if base > 0.0:
                for i in idx:
                    w[i] += add * float(w[i]) / base
            else:
                for i in idx:
                    w[i] += add / len(idx)
    for ind in set(ind_ids):
        idx = [i for i, x in enumerate(ind_ids) if x == ind]
        e = sum(float(w[i]) for i in idx)
        if e > cap + 1e-12 and e > 0.0:
            scale = cap / e
            for i in idx:
                w[i] *= scale
    return w


def _project_simplex(v: np.ndarray, target: float = 1.0) -> np.ndarray:
    """欧氏投影到 `{w ≥ 0, Σw = target}`（排序法，确定性、无随机数）。"""
    v = np.asarray(v, dtype=float)
    n = int(v.size)
    if n == 0:
        return v.copy()
    u = np.sort(v)[::-1]
    cssv = np.cumsum(u) - float(target)
    ind = np.arange(1, n + 1, dtype=float)
    cond = (u - cssv / ind) > 0.0
    if not bool(cond.any()):
        return np.zeros(n, dtype=float)
    rho = int(ind[cond][-1])
    theta = float(cssv[cond][-1]) / rho
    return np.maximum(v - theta, 0.0)


def _soft_threshold(x: np.ndarray, center: np.ndarray, radius: float) -> np.ndarray:
    """`prox_{radius·‖·−center‖₁}(x)` = center + soft(x − center, radius)。"""
    d = np.asarray(x, dtype=float) - np.asarray(center, dtype=float)
    return np.asarray(center, dtype=float) + np.sign(d) * np.maximum(np.abs(d) - float(radius), 0.0)


def _solve_tilted_weights(
    z: np.ndarray,
    w_prev: np.ndarray,
    w_eq: np.ndarray,
    *,
    turnover_penalty: float,
    diversification_gamma: float,
    max_iter: int,
    learning_rate: float,
    tol: float = DEFAULT_TOL,
) -> tuple[np.ndarray, dict]:
    """最大化 `Σ wᵢzᵢ − λΣ|wᵢ−w_prevᵢ| − γΣ(wᵢ−w_eqᵢ)²`，约束 `w ≥ 0, Σw = 1`。

    近端梯度**上升**（梯度步 → L1 软阈值 → 单纯形投影）。目标凹、可行域凸 ⇒ 收敛到全局最优。
    🔴 梯度里 `z` 的符号是 **+**（分数越高权重越大）；写成下降会得到「反信号」组合。
    """
    gamma = float(diversification_gamma)
    if gamma <= 0.0:
        raise ValueError(f"diversification_gamma 必须 > 0，实际 {diversification_gamma!r}")
    lam = float(turnover_penalty)
    if lam < 0.0:
        raise ValueError(f"turnover_penalty 必须 >= 0，实际 {turnover_penalty!r}")
    step = min(float(learning_rate), 0.9 / (2.0 * gamma))
    w = _project_simplex(np.asarray(w_eq, dtype=float).copy(), 1.0)
    iterations = 0
    converged = False
    for iterations in range(1, int(max_iter) + 1):
        grad = np.asarray(z, dtype=float) - 2.0 * gamma * (w - np.asarray(w_eq, dtype=float))
        cand = w + step * grad
        cand = _soft_threshold(cand, np.asarray(w_prev, dtype=float), step * lam)
        w_new = _project_simplex(cand, 1.0)
        delta = float(np.max(np.abs(w_new - w))) if w_new.size else 0.0
        w = w_new
        if delta <= float(tol):
            converged = True
            break
    return w, {
        "solver": "proximal_gradient_ascent_simplex",
        "iterations": int(iterations),
        "converged": bool(converged),
        "step": float(step),
        "diversification_gamma": gamma,
        "turnover_penalty": lam,
    }


def _max_exposure(w: np.ndarray, ind_ids: list[str]) -> float:
    expo: dict[str, float] = {}
    for i, ind in enumerate(ind_ids):
        expo[ind] = expo.get(ind, 0.0) + float(w[i])
    return float(max(expo.values())) if expo else 0.0


def _optimize(
    scores: pd.Series,
    current_weights: pd.Series,
    candidates: list[str],
    *,
    industry_map: Mapping[str, str] | None,
    industry_max_weight: float,
    turnover_penalty: float,
    top_k: int,
    max_iter: int,
    learning_rate: float,
    diversification_gamma: float = DEFAULT_DIVERSIFICATION_GAMMA,
) -> tuple[pd.Series, dict]:
    """确定性凹规划（分数倾斜 + 换手惩罚 + 分散化）+ 行业上限硬修复 ⇒ (权重, 中间量)。"""
    n = len(candidates)
    z = np.zeros(n, dtype=float)
    if n:
        raw = np.array([float(scores.get(sym, np.nan)) for sym in candidates], dtype=float)
        finite = raw[np.isfinite(raw)]
        if finite.size:
            mu = float(finite.mean())
            sd = float(finite.std(ddof=0))
            filled = np.where(np.isfinite(raw), raw, mu)
            z = (filled - mu) / (sd if sd > 0 else 1.0)
    w_prev = np.array([float(current_weights.get(sym, 0.0)) for sym in candidates], dtype=float)

    w_eq = np.zeros(n, dtype=float)
    seed = min(int(top_k), n)
    if seed > 0:
        w_eq[:seed] = 1.0 / seed

    w, solver = _solve_tilted_weights(
        z,
        w_prev,
        w_eq,
        turnover_penalty=float(turnover_penalty),
        diversification_gamma=float(diversification_gamma),
        max_iter=int(max_iter),
        learning_rate=float(learning_rate),
    )

    ind_ids = _industry_ids(candidates, industry_map) if industry_map is not None else ["__UNKNOWN__"] * n
    if industry_map is not None:
        w = _repair_industry_cap(w, ind_ids, float(industry_max_weight))

    nz = [i for i in range(n) if w[i] > 1e-12]
    if len(nz) > int(top_k):
        nz_sorted = sorted(nz, key=lambda i: (-float(w[i]), candidates[i]))
        keep = set(nz_sorted[: int(top_k)])
        for i in nz:
            if i not in keep:
                w[i] = 0.0

    total = float(w.sum())
    if total > 0.0 and abs(total - 1.0) > 1e-12:
        if industry_map is None:
            w = w / total  # 无行业上限 ⇒ 裁剪后重新满仓，避免人为现金拖累
        else:
            scaled = _repair_industry_cap(w / total, ind_ids, float(industry_max_weight))
            if _max_exposure(scaled, ind_ids) <= float(industry_max_weight) + 1e-9:
                w = scaled
            else:
                w = _repair_industry_cap(w, ind_ids, float(industry_max_weight))

    weights = pd.Series(w, index=pd.Index(candidates, name="symbol"), dtype=float)
    weights = weights[weights > 1e-12]
    weights = weights.sort_values(ascending=False, kind="mergesort")
    weights.name = "weight"

    expo: dict[str, float] = {}
    for sym, wt in weights.items():
        ind = str(industry_map.get(sym, "__UNKNOWN__")) if industry_map is not None else "__UNKNOWN__"
        expo[ind] = expo.get(ind, 0.0) + float(wt)
    turnover_l1 = float(
        sum(
            abs(float(weights.get(sym, 0.0)) - float(current_weights.get(sym, 0.0)))
            for sym in set(weights.index) | set(current_weights.index)
        )
    )
    info = {
        "n_candidates": int(n),
        "industry_exposure": expo,
        "max_industry_exposure": float(max(expo.values()) if expo else 0.0),
        "turnover_l1": turnover_l1,
        "one_way_turnover": 0.5 * turnover_l1,
        "n_held_kept": int(len(set(weights.index) & set(current_weights.index))),
        "optimizer": "proximal_gradient_score_tilt_plus_industry_repair",
        "objective": "max Σ wᵢzᵢ − λΣ|wᵢ−w_prevᵢ| − γΣ(wᵢ−w_eqᵢ)²  s.t. w≥0, Σw=1",
        "max_iter": int(max_iter),
        "learning_rate": float(learning_rate),
        **solver,
    }
    return weights, info


def build_target_weights(
    scores,
    holdings=None,
    *,
    mode: str = MODE_TOPK,
    top_k: int = TOP_K,
    hold_buffer_rank: int = HOLD_BUFFER_RANK,
    industry_map: Mapping[str, str] | None = None,
    industry_max_weight: float = DEFAULT_INDUSTRY_MAX_WEIGHT,
    turnover_penalty: float = DEFAULT_TURNOVER_PENALTY,
    strict: bool = True,
    max_iter: int = DEFAULT_MAX_ITER,
    learning_rate: float = DEFAULT_LEARNING_RATE,
    diversification_gamma: float = DEFAULT_DIVERSIFICATION_GAMMA,
) -> TargetPortfolio:
    """按模式构建目标权重。

    参数
    ----
    scores : Series / Mapping
        信号日 `T` 的截面预测分（index=symbol）；NaN 视为不可选。
    holdings : Series / Mapping / None
        **当前持仓权重**（symbol → 权重占比，> 0 视为持有）。hold_buffer / optimized 用它。
    mode : str
        `topk` / `hold_buffer` / `optimized`。
    top_k : int
        目标持仓只数（默认 `config_v8.TOP_K` = 25）。
    hold_buffer_rank : int
        缓冲区名次（默认 `config_v8.HOLD_BUFFER_RANK` = 45）。
    industry_map : Mapping[str, str] | None
        个股 → 行业；`optimized` 模式下缺省 None ⇒ strict 抛错 / degraded 披露降级。
    industry_max_weight : float
        单行业暴露上限（默认 0.20）。
    turnover_penalty : float
        换手惩罚系数 λ（默认 0.5）。
    strict : bool
        `optimized` 缺行业映射时是否 fail-closed（默认 True）。
    diversification_gamma : float
        分散化系数 γ（默认 50.0）：把权重拉回 top-K 等权，防角点解。

    返回
    ----
    `TargetPortfolio`（`.weights` / `.mode` / `.attrs`）。
    """
    if mode not in MODES:
        raise ValueError(f"mode 必须是 {MODES} 之一，实际 {mode!r}")
    if int(top_k) <= 0:
        raise ValueError(f"top_k 必须 > 0，实际 {top_k!r}")
    if int(hold_buffer_rank) <= 0:
        raise ValueError(f"hold_buffer_rank 必须 > 0，实际 {hold_buffer_rank!r}")

    s = _as_score_series(scores)
    cur = _as_weight_series(holdings)
    ranked = _ranked_symbols(s)
    rank_map = {sym: i + 1 for i, sym in enumerate(ranked)}

    if mode == MODE_TOPK:
        sel = ranked[: int(top_k)]
        weights = _equal_weights(sel)
        attrs = {
            "mode": mode,
            "n_selected": int(len(sel)),
            "top_k": int(top_k),
            "hold_buffer_rank": int(hold_buffer_rank),
            "industry_map_available": industry_map is not None,
            "degraded": False,
            "degradation_reason": "",
            "cash_weight": float(max(0.0, 1.0 - float(weights.sum()))),
        }
        return TargetPortfolio(weights=weights, mode=mode, attrs=attrs)

    if mode == MODE_HOLD_BUFFER:
        kept = [sym for sym in cur.index if sym in rank_map and rank_map[sym] <= int(hold_buffer_rank)]
        kept = sorted(kept, key=lambda sym: rank_map[sym])
        dropped = [sym for sym in cur.index if sym not in kept]
        need = max(0, int(top_k) - len(kept))
        new = [sym for sym in ranked if sym not in set(kept) and sym not in set(dropped)][:need]
        sel = kept + new
        weights = _equal_weights(sel)
        attrs = {
            "mode": mode,
            "n_selected": int(len(sel)),
            "n_held_kept": int(len(kept)),
            "held_dropped": [str(x) for x in dropped],
            "held_kept": [str(x) for x in kept],
            "top_k": int(top_k),
            "hold_buffer_rank": int(hold_buffer_rank),
            "industry_map_available": industry_map is not None,
            "degraded": False,
            "degradation_reason": "",
            "cash_weight": float(max(0.0, 1.0 - float(weights.sum()))),
        }
        return TargetPortfolio(weights=weights, mode=mode, attrs=attrs)

    degraded = False
    reason = ""
    if industry_map is None:
        if strict:
            raise IndustryMapMissingError(
                "optimized 模式缺少行业映射（industry_map=None）：单行业暴露上限无法施加 "
                "⇒ strict 模式 fail-closed。config_v8.INDUSTRY_MAP_AVAILABLE is False"
                "（本轮无个股→行业数据源）。"
            )
        degraded = True
        reason = (
            "🔴 降级披露：optimized 模式在**无行业映射**下运行"
            "（industry_map=None；config_v8.INDUSTRY_MAP_AVAILABLE is False）"
            "⇒ **单行业暴露上限未施加**，只保留了换手惩罚项。"
        )

    top_sel = ranked[: int(top_k)]
    candidates = list(top_sel) + [str(sym) for sym in cur.index if str(sym) not in set(top_sel)]
    unknown_holdings: list[str] = []
    if industry_map is not None and strict:
        # 🔴 strict 只对**本轮新选**（top_sel，来自当日有信号的截面）fail-closed：
        #    这些标的的因子行必然带行业标签（strict 中性化已保证），缺标签 ⇒ 数据有问题 ⇒ 必须报错。
        #    **存续持仓**里若有无行业标签的标的（实测：已退市 / 停牌导致当日无外部数据行、
        #    但仓位还在），**不**阻断整轮调仓 —— 它们由 `_industry_ids` 归入 `__UNKNOWN__` 桶，
        #    与其他未知行业一起**同样受 ≤20% 上限约束**（保守处理，不是放宽），并写进 attrs 披露。
        lack = sorted(
            {
                str(sym)
                for sym in top_sel
                if industry_map.get(str(sym)) is None or pd.isna(industry_map.get(str(sym)))
            }
        )
        if lack:
            raise IndustryMapMissingError(
                "optimized 模式 strict：**本轮新选**标的缺行业标签 ⇒ 单行业暴露上限无法施加 "
                f"⇒ fail-closed。缺行业 {lack[:10]}（共 {len(lack)}）；"
                "请先补齐行业映射（或显式传 strict=False 走 degraded 并披露）。"
            )
        unknown_holdings = sorted(
            {
                str(sym)
                for sym in cur.index
                if str(sym) not in set(top_sel)
                and (industry_map.get(str(sym)) is None or pd.isna(industry_map.get(str(sym))))
            }
        )
    weights, info = _optimize(
        s,
        cur,
        candidates,
        industry_map=industry_map,
        industry_max_weight=float(industry_max_weight),
        turnover_penalty=float(turnover_penalty),
        top_k=int(top_k),
        max_iter=int(max_iter),
        learning_rate=float(learning_rate),
        diversification_gamma=float(diversification_gamma),
    )
    attrs = {
        "mode": mode,
        "n_selected": int(len(weights)),
        "top_k": int(top_k),
        "industry_map_available": industry_map is not None,
        "unknown_industry_holdings": unknown_holdings,
        "industry_max_weight": float(industry_max_weight),
        "turnover_penalty": float(turnover_penalty),
        "diversification_gamma": float(diversification_gamma),
        "degraded": bool(degraded),
        "degradation_reason": reason,
        "cash_weight": float(max(0.0, 1.0 - float(weights.sum()))),
        **info,
    }
    if degraded:
        attrs["industry_constraint_applied"] = False
        warnings.warn(reason, UserWarning, stacklevel=2)
        LOGGER.warning(reason)
    else:
        attrs["industry_constraint_applied"] = True
    return TargetPortfolio(weights=weights, mode=mode, attrs=attrs)


def plan_target_shares(
    weights,
    prices,
    capital: float,
    *,
    lot_size: int = LOT_SIZE,
) -> pd.DataFrame:
    """按目标权重与给定价格算出**目标股数**（买入按 lot_size 向下取整，零头留现金）。

    参数
    ----
    weights : Series / Mapping：symbol → 目标权重（> 0 的才保留）。
    prices : Series / Mapping：symbol → 价格（缺失 / 非正 / NaN ⇒ 该标的目标股数 0）。
    capital : float：组合权益（目标市值 = 权重 × capital）。
    lot_size : int：每手股数（默认 `config_v8.LOT_SIZE` = 100）。

    返回
    ----
    DataFrame（index=symbol）：weight / price / target_value / shares。
    """
    w = _as_weight_series(weights)
    if isinstance(prices, pd.Series):
        p = prices.astype(float)
    elif isinstance(prices, Mapping):
        p = pd.Series(dict(prices), dtype=float)
    else:
        raise TypeError(f"prices 必须是 Series 或 Mapping，实际 {type(prices)!r}")
    rows = []
    for sym, wt in w.items():
        price = float(p.get(sym, float("nan"))) if sym in p.index else float("nan")
        value = float(wt) * float(capital)
        shares = (
            0
            if not np.isfinite(price) or price <= 0.0
            else int(value / price // int(lot_size)) * int(lot_size)
        )
        rows.append(
            {
                "symbol": str(sym),
                "weight": float(wt),
                "price": price,
                "target_value": value,
                "shares": int(shares),
            }
        )
    out = pd.DataFrame(rows, columns=["symbol", "weight", "price", "target_value", "shares"])
    if len(out):
        out = out.set_index("symbol")
    out.index.name = "symbol"
    return out
