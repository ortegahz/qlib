#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 5 · 开盲 wrapper 冒烟测试（**不碰盲段**）。

🔴 目的：在真正 One-Shot 开盲**之前**，证明 `arms/unseal.py` 的运行期窗口覆盖
   **没有改变任何口径** —— 用**阶段 2 的五折 + forbid_from=2024-01-01** 跑一遍终局锁定配置，
   必须与阶段 4 冻结产物 `probes/s2_parking/arm2__B1_gold/nav_oos.csv` **逐日完全一致**。

用法（服务器，ql env）：
    python manu/etf_rotation/v5/probes/probe_v5_unseal_smoke.py
退出码：0 = 逐日一致；1 = 有差异或不可比。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
from arms.unseal import final_policy, run_unseal  # noqa: E402

OUT_DIR = C.V5_RESULTS_ROOT / "probes" / "unseal_smoke"
REF = C.V5_RESULTS_ROOT / "probes" / "s2_parking" / "arm2__B0_cash" / "nav_oos.csv"


def main() -> int:
    if not REF.is_file():
        print("🔴 阶段 4 冻结产物不存在：%s" % REF)
        return 1
    feat = pd.read_csv(C.FEATURES_CSV, dtype={"code": str})
    feat["date"] = feat["date"].astype(str)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    # 🔴 **只喂 2019–2023 段**（与阶段 4 完全同输入）⇒ 绝不触碰盲段
    feat = feat[feat["date"] < C.FORBIDDEN_FROM].copy()
    print("[smoke] 特征表：%d 行 / %d 只 / %s→%s"
          % (len(feat), feat["code"].nunique(), feat["date"].min(), feat["date"].max()),
          flush=True)

    pol = final_policy("final_locked", C.FINAL_CASH_PARKING)
    res = run_unseal(C.FINAL_MODEL_ARM, feat, folds=C.WALK_FORWARD_FOLDS,
                     oos_window=C.WALK_FORWARD_OOS_WINDOW, out_dir=OUT_DIR,
                     policy=pol, top_k=C.FINAL_TOP_K, forbid_from=C.FORBIDDEN_FROM)
    m = res["oos_metrics"]
    print("[smoke] wrapper 跑出的指标：sharpe=%.10f cagr=%.10f mdd=%.10f 2023=%.10f"
          % (m["sharpe"], m["cagr"], m["mdd"], m["ret_2023"]), flush=True)

    a = pd.read_csv(REF, dtype={"date": str})
    a["date"] = a["date"].astype(str)
    b = res["nav_oos"].copy()
    b["date"] = b["date"].astype(str)
    mrg = a.merge(b[["date", "nav"]], on="date", how="outer",
                  suffixes=("_ref", "_new"), indicator=True)
    only_ref = int((mrg["_merge"] == "left_only").sum())
    only_new = int((mrg["_merge"] == "right_only").sum())
    both = mrg[mrg["_merge"] == "both"]
    d = (pd.to_numeric(both["nav_ref"], errors="coerce")
         - pd.to_numeric(both["nav_new"], errors="coerce")).abs()
    print("[smoke] 日期对齐：ref=%d new=%d 交集=%d 仅ref=%d 仅new=%d"
          % (len(a), len(b), len(both), only_ref, only_new), flush=True)
    print("[smoke] 逐日净值最大绝对差 = %.12f" % float(d.max()), flush=True)
    ok = (only_ref == 0 and only_new == 0 and float(d.max()) < 1e-6)
    print("[smoke] 判定：%s" % ("✅ 逐日完全一致 ⇒ 开盲 wrapper 零口径漂移"
                                 if ok else "🔴 存在差异 ⇒ 开盲前必须先修"), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
