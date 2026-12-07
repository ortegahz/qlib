#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 1 数据完整度审计（规范 §3 阶段 1 交付物）。

逐只统计：上市日期 / 行情覆盖 / 份额字段缺失率 / IOPV(折溢价代理)缺失率 / 异常跳变（拆分等），
并给出「该只 ETF 能否支撑 V5 原生特征集」的判定。**审计只报事实，不补数、不造数。**

产物（落 <RESULTS_ROOT>/v5/stage1_audit/）：
  audit_report.md     —— 人读报告（表 + 缺口 + 风险 + 阶段 2 建议）
  per_etf_audit.csv   —— 机读逐只明细
  summary.json        —— 汇总指标
退出码：0 = 审计完成；1 = 致命错误（fail-closed）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402

NAV_SPLIT_MARK = "拆分"
PRICE_JUMP_THRESH = 0.20
SHARE_JUMP_THRESH = 0.50


def _norm_date(s) -> str:
    try:
        return str(s)[:10]
    except Exception:
        return ""


def audit_one(g: pd.DataFrame) -> dict:
    g = g.sort_values("date")
    n = len(g)
    nav = g["nav"] if "nav" in g.columns else pd.Series(dtype=float)
    nav_valid = int(nav.notna().sum()) if len(nav) else 0
    prem = g["premium_proxy"] if "premium_proxy" in g.columns else pd.Series(dtype=float)
    prem_valid = int(prem.notna().sum()) if len(prem) else 0
    sh = g["shares_sse"] if "shares_sse" in g.columns else pd.Series(dtype=float)
    sh_valid = int(sh.notna().sum()) if len(sh) else 0
    imp = g["shares_implied"] if "shares_implied" in g.columns else pd.Series(dtype=float)
    imp_valid = int(imp.notna().sum()) if len(imp) else 0
    listed = g["listed_date"].iloc[0] if "listed_date" in g.columns else ""
    first_date = str(g["date"].iloc[0]) if n else ""
    last_date = str(g["date"].iloc[-1]) if n else ""

    close = pd.to_numeric(g["close"], errors="coerce")
    ret = close.pct_change().abs()
    price_jumps = int((ret > PRICE_JUMP_THRESH).sum())
    share_jumps = 0
    max_share_jump = 0.0
    if sh_valid > 25:
        s = pd.to_numeric(sh, errors="coerce")
        chg = (s / s.shift(20) - 1.0).abs()
        share_jumps = int((chg > SHARE_JUMP_THRESH).sum())
        max_share_jump = float(chg.max()) if chg.notna().any() else 0.0
    nav_splits = 0
    if "nav_note" in g.columns and len(g):
        nav_splits = int(g["nav_note"].astype(str).str.contains(NAV_SPLIT_MARK).sum())

    pit = g["pit_eligible"] if "pit_eligible" in g.columns else pd.Series(dtype=bool)
    pit_n = int(pit.fillna(False).sum()) if len(pit) else 0
    pit_first = ""
    if pit_n:
        sub = g[pit.fillna(False)]
        pit_first = str(sub["date"].iloc[0]) if len(sub) else ""

    verdict, reason = "OK", ""
    if n == 0:
        verdict, reason = "BLOCK", "宽表内无任何行情行"
    elif nav_valid / max(n, 1) < 0.5:
        verdict, reason = "BLOCK", "净值(NAV)覆盖率 < 50% ⇒ 折溢价特征不可用"
    elif sh_valid / max(n, 1) < 0.5 and imp_valid / max(n, 1) < 0.5:
        verdict, reason = "WARN", "无日频份额（SSE 官方缺 + 隐含份额缺）⇒ share_chg_* 不可用"
    elif price_jumps > 3:
        verdict, reason = "WARN", "日收益跳变 > 20%% 共 %d 次（复权/拆分待查）" % price_jumps
    elif pit_n == 0:
        verdict, reason = "WARN", "PIT 掩码下无可用交易日（上市 < 120 日 或 20 日均额 < 5000 万）"

    return {
        "code": str(g["code"].iloc[0]),
        "name": str(g["name"].iloc[0]) if "name" in g.columns and pd.notna(g["name"].iloc[0]) else "",
        "bucket": str(g["bucket"].iloc[0]) if "bucket" in g.columns else "",
        "track": str(g["track"].iloc[0]) if "track" in g.columns else "",
        "listed_date": _norm_date(listed),
        "panel_first_date": first_date,
        "panel_last_date": last_date,
        "n_days": n,
        "nav_valid": nav_valid,
        "nav_missing_rate": round(1.0 - nav_valid / max(n, 1), 4),
        "premium_valid": prem_valid,
        "premium_missing_rate": round(1.0 - prem_valid / max(n, 1), 4),
        "shares_sse_valid": sh_valid,
        "shares_missing_rate": round(1.0 - sh_valid / max(n, 1), 4),
        "shares_implied_valid": imp_valid,
        "price_jumps_gt20pct": price_jumps,
        "share_jumps_20d_gt50pct": share_jumps,
        "max_share_jump_20d": round(max_share_jump, 4),
        "nav_split_events": nav_splits,
        "pit_eligible_days": pit_n,
        "pit_first_eligible_date": pit_first,
        "verdict": verdict,
        "reason": reason,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 阶段 1 数据完整度审计")
    ap.add_argument("--panel", default="")
    args = ap.parse_args(argv)

    C.ensure_dirs()
    panel_path = Path(args.panel) if args.panel else C.PANEL_CSV
    if not panel_path.is_file():
        raise SystemExit("🔴 宽表不存在：%s（先跑 build_native_etf_panel.py）" % panel_path)
    df = pd.read_csv(panel_path, dtype={"code": str})
    df["code"] = df["code"].str.zfill(6)
    if len(df) == 0:
        raise SystemExit("🔴 宽表为空")

    universe = C.load_universe()
    rows = [audit_one(g) for _, g in df.groupby("code", sort=True)]
    # 🔴 候选池里有、宽表里没有的代码 ⇒ 如实登记为 BLOCK（不许静默消失）
    in_panel = {r["code"] for r in rows}
    for u in universe:
        if u["code"] not in in_panel:
            rows.append({
                "code": u["code"], "name": u["name"], "bucket": u["bucket"], "track": u["track"],
                "listed_date": "", "panel_first_date": "", "panel_last_date": "", "n_days": 0,
                "nav_valid": 0, "nav_missing_rate": 1.0, "premium_valid": 0,
                "premium_missing_rate": 1.0, "shares_sse_valid": 0, "shares_missing_rate": 1.0,
                "shares_implied_valid": 0, "price_jumps_gt20pct": 0, "share_jumps_20d_gt50pct": 0,
                "max_share_jump_20d": 0.0, "nav_split_events": 0, "pit_eligible_days": 0,
                "pit_first_eligible_date": "",
                "verdict": "BLOCK", "reason": "宽表内无该代码行情行（需东财回溯补数）",
            })
    per = pd.DataFrame(rows).sort_values(["bucket", "code"]).reset_index(drop=True)
    per_csv = C.AUDIT_DIR / "per_etf_audit.csv"
    per.to_csv(per_csv, index=False)

    by_bucket = per.groupby("bucket").agg(
        n=("code", "size"),
        nav_missing_med=("nav_missing_rate", "median"),
        shares_missing_med=("shares_missing_rate", "median"),
        pit_days_med=("pit_eligible_days", "median"),
        n_ok=("verdict", lambda s: int((s == "OK").sum())),
        n_warn=("verdict", lambda s: int((s == "WARN").sum())),
        n_block=("verdict", lambda s: int((s == "BLOCK").sum())),
    ).reset_index()

    fr = {
        "ohlcv_amount": "READY（本地事实源，2018-01-02 起）",
        "nav_premium_proxy": "READY（东财 pingzhongdata 日频净值；不是 IOPV，信号须滞后 1 日）",
        "shares_sse_daily": "READY（上交所官方日频；仅沪市代码）",
        "shares_szse_daily": "MISSING（深交所只给当日快照 ⇒ 历史为空）",
        "shares_implied": "CONDITIONAL（成交量/换手率 ⇒ 只可做比值变化，水平不可信）",
        "turnover_rate": "PARTIAL（沪市代码可用代理 turnover_rate_calc＝100×k×volume/shares，k=0.0102，误差约 ±10%；深市缺）",
        "iopv_history": "MISSING（交易所历史 IOPV 无公开源 ⇒ 用 close/nav-1 代理并披露）",
    }
    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "panel_csv": str(panel_path),
        "panel_rows": int(len(df)),
        "panel_codes": int(df["code"].nunique()),
        "panel_date_min": str(df["date"].min()),
        "panel_date_max": str(df["date"].max()),
        "universe_size": len(universe),
        "verdict_counts": {k: int(v) for k, v in per["verdict"].value_counts().items()},
        "by_bucket": by_bucket.to_dict(orient="records"),
        "feature_readiness": fr,
        "disclosure": {
            "premium_proxy": C.IOPV_PROXY_NOTE,
            "no_2024_plus": "评价窗只用 2019-01-01~2023-12-31；2024+ 单盲段未触碰",
        },
    }
    (C.AUDIT_DIR / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str))

    L = []
    L.append("# V5 阶段 1 · 候选池与原生数据完整度审计")
    L.append("")
    L.append("> 生成时间：%s｜宽表：%s（%d 行 / %d 只 / %s→%s）"
             % (summary["generated_at"], panel_path, len(df), df["code"].nunique(),
                df["date"].min(), df["date"].max()))
    L.append("> 候选池：%d 只｜审计对象：**逐只**上市日期、份额缺失率、IOPV(折溢价代理)缺失率、异常跳变"
             % len(universe))
    L.append("> 🔴 本报告只报事实；**缺失即缺失**，不用别的字段顶替。")
    L.append("")
    L.append("## 1. 总体判定")
    L.append("")
    L.append("| 判定 | 只数 |")
    L.append("|---|---|")
    for k, v in sorted(summary["verdict_counts"].items()):
        L.append("| %s | %d |" % (k, v))
    L.append("")
    L.append("## 2. 分桶覆盖")
    L.append("")
    L.append("| 桶 | 只数 | NAV 缺失率(中位) | 份额缺失率(中位) | PIT 可用日(中位) | OK | WARN | BLOCK |")
    L.append("|---|---|---|---|---|---|---|---|")
    for _, r in by_bucket.iterrows():
        L.append("| %s | %d | %.3f | %.3f | %d | %d | %d | %d |"
                 % (r["bucket"], r["n"], r["nav_missing_med"], r["shares_missing_med"],
                    r["pit_days_med"], r["n_ok"], r["n_warn"], r["n_block"]))
    L.append("")
    L.append("## 3. 逐只明细")
    L.append("")
    L.append("| 代码 | 名称 | 桶 | 赛道 | 上市日 | 面板区间 | 天数 | NAV缺失 | 折溢价缺失 | 份额缺失(SSE) | 拆分事件 | 20日份额跳变>50% | 价格跳变>20% | PIT可用日 | 判定 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for _, r in per.iterrows():
        L.append("| %s | %s | %s | %s | %s | %s~%s | %d | %.2f | %.2f | %.2f | %d | %d | %d | %d | %s |"
                 % (r["code"], r["name"], r["bucket"], r["track"], r["listed_date"],
                    r["panel_first_date"], r["panel_last_date"], r["n_days"],
                    r["nav_missing_rate"], r["premium_missing_rate"], r["shares_missing_rate"],
                    r["nav_split_events"], r["share_jumps_20d_gt50pct"], r["price_jumps_gt20pct"],
                    r["pit_eligible_days"], r["verdict"]))
    L.append("")
    L.append("## 4. 特征可得性矩阵（阶段 2 的事实依据）")
    L.append("")
    L.append("| 特征依赖 | 状态 | 说明 |")
    L.append("|---|---|---|")
    for k, v in fr.items():
        head = v.split("（")[0].split("，")[0]
        L.append("| %s | %s | %s |" % (k, head, v))
    L.append("")
    L.append("## 4b. 换手率代理标定（派生口径，🔴 非官方）")
    L.append("")
    L.append("| 代码 | 标定 k |")
    L.append("|---|---|")
    for code, k in C.VOL_TURNOVER_CALIB_SAMPLES:
        L.append("| %s | %.4f |" % (code, k))
    L.append("")
    L.append("- 公式：turnover%% = 100 × k × (volume_手 / shares_万份)，取 k = %.4f" % C.VOL_TURNOVER_CALIB)
    L.append("- 样本：2026-11-04 快照换手率 × 同日上交所官方份额 × 本地面板成交量（4 只沪市 ETF）")
    L.append("- 🔴 **误差约 ±10%**（k 的样本散布 0.0097~0.0112）⇒ 只可用于**相对排序/比值**特征，"
             "不可当绝对换手率；深市代码无官方份额 ⇒ 仍缺")
    L.append("")
    L.append("## 5. 缺口与风险（必须在阶段 2 前拍板）")
    L.append("")
    L.append("1. **历史 IOPV 无官方源** ⇒ 折溢价一律用 close/NAV-1 代理；NAV 当日盘后公布 ⇒ 作信号输入须滞后 1 个交易日。")
    L.append("2. **深市 ETF 无日频份额**（深交所只给当日快照）⇒ 深市代码的 share_chg_* 目前**不可用**；"
             "候选方案：① 用「成交量/换手率」的**隐含份额**做**比值**变化（水平不可信，需先验证比例稳定性）；"
             "② 放弃深市代码的份额特征；③ 改用申赎/资金流替代源。")
    L.append("3. **东财 push2 有 IP 限流** ⇒ 换手率等需节流 + 缓存 + 退避回溯（本次已实现），大范围回溯存在时间成本。")
    L.append("4. **V2 零污染**：本阶段未触碰 v2/**、未触碰 2024+ 单盲段；产物只落 <DATASET_ROOT>/v5/ 与 <RESULTS_ROOT>/v5/。")
    L.append("")
    L.append("## 6. 产物")
    L.append("")
    L.append("- 宽表：%s" % panel_path)
    L.append("- 宽表 manifest：%s" % C.PANEL_MANIFEST)
    L.append("- 逐只明细：%s" % per_csv)
    L.append("- 汇总：%s" % (C.AUDIT_DIR / "summary.json"))
    L.append("")
    report = C.AUDIT_DIR / "audit_report.md"
    report.write_text(chr(10).join(L), encoding="utf-8")
    print("审计完成：%s（%d 行）" % (report, len(L)))
    print("判定分布：%s" % summary["verdict_counts"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
