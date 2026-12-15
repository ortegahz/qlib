#!/usr/bin/env python3
"""`pit_coverage` 披露缺陷（2026-12-15 修）的**全量函数级重算** —— 不重跑全量、不改已交付产物。

为什么需要：12-14 拍板口径全量重跑的产物 `phase3_strict_full_2012_v8.1.json` 里，`pit_coverage` 块是
**修复前**口径（只登记、未改代码）：
  ① `delisted.industry_pit_symbol_ratio` 只统计主表（实测 1.17%），未计申万 PIT 兜底；
  ② ST 缺口把「不在 ST 表里」一律算缺口（沪 2,035 只 / 合计 2,645 只），与跑批 `unknown_st=13` 自相矛盾；
  ③ `st_source_note` 写「沪 / 北未施加」，与实际已施加的巨潮公告重建表矛盾。

修复只动 `pit_coverage_report`（**纯披露函数**，不进训练 / 预测 / 回测），但要拿到**全量口径**的修正值
就得再跑 4.6 小时全量 —— 本脚本用与 `main()` **逐字同源**的输入（同一 `QlibSource.instruments()` /
同一 `drop_index_like` / 同一 `resolve_fetch_start` + `fold_calendar` / 同一 `ext_root`）直接重算该函数，
并与产物里的旧值逐字段对照；`n_tradable_rows` 从产物原样带入（**不重算**，因为它来自面板可交易池）。

🔴 判据（fail-closed）：
  * 「同源」检查全绿（标的数 / 板块计数 / 剔指数数 / fetch_start / 日期轴 / 逐年 n_days·n_rows·
    shares_pit_ratio·st_pit_ratio 与产物**完全一致**）—— 否则说明重算不是同一口径 ⇒ 非零退出；
  * 修正后 `st_gap_by_exchange.total.n_symbols` 必须等于产物里跑批自己的 `stress.unknown_st.n_symbols`。

用法（服务器 ql env）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python \
        manu/etf_rotation/v8/probes/verify_pit_coverage_fix.py \
        --artifact /mnt/data/siping/runs/etf_rotation_results/v8/phase3_strict_full_2012_v8.1.json \
        --out /mnt/data/siping/runs/etf_rotation_results/v8/phase3_pit_coverage_recomputed_20261215.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.data.external import ext_root  # noqa: E402
from v8.data.provider import QlibSource  # noqa: E402
from v8.probes import run_phase3_strict_windowed as probe  # noqa: E402

#: 修复**不应**触碰的逐年字段 ⇒ 必须与产物逐位一致（同源自证）。
INVARIANT_YEAR_KEYS = ("year", "n_days", "n_symbols", "n_rows", "shares_pit_ratio", "st_pit_ratio")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifact", required=True, help="已交付的全量产物（含修复前 pit_coverage）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--ext-root", default="", help="缺省 = 产物 meta.external_root")
    args = ap.parse_args()

    art_path = Path(args.artifact)
    art = json.loads(art_path.read_text(encoding="utf-8"))
    meta = art["meta"]
    old = art["pit_coverage"]

    start, end = pd.Timestamp(meta["start"]), pd.Timestamp(meta["end"])
    warmup = int(meta["warmup_days"])
    root = ext_root(args.ext_root or meta.get("external_root") or None)

    # ---------------- 与 main() 逐字同源的输入 ----------------
    src = QlibSource()
    inst = src.instruments()
    sample_counts = None
    if bool(meta.get("same_source_sample")):
        # 🔴 同源对照产物（`--n-stocks N --same-source-sample`）必须走 main() 的**同一条抽样路径**，
        #    否则重算出来的就不是那个样本的披露值（n_stocks = 剔指数后的 n_symbols ＋ 剔掉的指数数）。
        n_stocks = int(meta["n_symbols"]) + int(meta["n_index_like_excluded"])
        symbols, sample_counts = probe.sample_symbols(
            inst,
            start,
            end,
            n_stocks,
            int(meta.get("seed", 20261210)),
            exclude_bse=True,
            exclude_index_like=True,
        )
    else:
        symbols = sorted({str(s) for s in inst["symbol"].astype(str)})
    symbols, n_index_like = probe.drop_index_like(symbols)
    board_counts = probe.board_counts_of(symbols)

    cal = src.calendar()
    fetch_start, warmup_eff = probe.resolve_fetch_start(cal, start, warmup)
    panel_dates = cal[(cal >= pd.Timestamp(fetch_start)) & (cal <= end)]  # = fetch_reindexed 的日期轴
    dates_all = probe.fold_calendar(panel_dates, start)

    tradable_by_year = {
        int(r["year"]): int(r["n_tradable_rows"]) for r in old["years"] if "n_tradable_rows" in r
    }

    t0 = time.perf_counter()
    new = probe.pit_coverage_report(
        dates_all, symbols, inst, root, tradable_by_year=tradable_by_year or None
    )
    elapsed = time.perf_counter() - t0

    # 🔴 跑批候选池**剔北交所**（exclude_bse=True）⇒ 决策相关口径是 ex-BSE；北交所退市股无 PIT 源，
    #    混在一起会把「无源」误读成「兜底没生效」。这里用**同一个函数**再算一遍 ex-BSE 视图（不复制逻辑）。
    syms_ex_bse = [s for s in symbols if probe.exchange_of(s) != "BJ"]
    new_ex_bse = probe.pit_coverage_report(dates_all, syms_ex_bse, inst, root, tradable_by_year=None)

    # ---------------- 同源检查（fail-closed） ----------------
    checks: list[dict] = []

    def chk(name: str, expected, actual) -> None:
        checks.append({"name": name, "expected": expected, "actual": actual, "ok": bool(expected == actual)})

    chk("meta.n_symbols", int(meta["n_symbols"]), len(symbols))
    chk("meta.board_counts", meta["board_counts"], board_counts)
    chk("meta.n_index_like_excluded", int(meta["n_index_like_excluded"]), int(n_index_like))
    if meta.get("sample_board_counts") is not None:
        chk("meta.sample_board_counts", meta["sample_board_counts"], sample_counts)
    chk("meta.fetch_start", str(meta["fetch_start"]), str(pd.Timestamp(fetch_start).date()))
    chk("meta.warmup_days_effective", int(meta["warmup_days_effective"]), int(warmup_eff))
    chk("pit_coverage.n_dates", int(old["n_dates"]), int(new["n_dates"]))
    chk("pit_coverage.n_symbols", int(old["n_symbols"]), int(new["n_symbols"]))
    chk("pit_coverage.window", old["window"], new["window"])
    chk("pit_coverage.years.len", len(old["years"]), len(new["years"]))
    for o_row, n_row in zip(old["years"], new["years"]):
        for k in INVARIANT_YEAR_KEYS:
            chk(f"years[{o_row['year']}].{k}", o_row.get(k), n_row.get(k))

    run_unknown = art.get("stress", {}).get("unknown_st", {}).get("n_symbols")
    gap_total_new = int(new["st_gap_by_exchange"]["total"]["n_symbols"])
    gap_matches = run_unknown is not None and int(run_unknown) == gap_total_new
    checks.append(
        {
            "name": "st_gap.total == stress.unknown_st.n_symbols",
            "expected": run_unknown,
            "actual": gap_total_new,
            "ok": bool(gap_matches),
        }
    )
    same_source_ok = all(c["ok"] for c in checks)

    # ---------------- 变化字段（修复前 → 修复后） ----------------
    changed = {
        "years_industry_pit_ratio": [
            {
                "year": int(o_row["year"]),
                "old": o_row["industry_pit_ratio"],
                "new": n_row["industry_pit_ratio"],
                "delta": float(n_row["industry_pit_ratio"] - o_row["industry_pit_ratio"]),
            }
            for o_row, n_row in zip(old["years"], new["years"])
        ],
        "delisted": {"old": old["delisted"], "new": new["delisted"]},
        "sh_historical_st_gap": {"old": old["sh_historical_st_gap"], "new": new["sh_historical_st_gap"]},
        "st_gap_by_exchange": {"old": old["st_gap_by_exchange"], "new": new["st_gap_by_exchange"]},
        "st_source_note": {"old": old["st_source_note"], "new": new["st_source_note"]},
        "definitions": {"old": old.get("definitions"), "new": new.get("definitions")},
    }
    verdict = {
        "same_source_ok": bool(same_source_ok),
        "st_gap_matches_run_unknown": bool(gap_matches),
        "delisted_industry_pit_symbol_ratio": {
            "old": old["delisted"]["industry_pit_symbol_ratio"],
            "new": new["delisted"]["industry_pit_symbol_ratio"],
            "new_ex_bse": new_ex_bse["delisted"]["industry_pit_symbol_ratio"],
        },
        "delisted_shares_pit_symbol_ratio": {
            "old": old["delisted"]["shares_pit_symbol_ratio"],
            "new": new["delisted"]["shares_pit_symbol_ratio"],
            "new_ex_bse": new_ex_bse["delisted"]["shares_pit_symbol_ratio"],
        },
        "delisted_n_symbols": {
            "all": int(new["delisted"]["n_symbols"]),
            "ex_bse": int(new_ex_bse["delisted"]["n_symbols"]),
        },
        "sh_st_gap_symbols": {
            "old": int(old["sh_historical_st_gap"]["n_symbols"]),
            "new": int(new["sh_historical_st_gap"]["n_symbols"]),
        },
        "total_st_gap_symbols": {
            "old": int(old["st_gap_by_exchange"]["total"]["n_symbols"]),
            "new": gap_total_new,
            "run_unknown_st": run_unknown,
        },
        "affects_training_prediction_backtest": False,
        "scope_note": "只重算披露函数 pit_coverage_report；已交付产物本身未被修改，仍是修复前披露值",
    }

    out = {
        "meta": {
            "script": "manu/etf_rotation/v8/probes/verify_pit_coverage_fix.py",
            "artifact": str(art_path),
            "provider_uri": str(src.provider_uri),
            "start": str(start.date()),
            "end": str(end.date()),
            "fetch_start": str(pd.Timestamp(fetch_start).date()),
            "n_symbols": len(symbols),
            "board_counts": board_counts,
            "same_source_sample": bool(meta.get("same_source_sample")),
            "external_root": str(root),
            "elapsed_sec": round(elapsed, 3),
            "carried_fields": ["pit_coverage.years[].n_tradable_rows（来自产物，未重算）"],
            "note": "函数级重算，**不是**全量重跑；训练 / 预测 / 回测 / 指标数字不受影响",
        },
        "verdict": verdict,
        "same_source_checks": checks,
        "changed": changed,
        "recomputed": new,
        "recomputed_ex_bse": new_ex_bse,
        "artifact_before": old,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")

    bad = [c for c in checks if not c["ok"]]
    print(f"[verify_pit_coverage_fix] 标的 {len(symbols)} 只 | 日期 {new['window']} | {elapsed:.1f}s")
    print(f"  同源检查 {len(checks) - len(bad)}/{len(checks)} 通过 | 产物 {out_path}")
    for c in bad:
        print(f"  ❌ {c['name']}: expected={c['expected']!r} actual={c['actual']!r}")
    print(
        f"  退市股行业覆盖率 {verdict['delisted_industry_pit_symbol_ratio']['old']:.4%}"
        f" → {verdict['delisted_industry_pit_symbol_ratio']['new']:.4%}"
        f"（剔北交所 {verdict['delisted_industry_pit_symbol_ratio']['new_ex_bse']:.4%}，"
        f"退市股 {verdict['delisted_n_symbols']['all']} → {verdict['delisted_n_symbols']['ex_bse']} 只）"
    )
    print(
        f"  沪市 ST 缺口 {verdict['sh_st_gap_symbols']['old']} → {verdict['sh_st_gap_symbols']['new']} 只"
        f" | 合计缺口 {verdict['total_st_gap_symbols']['old']} → {verdict['total_st_gap_symbols']['new']} 只"
        f"（跑批 unknown_st={run_unknown}）"
    )
    return 0 if same_source_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
