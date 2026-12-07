#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 V4 因子面板构建器（**服务器跑**）：个股面板 → ETF 面板 → ``etf_factors.csv``。

【流程】
1. 读 ``fundamentals_pit.csv``（PIT 业绩报表，``NOTICE_DATE`` 锚）；
2. 从 qlib ``cn_data`` 取**不复权**收盘价（``$close/$factor``）＋ 成交额；
3. 装配**个股**因子面板（``val_score`` / ``sue`` / ``roe_delta`` / ``margin_flow``）；
4. 用 **同一份 ``W``**（成分股权重）聚合成 **ETF** 面板（``W`` 加权 ⇒ 板块内同向共振）；
5. 叠加**拥挤度惩罚**（成交额 250 日分位）；
6. 落 ``<DATASET_ROOT>/v4/stock_factors.csv`` ＋ ``<DATASET_ROOT>/v4/etf_factors.csv``。

【产出物】
* ``stock_factors.csv``：长表 ``instrument, date, val_score, sue, roe_delta, margin_flow, …``
* ``etf_factors.csv``：长表 ``date, code, factor, factor_raw, factor_z, coverage`` ＋
  ``crowd_pct`` / ``crowd_penalty`` / ``margin_flow``
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent
_V4_DIR = _HERE.parent
if str(_V4_DIR) not in sys.path:
    sys.path.insert(0, str(_V4_DIR))

import config_v4 as C  # noqa: E402
from factors.etf_factors import (  # noqa: E402
    aggregate_factor_panel,
    build_crowding_penalty,
    build_margin_flow,
    build_weight_map,
)
from factors.stock_factors import (  # noqa: E402
    build_stock_factor_panel,
    load_raw_close,
)

QLIB_PROVIDER = "/mnt/data/siping/datasets/manu/etf_rotation/datasets/qlib/cn_data"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2015-01-01")
    ap.add_argument("--end", default="2026-12-01")
    ap.add_argument("--fundamentals", default=str(C.FUNDAMENTALS_PIT_CSV))
    ap.add_argument("--margin", default=str(C.MARGIN_DAILY_CSV))
    ap.add_argument("--holdings", default=str(C.HOLDINGS_CSV))
    ap.add_argument("--etf-prices", default=str(C.ETF_PRICES_EXT_CSV))
    ap.add_argument("--stock-out", default=str(C.STOCK_FACTOR_CSV))
    ap.add_argument("--etf-out", default=str(C.ETF_FACTOR_CSV))
    ap.add_argument("--skip-margin", action="store_true")
    args = ap.parse_args()

    t0 = time.time()
    print("[1/6] 读 PIT 业绩报表 …", flush=True)
    fund = pd.read_csv(args.fundamentals, dtype={"code": str})
    print(f"      行数={len(fund)}｜股票数={fund['code'].nunique()}", flush=True)

    print("[2/6] 读成分股权重（W）…", flush=True)
    holdings = pd.read_csv(args.holdings, dtype={"etf_code": str, "stock_code": str})
    weights = build_weight_map(holdings)
    insts = sorted({i for w in weights.values() for i in w})
    print(f"      ETF 数={len(weights)}｜成分股 instrument 数={len(insts)}", flush=True)

    print("[3/6] 取 qlib 不复权收盘价 …", flush=True)
    px = load_raw_close(QLIB_PROVIDER, insts, args.start, args.end)
    print(f"      价格行数={len(px)}｜instrument 数={px['instrument'].nunique()}", flush=True)

    print("[4/6] 装配个股因子面板（PIT asof）…", flush=True)
    panel = build_stock_factor_panel(
        fund, px, val_window=C.VAL_PERCENTILE_WINDOW,
        val_min_periods=C.VAL_PERCENTILE_MIN_PERIODS, flow_window=C.FLOW_WINDOW,
        sue_lookback=C.SUE_LOOKBACK_QUARTERS)
    print(f"      个股面板行数={len(panel)}", flush=True)

    # ---- 融资净买入（个股侧）：20 日融资净买入 / 20 日成交额 ----
    if not args.skip_margin and Path(args.margin).exists():
        print("[5/6] 融资净买入（个股侧）…", flush=True)
        mg = pd.read_csv(args.margin, dtype={"code": str})
        # 🔴 个股侧用**该股票自身**的成交额分母（amount 已含在个股面板里）
        # 🔴 **性能修复（O(n·m) → O(n)）**：原写法对**每一行**线性扫 ``insts``
        #    （520 万行 × 4032 只 ≈ 200 亿次比较 ⇒ 跑几小时）⇒ 改成**一次建表 + map**。
        code_to_inst = {str(i)[2:]: i for i in insts}
        mg = mg[mg["code"].isin(code_to_inst)].copy()
        mg["instrument"] = mg["code"].map(code_to_inst)
        mg = mg.dropna(subset=["instrument"])
        mg["date"] = pd.to_datetime(mg["date"], errors="coerce")
        mg["rzmre"] = pd.to_numeric(mg["rzmre"], errors="coerce")
        flows: list[pd.DataFrame] = []
        # 🔴 **性能修复**：原写法每次循环都全表扫 ``panel``（4032 次 × 790 万行
        #    ⇒ 300 亿次比较）⇒ 改成**先分组一次**。
        panel_by_inst = dict(tuple(panel.groupby("instrument", sort=False)))
        for inst, g in mg.groupby("instrument"):
            g = g.sort_values("date")
            idx = pd.DatetimeIndex(g["date"])
            num = pd.Series(g["rzmre"].to_numpy(), index=idx).rolling(
                C.FLOW_WINDOW, min_periods=max(3, C.FLOW_WINDOW // 2)).sum()
            p = panel_by_inst.get(inst)
            if p is None or p.empty:
                continue
            p = p.set_index("date").sort_index()
            den = pd.Series(p["amount"].to_numpy(), index=pd.DatetimeIndex(p.index)).rolling(
                C.FLOW_WINDOW, min_periods=max(3, C.FLOW_WINDOW // 2)).sum()
            # 🔴 **口径对齐（bug 修复）**：``num``（融资净买入日轴）与 ``den``（个股成交额日轴）
            #    **不是同一条轴** ⇒ 直接相除会按 pandas 索引求并集 ⇒ 长度 ≠ 原表 ⇒
            #    ``DataFrame`` 构造报 "All arrays must be of the same length"。
            #    ⇒ 统一**重采样到融资净买入的日期轴**（``reindex`` ⇒ 不外推、不前视）。
            den = den.reindex(idx)
            ratio = (num / den.replace(0.0, np.nan)).reindex(idx)
            flows.append(pd.DataFrame({"instrument": inst, "date": idx,
                                       "margin_flow": ratio.to_numpy()}))
        if flows:
            fdf = pd.concat(flows, ignore_index=True)
            panel = panel.merge(fdf, on=["instrument", "date"], how="left")
    else:
        print("[5/6] 跳过融资净买入（个股侧）", flush=True)
        panel["margin_flow"] = np.nan

    panel = panel.sort_values(["instrument", "date"]).reset_index(drop=True)
    Path(args.stock_out).parent.mkdir(parents=True, exist_ok=True)
    panel.to_csv(args.stock_out, index=False)
    print(f"      → {args.stock_out}", flush=True)

    print("[6/6] 聚合到 ETF 层面（W 加权）＋ 拥挤度惩罚 …", flush=True)
    etf_px = pd.read_csv(args.etf_prices, dtype={"code": str})
    etf_px["date"] = pd.to_datetime(etf_px["date"])
    fac = aggregate_factor_panel(panel, weights,
                                 factor_cols=["val_score", "sue", "roe_delta", "margin_flow"])
    crowd = build_crowding_penalty(etf_px, window=C.CROWDING_WINDOW,
                                   short_window=C.FLOW_WINDOW,
                                   penalty_quantile=C.CROWDING_PENALTY_QUANTILE)
    if not args.skip_margin and Path(args.margin).exists():
        mflow = build_margin_flow(pd.read_csv(args.margin, dtype={"code": str}), etf_px,
                                  window=C.FLOW_WINDOW)
    else:
        mflow = pd.DataFrame(columns=["date", "code", "margin_flow"])
    if not fac.empty:
        fac = fac.merge(crowd, on=["date", "code"], how="left")
        if not mflow.empty:
            fac = fac.merge(mflow, on=["date", "code"], how="left")
        # 🔴 综合分：估值 + 盈利 + 资金流（**各自截面 Z 后等权**）− 拥挤度惩罚
        piv = fac.pivot_table(index=["date", "code"], columns="factor",
                              values="factor_z", aggfunc="first")
        if not piv.empty:
            # 🔴 **综合分 = 配置权重加权**（唯一事实源 = ``config_v4.FACTOR_WEIGHTS``）
            #    【为什么必须在这里算】综合分若在「面板构建器」和「探针」各算一套，
            #    就会口径漂移 ⇒ λ 曲线不可比 ⇒ 结论不可信 ⇒ **探针只读 ``composite_z``，不重算**。
            cols = {c: float(w) for c, w in C.FACTOR_WEIGHTS.items()
                    if c in piv.columns and float(w) > 0}
            if cols:
                num = sum(piv[c] * w for c, w in cols.items())
                den = sum(piv[c].notna().astype(float) * w for c, w in cols.items())
                comp = num / den.replace(0.0, np.nan)      # 🔴 缺该因子的行 ⇒ NaN（不补 0）
                fac = fac.merge(comp.rename("composite_z"), left_on=["date", "code"],
                                right_index=True, how="left")
        # 🔴 拥挤度惩罚：只作用在**综合分**上（>90% 分位 ⇒ 负向惩罚）
        if "crowd_penalty" in fac.columns:
            fac["crowd_penalty"] = pd.to_numeric(fac["crowd_penalty"], errors="coerce")
            if C.APPLY_CROWDING_PENALTY and "composite_z" in fac.columns:
                pen = fac["crowd_penalty"].fillna(0.0)
                fac["composite_z"] = (fac["composite_z"]
                                      - C.CROWDING_PENALTY_STRENGTH * pen)
    fac = fac.sort_values(["date", "code", "factor"]).reset_index(drop=True)
    fac.to_csv(args.etf_out, index=False)
    print(f"      → {args.etf_out}｜行数={len(fac)}", flush=True)

    meta = {
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "elapsed_s": round(time.time() - t0, 1),
        "fundamentals_rows": int(len(fund)),
        "n_etf": len(weights), "n_instruments": len(insts),
        "stock_panel_rows": int(len(panel)),
        "etf_panel_rows": int(len(fac)),
        "qlib_provider": QLIB_PROVIDER,
        "config": {
            "val_window": C.VAL_PERCENTILE_WINDOW,
            "val_min_periods": C.VAL_PERCENTILE_MIN_PERIODS,
            "crowding_window": C.CROWDING_WINDOW,
            "flow_window": C.FLOW_WINDOW,
            "sue_lookback": C.SUE_LOOKBACK_QUARTERS,
        },
    }
    Path(str(args.etf_out) + ".meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[done] {json.dumps(meta, ensure_ascii=False)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
