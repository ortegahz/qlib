#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 V4 路线 B/A 抓数器 · **PIT 业绩报表**（东财 ``RPT_LICO_FN_CPD``）。

【为什么必须按 ``NOTICE_DATE`` 抓】
财报指标在**公告日**才对市场可见 ⇒ 回测只能按 ``ann_date``（东财字段 ``NOTICE_DATE``）
向后 ffill。**绝不能**按 ``REPORTDATE``（会计截止日）对齐 —— 那会偷看到 1~2 个月后
才公布的业绩（route B 三条工程差异之①）。

【抓什么】
每只股票一次请求，``pageSize=500`` 一次拿全历史（实测 ``pages=1``）⇒ 4839 只 ≈ 1 次/只。
落盘列：``code, notice_date, report_date, eps, deduct_eps, net_profit, revenue,
roe, ystz, sjltz, bps, xsmll``（全部是**披露口径**，不是估算）。

【落点】
``<DATASET_ROOT>/v4/fundamentals_pit.csv``（append-only 新目录 ⇒ 不碰任何现役数据）。
"""
from __future__ import annotations

import csv
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

OUT_DIR = Path("/mnt/data/siping/datasets/manu/etf_rotation/datasets/v4")
OUT_CSV = OUT_DIR / "fundamentals_pit.csv"
API = "https://datacenter-web.eastmoney.com/api/data/v1/get"

FIELDS = [
    "code", "notice_date", "report_date", "eps", "deduct_eps", "net_profit",
    "revenue", "roe", "ystz", "sjltz", "bps", "xsmll",
]
#: 🔴 东财原始列名 → 落盘列名（只取披露口径的原始值，**不加工**）
COLMAP = {
    "SECURITY_CODE": "code", "NOTICE_DATE": "notice_date", "REPORTDATE": "report_date",
    "BASIC_EPS": "eps", "DEDUCT_BASIC_EPS": "deduct_eps",
    "PARENT_NETPROFIT": "net_profit", "TOTAL_OPERATE_INCOME": "revenue",
    "WEIGHTAVG_ROE": "roe", "YSTZ": "ystz", "SJLTZ": "sjltz",
    "BPS": "bps", "XSMLL": "xsmll",
}

HDRS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Referer": "https://data.eastmoney.com/"}


def _s(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return repr(v)
    return str(v)


def fetch_one(sess: requests.Session, code: str, retries: int = 4) -> list[dict]:
    """抓单只股票的全部季度报表（**含重试**；失败抛异常由上层记录）。"""
    url = (f"{API}?reportName=RPT_LICO_FN_CPD&columns=ALL"
           f"&filter=(SECURITY_CODE%3D%22{code}%22)"
           f"&sortColumns=NOTICE_DATE&sortTypes=-1"
           f"&pageSize=500&pageNumber=1&source=WEB&client=WEB")
    last = None
    for attempt in range(retries):
        try:
            r = sess.get(url, timeout=30)
            if r.status_code != 200:
                raise RuntimeError(f"http {r.status_code}")
            j = r.json()
            res = j.get("result") or {}
            data = res.get("data") or []
            out = []
            for row in data:
                rec = {}
                for src, dst in COLMAP.items():
                    val = row.get(src)
                    if dst in ("notice_date", "report_date"):
                        rec[dst] = (str(val)[:10] if val else "")
                    else:
                        rec[dst] = _s(val)
                out.append(rec)
            return out
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"{code}: {last!r}")


def main() -> int:
    code_file = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if code_file is None or not code_file.exists():
        print("用法: fetch_fundamentals_pit.py <codes.txt> [out.csv]")
        return 2
    codes = [ln.strip() for ln in code_file.read_text().splitlines() if ln.strip()]
    out_csv = Path(sys.argv[2]) if len(sys.argv) > 2 else OUT_CSV
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    done_file = out_csv.with_suffix(".done.json")
    done = json.loads(done_file.read_text()) if done_file.exists() else {}
    todo = [c for c in codes if c not in done]
    print(f"[fetch] 总计 {len(codes)}｜已完成 {len(done)}｜本次待抓 {len(todo)}", flush=True)

    ok = 0
    fail = 0
    fout = out_csv.open("a", newline="", encoding="utf-8")
    writer = csv.DictWriter(fout, fieldnames=FIELDS)
    if fout.tell() == 0:
        writer.writeheader()
    sess = requests.Session()
    sess.headers.update(HDRS)
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(fetch_one, sess, c): c for c in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            c = futs[fut]
            try:
                rows = fut.result()
                for r in rows:
                    writer.writerow(r)
                fout.flush()
                done[c] = len(rows)
                ok += 1
            except Exception as exc:  # noqa: BLE001
                fail += 1
                print(f"[FAIL] {c}: {exc}", flush=True)
            if i % 200 == 0:
                done_file.write_text(json.dumps(done))
                print(f"[progress] {i}/{len(todo)} ok={ok} fail={fail} "
                      f"elapsed={time.time()-t0:.0f}s", flush=True)
    done_file.write_text(json.dumps(done))
    fout.close()
    print(f"[done] ok={ok} fail={fail} elapsed={time.time()-t0:.0f}s → {out_csv}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
