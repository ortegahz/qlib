#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SZSE ETF 列表快照抓取（**必须在带 openpyxl 的 python 环境跑**：ak env）。

落点：<DATASET_ROOT>/v5/_cache/szse_snapshot.csv ＋ szse_snapshot.meta.json
内容：基金代码 / 基金简称 / 上市日期 / 当前规模(份) / 净值   ⇒ 供 V5 宽表补**深市上市日期**与**当前份额快照**

用法（服务器）：
    /home/huangzhe/anaconda3/envs/ak/bin/python manu/etf_rotation/v5/data/fetch_szse_snapshot.py
"""
from __future__ import annotations

import io
import json
import sys
import time
from pathlib import Path

import pandas as pd
import requests

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402

URL = C.SZSE_LIST_URL
PARAMS = {"SHOWTYPE": "xlsx", "CATALOGID": "1000_lf", "TABKEY": "tab1", "random": "0.076"}
HEADERS = {"Referer": "https://fund.szse.cn/marketdata/fundslist/index.html", "User-Agent": C.UA}


def main() -> int:
    C.ensure_dirs()
    r = requests.get(URL, params=PARAMS, headers=HEADERS, timeout=90)
    df = pd.read_excel(io.BytesIO(r.content), engine="openpyxl", dtype={"基金代码": str})
    df = df.rename(columns={
        "基金代码": "code", "基金简称": "name_szse", "上市日期": "listed_date",
        "当前规模(份)": "shares_szse_snapshot", "净值": "nav_szse"})
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["shares_szse_snapshot"] = pd.to_numeric(
        df["shares_szse_snapshot"].astype(str).str.replace(",", "", regex=False), errors="coerce")
    df["listed_date"] = df["listed_date"].astype(str)
    keep = ["code", "name_szse", "listed_date", "shares_szse_snapshot", "nav_szse"]
    out = C.CACHE_ROOT / "szse_snapshot.csv"
    df[keep].to_csv(out, index=False)
    (C.CACHE_ROOT / "szse_snapshot.meta.json").write_text(json.dumps(
        {"fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "rows": int(len(df))}, ensure_ascii=False))
    print("SZSE 快照落盘：%s（%d 只）" % (out, df["code"].nunique()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
