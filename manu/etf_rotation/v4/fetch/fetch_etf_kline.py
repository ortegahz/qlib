#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 V4 抓数器 · **ETF 日 K（含换手率 f61）**（东财 ``push2his`` kline）。

【为什么需要它】
拥挤度惩罚因子要的是「**近 20 日平均换手率在过去 250 日的分位数**」⇒ 必须有
**ETF 层面的换手率**。V2 现有行情面板 ``etf_prices.csv`` 只有 ``volume`` /
``amount``，**没有换手率**（换手率需要流通份额 ⇒ 只能从行情接口拿 f61）。

【口径】
* ``fqt=1``（**前复权**）⇒ 与 V2 的 ``etf_ext_qfq_merged`` 面板同口径；
* ``fields2=f51..f61`` ⇒ 日期/开/收/高/低/量/额/振幅/涨跌幅/涨跌额/**换手率**；
* ``secid`` 前缀：沪市 ``1.`` / 深市 ``0.``（按代码首位判）。

【落点】``<DATASET_ROOT>/v4/etf_kline.csv``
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
HOSTS = ["push2his.eastmoney.com", "push2hisq.eastmoney.com"]
FIELDS = ["date", "code", "open", "close", "high", "low", "volume", "amount",
          "amplitude", "pct_chg", "chg", "turnover_rate"]
HDRS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Referer": "https://quote.eastmoney.com/"}


def market_prefix(code: str) -> str:
    """沪市 ETF（5/6 开头）⇒ ``1.``；深市（0/1/3 开头）⇒ ``0.``。"""
    return "1" if code[0] in "56" else "0"


def fetch_one(sess: requests.Session, code: str, beg: str, end: str,
              retries: int = 4) -> list[dict]:
    secid = f"{market_prefix(code)}.{code}"
    last = None
    for attempt in range(retries):
        for host in HOSTS:
            url = (f"https://{host}/api/qt/stock/kline/get?secid={secid}&klt=101"
                   f"&fqt=1&beg={beg}&end={end}"
                   "&fields1=f1,f2,f3,f4,f5,f6"
                   "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61")
            try:
                r = sess.get(url, timeout=30)
                if r.status_code != 200:
                    last = RuntimeError(f"http {r.status_code}")
                    continue
                j = r.json()
                kl = (j.get("data") or {}).get("klines") or []
                out = []
                for line in kl:
                    p = line.split(",")
                    if len(p) < 11:
                        continue
                    out.append({
                        "date": p[0], "code": code, "open": p[1], "close": p[2],
                        "high": p[3], "low": p[4], "volume": p[5], "amount": p[6],
                        "amplitude": p[7], "pct_chg": p[8], "chg": p[9],
                        "turnover_rate": p[10],
                    })
                return out
            except Exception as exc:  # noqa: BLE001
                last = exc
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"{code}: {last!r}")


def main() -> int:
    code_file = Path(sys.argv[1])
    beg = sys.argv[2] if len(sys.argv) > 2 else "20160101"
    end = sys.argv[3] if len(sys.argv) > 3 else "20261231"
    out_csv = Path(sys.argv[4]) if len(sys.argv) > 4 else OUT_DIR / "etf_kline.csv"
    codes = [ln.strip() for ln in code_file.read_text().splitlines() if ln.strip()]
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    done_file = out_csv.with_suffix(".done.json")
    done = json.loads(done_file.read_text()) if done_file.exists() else {}
    todo = [c for c in codes if c not in done]
    print(f"[kline] 总计 {len(codes)}｜已完成 {len(done)}｜本次待抓 {len(todo)}", flush=True)
    fout = out_csv.open("a", newline="", encoding="utf-8")
    writer = csv.DictWriter(fout, fieldnames=FIELDS)
    if fout.tell() == 0:
        writer.writeheader()
    sess = requests.Session()
    sess.headers.update(HDRS)
    ok = fail = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fetch_one, sess, c, beg, end): c for c in todo}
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
            if i % 25 == 0:
                done_file.write_text(json.dumps(done))
                print(f"[progress] {i}/{len(todo)} ok={ok} fail={fail} "
                      f"elapsed={time.time()-t0:.0f}s", flush=True)
    done_file.write_text(json.dumps(done))
    fout.close()
    print(f"[done] ok={ok} fail={fail} elapsed={time.time()-t0:.0f}s → {out_csv}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
