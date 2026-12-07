#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2 · 模块 A 的**可复现验收**（6 项检查）。

🔴 **为什么单独成文件**：验收要能被第三方原样重跑（rules.md §十二「交付物自证」）。

检查项：
  1) 规模 + 每列非空率 + md5
  2) 深市（159xxx）share_chg_* **恒 NaN**（用户拍板）
  3) prem_used 的因果滞后：国内 T-1、QDII T-2（**按代码自身交易日序列**）
  4) **无前视扰动自证**：把某日 close 改 10% ⇒ 该日**之前**的特征逐字节不变；
     该日**及之后**的 mom_*/ma60/rsv_60 才变（label_* 天然跨未来，另注）
  5) cs_rank 的 NaN → 0.5 中性填充（深市 share 特征在截面上取 0.5）
  6) 特征间相关系数矩阵（arm1 的 8 个 + 候选 4 个）⇒ 供报告解释取舍

用法（服务器端，env ql）：
    python manu/etf_rotation/v5/features/verify_features.py
退出码：0 = 全部通过；1 = 有检查失败（fail-closed）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402

from build_features import build_features, md5_of  # noqa: E402
from feature_sets import cs_rank  # noqa: E402

FAILS: list[str] = []


def check(cond: bool, msg: str) -> None:
    tag = "PASS" if cond else "FAIL"
    print("[%s] %s" % (tag, msg), flush=True)
    if not cond:
        FAILS.append(msg)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 阶段 2 · 特征引擎验收")
    ap.add_argument("--panel", default=None)
    ap.add_argument("--features", default=None)
    ap.add_argument("--perturb-code", default="510300")
    ap.add_argument("--perturb-date", default=None, help="默认取该代码中位日期")
    args = ap.parse_args(argv)

    panel_path = Path(args.panel or C.PANEL_CSV)
    feat_path = Path(args.features or C.FEATURES_CSV)

    # ---------- 1) 规模 + 非空率 ----------
    feat = pd.read_csv(feat_path, dtype={"code": str}, low_memory=False)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    print("=== 1) 规模 / 非空率 / md5 ===")
    print("rows=%d codes=%d dates=%s→%s md5=%s" % (
        len(feat), feat["code"].nunique(), feat["date"].min(), feat["date"].max(),
        md5_of(feat_path)[:12]))
    for col in C.ARM_FEATURE_SETS["arm1"]:
        print("  %-20s 非空率 %.4f" % (col, 1.0 - float(feat[col].isna().mean())))
    for col in ("prem_used", "label_fwd_ret", "label_rank", "turnover_crowding"):
        print("  %-20s 非空率 %.4f" % (col, 1.0 - float(feat[col].isna().mean())))
    check(feat["code"].nunique() == 44, "特征表覆盖 44 只")
    check(feat["turnover_crowding"].notna().mean() > 0.95, "turnover_crowding 覆盖 >95%")

    # ---------- 2) 深市 share 恒 NaN ----------
    print("=== 2) 深市 share_chg_* 恒 NaN ===")
    sz = feat[feat["is_sz"].astype(str).str.lower() == "true"]
    sh = feat[feat["is_sz"].astype(str).str.lower() != "true"]
    print("深市代码数=%d，行数=%d" % (sz["code"].nunique(), len(sz)))
    for col in ("share_chg_5d", "share_chg_20d"):
        nan_rate = float(sz[col].isna().mean())
        print("  %-14s 深市 NaN 率 %.4f ｜ 沪市非空率 %.4f" % (
            col, nan_rate, 1.0 - float(sh[col].isna().mean())))
        check(nan_rate == 1.0, "%s 深市 NaN 率 = 1.0" % col)
    check(set(sz["code"].unique()) == {
        "159766", "159998", "159530", "159611", "159819", "159870", "159915", "159928", "159992",
    } or sz["code"].nunique() == 9, "深市 9 只（159xxx）")

    # ---------- 3) prem_used 因果滞后 ----------
    print("=== 3) prem_used 因果滞后（国内 T-1 / QDII T-2）===")
    ok_dom = True
    ok_qdii = True
    sample_qdii = None
    sample_dom = None
    for code, g in feat.groupby("code"):
        g = g.sort_values("date").reset_index(drop=True)
        lag = C.PREMIUM_LAG_QDII if C.is_qdii(code) else C.PREMIUM_LAG_DOMESTIC
        expect = g["prem_raw"].shift(lag)
        same = np.allclose(
            expect.fillna(-9e9).to_numpy(dtype=float),
            g["prem_used"].fillna(-9e9).to_numpy(dtype=float),
            atol=1e-12, rtol=0.0)
        if not same:
            if C.is_qdii(code):
                ok_qdii = False
            else:
                ok_dom = False
        if code == "513100" and sample_qdii is None:
            sample_qdii = g[["date", "prem_raw", "prem_used"]].tail(4)
        if code == "510300" and sample_dom is None:
            sample_dom = g[["date", "prem_raw", "prem_used"]].tail(4)
    check(ok_dom, "国内（35 只）prem_used = prem_raw 前移 1 个交易日")
    check(ok_qdii, "QDII（513xxx）prem_used = prem_raw 前移 2 个交易日")
    if sample_dom is not None:
        print("--- 国内样例 510300 ---"); print(sample_dom.to_string(index=False))
    if sample_qdii is not None:
        print("--- QDII 样例 513100 ---"); print(sample_qdii.to_string(index=False))

    # ---------- 4) 无前视扰动自证 ----------
    print("=== 4) 无前视扰动自证 ===")
    code = str(args.perturb_code).zfill(6)
    sub = feat[feat["code"] == code].sort_values("date").reset_index(drop=True)
    if args.perturb_date:
        pdate = args.perturb_date
    else:
        pdate = str(sub["date"].iloc[len(sub) // 2])
    panel = pd.read_csv(panel_path, dtype={"code": str}, low_memory=False)
    panel["code"] = panel["code"].astype(str).str.zfill(6)
    mask = (panel["code"] == code) & (panel["date"].astype(str) == pdate)
    print("扰动：%s @ %s（close ×1.10）" % (code, pdate))
    panel.loc[mask, "close"] = panel.loc[mask, "close"] * 1.10
    tmp_panel = Path(str(panel_path) + ".perturb")
    tmp_panel.parent.mkdir(parents=True, exist_ok=True)
    panel.to_csv(tmp_panel, index=False)
    try:
        feat2 = build_features(panel_path=tmp_panel)
    finally:
        if tmp_panel.exists():
            tmp_panel.unlink()
    base = feat[feat["code"] == code].sort_values("date").reset_index(drop=True)
    pert = feat2[feat2["code"] == code].sort_values("date").reset_index(drop=True)
    feat_cols = [c for c in C.ARM_FEATURE_SETS["arm1"] if c in base.columns]
    feat_cols += ["ma60", "turnover_crowding", "iopv_prem_5d"]
    before = base[base["date"] < pdate].reset_index(drop=True)
    before2 = pert[pert["date"] < pdate].reset_index(drop=True)
    same_before = True
    for col in feat_cols:
        a = before[col].fillna(-9e9).to_numpy(dtype=float)
        b = before2[col].fillna(-9e9).to_numpy(dtype=float)
        if not np.allclose(a, b, atol=1e-12, rtol=0.0):
            same_before = False
            print("  ⚠ %s 在 %s 之前发生变化" % (col, pdate))
    check(same_before, "扰动日**之前**的全部特征逐值不变（无前视）")
    after = base[base["date"] >= pdate].reset_index(drop=True)
    after2 = pert[pert["date"] >= pdate].reset_index(drop=True)
    changed = []
    for col in ("mom_20", "ma60", "rsv_60"):
        a = after[col].fillna(-9e9).to_numpy(dtype=float)
        b = after2[col].fillna(-9e9).to_numpy(dtype=float)
        if not np.allclose(a, b, atol=1e-12, rtol=0.0):
            changed.append(col)
    print("扰动日及之后发生变化的特征：%s" % changed)
    check(len(changed) >= 2, "扰动日及之后 mom_20/ma60/rsv_60 确实变化（证明扰动生效）")

    # ---------- 4b) 无前视扰动自证（**折溢价路径**：扰动 close_raw）----------
    # 🔴 P0 之后折溢价走 `close_raw` ⇒ 必须**单独**证明这条路径也是因果的
    #    （否则「prem_raw 无前视」只是靠 lag 断言，没被扰动法验证过）。
    print("=== 4b) 无前视扰动自证（close_raw 路径 ⇒ 折溢价）===")
    panel2 = pd.read_csv(panel_path, dtype={"code": str}, low_memory=False)
    panel2["code"] = panel2["code"].astype(str).str.zfill(6)
    mask2 = (panel2["code"] == code) & (panel2["date"].astype(str) == pdate)
    print("扰动：%s @ %s（close_raw ×1.10）" % (code, pdate))
    panel2.loc[mask2, "close_raw"] = panel2.loc[mask2, "close_raw"] * 1.10
    tmp_panel2 = Path(str(panel_path) + ".perturb_raw")
    tmp_panel2.parent.mkdir(parents=True, exist_ok=True)
    panel2.to_csv(tmp_panel2, index=False)
    try:
        feat3 = build_features(panel_path=tmp_panel2)
    finally:
        if tmp_panel2.exists():
            tmp_panel2.unlink()
    pert3 = feat3[feat3["code"] == code].sort_values("date").reset_index(drop=True)
    b3 = pert3[pert3["date"] < pdate].reset_index(drop=True)
    same_b3 = True
    for col in feat_cols:
        a = before[col].fillna(-9e9).to_numpy(dtype=float)
        b = b3[col].fillna(-9e9).to_numpy(dtype=float)
        if not np.allclose(a, b, atol=1e-12, rtol=0.0):
            same_b3 = False
            print("  ⚠ %s 在 %s 之前发生变化（close_raw 扰动 ⇒ 前视！）" % (col, pdate))
    check(same_b3, "close_raw 扰动日**之前**的全部特征逐值不变（折溢价路径无前视）")
    a3 = pert[pert["date"] >= pdate].reset_index(drop=True)["prem_raw"].fillna(-9e9).to_numpy(dtype=float)
    b4 = pert3[pert3["date"] >= pdate].reset_index(drop=True)["prem_raw"].fillna(-9e9).to_numpy(dtype=float)
    check(not np.allclose(a3, b4, atol=1e-12, rtol=0.0),
          "close_raw 扰动后 prem_raw 确实变化（证明扰动打到了折溢价路径）")

    # ---------- 5) cs_rank 中性填充 ----------
    print("=== 5) cs_rank：NaN → 0.5 ===")
    ranked = cs_rank(feat, ["share_chg_5d"])
    szr = ranked[ranked["is_sz"].astype(str).str.lower() == "true"]
    print("深市 share_chg_5d 的 rank 值：unique=%s" % sorted(szr["share_chg_5d"].unique())[:5])
    check(set(np.round(szr["share_chg_5d"].unique(), 6)) == {C.RANK_NEUTRAL_FILL},
          "深市 share_chg_5d 截面 rank 恒为 0.5")
    sub_rank = ranked[(ranked["date"] == ranked["date"].iloc[0])]["share_chg_5d"]
    check(bool(((sub_rank >= 0) & (sub_rank <= 1)).all()), "rank 值域 [0,1]")

    # ---------- 6) 相关性矩阵 ----------
    print("=== 6) 特征相关性（arm1 8 个 + 候选 4 个）===")
    cols = list(C.ARM_FEATURE_SETS["arm1"]) + list(C.CANDIDATE_ONLY_FEATURES)
    corr = feat[cols].corr(method="pearson").round(3)
    print(corr.to_string())
    out_dir = C.STAGE2_RESULTS_DIR / "feature_diag"
    out_dir.mkdir(parents=True, exist_ok=True)
    corr.to_csv(out_dir / "feature_corr.csv")
    print("相关矩阵落盘：%s" % (out_dir / "feature_corr.csv"))

    print("\n合计：%d 项检查失败" % len(FAILS))
    for f in FAILS:
        print("  FAIL: %s" % f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
