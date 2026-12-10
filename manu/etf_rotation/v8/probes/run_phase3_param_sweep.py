"""v8 Phase 3 补充：**持仓只数 K × 缓冲带名次** 敏感性（需求书 K = 25~30、缓冲 25/45）。

🔴 隔离纪律：本脚本**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`；产物只落 `/mnt/data`。
🔴 复用 `run_phase3_ablation.py` 落盘的**样本外分数缓存**（同一批 walk-forward 预测）⇒ 秒级重跑。
🔴 口径同主消融：子集 800 只 / 中性化 degraded / ST 未过滤 / 费税滑点全开。

用法：
    $P manu/etf_rotation/v8/probes/run_phase3_param_sweep.py \
        --out <RESULTS_ROOT>/v8/phase3_param_sweep.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.backtest.engine import BacktestEngine  # noqa: E402
from v8.backtest.metrics import performance_report  # noqa: E402
from v8.config_v8 import H_DAYS, INITIAL_CAPITAL  # noqa: E402
from v8.data.provider import QlibSource  # noqa: E402

DEFAULT_OUT = "/mnt/data/siping/runs/etf_rotation_results/v8/phase3_param_sweep.json"
DEFAULT_CACHE = "/mnt/data/siping/runs/etf_rotation_results/v8/phase3_ablation_scores.parquet"
#: `mode:top_k[:hold_buffer_rank]`
DEFAULT_GRID = "topk:20,topk:25,topk:30,hold_buffer:25:35,hold_buffer:25:45,hold_buffer:25:60,hold_buffer:30:45"


def _jsonable(obj):
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (int, float, str, bool)) or obj is None:
        return obj
    if isinstance(obj, pd.Series):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    return str(obj)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--scores-cache", default=DEFAULT_CACHE)
    ap.add_argument("--grid", default=DEFAULT_GRID)
    ap.add_argument("--start", default="2019-01-02")
    ap.add_argument("--end", default="2026-12-01")
    args = ap.parse_args()

    out = Path(args.out)
    cache = Path(args.scores_cache)
    if not cache.exists():
        raise SystemExit(f"分数缓存不存在：{cache}（先跑 run_phase3_ablation.py）")

    grid: list[tuple[str, int, int | None]] = []
    for item in str(args.grid).split(","):
        parts = [p.strip() for p in item.split(":") if p.strip()]
        if len(parts) == 2:
            grid.append((parts[0], int(parts[1]), None))
        elif len(parts) == 3:
            grid.append((parts[0], int(parts[1]), int(parts[2])))
        else:
            raise SystemExit(f"grid 项格式应为 mode:top_k[:hold_buffer_rank]，实际 {item!r}")

    t_all = time.perf_counter()
    scores = pd.read_parquet(cache)
    symbols = [str(c) for c in scores.columns]
    src = QlibSource()
    panel = src.fetch_reindexed(symbols, pd.Timestamp(args.start), pd.Timestamp(args.end))
    oos_first, oos_last = scores.index[0], scores.index[-1]
    panel_oos = panel[
        (panel.index.get_level_values("date") >= oos_first)
        & (panel.index.get_level_values("date") <= oos_last)
    ]
    print(f"[sweep] 缓存 {len(scores)} 日 / {len(symbols)} 只 | 面板 {len(panel_oos)} 行", flush=True)

    payload: dict = {
        "meta": {
            "scores_cache": str(cache),
            "oos_first": str(pd.Timestamp(oos_first).date()),
            "oos_last": str(pd.Timestamp(oos_last).date()),
            "n_symbols": len(symbols),
            "h_days": H_DAYS,
            "initial_capital": INITIAL_CAPITAL,
            "grid": [
                {"mode": m, "top_k": k, "hold_buffer_rank": b} for m, k, b in grid
            ],
            "note": "同一批样本外分数；degraded 中性化；ST 未过滤；子集 ≠ 全市场",
        },
        "runs": {},
    }

    for mode, top_k, buf in grid:
        name = f"{mode}_k{top_k}" + (f"_b{buf}" if buf is not None else "")
        t0 = time.perf_counter()
        kw = {"mode": mode, "top_k": int(top_k)}
        if buf is not None:
            kw["hold_buffer_rank"] = int(buf)
        eng = BacktestEngine(
            panel_oos,
            scores,
            initial_capital=INITIAL_CAPITAL,
            h_days=H_DAYS,
            rebalance_offset=0,
            **kw,
        )
        res = eng.run()
        rep = performance_report(
            res.nav,
            nav_gross=res.nav_gross,
            trades=res.trades,
            initial_capital=INITIAL_CAPITAL,
            fees=res.fees,
            turnover=res.turnover,
        )
        payload["runs"][name] = {
            "config": kw,
            "elapsed_sec": round(time.perf_counter() - t0, 3),
            "performance": _jsonable(rep),
            "fees": _jsonable(res.fees),
            "turnover": _jsonable(res.turnover),
            "failures": _jsonable(res.failures),
            "summary": _jsonable(res.summary),
            "n_trades": int(len(res.trades)),
        }
        post = rep["fee_post"]
        turn = res.turnover
        print(
            f"[{name}] {payload['runs'][name]['elapsed_sec']}s | 费后年化 {post['annual_return']:.4f}"
            f" | 夏普 {post['sharpe']:.4f} | MDD {post['max_drawdown']:.4f}"
            f" | 年化双边换手(avg_nav) {turn.get('annualized_two_sided_avg_nav', float('nan')):.2f}"
            f" | FeeDrag {rep['fee_drag']['fee_drag_ratio']:.4f} | 成交 {len(res.trades)}",
            flush=True,
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    payload["timing"] = {"elapsed_sec": round(time.perf_counter() - t_all, 3)}
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[done] {payload['timing']['elapsed_sec']}s -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
