#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V6 分散化诊断 —— 对**已落盘的目标权重**（各臂 targets.csv）算两两相似度统计。

🔴 **只读诊断**：不改任何配置、不改任何产物（只写自己的 diversification.csv/json/md）。
🔴 **用途**：闸门关的对照臂没有 sim_stats ⇒ 这里用**同一口径**（阈值**全部取自 config_v6**，
   不在本文件写死）给所有臂算「目标持仓两两最大/平均相关、最大重叠、越线对数」⇒ 才能并排说清
   「**分散化收益 vs 净值代价**」。
用法（服务器，ql env）：
    /home/huangzhe/anaconda3/envs/ql/bin/python manu/etf_rotation/v6/probes/probe_v6_diversification.py
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V6_DIR = _HERE.parents[1]
_V5_DIR = _V6_DIR.parent / "v5"
for _p in (str(_V6_DIR), str(_V5_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config_v5 as C5  # noqa: E402
import config_v6 as C6  # noqa: E402
from v6_similarity import SimilarityProvider  # noqa: E402


def _load_targets(arm_dir: Path) -> pd.DataFrame:
    frames = []
    for p in sorted(arm_dir.glob("fold*/targets.csv")):
        t = pd.read_csv(p, dtype={"code": str, "signal_date": str})
        if len(t):
            frames.append(t)
    if not frames:
        return pd.DataFrame(columns=["signal_date", "code", "weight"])
    df = pd.concat(frames, ignore_index=True)
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["weight"] = pd.to_numeric(df["weight"], errors="coerce").fillna(0.0)
    return df[df["weight"] > 0].reset_index(drop=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fold-dir", default=None)
    ap.add_argument("--features", default=None)
    ap.add_argument("--holdings", default=None)
    args = ap.parse_args(argv)

    fold_dir = Path(args.fold_dir) if args.fold_dir else C6.V6_FOLD_DIR
    fpath = Path(args.features) if args.features else C6.V5_FEATURES_CSV
    feat = pd.read_csv(fpath, dtype={"code": str})
    feat["date"] = feat["date"].astype(str)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    feat = feat[feat["date"] < C5.FORBIDDEN_FROM].copy()
    prov = SimilarityProvider(feat, holdings_path=args.holdings)

    ov_thr = float(C6.SIMILARITY_OVERLAP_THRESHOLD)
    co_thr = float(C6.SIMILARITY_CORR_THRESHOLD)

    rows = []
    for arm_dir in sorted([p for p in fold_dir.iterdir() if p.is_dir()]):
        tg = _load_targets(arm_dir)
        if tg.empty:
            continue
        per_date = []
        for d, g in tg.groupby("signal_date", sort=True):
            codes = sorted(set(g["code"].tolist()))
            if len(codes) < 2:
                per_date.append({"signal_date": str(d), "n": len(codes), "max_corr": None,
                                 "mean_corr": None, "max_overlap": None, "n_conflict": 0})
                continue
            idx = prov.pair_index(d, codes, overlap_thresh=ov_thr, corr_thresh=co_thr)
            corrs, ovs, n_conf = [], [], 0
            for i, a in enumerate(codes):
                for b in codes[i + 1:]:
                    p = idx.get((a, b))
                    if p is None:
                        continue
                    if p.get("conflict"):
                        n_conf += 1
                    if p.get("corr") is not None:
                        corrs.append(float(p["corr"]))
                    if p.get("weight_overlap_ready"):
                        ovs.append(float(p["weight_overlap"]))
            per_date.append({
                "signal_date": str(d), "n": len(codes),
                "max_corr": (max(corrs) if corrs else None),
                "mean_corr": (float(np.mean(corrs)) if corrs else None),
                "max_overlap": (max(ovs) if ovs else None),
                "n_conflict": int(n_conf),
            })
        pdf = pd.DataFrame(per_date)
        pdf.to_csv(fold_dir / ("diversification_%s.csv" % arm_dir.name), index=False)
        rows.append({
            "tag": arm_dir.name,
            "n_rebalances": int(len(pdf)),
            "mean_max_corr": (float(pd.to_numeric(pdf["max_corr"], errors="coerce").mean())
                              if pdf["max_corr"].notna().any() else None),
            "max_max_corr": (float(pd.to_numeric(pdf["max_corr"], errors="coerce").max())
                             if pdf["max_corr"].notna().any() else None),
            "mean_mean_corr": (float(pd.to_numeric(pdf["mean_corr"], errors="coerce").mean())
                               if pdf["mean_corr"].notna().any() else None),
            "mean_max_overlap": (float(pd.to_numeric(pdf["max_overlap"], errors="coerce").mean())
                                 if pdf["max_overlap"].notna().any() else None),
            "max_max_overlap": (float(pd.to_numeric(pdf["max_overlap"], errors="coerce").max())
                                if pdf["max_overlap"].notna().any() else None),
            "n_rebalances_with_conflict_pair": int((pdf["n_conflict"] > 0).sum()),
            "total_conflict_pairs": int(pdf["n_conflict"].sum()),
        })

    df = pd.DataFrame(rows)
    df.to_csv(fold_dir / "diversification.csv", index=False)
    (fold_dir / "diversification.json").write_text(
        json.dumps({"thresholds": {"overlap": ov_thr, "corr": co_thr,
                                   "corr_window": C6.SIMILARITY_CORR_WINDOW},
                    "rows": rows}, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    L = ["# V6 分散化诊断（同一口径：overlap %.2f / corr%d %.2f）" % (ov_thr, C6.SIMILARITY_CORR_WINDOW, co_thr),
         "", "| tag | 调仓次数 | 平均最大相关 | 最大最大相关 | 平均两两相关 | 平均最大重叠 | 最大重叠 | 越线调仓数 | 越线对数 |",
         "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        def _f(v, nd=4):
            return "—" if v is None else ("%.*f" % (nd, float(v)))
        L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r["tag"], r["n_rebalances"], _f(r["mean_max_corr"]), _f(r["max_max_corr"]),
            _f(r["mean_mean_corr"]), _f(r["mean_max_overlap"]), _f(r["max_max_overlap"]),
            r["n_rebalances_with_conflict_pair"], r["total_conflict_pairs"]))
    L += ["", "口径：每次调仓的**目标持仓**两两取 corr60（信号日及之前 60 交易日）与穿透成分重叠度；"
          "越线 = overlap > %.2f 或 corr > %.2f（与闸门同判据）。" % (ov_thr, co_thr)]
    (fold_dir / "diversification.md").write_text("\n".join(L), encoding="utf-8")
    print("\n".join(L), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
