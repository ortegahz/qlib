#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 V4 抓数器 · **融资融券日频明细**（东财 ``RPTA_WEB_RZRQ_GGMX``）。

【为什么用它】
文档给的三个"真实可用的日频替代指标"里：
* ❌ 北向资金个股净买入（2024-08-19 起停披 ⇒ **禁用**）；
* ✅ **融资余额净买入占比**（本脚本）—— 捕捉杠杆资金持续流入方向；
* ⚠️ ETF 份额净申赎（东财 ``fundf10`` 端点已 404 ⇒ 本轮**无源**）。

【口径（关键）】
* ``RZMRE`` = 融资净买入额（**元**）；``RZYE`` = 融资余额（**元**）；
* ``SZ`` = 总市值（**元**，实测 600519 约 1.85e12 ✓）；
* 资金流因子 = 近 20 日融资净买入额 / 近 20 日成交额（成交额来自 ETF 行情面板）；
  ⇒ 成交额口径必须与 E 层面板一致（**同一份** ``etf_prices.csv``）。

【落点】``<DATASET_ROOT>/v4/margin_daily.csv``
"""
from __future__ import annotations

import csv
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

OUT_DIR = Path("/mnt/data/siping/datasets/manu/etf_rotation/datasets/v4")
API = "https://datacenter-web.eastmoney.com/api/data/v1/get"

FIELDS = ["code", "date", "market", "rzye", "rzmre", "rzrqye", "rqye", "sz"]
COLMAP = {
    "SCODE": "code", "DATE": "date", "MARKET": "market", "RZYE": "rzye",
    "RZMRE": "rzmre", "RZRQYE": "rzrqye", "RQYE": "rqye", "SZ": "sz",
}
HDRS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Referer": "https://data.eastmoney.com/"}


def _s(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return repr(v)
    return str(v)


def fetch_one(sess: requests.Session, code: str, retries: int = 4) -> list[dict]:
    """翻完该证券的全部融资融券日频明细（**按 ``DATE`` 倒序**分页）。"""
    out: list[dict] = []
    page = 1
    while True:
        url = (f"{API}?reportName=RPTA_WEB_RZRQ_GGMX&columns=ALL"
               f"&filter=(SCODE%3D%22{code}%22)&sortColumns=DATE&sortTypes=-1"
               f"&pageSize=500&pageNumber={page}&source=WEB&client=WEB")
        last = None
        for attempt in range(retries):
            try:
                r = sess.get(url, timeout=30)
                if r.status_code != 200:
                    raise RuntimeError(f"http {r.status_code}")
                res = (r.json().get("result") or {})
                data = res.get("data") or []
                for row in data:
                    rec = {}
                    for src, dst in COLMAP.items():
                        val = row.get(src)
                        rec[dst] = (str(val)[:10] if dst == "date" else _s(val))
                    out.append(rec)
                if page >= int(res.get("pages") or 1):
                    return out
                page += 1
                break
            except Exception as exc:  # noqa: BLE001
                last = exc
                time.sleep(1.5 * (attempt + 1))
        else:
            raise RuntimeError(f"{code} p{page}: {last!r}")
    return out


def main() -> int:
    code_file = Path(sys.argv[1])
    out_csv = Path(sys.argv[2]) if len(sys.argv) > 2 else OUT_DIR / "margin_daily.csv"
    codes = [ln.strip() for ln in code_file.read_text().splitlines() if ln.strip()]
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    done_file = out_csv.with_suffix(".done.json")
    done = json.loads(done_file.read_text()) if done_file.exists() else {}
    todo = [c for c in codes if c not in done]
    print(f"[margin] 总计 {len(codes)}｜已完成 {len(done)}｜本次待抓 {len(todo)}", flush=True)
    fout = out_csv.open("a", newline="", encoding="utf-8")
    writer = csv.DictWriter(fout, fieldnames=FIELDS)
    if fout.tell() == 0:
        writer.writeheader()
    sess = requests.Session()
    sess.headers.update(HDRS)
    ok = fail = 0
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
            if i % 50 == 0:
                done_file.write_text(json.dumps(done))
                print(f"[progress] {i}/{len(todo)} ok={ok} fail={fail} "
                      f"elapsed={time.time()-t0:.0f}s", flush=True)
    done_file.write_text(json.dumps(done))
    fout.close()
    print(f"[done] ok={ok} fail={fail} elapsed={time.time()-t0:.0f}s → {out_csv}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
