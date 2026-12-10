"""v8 外部数据补齐 · akshare 能力探针（**只在 `ak` env 跑**）。

🔴 隔离纪律：本脚本**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`；产物只落 `/mnt/data`。
🔴 环境纪律：`akshare` 只装在 `ak` env，**绝不许装进 `ql` env**。

用途：在真正开抓之前，逐个实测候选接口的**连通性 / 返回形状 / 字段口径**，
把「哪个接口能用、字段长什么样、是否 PIT」固化成可审计的 JSON 证据。

用法（服务器 ak env）：
    /home/huangzhe/anaconda3/envs/ak/bin/python \
        manu/etf_rotation/v8/probes/probe_akshare_external.py \
        --out /mnt/data/siping/runs/etf_rotation_results/v8/probe_akshare_external.json
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import akshare as ak
import pandas as pd

DEFAULT_OUT = "/mnt/data/siping/runs/etf_rotation_results/v8/probe_akshare_external.json"


def describe(obj) -> dict:
    if isinstance(obj, pd.DataFrame):
        return {
            "type": "DataFrame",
            "shape": [int(obj.shape[0]), int(obj.shape[1])],
            "columns": [str(c) for c in obj.columns],
            "dtypes": {str(c): str(t) for c, t in obj.dtypes.items()},
            "head": obj.head(3).astype(str).to_dict(orient="records"),
            "tail": obj.tail(2).astype(str).to_dict(orient="records"),
        }
    return {"type": type(obj).__name__, "repr": str(obj)[:800]}


#: (名字, 调用) —— 顺序即执行顺序；每个都单独 try/except，互不影响
PROBES = [
    ("stock_industry_clf_hist_sw", lambda: ak.stock_industry_clf_hist_sw()),
    (
        "stock_industry_category_cninfo__申银万国",
        lambda: ak.stock_industry_category_cninfo(symbol="申银万国行业分类标准"),
    ),
    (
        "stock_industry_change_cninfo__600000",
        lambda: ak.stock_industry_change_cninfo(symbol="600000", start_date="20180101", end_date="20261210"),
    ),
    (
        "stock_share_change_cninfo__600000",
        lambda: ak.stock_share_change_cninfo(symbol="600000", start_date="20180101", end_date="20261210"),
    ),
    ("stock_info_change_name__600000", lambda: ak.stock_info_change_name(symbol="600000")),
    ("stock_info_sz_change_name__简称变更", lambda: ak.stock_info_sz_change_name(symbol="简称变更")),
    ("stock_info_a_code_name", lambda: ak.stock_info_a_code_name()),
    ("stock_zh_a_st_em", lambda: ak.stock_zh_a_st_em()),
    ("stock_zh_a_spot_em", lambda: ak.stock_zh_a_spot_em()),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--only", default="", help="逗号分隔的子串过滤，只跑匹配的探针")
    ap.add_argument("--sleep", type=float, default=1.0, help="探针之间的间隔秒（第三方限流自我保护）")
    args = ap.parse_args()

    only = [s.strip() for s in str(args.only).split(",") if s.strip()]
    payload: dict = {
        "meta": {
            "akshare_version": getattr(ak, "__version__", "unknown"),
            "pandas_version": pd.__version__,
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
        "api_name_candidates": {
            "name_change": sorted(n for n in dir(ak) if "name" in n.lower() and "change" in n.lower()),
            "st_or_risk": sorted(n for n in dir(ak) if "st" == n.lower()[:2] or "risk" in n.lower()),
            "delist": sorted(n for n in dir(ak) if "delist" in n.lower() or "tuishi" in n.lower()),
            "share": sorted(n for n in dir(ak) if "share" in n.lower()),
            "industry": sorted(n for n in dir(ak) if "industry" in n.lower()),
        },
        "probes": {},
    }

    for name, fn in PROBES:
        if only and not any(s in name for s in only):
            continue
        t0 = time.perf_counter()
        try:
            obj = fn()
            rec = {"ok": True, "elapsed_sec": round(time.perf_counter() - t0, 3), **describe(obj)}
        except Exception as exc:  # noqa: BLE001 —— 探针必须逐个容错
            rec = {
                "ok": False,
                "elapsed_sec": round(time.perf_counter() - t0, 3),
                "error_type": type(exc).__name__,
                "error": str(exc)[:600],
            }
        payload["probes"][name] = rec
        head = rec.get("shape") or rec.get("error_type")
        print(f"[probe] {name} ok={rec['ok']} {rec['elapsed_sec']}s {head}", flush=True)
        time.sleep(max(0.0, float(args.sleep)))

    payload["meta"]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[done] -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
