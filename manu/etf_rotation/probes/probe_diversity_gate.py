#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔍 **分散闸门（穿透重叠度 + 滚动相关性）**证据探针（只读，不改任何产物）。

【为什么要有这个探针】
2026-12-02 实盘卡出现「`512800` 银行ETF ＋ `512890` 红利低波ETF」**同时入选**：
两者底层都是同一批银行股（红利指数银行权重 20%~35%），日收益相关性常年 0.75~0.85
⇒ 组合对银行板块的真实敞口**翻倍**，分散化形同虚设。

【为什么现役闸门拦不住】
- 规则层冲突对（`engine.filters.build_theme_and_conflicts`）判据是
  **成分重叠 ≥ 0.90 或 corr120 ≥ 0.95** ⇒ 银行 vs 红利低波（重叠 ~0.3、corr ~0.8）**不冲突**；
- 静态「同族」标签靠**名称关键词**（`_family_of`）⇒ 银行族 vs 红利族 **不同族**；
- V2 冻结件 `allow_theme_cap=false` ⇒ 同族上限**不限**。

【本探针做什么】
用**真实成分权重表**（`etf_holdings.csv`）＋**真实日线**算两两
  * `weight_overlap = Σ min(w_A, w_B)`（穿透成分重叠度）
  * `corr60` / `corr120`（滚动收益率相关性）
⇒ 并按候选阈值模拟「贪心选取 + 硬互斥」的**结果**（选前/选后）。

用法：
    python probe_diversity_gate.py <快照目录> [--ov 0.20] [--corr 0.75] [--win 60]
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
from pathlib import Path

import pandas as pd

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# 🔴 **必须先 import config**（与 `analyze.py` / `final_rebalance_plan.py` 同序）：
#    `engine.features` 自己会 `sys.path.insert(0, manu/)` 再 `import config`
#    ⇒ 若 config 还没进 sys.modules，就会绑到 **V1** 的 `manu/config.py`
#    （它要 `experiments/ashare_topk_selection/config.py` ⇒ 直接 FileNotFoundError）。
import config as _C  # noqa: E402,F401

from engine.features import compute_corr_matrix, load_prices  # noqa: E402
from engine.filters import _weight_overlap  # noqa: E402
from engine.weights import load_holdings  # noqa: E402
from overlap import _normalize_holdings, build_weight_map  # noqa: E402

HOLDINGS_CSV = "/mnt/data/siping/datasets/manu/etf_rotation/datasets/etf/etf_holdings.csv"


def _f(x, d=0.0):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return d
    return v if pd.notna(v) else d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("snapshot", help="快照目录（含 etf_analysis_report.json）")
    ap.add_argument("--ov", type=float, default=0.20, help="穿透成分重叠度互斥阈值")
    ap.add_argument("--corr", type=float, default=0.75, help="滚动相关性互斥阈值")
    ap.add_argument("--win", type=int, default=60, help="相关性窗口（交易日）")
    ap.add_argument("--holdings", default=HOLDINGS_CSV)
    ap.add_argument("--top", type=int, default=15, help="打印前 N 对")
    ap.add_argument("--json-out", default=None, help="把逐对明细写到这个 JSON")
    args = ap.parse_args(argv)

    snap = Path(args.snapshot)
    rep = json.loads((snap / "etf_analysis_report.json").read_text(encoding="utf-8"))
    cands = rep.get("candidates") or []
    codes = [str(c.get("code") or "").zfill(6) for c in cands]
    names = {str(c.get("code") or "").zfill(6): str(c.get("name") or "") for c in cands}
    scores = {str(c.get("code") or "").zfill(6): _f(c.get("final_score")) for c in cands}
    sel = {str(c.get("code") or "").zfill(6): bool(c.get("selected")) for c in cands}
    asof = pd.Timestamp(rep.get("meta", {}).get("asof") or snap.name[:8])

    holdings = load_holdings(args.holdings)
    #: 🔴 2026-12-02 **修正**：日线必须用**合并后的 effective 面板**。
    #:    旧口径只找 `etf_prices_daily_{asof}.csv`（**只有增量那几天**，实测 12 天）
    #:    ⇒ 不足 `window+1` 个交易日 ⇒ 相关性**根本算不出来** ⇒ 打印成 0.0
    #:    ⇒ **看起来**「都不相关」⇒ **误导**。
    #:    生产链路用的是 `etf_prices_effective_{asof}.csv`（canonical + 增量合并）⇒ 同源。
    _stamp = asof.strftime("%Y%m%d")
    _cands = [
        snap / f"etf_prices_effective_{_stamp}.csv",
        snap / f"etf_prices_daily_{_stamp}.csv",
    ]
    price_file = next((p for p in _cands if p.exists()), None)
    if price_file is None:
        print(f"🔴 快照 {snap} 里找不到日线（试过：{[p.name for p in _cands]}）"
              " ⇒ 相关性算不出来")
        prices = None
    else:
        prices = load_prices(str(price_file))
        print(f"[prices] {price_file.name}｜{len(prices)} 行"
              f"｜{pd.to_datetime(prices['date']).min().date()} ~ "
              f"{pd.to_datetime(prices['date']).max().date()}")

    wmap = build_weight_map(_normalize_holdings(holdings))
    cm = compute_corr_matrix(prices, codes, asof, args.win)

    rows = []
    for a, b in itertools.combinations(codes, 2):
        wa, wb = wmap.get(a) or {}, wmap.get(b) or {}
        ov = float(_weight_overlap(wa, wb))
        try:
            corr = float(cm.at[a, b])
        except (TypeError, ValueError, KeyError):
            corr = float("nan")
        rows.append({
            "a": a, "b": b, "a_name": names.get(a, ""), "b_name": names.get(b, ""),
            "weight_overlap": round(ov, 6),
            "corr": None if pd.isna(corr) else round(corr, 6),
            "weight_overlap_ready": bool(wa) and bool(wb),
            "selected_a": sel.get(a), "selected_b": sel.get(b),
            "score_a": scores.get(a), "score_b": scores.get(b),
            "blocked_by_gate": bool(ov > args.ov or (pd.notna(corr) and corr > args.corr)),
        })
    rows.sort(key=lambda r: -r["weight_overlap"])

    # 贪心：按 final_score 降序选取，与已入选者互斥（重叠 > ov 或 corr > corr ⇒ 跳过）
    order = sorted(codes, key=lambda c: -scores.get(c, 0.0))
    kept: list[str] = []
    dropped: list[tuple[str, str]] = []
    for cand in order:
        block = ""
        for k in kept:
            pair = next((r for r in rows if {r["a"], r["b"]} == {cand, k}), None)
            if pair is None:
                continue
            if pair["weight_overlap"] > args.ov:
                block = f"overlap {pair['weight_overlap']:.3f} > {args.ov} vs {k}"
                break
            if pair["corr"] is not None and pair["corr"] > args.corr:
                block = f"corr{args.win} {pair['corr']:.3f} > {args.corr} vs {k}"
                break
        if block:
            dropped.append((cand, block))
        else:
            kept.append(cand)

    print(f"[pool] {len(codes)} 只｜成分数据齐 {sum(1 for c in codes if wmap.get(c))} 只｜asof={asof.date()}")
    print(f"[thresholds] overlap>{args.ov} 或 corr{args.win}>{args.corr} ⇒ 互斥（hard mutual exclusion）")
    print("[rule-layer 现役] overlap>=0.90 或 corr120>=0.95 ⇒ 冲突对（拦截线过松 ⇒ 本案拦不住）")
    print("--- TOP 重叠对 ---")
    for r in rows[: args.top]:
        flag = "BLOCK" if r["blocked_by_gate"] else "  ok "
        print(f"[{flag}] {r['a']} {r['a_name'][:14]:14s} x {r['b']} {r['b_name'][:14]:14s} "
              f"ov={r['weight_overlap']:.4f} corr{args.win}={r['corr']} sel={r['selected_a']}/{r['selected_b']}")
    print("--- 现役同时入选的对 ---")
    for r in rows:
        if r["selected_a"] and r["selected_b"]:
            print(f"{r['a']} {r['a_name']} x {r['b']} {r['b_name']} ov={r['weight_overlap']:.4f} "
                  f"corr{args.win}={r['corr']} ⇒ {'闸门会拦' if r['blocked_by_gate'] else '闸门放行'}")
    print("--- 贪心选取（按 final_score 降序）---")
    print("kept:", kept)
    for c, why in dropped:
        print(f"dropped: {c} {names.get(c,'')} ⇒ {why}")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(
            {"pool": codes, "names": names, "pairs": rows, "kept": kept,
             "dropped": [{"code": c, "reason": w} for c, w in dropped],
             "thresholds": {"overlap": args.ov, "corr": args.corr, "window": args.win}},
            ensure_ascii=False, indent=1), encoding="utf-8")
        print("json-out:", args.json_out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
