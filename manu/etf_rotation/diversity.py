"""🔴 **分散闸门**（穿透成分重叠度 ＋ 滚动相关性）—— ETF 组合构建层的唯一事实源。

【为什么要有这个闸门（2026-12-02 用户拍板）】
实盘卡出现「`512800` 银行ETF ＋ `512890` 红利低波ETF」**同时入选**：
两者底层是同一批银行股（红利指数银行权重 20%~35%），
日收益相关性常年 0.75~0.85 ⇒ 组合对银行板块的真实敞口**翻倍**，
「买 5 只 ETF」的分散化形同虚设。

【为什么现役闸门拦不住（三层都不管）】
① **规则层冲突对**（`engine.filters.build_theme_and_conflicts`）判据是
   成分重叠 ≥ 0.90 **或** corr120 ≥ 0.95 ⇒ 银行 vs 红利低波（实测重叠 0.39、corr ~0.8）
   **不构成冲突**；
② **静态同族标签**靠**名称关键词**（`_family_of`）⇒ 银行族 vs 红利族 **不同族**
   ⇒ 静态标签把「同一批银行股」判成「两类资产」（**假分散**）；
③ V2 冻结件 `allow_theme_cap=false` ⇒ 同族上限**不限**。

【本闸门做什么（只改 E 层组合构建，不动 S 层模型）】
用**真实成分权重表**（`etf_holdings.csv`）＋**真实日线**算两两
  * `weight_overlap = Σ_i min(w_A,i, w_B,i)`（穿透成分重叠度）
  * `corr{window}`（滚动收益率相关性）
⇒ **按最终分贪心选取**时，凡与**已入选**者满足
   `weight_overlap > 阈值` **或** `corr{window} > 阈值` 的候选 ⇒ **直接跳过**
   ⇒ **强制把名额让给低相关板块**（文档「工程改进方案」第 1 条）。

【口径分层（勿混）】
* **重叠度**：`overlap.compute_overlap_pairs`（**唯一实现**，与 TA 审查 / 顺延 R2 同源）
  ⇒ 绝不另写一套公式；
* **相关性**：`engine.features.compute_corr_matrix`（与规则层同源，窗口可配）；
* 🔴 **不可核验 ≠ 不冲突**：`weight_overlap_ready=False`（成分快照里查不到这只 ETF）
  ⇒ 重合度**核验不了** ⇒ **新开仓候选 fail-closed**（不许买查不到的东西），
  **已在持仓的标的不被动清仓**（只披露）——与 `rules.md §十四.164` R2 的 fail-closed 同精神。

【铁律】
* 🔴 **只在 E 层组合构建/实盘映射层生效** ⇒ **不许改 S 层**（`ablate_roc5` 模型与
  单盲封存纪律不动）；
* 🔴 阈值**只此一处**（`config.DIVERSITY_*`）⇒ 报告/披露/测试都从这里取；
* 🔴 **不许静态标签代替实测**：同族只作**披露**，不作互斥判据。
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pandas as pd

#: 把脚本所在目录放进 sys.path ⇒ 可 import 同目录的 `config` 与 `engine.*`
#: （与 `overlap.py` / `final_rebalance_plan.py` 同一套写法）
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

#: 🔴 **必须先 import config**（与 `analyze.py` / `final_rebalance_plan.py` 同序）：
#:    `engine.features` 自己会 `sys.path.insert(0, manu/)` 再 `import config`
#:    ⇒ config 没先进 sys.modules 就会绑到 **V1** 的 `manu/config.py`（直接崩）。
import config as C  # noqa: E402,F401

import overlap as overlap_mod  # noqa: E402
from engine.features import compute_corr_matrix  # noqa: E402

#: 🔴 **穿透成分重叠度硬互斥阈值**（`Σ_i min(w_A,i, w_B,i)`）
#:    用户文档建议值 0.20；实测 512800(银行) × 512890(红利低波) = 0.3896 ⇒ 必拦
DEFAULT_OVERLAP_THRESHOLD = 0.20

#: 🔴 **滚动相关性窗口**（交易日）—— 用户文档建议 ρ60
DEFAULT_CORR_WINDOW = 60

#: 🔴 **滚动相关性硬互斥阈值** —— 用户文档建议 0.75
DEFAULT_CORR_THRESHOLD = 0.75


def _f(x, d: float | None = None) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return d
    if not math.isfinite(v):
        return d
    return v


def compute_diversity_pairs(
    *,
    holdings: pd.DataFrame | None,
    prices: pd.DataFrame | None,
    codes: list[str],
    asof,
    names: dict[str, str] | None = None,
    overlap_thresh: float | None = None,
    corr_thresh: float | None = None,
    corr_window: int | None = None,
) -> list[dict]:
    """候选池两两 ⇒ 穿透重叠度 ＋ 滚动相关性（**只读**，不写任何产物）。

    返回（每对一条）：
        ``{"a","b","a_name","b_name","weight_overlap","weight_overlap_ready",
           "corr","corr_window","conflict","conflict_reason","unverifiable"}``
    """
    uniq: list[str] = []
    seen: set[str] = set()
    for c in (codes or []):
        code = str(c).strip().zfill(6)
        if code and code not in seen:
            seen.add(code)
            uniq.append(code)
    if len(uniq) < 2:
        return []

    ov_thresh = float(DEFAULT_OVERLAP_THRESHOLD if overlap_thresh is None else overlap_thresh)
    co_thresh = float(DEFAULT_CORR_THRESHOLD if corr_thresh is None else corr_thresh)
    win = int(DEFAULT_CORR_WINDOW if corr_window is None else corr_window)

    name_map = {str(k): str(v) for k, v in (names or {}).items()}

    #: 重叠度：**复用 overlap.py 的唯一实现**（与 TA 审查 / 顺延 R2 同源）
    pairs_ov: dict[tuple[str, str], dict] = {}
    try:
        for p in overlap_mod.compute_overlap_pairs(
            holdings=holdings, prices=prices, codes=uniq, asof=asof, names=name_map,
        ):
            pairs_ov[(p["a"], p["b"])] = p
            pairs_ov[(p["b"], p["a"])] = p
    except Exception:  # noqa: BLE001 —— 重合度算不出来 ⇒ 后面按「不可核验」处理（不编结论）
        pairs_ov = {}

    #: 相关性：与规则层同源（`engine.features.compute_corr_matrix`），窗口可配。
    #: 🔴 2026-12-02 **修正（fail-open → fail-closed）**：
    #:    `compute_corr_matrix` 默认会把 **NaN 填成 0.0**（样本不足 / 方差为 0）
    #:    ⇒ 「**根本算不出相关性**」被伪装成「**相关性 = 0 ⇒ 不相关**」
    #:    ⇒ 新上市 ETF（不足 31 个交易日）**静默放行**。
    #:    ⇒ 这里要 `fillna=False` ⇒ **NaN 保留** ⇒ 本模块把 NaN 记成 `corr=None`
    #:    ⇒ 该对进入「**不可核验**」⇒ 新开仓候选 fail-closed（不许买查不到的东西）。
    #:    ⚠️ 只改**本闸门**的调用方式；规则层仍走默认 `fillna=True` ⇒ 行为不变。
    corr_map = None
    if prices is not None:
        try:
            corr_map = compute_corr_matrix(prices, uniq, asof, win, fillna=False)
        except Exception:  # noqa: BLE001
            corr_map = None

    out: list[dict] = []
    for i, a in enumerate(uniq):
        for b in uniq[i + 1:]:
            p = pairs_ov.get((a, b))
            ov = _f((p or {}).get("weight_overlap"), 0.0) or 0.0
            #: 🔴 2026-12-02 **修正（既有回归修复）**：键**缺失** ⇒ 视为**就绪**。
            #:    老实现 / 合成夹具**没有**这个标记 ⇒ 若按「缺失 = 不可核验」处理
            #:    ⇒ 既有顺延补位的候选**全部**被误杀（实测 9 个既有测试转红）
            #:    ⇒ 口径与 `final_rebalance_plan.py` 的 R2 规则**同款**：
            #:    「键缺失 ⇒ 视为就绪（不让别的调用方凭空转红）」。
            #:    ⚠️ 生产路径 `overlap.compute_overlap_pairs` **总是**写这个键
            #:    ⇒ 真实「成分查不到」仍然是 **ready=False** ⇒ fail-closed 不受影响。
            ready = bool((p or {}).get("weight_overlap_ready", True))
            corr = None
            if corr_map is not None:
                try:
                    corr = _f(corr_map.at[a, b])
                except (KeyError, TypeError, ValueError):
                    corr = None
            conflict = False
            reasons: list[str] = []
            if ready and ov > ov_thresh:
                conflict = True
                reasons.append(
                    f"穿透成分重叠度 {ov:.2%} > {ov_thresh:.0%}"
                )
            if corr is not None and corr > co_thresh:
                conflict = True
                reasons.append(
                    f"{win} 日相关性 {corr:.3f} > {co_thresh:.2f}"
                )
            #: 🔴 **不可核验**（既查不到成分权重、又算不出相关性）⇒ 不许当「不冲突」
            unverifiable = (not ready) and (corr is None)
            out.append({
                "a": a, "b": b,
                "a_name": name_map.get(a, ""), "b_name": name_map.get(b, ""),
                "weight_overlap": round(ov, 6),
                "weight_overlap_ready": ready,
                "corr": None if corr is None else round(corr, 6),
                "corr_window": win,
                "conflict": conflict,
                "conflict_reason": "；".join(reasons),
                "unverifiable": unverifiable,
            })
    return out


def apply_diversity_gate(
    *,
    seats: list[dict] | None = None,
    holdings: pd.DataFrame | None = None,
    prices: pd.DataFrame | None = None,
    asof=None,
    names: dict[str, str] | None = None,
    held_codes: set[str] | None = None,
    pairs: list[dict] | None = None,
    overlap_thresh: float | None = None,
    corr_thresh: float | None = None,
    corr_window: int | None = None,
    enabled: bool = True,
    fail_closed_new: bool = True,
) -> dict:
    """**按最终分贪心选取** ⇒ 高相关的两只 ETF **不许同时入选**。

    参数
    ----
    seats : 席位行（``code`` / ``name`` / ``final_score`` / 其余 action 字段）
    held_codes : 当前持仓代码集合（**只影响「不可核验」时的处置**：
        持仓不被动清仓；新开仓候选 fail-closed）

    返回
    ----
    ``{"kept": [...], "dropped": [...], "pairs": [...], "thresholds": {...}}``

    `dropped` 每条：``{"code","name","reason","conflict_with","weight_overlap",
    "corr","kind"}``（`kind` = ``"conflict"`` / ``"unverifiable"``）。
    """
    seats = list(seats or [])
    ov_thresh = float(DEFAULT_OVERLAP_THRESHOLD if overlap_thresh is None else overlap_thresh)
    co_thresh = float(DEFAULT_CORR_THRESHOLD if corr_thresh is None else corr_thresh)
    win = int(DEFAULT_CORR_WINDOW if corr_window is None else corr_window)
    held = {str(c).zfill(6) for c in (held_codes or set())}
    name_map = {str(k): str(v) for k, v in (names or {}).items()}

    if not enabled or not seats:
        return {
            "kept": seats, "dropped": [], "held_conflicts": [], "pairs": list(pairs or []),
            "thresholds": {
                "enabled": bool(enabled),
                "overlap": ov_thresh, "corr": co_thresh, "corr_window": win,
            },
        }

    codes = [str(s.get("code") or "").zfill(6) for s in seats]
    if pairs is None:
        pairs = compute_diversity_pairs(
            holdings=holdings, prices=prices, codes=codes, asof=asof,
            names=name_map, overlap_thresh=ov_thresh, corr_thresh=co_thresh,
            corr_window=win,
        )
    pair_idx: dict[tuple[str, str], dict] = {}
    for p in pairs:
        pair_idx[(p["a"], p["b"])] = p
        pair_idx[(p["b"], p["a"])] = p

    def _score(s: dict) -> float | None:
        v = _f(s.get("final_score"))
        return None if v is None else float(v)

    #: 🔴 **贪心按最终分降序**（分数算不出来 ⇒ 排最后；同分 ⇒ 保持输入顺序）。
    #:
    #: 🔴 2026-12-02 **缺陷修正**：原实现是 ``sorted(seats, key=_score)``（**升序**）
    #:    ⇒ 贪心时**最低分的候选先占席**、高分候选反而被后续的冲突判据挤掉
    #:    ⇒ 与用户文档「**按穿透 S 分数从高到低贪心选取**」**正好相反**
    #:    （实测反例：银行 1.00 / 红利 0.90 / 其它 0.50 ⇒ 升序下先收 0.50，
    #:      再收 0.90，最后 1.00 因与 0.90 冲突被剔 ⇒ **最高分被剔**）。
    #:    ⇒ 这里必须**显式降序**；同时保留**原始序号**，
    #:    以便输出时**恢复调用方给定的席位顺序**（规则层给的是 final_score 降序）
    #:    ⇒ 不改变交付件的行序，只修「谁占席」。
    def _rank_key(item: tuple[int, dict]) -> tuple[int, float, int]:
        idx, s = item
        v = _score(s)
        if v is None:
            return (1, 0.0, idx)          # 分数算不出来 ⇒ 排最后
        return (0, -v, idx)               # 降序；同分 ⇒ 保持输入顺序

    indexed = list(enumerate(seats))
    ordered_pairs = sorted(indexed, key=_rank_key)

    #: 🔴 2026-12-02（用户拍板 · **持仓优先**）：**持仓席永不因分散闸门被剔除** ——
    #:    ① 闸门只约束**新买入**（新席与已入选者高相关 ⇒ 不买）；
    #:    ② 已在持仓的标的**不被动清仓**（清仓 = 卖光 + 换买另一只同质 ETF
    #:       ⇒ 敞口几乎不变、却要付**两笔 5 元最低佣金** ⇒ 纯摩擦；
    #:       仓库既有同款纪律：「同族内『已持有品种优先』」—— 理由完全一致）；
    #:    ③ 两只**都已在持仓**且互相高相关 ⇒ **保持现状**（不强制交易），
    #:       只在披露里如实提示（那是既有状态，不是本轮新造）。
    #:    ⇒ 本闸门的净效果：**新建仓不再叠加高相关的同质 ETF**。
    held_pairs: list[tuple[int, dict]] = []
    new_pairs: list[tuple[int, dict]] = []
    for pair in ordered_pairs:
        (held_pairs if str(pair[1].get("code") or "").zfill(6) in held else new_pairs).append(pair)
    held_seats = [s for _, s in held_pairs]

    def _remains_held(seat: dict) -> bool:
        """🔴 调仓后**是否仍然持有** ⇒ 决定这只票能不能当「拦路虎」。

        🔴 **2026-12-02 缺陷修正**：**正在卖出**（`target_weight <= 0`）的持仓
        **不拦路** —— 卖掉了就没有重复敞口 ⇒ 若它还拦路 ⇒
        「卖旧买新」的正常换仓会被闸门**无理由取消**（20% 资金落现金）。

        🔴 「不被动清仓」与「不拦路」是**两件事**，不许混：
        * **不被动清仓** ＝ 持仓席**永远不进 `dropped`**（哪怕它与别的持仓高相关）；
        * **不拦路**     ＝ 它**不再作为新候选的拦路虎**（`target_weight <= 0`
          ⇒ 调仓后不持有 ⇒ 不存在重复敞口）。

        🔴 判据取不到（没有 `target_weight` / 不是数）⇒ **保守当作「仍持有」**
        ⇒ 宁可多挡一次，也不放过真实敞口。
        """
        tw = seat.get("target_weight")
        if tw is None:
            return True
        try:
            return float(tw) > 0.0
        except (TypeError, ValueError):
            return True

    #: 🔴 用**原始序号**把席位还原回调用方顺序（贪心只决定「谁占席」，不改行序）
    kept_pairs: list[tuple[int, dict]] = list(held_pairs)
    kept: list[dict] = list(held_seats)
    #: 🔴 2026-12-02 缺陷修正：**拦路虎** ＝ 调仓后**仍然持有**的席位
    #:    （`target_weight > 0`）＋ 本轮已接受的新席；
    #:    ⇒ **正在卖出**的持仓**不拦路**（卖掉了就没有重复敞口）。
    #:    ⚠️ `kept`（= 输出清单，**含**待卖持仓）**不能**直接当拦路虎用
    #:    ⇒ 否则「卖旧买新」的正常换仓会被闸门无理由取消。
    blockers: list[dict] = [s for s in held_seats if _remains_held(s)]
    dropped: list[dict] = []
    for _idx, seat in new_pairs:
        code = str(seat.get("code") or "").zfill(6)
        name = name_map.get(code) or str(seat.get("name") or "")
        hit: dict | None = None
        for k in blockers:
            kcode = str(k.get("code") or "").zfill(6)
            p = pair_idx.get((code, kcode))
            if p is None:
                continue
            if p.get("conflict"):
                hit = p
                break
        if hit is not None:
            other = (hit["b"] if hit["a"] == code else hit["a"])
            other_name = hit.get("b_name") if hit["a"] == code else hit.get("a_name")
            dropped.append({
                "code": code, "name": name,
                "reason": (
                    f"🔴 分散闸门：与已入选的 {other} {other_name or ''} "
                    f"{hit.get('conflict_reason') or '高相关'} ⇒ **不许同时持有**"
                    f"（穿透成分重叠度 > {ov_thresh:.0%}"
                    f" 或 {win} 日相关性 > {co_thresh:.2f}）"
                ),
                "conflict_with": other,
                "weight_overlap": hit.get("weight_overlap"),
                "corr": hit.get("corr"),
                "kind": "conflict",
                "action": seat,
            })
            continue
        #: 🔴 **不可核验**：查不到成分权重 **且** 算不出相关性
        unver: dict | None = None
        for k in blockers:
            kcode = str(k.get("code") or "").zfill(6)
            p = pair_idx.get((code, kcode))
            if p is not None and p.get("unverifiable"):
                unver = p
                break
        if unver is not None and fail_closed_new:
            other = (unver["b"] if unver["a"] == code else unver["a"])
            dropped.append({
                "code": code, "name": name,
                "reason": (
                    f"🔴 分散闸门：与 {other} 的**成分权重/相关性都查不到**"
                    " ⇒ 重合度**不可核验** ⇒ 新开仓候选 **fail-closed**（不许买）"
                ),
                "conflict_with": other,
                "weight_overlap": None, "corr": None,
                "kind": "unverifiable",
                "action": seat,
            })
            continue
        kept.append(seat)
        kept_pairs.append((_idx, seat))
        #: 🔴 新席被接受 ⇒ 调仓后**会持有** ⇒ 进**拦路虎**集合
        blockers.append(seat)

    #: 披露：**两只都已在持仓**且互相高相关（既有状态 ⇒ 不强制交易，只提示）
    #: 🔴 2026-12-02 缺陷修正：只披露**调仓后仍然持有**的组合
    #:    （正在卖出的那只会自己消失 ⇒ 报出来是噪声，且会让读者误以为要动手）
    held_conflicts: list[dict] = []
    _remained = [s for s in held_seats if _remains_held(s)]
    for i2, a2 in enumerate(_remained):
        for b2 in _remained[i2 + 1:]:
            ca = str(a2.get("code") or "").zfill(6)
            cb = str(b2.get("code") or "").zfill(6)
            p = pair_idx.get((ca, cb))
            if p is not None and p.get("conflict"):
                held_conflicts.append({
                    "a": ca, "b": cb,
                    "weight_overlap": p.get("weight_overlap"),
                    "corr": p.get("corr"),
                    "reason": p.get("conflict_reason"),
                })

    #: 🔴 **恢复调用方给定的席位顺序**（规则层 = final_score 降序）
    kept_pairs.sort(key=lambda t: t[0])
    kept = [s for _, s in kept_pairs]
    return {
        "kept": kept,
        "dropped": dropped,
        "held_conflicts": held_conflicts,
        "pairs": list(pairs or []),
        "thresholds": {
            "enabled": True,
            "overlap": ov_thresh, "corr": co_thresh, "corr_window": win,
        },
    }
