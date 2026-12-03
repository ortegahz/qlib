#!/usr/bin/env python3
"""🔴 **分散闸门 · 5 折滚动前推 OOS A/B 对照**探针（闸门开 vs 闸门关）

【问的问题】
  2026-12-02 上线的「分散闸门」（`manu/etf_rotation/diversity.py`）在
  **2019-01-01 ~ 2023-12-31 的 5 折滚动前推 OOS** 上，到底把净值改好了没有？

【铁律（本探针自证）】
  ① **只准用生产回测函数**：`run_v2._backtest`（⇒ `backtest_v2.run_backtest_v2`）
     与 `metrics.summarize` —— 本文件**不重写回测**、不重写指标；
  ② **只读生产件**：`diversity.py` / `config.py` / `final_rebalance_plan.py` /
     `v2/*` **一律不改**；本文件只 import、只调用；
  ③ **两臂同源**：闸门关臂的 targets 直接来自 `run_v2._build_targets_for`
     （= 冻结件跑出来的同一套 targets）；闸门开臂 = **同一份 targets**
     过一遍 `diversity.apply_diversity_gate`（阈值取 `config.DIVERSITY_*`）
     ⇒ 两臂差异**只来自闸门**；
  ④ **基准必须复现**：闸门关臂的 OOS 指标必须与冻结件
     `v2/_walkforward_ext2018/oos_grid.csv` 的冠军臂
     （`pure_E_native,hold_buffer=2,gate=off`）**逐项对上**
     ⇒ 对不上 = 口径漂移 ⇒ **直接停，不许往下做**；
  ⑤ **不碰测试段**：OOS 只到 2023-12-31（2024+ 单盲已消耗）；
  ⑥ **产物落 `/mnt/data/siping/runs/etf_rotation_results/`**（不许写 `/tmp`）。

【闸门口径（唯一事实源 = `config.DIVERSITY_*`）】
  穿透成分重叠度 `Σ_i min(w_A,i, w_B,i) / min(Σw_A, Σw_B) > 0.20`
  **或** `corr60 > 0.75` ⇒ **不许同时入选**（只约束新买入，持仓席优先）。

【用法（服务器）】
    cd /tmp/pycharm_project_3b68a403
    ~/anaconda3/envs/ql/bin/python manu/etf_rotation/probes/probe_diversity_oos_ab.py
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import pandas as pd

#: ---- 路径：先 v2（`config_v2` 等），再 etf_rotation（`config` / `diversity` / `engine`）----
_PROBES = Path(__file__).resolve().parent
_ETFB = _PROBES.parent                 # manu/etf_rotation
_V2 = _ETFB / "v2"                     # manu/etf_rotation/v2
for _p in (str(_V2), str(_ETFB)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

#: 🔴 **必须先 import config**（`diversity.py` / `engine.features` 都会 `import config`
#:    ⇒ 先先进 `sys.modules` 才绑到 `manu/etf_rotation/config.py`（V1 的 `manu/config.py` 会崩））
import config as C_ETF  # noqa: E402  （`DIVERSITY_*` 唯一事实源）
import diversity as diversity_mod  # noqa: E402  （生产分散闸门，只读）

import attribution as AT  # noqa: E402
import config_v2 as C2  # noqa: E402
import constituents as CON  # noqa: E402
import etf_layer as EL  # noqa: E402
import metrics as ME  # noqa: E402
import run_v2 as R  # noqa: E402
import splits as SP  # noqa: E402

#: 🔴 **冻结件目录**（只读）：模型 / 分数 / 对照基准
FROZEN_DIR = Path("/mnt/data/siping/runs/etf_rotation_results/v2/_walkforward_ext2018")

#: 🔴 **行情面板候选**（2018 起 ⇒ 折 1（2019）可评）。
#:    两个候选都覆盖 2018-01-02 ~ 2026-11-10（2147 个交易日），内容不同 ⇒
#:    本探针**逐个试**，用「基准能否复现」来判定冻结件当年用的是哪一份。
PANEL_CANDIDATES = (
    "/mnt/data/siping/datasets/manu/etf_rotation/datasets/etf_ext_qfq_merged/etf_prices.csv",
    "/mnt/data/siping/datasets/manu/etf_rotation/datasets/etf_ext/etf_prices_merged_2018.csv",
)

#: 🔴 **闸门用的行情面板**（`engine.features.load_prices` 读的那几份）
GATE_PRICE_PANELS = {
    "prod_2020plus": "/mnt/data/siping/datasets/manu/etf_rotation/datasets/etf/etf_prices.csv",
    "ext_2018": "/mnt/data/siping/datasets/manu/etf_rotation/datasets/etf_ext_qfq_merged/etf_prices.csv",
}

#: 🔴 **成分权重表**（生产默认路径；**只有 2026-11-04 单快照** ⇒ 历史重叠度是
#:    「按今天已知权重」算的 ⇒ **前视偏差，必须披露**）
GATE_HOLDINGS_CSV = "/mnt/data/siping/datasets/manu/etf_rotation/datasets/etf/etf_holdings.csv"

#: 🔴 **冠军臂参数**（= 冻结件 `oos_grid.csv` 里 `pure_E_native,2,off` 那一行）
CHAMPION = {
    "arm": "pure_E_native",
    "alpha_weight": 1.0,
    "momentum_weight": 0.0,
    "entry_ma_window": 0,
    "exit_ma_window": 0,
    "smoothing_arm": "B_native_slow",
    "allow_theme_cap": False,
    "top_k": int(C2.WALK_FORWARD_TOPK_LOCKED),
    "hold_buffer": 2,
    "rebalance_every_n_days": int(C2.WALK_FORWARD_CADENCE),
    "neg_score_gate": False,
    "neg_score_gate_stat": str(C2.NEG_SCORE_GATE_STAT),
    "neg_score_gate_scale": 0.05,
    "neg_score_gate_min_exposure": 0.0,
}

WARMUP_DAYS = 240          # 冻结件口径：打分窗口向前延伸 240 个交易日做预热
FOLD_IDS = (1, 2, 3, 4, 5)

#: 🔴 **基准对照数字**（冻结件 `oos_grid.csv` 冠军臂；逐项必须对上）
FROZEN_BASELINE = {
    "annualized_return": 0.135115265855817,
    "max_drawdown": -0.32288492472811336,
    "sharpe": 0.6412388874624496,
    "annualized_turnover": 14.100247974306782,
    # 🔴 单边换手**并列披露**（双边 → 单边的唯一实现 = `config_v2.one_way_turnover`）
    "annualized_turnover_one_way": C2.one_way_turnover(14.100247974306782),
    "total_turnover": 68.13239821185037,
    "excess_vs_benchmark": 0.07386111447920429,
    "etf_rank_ic": 0.04882771659192434,
}


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        if not math.isfinite(value):
            return "—"
        return f"{value:.6f}"
    return str(value)


def _write_csv(path: Path, rows: list[dict]) -> Path:
    import csv as _csv

    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return path
    keys: list[str] = []
    for row in rows:
        for k in row:
            if k not in keys:
                keys.append(k)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = _csv.DictWriter(fh, fieldnames=keys)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k) for k in keys})
    return path


# ----------------------------------------------------------------- 折 / 栅格
def fold_signal_days(spec, k: int, start: str | None, global_grid: list[pd.Timestamp],
                     grid_pos: dict[pd.Timestamp, int], px_first: pd.Timestamp):
    """🔴 **逐字复刻**冻结件 `v2_walkforward_probe.py::fold_signal_days` 的口径
    （信号日栅格 + 锚点 ⇒ 与全局 cadence 逐日对齐）。

    ⚠️ 冻结件脚本在备份目录里（只读）⇒ 这里按其**现行口径**复现，不改它。
    """
    vs = pd.Timestamp(spec.valid_start)
    ve = pd.Timestamp(spec.valid_end)
    lo = pd.Timestamp(start) if start else vs
    if lo < px_first:
        lo = px_first
    in_range = [pd.Timestamp(d) for d in global_grid if lo <= pd.Timestamp(d) <= ve]
    if not in_range:
        raise RuntimeError(f"🔴 折 {spec.fold_id}：{lo}~{ve} 内无信号日")
    first_idx = grid_pos[in_range[0]]
    anchor = None
    if first_idx % int(k) != 0:
        anchor = pd.Timestamp(global_grid[first_idx - 1])
    signal = ([anchor] if anchor is not None else []) + in_range
    picked = signal[::int(k)]
    expect = [pd.Timestamp(d) for d in global_grid[::int(k)] if vs <= pd.Timestamp(d) <= ve]
    got = [d for d in picked if vs <= d <= ve]
    if [str(x.date()) for x in got] != [str(x.date()) for x in expect]:
        raise RuntimeError(
            f"🔴 折 {spec.fold_id} 调仓栅格与全局 cadence 不一致（stride={k}）")
    signal = [d for d in signal if d >= px_first]
    if not signal:
        raise RuntimeError(f"🔴 折 {spec.fold_id}：剔除面板起点前的信号日后为空")
    return signal, expect


# ----------------------------------------------------------------- 闸门工具
def _pair_conflict(pairs_idx: dict, code: str, kept: list[str]) -> dict | None:
    """``code`` 与 ``kept`` 里任一标的是否冲突（冲突 / 不可核验都算「不许同席」）。"""
    for other in kept:
        p = pairs_idx.get((code, other))
        if p is None:
            continue
        if p.get("conflict") or p.get("unverifiable"):
            return p
    return None


def _pairs_for_date(codes: list[str], asof, holdings, prices, names,
                    ov_thresh: float | None = None,
                    corr_thresh: float | None = None,
                    corr_window: int | None = None) -> tuple[list[dict], dict]:
    """算某调仓日的两两（重叠度 + corr）⇒ **只读**生产函数。"""
    pairs = diversity_mod.compute_diversity_pairs(
        holdings=holdings, prices=prices, codes=codes, asof=asof, names=names,
        overlap_thresh=(float(C_ETF.DIVERSITY_OVERLAP_THRESHOLD) if ov_thresh is None
                        else float(ov_thresh)),
        corr_thresh=(float(C_ETF.DIVERSITY_CORR_THRESHOLD) if corr_thresh is None
                     else float(corr_thresh)),
        corr_window=(int(C_ETF.DIVERSITY_CORR_WINDOW) if corr_window is None
                     else int(corr_window)),
    )
    idx: dict[tuple[str, str], dict] = {}
    for p in pairs:
        idx[(p["a"], p["b"])] = p
        idx[(p["b"], p["a"])] = p
    return pairs, idx


def build_gate_arm(
    *,
    base_targets: dict,
    seats_by_date: dict,
    pool_by_date: dict,
    gate_prices,
    gate_holdings,
    names,
    order_mode: str,
    refill: bool,
    refill_depth: int,
    price_key: str = "",
    ov_thresh: float | None = None,
    corr_thresh: float | None = None,
    corr_window: int | None = None,
):
    """把**同一套 targets** 过一遍生产闸门 ⇒ 闸门开臂的 targets。

    参数
    ----
    base_targets : 闸门关臂的 targets（`run_v2._build_targets_for` 的输出）——**唯一事实源**
    seats_by_date : {日期: [席位行]}（入选的 ETF + final_score）
    pool_by_date  : {日期: [候选池行]}（按 final_score 降序，用于「顺延补位」）
    order_mode    : ``prod`` = 原样调用生产模块（🔴 2026-12-02 起生产模块的贪心
                    排序已**修正为降序**，= 用户文档「按穿透 S 分数从高到低贪心选取」）；
                    ``legacy_asc`` = **复现修正前**的升序贪心（= 缺陷态）
                    ⇒ 仅用于**量化该缺陷对 OOS 的影响**，不是候选口径
    refill        : 是否按生产口径**顺延补位**（被拦席位让给下一名低相关候选）

    返回 ``(targets, stats_rows, trigger_rows)``
    """
    targets: dict[str, dict[str, float]] = {}
    stats_rows: list[dict] = []
    trigger_rows: list[dict] = []
    held: set[str] = set()

    for day in sorted(base_targets.keys()):
        base_sel = list(base_targets[day].keys())
        seats_raw = list(seats_by_date.get(day) or [])
        if not seats_raw:
            if base_sel:
                raise RuntimeError(
                    f"🔴 {day}：targets 有 {len(base_sel)} 个持仓，但 diag 里找不到对应席位"
                    " ⇒ 口径对不上（日期归一或席位口径漂移）")
            targets[day] = dict(base_targets[day])
            held = set(base_sel)
            continue

        #: 候选池（按 final_score 降序）—— 顺延补位的来源
        pool = list(pool_by_date.get(day) or [])
        need_codes = [str(s["code"]) for s in seats_raw]
        if refill:
            need_codes += [str(p["code"]) for p in pool[: int(refill_depth)]]
        need_codes = sorted(set(need_codes))

        asof = pd.Timestamp(day)
        pairs, pairs_idx = _pairs_for_date(
            need_codes, asof, gate_holdings, gate_prices, names,
            ov_thresh=ov_thresh, corr_thresh=corr_thresh, corr_window=corr_window,
        )

        #: 席位（喂给生产闸门）
        seats = []
        for s in seats_raw:
            score = float(s["final_score"]) if s.get("final_score") is not None else None
            seat = {
                "code": str(s["code"]),
                "name": names.get(str(s["code"]), ""),
                "final_score": score,
            }
            if order_mode == "legacy_asc":
                #: 🔴 **缺陷态复现**：修正前的生产模块内部是 `sorted(seats, key=_score)`
                #:    （**升序**）⇒ 最低分先占席 ⇒ 这里把分数取负来复现同一顺序。
                #:    ⚠️ 只作**缺陷影响量化**用；**不代表生产口径**。
                seat["final_score"] = None if score is None else -score
            seats.append(seat)

        res = diversity_mod.apply_diversity_gate(
            seats=seats, pairs=pairs, holdings=gate_holdings, prices=gate_prices,
            asof=asof, names=names, held_codes=held,
            overlap_thresh=(float(C_ETF.DIVERSITY_OVERLAP_THRESHOLD) if ov_thresh is None
                            else float(ov_thresh)),
            corr_thresh=(float(C_ETF.DIVERSITY_CORR_THRESHOLD) if corr_thresh is None
                         else float(corr_thresh)),
            corr_window=(int(C_ETF.DIVERSITY_CORR_WINDOW) if corr_window is None
                         else int(corr_window)),
            enabled=True,
        )
        kept = [str(k["code"]) for k in res["kept"]]
        dropped = list(res.get("dropped") or [])

        for d in dropped:
            other = str(d.get("conflict_with") or "")
            p = pairs_idx.get((str(d.get("code")), other)) if other else None
            trigger_rows.append({
                "date": day,
                "gate_price_panel": price_key,
                "order_mode": order_mode,
                "refill": refill,
                "dropped_code": d.get("code"),
                "dropped_name": d.get("name"),
                "conflict_with": other,
                "conflict_with_name": (
                    (p or {}).get("b_name", "") if p and p["a"] == str(d.get("code"))
                    else ((p or {}).get("a_name", "") if p else "")),
                "kind": d.get("kind"),
                "weight_overlap": (p or {}).get("weight_overlap", d.get("weight_overlap")),
                "corr": (p or {}).get("corr", d.get("corr")),
                "corr_window": int(C_ETF.DIVERSITY_CORR_WINDOW),
                "reason": d.get("reason"),
            })

        #: 顺延补位（生产口径：被剔除席位让给下一名**不冲突**的候选）
        if refill and dropped:
            dropped_codes = {str(d.get("code")) for d in dropped}
            seat_codes = {str(s["code"]) for s in seats_raw}
            #: 🔴 **补位数 = 被拦席位数**（生产口径：被拦席位**沿用既有顺延机制补位**
            #:    ⇒ 名额一换一 ⇒ 持仓只数不变 ⇒ 不是「无限补位」）
            n_add = len(dropped)
            for cand in pool:
                if n_add <= 0:
                    break
                ccode = str(cand["code"])
                if ccode in kept or ccode in dropped_codes or ccode in seat_codes:
                    continue
                if _pair_conflict(pairs_idx, ccode, kept) is not None:
                    continue
                kept.append(ccode)
                n_add -= 1
                trigger_rows.append({
                    "date": day, "gate_price_panel": price_key,
                    "order_mode": order_mode, "refill": refill,
                    "dropped_code": ccode, "dropped_name": names.get(ccode, ""),
                    "conflict_with": "", "conflict_with_name": "", "kind": "refill_in",
                    "weight_overlap": None, "corr": None,
                    "corr_window": int(C_ETF.DIVERSITY_CORR_WINDOW),
                    "reason": "顺延补位（被拦席位的名额让给下一名不冲突候选）",
                })

        w = (1.0 / len(kept)) if kept else 0.0
        targets[day] = {c: w for c in kept}
        held = set(kept)
        stats_rows.append({
            "date": day,
            "gate_price_panel": price_key,
            "order_mode": order_mode,
            "refill": refill,
            "n_base": len(base_sel),
            "n_kept": len(kept),
            "n_dropped": len(dropped),
            "kept": "|".join(kept),
            "dropped": "|".join(str(d.get("code")) for d in dropped),
        })
    return targets, stats_rows, trigger_rows


# ----------------------------------------------------------------- 主流程
def run_arm(arm_name: str, targets_by_fold: dict, close: pd.DataFrame, bench_full,
            fwd20, fold_specs: dict, diag_by_fold: dict) -> dict:
    """跑完一臂（5 折）⇒ OOS 指标（**与冻结件同一套聚合口径**）。"""
    nav_list: list[pd.Series] = []
    bench_list: list[pd.Series] = []
    turn_map: dict[str, float] = {}
    rank_panels: list[pd.DataFrame] = []
    per_fold: list[dict] = []

    for fid in FOLD_IDS:
        spec = fold_specs[fid]
        vs = pd.Timestamp(spec.valid_start)
        ve = pd.Timestamp(spec.valid_end)
        targets = targets_by_fold[fid]
        close_fold = close.loc[(close.index >= vs) & (close.index <= ve)]
        bt = R._backtest(close_fold, targets, CHAMPION)
        nav = bt["nav"]
        nav_list.append(nav)
        for k, v in (bt.get("turnover_by_date") or {}).items():
            turn_map[str(k)] = float(v)
        if bench_full is not None:
            b = bench_full.loc[(bench_full.index >= vs) & (bench_full.index <= ve)]
            bench_list.append(b / b.iloc[0] if len(b) else b)
        #: ETF 层排序分面板（诊断用；末尾 25 个交易日裁掉，标签窗口不许越年）
        diag = diag_by_fold[fid]
        rank_panel = pd.DataFrame(
            {pd.Timestamp(d): g.set_index("code")["final_score"] for d, g in diag.groupby("date")},
        ).T
        rank_panel.index = pd.DatetimeIndex(rank_panel.index)
        rank_panel = rank_panel.loc[(rank_panel.index >= vs) & (rank_panel.index <= ve)]
        keep = [d for d in rank_panel.index
                if pd.Timestamp(d) in set(R.val_score_dates_without_label_leak(
                    list(rank_panel.index), valid_end=str(spec.valid_end)))]
        rank_panels.append(rank_panel.loc[keep])
        mfold = ME.summarize(nav, None, bt.get("turnover_by_date"),
                             commission=float(C2.COMMISSION), slippage=float(C2.SLIPPAGE),
                             periods_per_year=250)
        n_hold = [len(v) for d, v in targets.items() if vs <= pd.Timestamp(d) <= ve]
        per_fold.append({
            "arm": arm_name, "fold_id": fid, "year": str(spec.valid_start)[:4],
            "annualized_return": mfold["annualized_return"],
            "max_drawdown": mfold["max_drawdown"],
            "annualized_turnover": mfold["annualized_turnover"],
            "annualized_turnover_one_way": C2.one_way_turnover(mfold["annualized_turnover"]),
            "total_turnover": mfold["total_turnover"],
            "n_rebalances": int(len(targets)),
            "mean_holdings": (float(sum(n_hold)) / len(n_hold)) if n_hold else None,
            "min_holdings": int(min(n_hold)) if n_hold else None,
        })

    rets = pd.concat([n.pct_change().dropna() for n in nav_list])
    nav_oos = (1.0 + rets).cumprod()
    nav_oos.index = pd.DatetimeIndex(nav_oos.index)
    bench_oos = None
    if bench_list and len(bench_list) == len(nav_list):
        brets = pd.concat([b.pct_change().dropna() for b in bench_list])
        bench_oos = (1.0 + brets).cumprod()
        bench_oos.index = pd.DatetimeIndex(bench_oos.index)
    to_series = pd.Series(turn_map, dtype="float64").sort_index()
    m = ME.summarize(nav_oos, bench_oos, to_series,
                     commission=float(C2.COMMISSION), slippage=float(C2.SLIPPAGE),
                     periods_per_year=250)
    panel = pd.concat(rank_panels) if rank_panels else pd.DataFrame()
    ic = AT.etf_rank_ic(panel, fwd20) if len(panel) else {"ic": None}
    hold_counts = []
    for fid in FOLD_IDS:
        spec = fold_specs[fid]
        vs = pd.Timestamp(spec.valid_start)
        ve = pd.Timestamp(spec.valid_end)
        hold_counts += [len(v) for d, v in targets_by_fold[fid].items() if vs <= pd.Timestamp(d) <= ve]
    return {
        "arm": arm_name,
        "annualized_return": m.get("annualized_return"),
        "max_drawdown": m.get("max_drawdown"),
        "sharpe": m.get("sharpe"),
        "calmar": m.get("calmar"),
        "annualized_turnover": m.get("annualized_turnover"),
        "annualized_turnover_one_way": C2.one_way_turnover(m.get("annualized_turnover")),
        "total_turnover": m.get("total_turnover"),
        "total_cost_drag": m.get("total_cost_drag"),
        "excess_vs_benchmark": m.get("excess_vs_benchmark"),
        "etf_rank_ic": ic.get("ic"),
        "etf_rank_ic_n": ic.get("n_cross_sections"),
        "n_oos_days": int(len(nav_oos)),
        "mean_holdings": (float(sum(hold_counts)) / len(hold_counts)) if hold_counts else None,
        "min_holdings": int(min(hold_counts)) if hold_counts else None,
        "max_holdings": int(max(hold_counts)) if hold_counts else None,
        "per_fold": per_fold,
        "_nav": nav_oos,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--panel-csv", default="", help="行情面板（逗号分隔候选，按顺序试）")
    ap.add_argument("--gate-price-panels", default="prod_2020plus,ext_2018")
    ap.add_argument("--refill-depth", type=int, default=30)
    ap.add_argument(
        "--threshold-grid", default="",
        help=(
            "阈值成组对照，格式 `ov/corr/win[,ov/corr/win...]`（如 "
            "`0.20/0.75/60,0.20/1.01/60`）。"
            "🔴 **只做敏感性分析**：生产阈值仍以 `config.DIVERSITY_*` 为唯一事实源，"
            "本参数仅供本探针**旁路覆盖**，结果逐行落盘标明阈值。"
        ),
    )
    args = ap.parse_args()

    stamp = time.strftime("%Y%m%dT%H%M%S")
    out_dir = Path(args.out_dir or f"/mnt/data/siping/runs/etf_rotation_results/"
                                  f"diversity_oos_ab_{stamp}")
    out_dir.mkdir(parents=True, exist_ok=True)
    _log(f"产物目录：{out_dir}")
    _log(f"阈值（唯一事实源 config.DIVERSITY_*）：overlap>{C_ETF.DIVERSITY_OVERLAP_THRESHOLD} "
         f"或 corr{C_ETF.DIVERSITY_CORR_WINDOW}>{C_ETF.DIVERSITY_CORR_THRESHOLD} "
         f"｜enabled={C_ETF.DIVERSITY_GATE_ENABLED}")

    panels = [p for p in (args.panel_csv.split(",") if args.panel_csv else list(PANEL_CANDIDATES))
              if p]

    #: ---- 折定义 + 信号栅格（交易日历只读，不联网）----
    fold_specs = {fid: SP.assert_fold_only(fid) for fid in FOLD_IDS}
    cal = [pd.Timestamp(d) for d in SP.trading_calendar(start=C2.START_TIME, end=C2.TEST[1])]
    global_grid = list(cal[:: int(C2.SIGNAL_STRIDE_N_DAYS)])
    grid_pos = {pd.Timestamp(d): i for i, d in enumerate(global_grid)}
    stride = int(C2.rebalance_signal_stride_for(int(C2.WALK_FORWARD_CADENCE)))
    _log(f"折 = {list(FOLD_IDS)}｜信号栅格 = {len(global_grid)} 个（步长 {C2.SIGNAL_STRIDE_N_DAYS}）"
         f"｜调仓步长 = {stride}")

    #: ---- 闸门输入（生产默认：成分权重 + 日线）----
    from engine.features import load_prices  # noqa: E402
    from engine.weights import load_holdings  # noqa: E402
    gate_holdings = load_holdings(GATE_HOLDINGS_CSV)
    gate_prices: dict[str, pd.DataFrame] = {}
    for key in [k for k in args.gate_price_panels.split(",") if k]:
        path = GATE_PRICE_PANELS.get(key)
        if not path:
            _log(f"⚠️ 未知的闸门行情面板键：{key} ⇒ 跳过")
            continue
        gate_prices[key] = load_prices(path)
        _log(f"闸门行情面板[{key}]：{path}（{len(gate_prices[key])} 行）")

    #: ---- 闸门关臂的 targets（各面板候选逐个试，先复现基准）----
    ns = argparse.Namespace()
    attempt_rows: list[dict] = []
    chosen = None
    for panel_csv in panels:
        _log(f"=== 面板候选：{panel_csv} ===")
        prices_long = EL.load_etf_prices(panel_csv)
        close = prices_long.pivot_table(index="date", columns="code", values="close", aggfunc="last")
        amount = prices_long.pivot_table(index="date", columns="code", values="amount", aggfunc="last")
        close, amount = close.sort_index(), amount.sort_index()
        _log(f"行情面板：{close.shape}，{close.index[0].date()} ~ {close.index[-1].date()}")
        feats = EL.compute_features(close, amount)
        bench_full = R._benchmark_nav(close)
        fwd20 = AT.etf_forward_return_panel(close, horizon=20)
        hold_frame = CON.read_holdings_frame()
        names: dict[str, str] = {}
        if "etf_name" in hold_frame.columns:
            for _c, _g in hold_frame.groupby("etf_code", sort=True):
                names[str(_c)] = str(_g["etf_name"].iloc[0])

        base_targets: dict[int, dict] = {}
        diag_by_fold: dict[int, pd.DataFrame] = {}
        ok = True
        for fid in FOLD_IDS:
            spec = fold_specs[fid]
            warmup_start = SP.trading_days_before(
                SP._d(spec.valid_start), WARMUP_DAYS).isoformat()
            signal, rebal = fold_signal_days(spec, stride, warmup_start, global_grid,
                                             grid_pos, pd.Timestamp(close.index[0]))
            p = dict(CHAMPION)
            p["_model_name"] = f"wf{fid}_ablate_roc5"
            targets, diag = R._build_targets_for(ns, FROZEN_DIR, p, close, amount, names, signal)
            if not targets:
                _log(f"  🔴 折 {fid}：无 targets ⇒ 该面板不可用")
                ok = False
                break
            base_targets[fid] = targets
            diag_by_fold[fid] = diag
            _log(f"  折 {fid}（{spec.valid_start}~{spec.valid_end}）："
                 f"信号日 {len(signal)} 个｜调仓日 {len(rebal)} 个｜targets {len(targets)} 个")
        if not ok:
            attempt_rows.append({"panel_csv": panel_csv, "status": "targets_failed"})
            continue

        off = run_arm("gate_off", base_targets, close, bench_full, fwd20, fold_specs, diag_by_fold)
        diffs = {}
        for k, want in FROZEN_BASELINE.items():
            got = off.get(k)
            diffs[k] = (None if got is None else float(got) - float(want))
        max_abs = max((abs(v) for v in diffs.values() if v is not None), default=0.0)
        matched = max_abs <= 1e-9
        _log(f"  闸门关臂 OOS：年化 {_fmt(off['annualized_return'])}｜回撤 {_fmt(off['max_drawdown'])}"
             f"｜Sharpe {_fmt(off['sharpe'])}｜换手 {_fmt(off['annualized_turnover'])}"
             f"｜超额 {_fmt(off['excess_vs_benchmark'])}｜IC {_fmt(off['etf_rank_ic'])}")
        _log(f"  与冻结件基准逐项差：{ {k: _fmt(v) for k, v in diffs.items()} }"
             f" ⇒ max|Δ|={max_abs:.3e} {'✅ 对上' if matched else '🔴 对不上'}")
        attempt_rows.append({"panel_csv": panel_csv, "status": "matched" if matched else "mismatch",
                             "max_abs_diff": max_abs, **{f"diff_{k}": v for k, v in diffs.items()}})
        if matched:
            chosen = {"panel_csv": panel_csv, "close": close, "amount": amount,
                      "feats": feats, "bench_full": bench_full, "fwd20": fwd20,
                      "names": names, "base_targets": base_targets,
                      "diag_by_fold": diag_by_fold, "off": off}
            break

    if chosen is None:
        _write_csv(out_dir / "panel_attempts.csv", attempt_rows)
        _log("🔴🔴 **没有任何面板候选能复现冻结件基准** ⇒ 口径漂移 ⇒ 停止（不产出结论）")
        return 2

    close = chosen["close"]
    bench_full = chosen["bench_full"]
    fwd20 = chosen["fwd20"]
    names = chosen["names"]
    base_targets = chosen["base_targets"]
    diag_by_fold = chosen["diag_by_fold"]
    off = chosen["off"]
    _log(f"✅ 采用面板：{chosen['panel_csv']}")

    #: ---- 把 diag 拆成「席位」与「候选池」（供闸门与顺延补位用）----
    seats_by_fold: dict[int, dict] = {}
    pool_by_fold: dict[int, dict] = {}
    for fid in FOLD_IDS:
        diag = diag_by_fold[fid].copy()
        #: 🔴 日期归一：diag 里的 date 可能是 `date` / `Timestamp` / 字符串 ⇒ 统一成
        #:    `targets` 的键格式（`YYYY-MM-DD`），否则席位与 targets 对不上（静默失效）
        diag["date_key"] = pd.to_datetime(diag["date"]).dt.strftime("%Y-%m-%d")
        seats: dict[str, list[dict]] = {}
        pool: dict[str, list[dict]] = {}
        for day, grp in diag.groupby("date_key"):
            #: 🔴 2026-12-02 **修正**：席位以 **targets（冻结臂的持仓）为唯一事实源**，
            #:    **不再**用 diag 的 `selected` 列 ⇒
            #:    ① 席位只数**恒等于**冻结臂的持仓只数（top_k + Rank Buffer）；
            #:    ② 闸门开臂与闸门关臂**逐日同席** ⇒ 差异只来自闸门本身。
            #:    （旧口径用 diag 的 `selected` 列 ⇒ 席位只数会漂 ⇒
            #:      闸门开臂的持仓只数与冻结臂对不上 ⇒ **A/B 不可比**；
            #:      实测旧口径顺延臂平均持仓 21.0 只（冻结臂只有 5~7 只）⇒ 口径漂移。）
            _score_by_code = {
                str(r["code"]): (None if pd.isna(r.get("final_score")) else float(r["final_score"]))
                for _, r in grp.iterrows()
            }
            _base_sel = list((base_targets[fid].get(day) or {}).keys())
            seats[day] = [{"code": str(c), "final_score": _score_by_code.get(str(c))}
                          for c in _base_sel]
            cand = grp[grp["coverage_ok"].astype(bool) & grp["liquidity_ok"].astype(bool)
                       & grp["tradable"].astype(bool)].copy()
            cand = cand.sort_values("final_score", ascending=False, na_position="last")
            pool[day] = [{"code": str(r["code"]),
                          "final_score": (None if pd.isna(r.get("final_score")) else float(r["final_score"]))}
                         for _, r in cand.iterrows()]
        seats_by_fold[fid] = seats
        pool_by_fold[fid] = pool

    #: ---- 阈值网格（🔴 2026-12-02）：用户文档建议的 `overlap>0.20 或 corr60>0.75`
    #:    **可能过紧** ⇒ 候选池里全是板块 ETF（两两 corr60 普遍 0.6~0.88）
    #:    ⇒ 闸门会把 top5 压到 ~2.5 只 ⇒ 现金拖累 ⇒ OOS 年化掉 3~5 个百分点。
    #:    ⇒ 本探针支持**成组对照**（`--threshold-grid "ov/corr/win,ov/corr/win"`）
    #:    ⇒ 找出「**拦得住银行+红利**」且「**不压扁组合**」的那一组阈值。
    threshold_grid: list[tuple[str, float, float, int]] = []
    if args.threshold_grid:
        for spec in args.threshold_grid.split(","):
            parts = spec.strip().split("/")
            if len(parts) != 3:
                raise SystemExit(f"--threshold-grid 格式错：{spec!r}（应为 ov/corr/win）")
            _ov, _corr, _win = float(parts[0]), float(parts[1]), int(parts[2])
            threshold_grid.append((f"ov{_ov:g}_c{_corr:g}_w{_win}", _ov, _corr, _win))
    else:
        threshold_grid.append((
            "default",
            float(C_ETF.DIVERSITY_OVERLAP_THRESHOLD),
            float(C_ETF.DIVERSITY_CORR_THRESHOLD),
            int(C_ETF.DIVERSITY_CORR_WINDOW),
        ))

    #: ---- 闸门开臂 ----
    results = [off]
    all_stats: list[dict] = []
    all_triggers: list[dict] = []
    for th_label, th_ov, th_corr, th_win in threshold_grid:
        for price_key, gprices in gate_prices.items():
            for order_mode in ("prod", "legacy_asc"):
                #: 🔴 `legacy_asc`（缺陷态复现）**只在默认阈值**上跑 ⇒ 不占额外机时
                if order_mode == "legacy_asc" and th_label != "default":
                    continue
                for refill in (False, True):
                    arm_name = (f"gate_on[{price_key}|{th_label}|"
                                f"{'prodsort' if order_mode == 'prod' else 'legacyasc'}"
                                f"|{'refill' if refill else 'norefill'}]")
                    t_by_fold: dict[int, dict] = {}
                    for fid in FOLD_IDS:
                        tg, st, tr = build_gate_arm(
                            base_targets=base_targets[fid],
                            seats_by_date=seats_by_fold[fid],
                            pool_by_date=pool_by_fold[fid],
                            gate_prices=gprices, gate_holdings=gate_holdings, names=names,
                            order_mode=order_mode, refill=refill,
                            refill_depth=int(args.refill_depth),
                            price_key=price_key,
                            ov_thresh=th_ov, corr_thresh=th_corr, corr_window=th_win,
                        )
                        t_by_fold[fid] = tg
                        all_stats.extend(st)
                        all_triggers.extend(tr)
                    res = run_arm(arm_name, t_by_fold, close, bench_full, fwd20,
                                  fold_specs, diag_by_fold)
                    res["gate_price_panel"] = price_key
                    res["order_mode"] = order_mode
                    res["refill"] = refill
                    res["threshold_label"] = th_label
                    res["overlap_thresh"] = th_ov
                    res["corr_thresh"] = th_corr
                    res["corr_window"] = th_win
                    results.append(res)
                    _log(f"  {arm_name}：年化 {_fmt(res['annualized_return'])}"
                         f"｜回撤 {_fmt(res['max_drawdown'])}｜Sharpe {_fmt(res['sharpe'])}"
                         f"｜换手 {_fmt(res['annualized_turnover'])}"
                         f"｜超额 {_fmt(res['excess_vs_benchmark'])}"
                         f"｜平均持仓 {_fmt(res['mean_holdings'])}｜最小持仓 {res['min_holdings']}")

    #: ---- 落盘 ----
    summary_rows = []
    for r in results:
        summary_rows.append({
            "arm": r["arm"],
            "gate_price_panel": r.get("gate_price_panel", ""),
            "order_mode": r.get("order_mode", ""),
            "refill": r.get("refill", ""),
            "threshold_label": r.get("threshold_label", "default"),
            "overlap_thresh": r.get("overlap_thresh", C_ETF.DIVERSITY_OVERLAP_THRESHOLD),
            "corr_thresh": r.get("corr_thresh", C_ETF.DIVERSITY_CORR_THRESHOLD),
            "corr_window": r.get("corr_window", C_ETF.DIVERSITY_CORR_WINDOW),
            "annualized_return": r["annualized_return"],
            "max_drawdown": r["max_drawdown"],
            "sharpe": r["sharpe"],
            "annualized_turnover": r["annualized_turnover"],
            "annualized_turnover_one_way": r["annualized_turnover_one_way"],
            "total_turnover": r["total_turnover"],
            "total_cost_drag": r["total_cost_drag"],
            "excess_vs_benchmark": r["excess_vs_benchmark"],
            "etf_rank_ic": r["etf_rank_ic"],
            "etf_rank_ic_n": r["etf_rank_ic_n"],
            "n_oos_days": r["n_oos_days"],
            "mean_holdings": r["mean_holdings"],
            "min_holdings": r["min_holdings"],
            "max_holdings": r["max_holdings"],
        })
    _write_csv(out_dir / "ab_summary.csv", summary_rows)
    _write_csv(out_dir / "ab_per_fold.csv",
               [r for res in results for r in res["per_fold"]])
    _write_csv(out_dir / "gate_triggers.csv", all_triggers)
    _write_csv(out_dir / "gate_holdings_stats.csv", all_stats)
    _write_csv(out_dir / "panel_attempts.csv", attempt_rows)
    (out_dir / "ab_summary.json").write_text(
        json.dumps({"summary": summary_rows,
                    "frozen_baseline": FROZEN_BASELINE,
                    "panel_used": chosen["panel_csv"],
                    "thresholds": {
                        "overlap": float(C_ETF.DIVERSITY_OVERLAP_THRESHOLD),
                        "corr_window": int(C_ETF.DIVERSITY_CORR_WINDOW),
                        "corr": float(C_ETF.DIVERSITY_CORR_THRESHOLD),
                        "enabled": bool(C_ETF.DIVERSITY_GATE_ENABLED),
                    }},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    _log(f"✅ 产物已落：{out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
