#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 4 · P0：折溢价**数据质量体检**（修复前 vs 修复后）。

🔴 **背景**
    面板 `close` 是**前复权(qfq)**，`nav` 是**单位净值** ⇒ 两者不同口径 ⇒
    `close/nav-1` 在分红/拆分过的品种上系统性失真（实测 22/43 只 median(close/nav) ≈ 0.50）。
    修复：折溢价改用**同日「不复权收盘价 close_raw / 单位净值 nav」**。

**四张表**（用户 2026-12-04 要求）：
  ① 逐代码 premium 分布（修复后 vs 修复前）＋ 失真判定（|median| > 2%）
  ② 失真只数：修复前 vs 修复后
  ③ **分红/拆分事件日连续性**（事件日不应出现人造跳变）
  ④ `prem_used > 0.8%` 的行数（修复前 vs 修复后）⇒ **QDII 0.8% 熔断会不会从「几乎不触发」变成「大量触发」**

落点：`<RESULTS_ROOT>/v5/probes/premium_quality_after_fix/`（🔴 禁落 /tmp）。
退出码：0 = 体检完成；1 = **修复后仍有失真标的**（fail-closed）。
"""
from __future__ import annotations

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

OUT_DIR = C.V5_RESULTS_ROOT / "probes" / "premium_quality_after_fix"
#: 失真判定阈值：|median(premium)| > 2% ⇒ 该标的的「折溢价」不是溢价（口径错配）
DISTORTION_TOL = 0.02
#: QDII 溢价熔断阈值（现行）
HALT = C.QDII_PREMIUM_HALT
HALT_V1 = C.QDII_PREMIUM_HALT_V1


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    panel = pd.read_csv(C.PANEL_CSV, dtype={"code": str}, low_memory=False)
    panel["code"] = panel["code"].astype(str).str.zfill(6)
    panel["date"] = panel["date"].astype(str).str.slice(0, 10)
    for c in ("close", "close_raw", "nav"):
        panel[c] = pd.to_numeric(panel[c], errors="coerce")
    panel = panel[panel["nav"] > 0].copy()

    # 修复前（qfq close）与修复后（不复权 close_raw）
    panel["prem_qfq"] = panel["close"] / panel["nav"] - 1.0
    panel["prem_rawfix"] = panel["close_raw"] / panel["nav"] - 1.0

    rows = []
    for code, g in panel.groupby("code", sort=True):
        g = g.sort_values("date")
        r = {"code": code,
             "name": str(g["name"].iloc[0]) if "name" in g.columns else "",
             "is_qdii": bool(C.is_qdii(code)),
             "n": int(len(g)),
             "date_min": str(g["date"].iloc[0]), "date_max": str(g["date"].iloc[-1])}
        for tag, col in (("fix", "prem_rawfix"), ("qfq", "prem_qfq")):
            v = g[col].dropna()
            r["median_%s" % tag] = float(v.median()) if len(v) else float("nan")
            r["mean_%s" % tag] = float(v.mean()) if len(v) else float("nan")
            r["std_%s" % tag] = float(v.std(ddof=1)) if len(v) > 1 else float("nan")
            r["p5_%s" % tag] = float(v.quantile(0.05)) if len(v) else float("nan")
            r["p95_%s" % tag] = float(v.quantile(0.95)) if len(v) else float("nan")
            r["distorted_%s" % tag] = bool(len(v) and abs(float(v.median())) > DISTORTION_TOL)
        rows.append(r)
    by_code = pd.DataFrame(rows)
    by_code.to_csv(OUT_DIR / "premium_quality_by_code.csv", index=False)

    n_dist_fix = int(by_code["distorted_fix"].sum())
    n_dist_qfq = int(by_code["distorted_qfq"].sum())

    # ---- 表 ③：分红/拆分事件日连续性 ----
    ev = []
    for code, g in panel.groupby("code", sort=True):
        g = g.sort_values("date").reset_index(drop=True)
        note = g["nav_note"].fillna("").astype(str) if "nav_note" in g.columns else pd.Series([""] * len(g))
        for i in np.where(note.str.strip() != "")[0]:
            if i == 0:
                continue
            ev.append({"code": code, "date": str(g["date"].iloc[i]), "nav_note": note.iloc[i],
                       "prem_fix": float(g["prem_rawfix"].iloc[i]),
                       "prem_qfq": float(g["prem_qfq"].iloc[i]),
                       "d_fix": float(g["prem_rawfix"].iloc[i] - g["prem_rawfix"].iloc[i - 1]),
                       "d_qfq": float(g["prem_qfq"].iloc[i] - g["prem_qfq"].iloc[i - 1])})
    evdf = pd.DataFrame(ev)
    # 全体日间变动分布（作参照系）
    panel = panel.sort_values(["code", "date"])
    panel["d_fix"] = panel.groupby("code")["prem_rawfix"].diff()
    panel["d_qfq"] = panel.groupby("code")["prem_qfq"].diff()
    ref = {"fix_p999": float(panel["d_fix"].abs().quantile(0.999)),
           "qfq_p999": float(panel["d_qfq"].abs().quantile(0.999)),
           "fix_p9999": float(panel["d_fix"].abs().quantile(0.9999)),
           "qfq_p9999": float(panel["d_qfq"].abs().quantile(0.9999))}
    if len(evdf):
        evdf["outlier_fix"] = evdf["d_fix"].abs() > ref["fix_p9999"]
        evdf["outlier_qfq"] = evdf["d_qfq"].abs() > ref["qfq_p9999"]
        evdf.to_csv(OUT_DIR / "premium_event_days.csv", index=False)

    # ---- 表 ④：熔断触发行数（修复前 vs 修复后）----
    feat = pd.read_csv(C.FEATURES_CSV, dtype={"code": str}, low_memory=False)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    feat["date"] = feat["date"].astype(str).str.slice(0, 10)
    feat = feat.merge(panel[["date", "code", "prem_qfq"]], on=["date", "code"], how="left")
    feat["prem_used_qfq"] = feat.groupby("code")["prem_qfq"].shift(
        C.PREMIUM_LAG_QDII).where(feat["is_qdii"].astype(str).str.lower() == "true",
                                 feat.groupby("code")["prem_qfq"].shift(C.PREMIUM_LAG_DOMESTIC))
    oos = feat[(feat["date"] >= C.EVAL_START) & (feat["date"] <= C.EVAL_END)]
    qdii_oos = oos[oos["is_qdii"].astype(str).str.lower() == "true"]
    halt_tbl = {
        "oos_window": [C.EVAL_START, C.EVAL_END],
        "n_rows_oos": int(len(oos)),
        "n_rows_oos_qdii": int(len(qdii_oos)),
        "rows_prem_used_gt_0p8_fix": int((oos["prem_used"] > HALT).sum()),
        "rows_prem_used_gt_0p8_qfq": int((oos["prem_used_qfq"] > HALT).sum()),
        "rows_prem_used_gt_1p5_fix": int((oos["prem_used"] > HALT_V1).sum()),
        "rows_prem_used_gt_1p5_qfq": int((oos["prem_used_qfq"] > HALT_V1).sum()),
        "qdii_rows_prem_used_gt_0p8_fix": int((qdii_oos["prem_used"] > HALT).sum()),
        "qdii_rows_prem_used_gt_0p8_qfq": int((qdii_oos["prem_used_qfq"] > HALT).sum()),
        "median_prem_used_fix": float(oos["prem_used"].median()),
        "median_prem_used_qfq": float(oos["prem_used_qfq"].median()),
    }

    rep = {
        "distortion_tol": DISTORTION_TOL,
        "n_codes": int(len(by_code)),
        "n_distorted_before_qfq": n_dist_qfq,
        "n_distorted_after_fix": n_dist_fix,
        "codes_distorted_before": by_code.loc[by_code["distorted_qfq"], "code"].tolist(),
        "codes_distorted_after": by_code.loc[by_code["distorted_fix"], "code"].tolist(),
        "median_premium_after_all_codes": float(by_code["median_fix"].median()),
        "median_premium_before_all_codes": float(by_code["median_qfq"].median()),
        "event_days": {"n": int(len(evdf)),
                       "n_outlier_after_fix": int(evdf["outlier_fix"].sum()) if len(evdf) else 0,
                       "n_outlier_before_qfq": int(evdf["outlier_qfq"].sum()) if len(evdf) else 0,
                       "ref_abs_diff_quantiles": ref},
        "qdii_halt_impact": halt_tbl,
    }
    (OUT_DIR / "premium_quality_report.json").write_text(
        json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")

    md = []
    A = md.append
    A("# V5 阶段 4 · P0：折溢价数据质量体检（修复前 vs 修复后）\n")
    A("## 1. 失真只数（|median(premium)| > %.0f%% ⇒ 口径错配）\n" % (DISTORTION_TOL * 100))
    A("| 口径 | 失真只数 | 全池 median(premium) 中位数 |")
    A("|:--|--:|--:|")
    A("| 修复前（qfq close / 单位净值） | **%d / %d** | %.4f |"
      % (n_dist_qfq, len(by_code), rep["median_premium_before_all_codes"]))
    A("| **修复后（不复权 close_raw / 单位净值）** | **%d / %d** | %.6f |"
      % (n_dist_fix, len(by_code), rep["median_premium_after_all_codes"]))
    A("")
    A("## 2. QDII 0.8%% 熔断的触发行数（OOS 2019-01-01~2023-12-31）\n")
    A("| 口径 | prem_used > 0.8%% | prem_used > 1.5%% | median(prem_used) |")
    A("|:--|--:|--:|--:|")
    A("| 修复前 | %d | %d | %.4f |"
      % (halt_tbl["rows_prem_used_gt_0p8_qfq"], halt_tbl["rows_prem_used_gt_1p5_qfq"],
         halt_tbl["median_prem_used_qfq"]))
    A("| **修复后** | **%d** | **%d** | **%.6f** |"
      % (halt_tbl["rows_prem_used_gt_0p8_fix"], halt_tbl["rows_prem_used_gt_1p5_fix"],
         halt_tbl["median_prem_used_fix"]))
    A("")
    A("> QDII 子集（%d 行）里 prem_used > 0.8%%：修复前 %d 行 / 修复后 %d 行。\n"
      % (halt_tbl["n_rows_oos_qdii"], halt_tbl["qdii_rows_prem_used_gt_0p8_qfq"],
         halt_tbl["qdii_rows_prem_used_gt_0p8_fix"]))
    A("## 3. 分红/拆分事件日连续性\n")
    A("| 口径 | 事件日数 | 相对全样本日间变动 p99.99%% 仍是离群 | ")
    A("|:--|--:|--:|")
    A("| 修复前 | %d | %d |" % (rep["event_days"]["n"], rep["event_days"]["n_outlier_before_qfq"]))
    A("| **修复后** | %d | **%d** |" % (rep["event_days"]["n"], rep["event_days"]["n_outlier_after_fix"]))
    A("")
    A("## 4. 逐代码明细\n")
    A("| 代码 | 名称 | QDII | 样本 | median(修复前) | median(修复后) | 失真(前) | 失真(后) |")
    A("|:--|:--|:--|--:|--:|--:|:--:|:--:|")
    for _, r in by_code.iterrows():
        A("| %s | %s | %s | %d | %.4f | %.6f | %s | %s |"
          % (r["code"], r["name"], "是" if r["is_qdii"] else "", int(r["n"]),
             r["median_qfq"], r["median_fix"],
             "❌" if r["distorted_qfq"] else "✅", "❌" if r["distorted_fix"] else "✅"))
    (OUT_DIR / "premium_quality_report.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print("失真只数：修复前 %d/%d → 修复后 %d/%d"
          % (n_dist_qfq, len(by_code), n_dist_fix, len(by_code)))
    print("QDII 0.8%% 触发行数（OOS）：修复前 %d → 修复后 %d"
          % (halt_tbl["rows_prem_used_gt_0p8_qfq"], halt_tbl["rows_prem_used_gt_0p8_fix"]))
    print("事件日离群：修复前 %d → 修复后 %d（事件日共 %d）"
          % (rep["event_days"]["n_outlier_before_qfq"], rep["event_days"]["n_outlier_after_fix"],
             rep["event_days"]["n"]))
    print("[probe] 报告落盘：%s" % OUT_DIR)
    if n_dist_fix > 0:
        print("🔴 修复后仍有 %d 只失真 ⇒ fail-closed（rc=1）：%s"
              % (n_dist_fix, ",".join(rep["codes_distorted_after"])))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
