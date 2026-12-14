"""v8 绩效**独立重算**校验器：从落盘的 NAV / NAV_费前 / 逐笔成交 CSV 重新算一遍指标，
与产物 JSON 里的 `performance` 逐项比对（2026-12-14；对应 `rules.md §十四.199` 第 1 条 ⑥「独立重算」）。

🔴 为什么需要：12-11 全量跑批只落汇总指标，**没有 NAV 序列**，夏普 / MDD / 换手无法独立复核。
现在跑批加 `--dump-series` 落序列，本脚本用**独立实现**（不 import `v8.backtest.metrics`）重算：
  * 费后 / 费前两套：total_return / annual_return / volatility / sharpe / max_drawdown / calmar / final_nav；
  * 换手：buy_amount / sell_amount / two_sided_amount / avg_nav / annualized_two_sided_avg_nav / n_trades；
  * 恒等式：`NAV_费前 − NAV_费后` 逐日单调不减，且末日差 ＝ `fees.total`。

用法（服务器 `ql` env）：
    python manu/etf_rotation/v8/probes/verify_metrics.py \
        --product /mnt/data/siping/runs/etf_rotation_results/v8/phase3_strict_full_2012.json
退出码 0 ＝ 全部一致；1 ＝ 有不一致（逐项打印）。
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

TOL = 1e-9  # 相对容差


def _close(a, b, tol: float = TOL) -> bool:
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return False
    if math.isnan(a) and math.isnan(b):
        return True
    if math.isnan(a) or math.isnan(b):
        return False
    return abs(a - b) <= tol * max(1.0, abs(a), abs(b))


def nav_metrics(nav: pd.Series) -> dict:
    """独立实现（**不 import** `v8.backtest.metrics`）：与 `performance_report` 同口径。"""
    s = nav.astype(float).dropna().sort_index()
    n = len(s)
    out = {k: float("nan") for k in ("total_return", "annual_return", "volatility", "sharpe", "max_drawdown", "calmar", "final_nav")}
    if n < 2 or float(s.iloc[0]) <= 0:
        return out
    years = n / 252.0
    ret = s.pct_change().iloc[1:]
    out["total_return"] = float(s.iloc[-1] / s.iloc[0] - 1.0)
    out["annual_return"] = float((float(s.iloc[-1]) / float(s.iloc[0])) ** (1.0 / years) - 1.0)
    if len(ret) >= 2:
        sd = float(ret.std(ddof=1))
        out["volatility"] = float(sd * math.sqrt(252.0))
        out["sharpe"] = float(ret.mean() / sd * math.sqrt(252.0)) if sd > 0 else float("nan")
    dd = s / s.cummax() - 1.0
    out["max_drawdown"] = float(dd.min())
    out["calmar"] = float(out["annual_return"] / abs(out["max_drawdown"])) if out["max_drawdown"] != 0 else float("nan")
    out["final_nav"] = float(s.iloc[-1])
    return out


def verify_experiment(name: str, payload_exp: dict, series_dir: Path) -> list[dict]:
    """返回逐项比对结果 `[{"exp", "metric", "expected", "actual", "ok"}]`。"""
    nav = pd.read_csv(series_dir / f"{name}_nav.csv", parse_dates=["date"]).set_index("date")["nav"]
    gross = pd.read_csv(series_dir / f"{name}_nav_gross.csv", parse_dates=["date"]).set_index("date")["nav_gross"]
    trades = pd.read_csv(series_dir / f"{name}_trades.csv")
    perf = payload_exp["performance"]
    checks: list[dict] = []

    def add(metric, actual, expected):
        checks.append({"exp": name, "metric": metric, "actual": actual, "expected": expected, "ok": bool(_close(actual, expected))})

    post = nav_metrics(nav)
    pre = nav_metrics(gross)
    for k, v in post.items():
        add(f"fee_post.{k}", v, perf["fee_post"].get(k))
    for k, v in pre.items():
        add(f"fee_pre.{k}", v, perf["fee_pre"].get(k))

    # 换手（以 *_avg_nav 为准；分母口径见 turnover_denominator_disclosure）
    t = payload_exp.get("turnover", {})
    buy = float(trades.loc[trades["side"] == "buy", "amount"].sum()) if len(trades) else 0.0
    sell = float(trades.loc[trades["side"] == "sell", "amount"].sum()) if len(trades) else 0.0
    two = buy + sell
    years = len(nav.dropna()) / 252.0
    avg_nav = float(nav.astype(float).dropna().mean())
    add("turnover.buy_amount", buy, t.get("buy_amount"))
    add("turnover.sell_amount", sell, t.get("sell_amount"))
    add("turnover.two_sided_amount", two, t.get("two_sided_amount"))
    add("turnover.avg_nav", avg_nav, t.get("avg_nav"))
    add("turnover.annualized_two_sided_avg_nav", two / avg_nav / years if avg_nav > 0 and years > 0 else float("nan"), t.get("annualized_two_sided_avg_nav"))
    add("summary.n_trades", float(len(trades)), float(payload_exp.get("n_trades", len(trades))))

    # 恒等式：NAV_费前 − NAV_费后 ＝ 累计费用（逐日单调不减，末日 ＝ fees.total）
    fees_total = float(trades["total"].sum()) if len(trades) else 0.0
    add("fees.total", fees_total, float(payload_exp.get("fees", {}).get("total", float("nan"))))
    diff = (gross.astype(float) - nav.astype(float)).dropna()
    add("identity.nav_gross_minus_nav_final", float(diff.iloc[-1]) if len(diff) else float("nan"), fees_total)
    add("identity.fee_accrual_monotone", 1.0 if bool((diff.diff().dropna() >= -1e-6).all()) else 0.0, 1.0)
    return checks


def verify(product: Path, series_dir: Path | None = None) -> dict:
    obj = json.loads(Path(product).read_text(encoding="utf-8"))
    sdir = Path(series_dir) if series_dir else Path(obj.get("meta", {}).get("series_dir", ""))
    checks: list[dict] = []
    for name, exp in obj.get("ablation", {}).items():
        if not isinstance(exp, dict) or "performance" not in exp:
            continue
        if not (sdir / f"{name}_nav.csv").exists():
            checks.append({"exp": name, "metric": "series", "actual": "缺失", "expected": str(sdir / f"{name}_nav.csv"), "ok": False})
            continue
        checks += verify_experiment(name, exp, sdir)
    bad = [c for c in checks if not c["ok"]]
    return {"product": str(product), "series_dir": str(sdir), "n_checks": len(checks), "n_failed": len(bad), "failed": bad, "pass": not bad}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--product", required=True)
    ap.add_argument("--series-dir", default="")
    args = ap.parse_args()
    out = verify(Path(args.product), Path(args.series_dir) if args.series_dir else None)
    print(json.dumps({k: out[k] for k in ("n_checks", "n_failed", "pass")}, ensure_ascii=False))
    for c in out["failed"]:
        print("FAIL", c)
    return 0 if out["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
