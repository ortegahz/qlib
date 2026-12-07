#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 5 · **V2 冻结基线盲窗对照**桥接器（2024-01-01 ~ 2026-11-03）。

🔴 **为什么需要它**
   V2 的权威冻结件 `frozen_params_wf.json`（cadence=20 / top_k=5 / hold_buffer=2）
   **只覆盖 2019–2023**；它在 2024–2026 单盲段**没有任何业绩**。
   现存的 `v2/single_blind_test_2024_2026.json` 是 **cadence=90 的「2026-11-17 事故」配置**
   （夏普 −0.2677 / MDD −54.93% / 年化 −12.93%）⇒ **不能**当作冻结基线的盲窗成绩。
   ⇒ 本脚本用**冻结参数**在盲窗重跑一次 V2，产出可对标的成绩单。

🔴 **隔离铁律（全部靠「运行时 monkeypatch」实现，v2 源码一个字都不改）**
   1. `config_v2.DEFAULT_V2_RUN_ROOT` 指向 V5 树 ⇒ **单盲登记文件也重定向进 V5 树**
      ⇒ v2 现存的单盲登记记录**零触碰**。
   2. 输入件（`frozen_params.json` / `stock_scores_v2_*.csv`）**复制**进 V5 树。
   3. `run_v2._backtest` 被 monkeypatch ⇒ 顺手把 **nav 曲线**存进 V5 树
      （`stage_blind` 本身不落 nav）。
   4. 产物只落 `<RESULTS_ROOT>/v5/stage5/v2_baseline/`。

用法（服务器，ql env）：
    python manu/etf_rotation/v5_v2bridge/run_v2_blind_baseline.py \
        --reason "V5 阶段5 开盲对照（用户 2026-12-04 显式授权）"
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

import numpy as np
import pandas as pd

#: -------------------------------------------------------------------------
#: 路径（env 可覆盖；默认＝服务器标准落点）
#: -------------------------------------------------------------------------
RESULTS_ROOT = Path(os.environ.get(
    "ETF_ROTATION_RESULTS_ROOT", "/mnt/data/siping/runs/etf_rotation_results"))
V2_RESULTS_ROOT = RESULTS_ROOT / "v2"
OUT_DIR = RESULTS_ROOT / "v5" / "stage5" / "v2_baseline"

#: 盲窗（与 config_v2.TEST 逐字一致）
BLIND_WINDOW = ("2024-01-01", "2026-11-03")
TRADING_DAYS_PER_YEAR = 252


def project_root() -> Path:
    """向上找工程根（含 manu/etf_rotation/v2/config_v2.py）。"""
    here = Path(__file__).resolve()
    for cand in [here.parent, *here.parents]:
        if (cand / "manu" / "etf_rotation" / "v2" / "config_v2.py").is_file():
            return cand
    raise FileNotFoundError("🔴 找不到工程根（应含 manu/etf_rotation/v2/config_v2.py）")


def _write_json(path: Path, payload) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8")
    return path


def compute_metrics(nav: pd.Series, turnover_by_date, window) -> dict:
    """盲窗指标（口径与任务书一致）：
    夏普 = 日收益 mean/std(ddof=1)×sqrt(252)；CAGR = (末/首)^(252/n_days)−1；
    MDD = (nav/cummax−1).min()；双边换手 = Σ|Δw| / 年数（V2 的 turnover_by_date 已是双边）。
    """
    s = nav.copy()
    s.index = pd.to_datetime(s.index)
    s = s[(s.index >= pd.Timestamp(window[0])) & (s.index <= pd.Timestamp(window[1]))]
    s = s.sort_index()
    out = {
        "window": [window[0], window[1]], "n_days": int(len(s)),
        "cagr": None, "sharpe": None, "mdd": None, "ann_vol": None,
        "total_return": None, "turnover_two_side_annual": None,
        "total_commission": None, "n_trades": None, "final_nav": None,
        "yearly": {},
    }
    if len(s) < 2:
        return out
    v = pd.to_numeric(s, errors="coerce").dropna()
    n = len(v)
    out["final_nav"] = float(v.iloc[-1])
    out["total_return"] = float(v.iloc[-1] / v.iloc[0] - 1.0)
    out["cagr"] = float((v.iloc[-1] / v.iloc[0]) ** (TRADING_DAYS_PER_YEAR / n) - 1.0)
    r = v.pct_change().dropna()
    sd = float(r.std(ddof=1))
    if len(r) > 1 and sd > 0:
        out["sharpe"] = float(r.mean() / sd * np.sqrt(TRADING_DAYS_PER_YEAR))
        out["ann_vol"] = float(sd * np.sqrt(TRADING_DAYS_PER_YEAR))
    out["mdd"] = float((v / v.cummax() - 1.0).min())
    idx = v.index
    for y in sorted({d.strftime("%Y") for d in idx}):
        pos = [i for i, d in enumerate(idx) if d.strftime("%Y") == y]
        base = pos[0] - 1 if pos[0] > 0 else pos[0]
        out["yearly"][y] = float(v.iloc[pos[-1]] / v.iloc[base] - 1.0)
    if turnover_by_date:
        t = pd.Series({pd.Timestamp(k): float(val) for k, val in turnover_by_date.items()})
        t = t.sort_index()
        t = t[(t.index >= pd.Timestamp(window[0])) & (t.index <= pd.Timestamp(window[1]))]
        if len(t):
            years = max((idx[-1] - idx[0]).days / 365.25, 1e-9)
            out["turnover_two_side_annual"] = float(t.sum() / years)
            t.rename("turnover_two_side").to_csv(OUT_DIR / "turnover_blind.csv",
                                                 header=True, index_label="date")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="V2 冻结基线盲窗对照（桥接器）")
    ap.add_argument("--reason", default="", help="重跑理由（写进单盲 token，可审计）")
    ap.add_argument("--out-dir", default=str(OUT_DIR))
    ap.add_argument("--summarize-only", action="store_true",
                    help="只重算 v2_blind_metrics.json（读已有 nav/token，不重跑回测）")
    args = ap.parse_args()
    reason = args.reason.strip() or "V5 阶段5 开盲对照（用户 2026-12-04 显式授权）"
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    root = project_root()
    v2_dir = root / "manu" / "etf_rotation" / "v2"
    if str(v2_dir) not in sys.path:
        sys.path.insert(0, str(v2_dir))

    import config_v2 as C          # noqa: E402
    import run_v2 as RV            # noqa: E402

    if args.summarize_only:
        return _summarize_only(out_dir, reason)
    # ---- 1. 复制输入件进 V5 树 ----
    src_frozen = V2_RESULTS_ROOT / "frozen_params_wf.json"
    dst_frozen = out_dir / "frozen_params.json"
    if not src_frozen.is_file():
        raise FileNotFoundError("🔴 找不到 V2 权威冻结件：%s" % src_frozen)
    shutil.copy2(src_frozen, dst_frozen)
    dst_frozen.chmod(0o644)
    model_name = json.loads(dst_frozen.read_text(encoding="utf-8")).get("model_name")
    src_scores = V2_RESULTS_ROOT / ("stock_scores_v2_%s.csv" % model_name)
    dst_scores = out_dir / ("stock_scores_v2_%s.csv" % model_name)
    if not src_scores.is_file():
        raise FileNotFoundError("🔴 找不到 V2 打分件：%s" % src_scores)
    shutil.copy2(src_scores, dst_scores)
    dst_scores.chmod(0o644)
    print("[bridge] 输入件已复制进 V5 树：%s / %s" % (dst_frozen.name, dst_scores.name), flush=True)

    # ---- 2. 🔴 重定向单盲登记处（v2 现存登记零触碰）----
    C.DEFAULT_V2_RUN_ROOT = str(out_dir)
    RV.C.DEFAULT_V2_RUN_ROOT = str(out_dir)
    print("[bridge] DEFAULT_V2_RUN_ROOT → %s（登记文件也落 V5 树）" % out_dir, flush=True)

    # ---- 3. 🔴 抓 nav 曲线（stage_blind 本身不落 nav）----
    captured = {}
    _orig_backtest = RV._backtest

    def _patched_backtest(close, targets, params):
        res = _orig_backtest(close, targets, params)
        nav = res.get("nav")
        if isinstance(nav, pd.Series) and len(nav):
            s = nav.copy()
            s.index = pd.to_datetime(s.index)
            s = s.sort_index()
            s.rename("nav").to_csv(out_dir / "nav_blind.csv", index_label="date")
            captured["nav"] = s
        to = res.get("turnover_by_date")
        if isinstance(to, dict):
            captured["turnover_by_date"] = to
        captured["audit"] = {k: res.get(k) for k in
                              ("commission", "slippage", "cost_rate_total", "n_rebalances",
                               "n_blocked", "start", "end", "n_days", "skipped_target_dates")}
        return res

    RV._backtest = _patched_backtest

    # ---- 4. 跑 V2 的 blind stage（用冻结参数 + 盲窗）----
    sys.argv = [
        "run_v2_blind_baseline.py", "--stage", "blind", "--out-dir", str(out_dir),
        "--allow-rerun-blind", "--blind-rerun-reason", reason,
    ]
    fdoc = json.loads(dst_frozen.read_text(encoding="utf-8"))
    print("[bridge] 开始跑 V2 blind stage（冻结参数 cadence=%s）…"
          % fdoc["params"]["rebalance_every_n_days"], flush=True)
    RV.run_pipeline(RV.parse_args())

    # ---- 5. 汇总 ----
    return _summarize_only(out_dir, reason, captured=captured)


def _summarize_only(out_dir: Path, reason: str, captured=None) -> int:
    """（重）生成 v2_blind_metrics.json；captured 为空时从落盘的 nav/token 复原。"""
    captured = captured or {}
    token = out_dir / "single_blind_test_2024_2026.json"
    v2_native = {}
    if token.is_file():
        doc = json.loads(token.read_text(encoding="utf-8"))
        v2_native = doc.get("result_json") or {}
        if not isinstance(v2_native, dict):
            v2_native = {}
    if captured.get("nav") is None and (out_dir / "nav_blind.csv").is_file():
        _s = pd.read_csv(out_dir / "nav_blind.csv", index_col="date", parse_dates=True)["nav"]
        captured["nav"] = _s
        _t = out_dir / "turnover_blind.csv"
        if _t.is_file():
            captured["turnover_by_date"] = {
                str(k.date()): float(v) for k, v in
                pd.read_csv(_t, index_col="date", parse_dates=True)["turnover_two_side"].items()}
    metrics = None
    if captured.get("nav") is not None:
        metrics = compute_metrics(captured["nav"], captured.get("turnover_by_date"),
                                  BLIND_WINDOW)
    if metrics is None:
        tm = (v2_native.get("test_metrics") or {})
        metrics = {
            "window": list(BLIND_WINDOW),
            "n_days": tm.get("n_days"),
            "cagr": tm.get("annualized_return"),
            "sharpe": tm.get("sharpe"),
            "mdd": tm.get("max_drawdown"),
            "ann_vol": None,
            "total_return": None,
            "turnover_two_side_annual": tm.get("annualized_turnover"),
            "total_commission": None,
            "n_trades": None,
            "final_nav": None,
            "yearly": {},
        }
    audit = captured.get("audit") or {}
    metrics["n_rebalances"] = audit.get("n_rebalances") or v2_native.get("n_rebalances_test")
    metrics["n_rebalances_total"] = v2_native.get("n_rebalances_total")
    metrics["n_blocked"] = audit.get("n_blocked")

    note = (
        "V2 **权威冻结配置**（frozen_params_wf.json：cadence=20 / top_k=5 / hold_buffer=2 / "
        "smoothing=B_native_slow / entry_ma_window=0 / exit_ma_window=0 / allow_theme_cap=false / "
        "alpha_weight=1.0）在 %s ~ %s 盲窗上的一次性重跑；v2 源码零改动、产物全落 V5 树。\n"
        "🔴 **口径披露**：(1) 本成绩单**不是** v2 现存 single_blind_test_2024_2026.json —— "
        "那份是 cadence=90 的「2026-11-17 事故」配置；(2) V2 的 ETF 层用的是**成分股权重快照**"
        "（2026-11-04 单一快照，覆盖全窗）⇒ 存在**权重快照滞后**（这正是 V5 架构要根治的病根）；"
        "(3) V2 是**连续权重、费率佣金**（无「未免五 5 元」与「100 股整手」约束）⇒ 与 V5 的"
        "实盘口径**不可直接比大小**，只能比方向；(4) V2 无成交明细 ⇒ total_commission 记 null，"
        "成本以费率口径的 cost_rate_total / total_cost_drag 披露；n_trades 记 null，用 n_rebalances 代替；"
        "(5) 夏普/波动/年化按 sqrt(252) 重算（V2 原生 summarize 用 periods_per_year=250，"
        "原生值同时列在 v2_native_metrics 里）；"
        "(6) **续跑口径**：V2 的净值链从 2020-01-02 起连续运行 ⇒ 盲窗起点 2024-01-02 时账户**已有持仓**"
        "（不是 3 万现金冷启动）⇒ 盲窗收益是「持续运行」的切片，与 V5「盲窗冷启动」口径**不完全同源**；"
        "盲窗内共 35 次调仓（cadence=20 与 685 交易日一致）。"
        % (BLIND_WINDOW[0], BLIND_WINDOW[1])
    )
    payload = {
        "source": str(token) if token.is_file() else str(out_dir),
        "caliber": "v2_frozen_cadence20 (V2 权威冻结参数 / 连续权重 / 费率佣金 / 2026-11-04 权重快照)",
        "note": note,
        "metrics": metrics,
        "v2_native_metrics": (v2_native.get("test_metrics") or {}),
        "v2_native_params": (v2_native.get("params") or {}),
        "v2_native_rank_ic_test": (v2_native.get("rank_ic_test") or {}),
        "v2_n_rebalances_test": v2_native.get("n_rebalances_test"),
        "v2_n_rebalances_total": v2_native.get("n_rebalances_total"),
        "cost_audit": audit,
        "rerun_reason": reason,
        "generated_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
    }
    _write_json(out_dir / "v2_blind_metrics.json", payload)
    print("[bridge] 完成 ⇒ %s" % (out_dir / "v2_blind_metrics.json"), flush=True)
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
