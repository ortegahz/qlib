#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2 集成入口：特征表 → 四臂五折滚动前推 → 报告渲染。

用法（服务器，ql env）：
    python manu/etf_rotation/v5/arms/run_stage2.py [--top-k 3] [--arms arm0,arm1,arm2,arm3]

🔴 **单盲段硬裁**：特征表覆盖到 2026-12-04，但 2024-01-01 起是 V2 的单盲段
   ⇒ 本入口**先裁掉**再进编排（run_walkforward 本身也会 fail-closed 拒收）。
🔴 **产物只落** <RESULTS_ROOT>/v5/stage2/（config_v5.STAGE2_RESULTS_DIR）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import pandas as pd  # noqa: E402

import config_v5 as C  # noqa: E402
from arms.walkforward import run_walkforward  # noqa: E402
from report.render_stage2 import render, summarize  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 阶段 2 集成入口")
    ap.add_argument("--features", default=None, help="特征表（默认 config_v5.FEATURES_CSV）")
    ap.add_argument("--top-k", type=int, default=None, help="席位数（默认 config_v5.TOP_K）")
    ap.add_argument("--arms", default="arm0,arm1,arm2,arm3")
    ap.add_argument("--out-dir", default=None)
    args = ap.parse_args(argv)

    fpath = Path(args.features) if args.features else C.FEATURES_CSV
    if not fpath.is_file():
        raise FileNotFoundError("🔴 特征表不存在：%s（先跑 features/build_features.py）" % fpath)

    feat = pd.read_csv(fpath, dtype={"code": str})
    feat["date"] = feat["date"].astype(str)
    n_all = len(feat)
    feat = feat[feat["date"] < C.FORBIDDEN_FROM].copy()
    print("[stage2] 特征表 %s：全量 %d 行 → 裁掉单盲段(>=%s) 后 %d 行 / %d 只 / %s→%s"
          % (fpath, n_all, C.FORBIDDEN_FROM, len(feat), feat["code"].nunique(),
             feat["date"].min(), feat["date"].max()))

    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    out_dir = Path(args.out_dir) if args.out_dir else C.STAGE2_RESULTS_DIR
    results = {}
    for arm in arms:
        print("[stage2] === 跑 %s ===" % arm, flush=True)
        results[arm] = run_walkforward(arm, feat, out_dir=out_dir / arm,
                                       top_k=args.top_k)
        m = results[arm].get("metrics") or results[arm].get("oos_metrics") or {}
        print("[stage2] %s 指标：%s" % (arm, m), flush=True)

    print("[stage2] === 渲染报告 ===", flush=True)
    try:
        tbl = summarize(results)
        print(tbl.to_string())
    except Exception as exc:  # noqa: BLE001
        print("[stage2] summarize 失败（不阻塞渲染）：%r" % (exc,))
    render(results, out_dir=out_dir)
    print("[stage2] 完成，产物目录：%s" % out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
