#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 原生 ETF 宽表构建器（阶段 1）。

🔴 **取数口径（每一条都写进 manifest，便于审计）**
  OHLCV+volume+amount : 本地事实源 <DATASET_ROOT>/etf_ext_qfq_merged/etf_prices.csv（2018-01-02 起，297 只，前复权）
  turnover_rate       : 东财 fund_etf_hist_em（**有 IP 限流** ⇒ 节流 + 缓存 + 退避；可选开关）
  nav(单位净值)        : fund.eastmoney.com/pingzhongdata/<code>.js → Data_netWorthTrend（日频，1 请求/只）
  shares(SSE 官方)     : query.sse.com.cn COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L（**日频**，2018→今）
  shares(SZSE)        : fund.szse.cn/api/report/ShowReport（**仅当日快照** ⇒ 历史为空，缺口如实登记）
  shares_implied      : 成交量/换手率（**比值口径** ⇒ 只用于 share_chg_* 的相对变化，水平值不可信）
  premium(折溢价代理)  : **close_raw(不复权) / nav(单位净值) - 1**（🔴 **不是真 IOPV**，历史 IOPV 无官方源 ⇒ 披露项）
                       🔴 **P0 口径修复（2026-12-04）**：`close` 是**前复权 qfq**，与**单位净值**不同口径 ⇒
                          `close/nav-1` 在分红/拆分品种上系统性失真（实测 22/43 只 median 偏 0.50）
                          ⇒ 折溢价改用 **不复权收盘价**（`close_raw`，新浪源，见 `data/fetch_raw_close.py`）；
                          **动量/波动/MA60 等仍用 qfq `close`（不动）**

用法（服务器端，conda env ql 或 ak 均可）：
    python manu/etf_rotation/v5/data/build_native_etf_panel.py --stage all
    python manu/etf_rotation/v5/data/build_native_etf_panel.py --stage nav --codes 510300,159915
退出码：0 = 成功；1 = 有致命错误（fail-closed）。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import time
from pathlib import Path

import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402

try:
    import requests
except Exception as exc:  # pragma: no cover
    raise SystemExit("🔴 需要 requests：%s" % exc)

import warnings
warnings.filterwarnings("ignore")

_LAST_EM_CALL = 0.0
LOG: list[str] = []


def log(msg: str) -> None:
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    LOG.append(line)


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _cached(name: str) -> Path:
    C.CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    return C.CACHE_ROOT / name


def _fresh(path: Path, ttl_s: float) -> bool:
    if not path.is_file():
        return False
    if ttl_s <= 0:
        return True
    return (time.time() - path.stat().st_mtime) < ttl_s


# ---------------------------------------------------------------------------
# 1. 本地行情事实源（无网络）
# ---------------------------------------------------------------------------
def load_local_prices() -> pd.DataFrame:
    if not C.LOCAL_PRICE_PANEL.is_file():
        raise FileNotFoundError("🔴 缺本地行情事实源：%s" % C.LOCAL_PRICE_PANEL)
    df = pd.read_csv(C.LOCAL_PRICE_PANEL, dtype={"code": str})
    df["code"] = df["code"].str.zfill(6)
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    log("本地行情面板：%d 行 / %d 只 / %s→%s"
        % (len(df), df["code"].nunique(), df["date"].min(), df["date"].max()))
    return df


# ---------------------------------------------------------------------------
# 2. NAV 历史（东财 pingzhongdata js，1 请求/只）
# ---------------------------------------------------------------------------
def load_raw_close() -> pd.DataFrame:
    """不复权收盘价（折溢价的**正确价格侧**）—— `data/fetch_raw_close.py` 的产物。

    🔴 **fail-closed**：文件缺失 ⇒ 直接 raise（不许静默退回 qfq —— 那正是 P0 缺陷本身）。
    """
    if not C.RAW_CLOSE_CSV.is_file():
        raise FileNotFoundError(
            "🔴 缺不复权收盘价：%s（先跑 `python manu/etf_rotation/v5/data/fetch_raw_close.py`）"
            % C.RAW_CLOSE_CSV)
    df = pd.read_csv(C.RAW_CLOSE_CSV, dtype={"code": str})
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    df["close_raw"] = pd.to_numeric(df["close"], errors="coerce")
    df = df[["date", "code", "close_raw"]].drop_duplicates(subset=["date", "code"], keep="last")
    log("不复权收盘价：%d 行 / %d 只 / %s→%s"
        % (len(df), df["code"].nunique(), df["date"].min(), df["date"].max()))
    return df


def _extract_nav_array(txt: str):
    """从 pingzhongdata js 里切出 Data_netWorthTrend 数组（**不用正则** ⇒ 杜绝转义被中间层吃掉）。"""
    key = "var Data_netWorthTrend"
    i = txt.find(key)
    if i < 0:
        return None
    j = txt.find("=", i)
    k = txt.find("[", j)
    e = txt.find("];", k)
    if k < 0 or e < 0:
        return None
    try:
        return json.loads(txt[k:e + 1])
    except Exception:
        return None


def fetch_nav(code: str, ttl_s: float = 7 * 86400) -> pd.DataFrame:
    out = _cached("nav_%s.csv" % code)
    if _fresh(out, ttl_s):
        return pd.read_csv(out, dtype={"code": str})
    url = C.EASTMONEY_PZH_URL.format(code=code)
    try:
        r = requests.get(url, headers={"User-Agent": C.UA}, timeout=40)
        txt = r.text
    except Exception as exc:
        log("  NAV %s 请求失败：%s" % (code, str(exc)[:120]))
        return pd.DataFrame(columns=["date", "code", "nav", "nav_note"])
    m = _extract_nav_array(txt)
    if not m:
        log("  NAV %s: 无 Data_netWorthTrend" % code)
        return pd.DataFrame(columns=["date", "code", "nav", "nav_note"])
    raw = m
    rows = []
    for item in raw:
        # 🔴 东财时间戳是**北京时间零点**（= UTC 前一日 16:00）⇒ 必须先 +8h 再转 UTC，否则日期整体错位一天（实测错位 ⇒ NAV 缺失率 21%）
        d = time.strftime("%Y-%m-%d", time.gmtime(item["x"] / 1000 + 8 * 3600))
        rows.append({"date": d, "code": code, "nav": item.get("y"), "nav_note": item.get("unitMoney", "")})
    df = pd.DataFrame(rows)
    df["nav"] = pd.to_numeric(df["nav"], errors="coerce")
    df.to_csv(out, index=False)
    return df


# ---------------------------------------------------------------------------
# 3. SSE 每日 ETF 份额（官方，日频）
# ---------------------------------------------------------------------------
def fetch_sse_scale(date: str, ttl_s: float = 30 * 86400) -> pd.DataFrame:
    d = date.replace("-", "")
    out = _cached("sse_scale_%s.csv" % d)
    if _fresh(out, ttl_s):
        return pd.read_csv(out, dtype={"code": str})
    params = {
        "isPagination": "true", "pageHelp.pageSize": "10000", "pageHelp.pageNo": "1",
        "pageHelp.beginPage": "1", "pageHelp.cacheSize": "1", "pageHelp.endPage": "1",
        "sqlId": C.SSE_SCALE_SQLID,
        "STAT_DATE": "-".join([d[:4], d[4:6], d[6:]]),
    }
    headers = {"Referer": "https://www.sse.com.cn/", "User-Agent": C.UA}
    try:
        j = requests.get(C.SSE_SCALE_URL, params=params, headers=headers, timeout=40).json()
    except Exception as exc:
        log("  SSE scale %s: 请求失败 %s" % (d, str(exc)[:120]))
        return pd.DataFrame(columns=["code", "shares_sse", "stat_date"])
    res = j.get("result") or []
    if not res:
        return pd.DataFrame(columns=["code", "shares_sse", "stat_date"])
    df = pd.DataFrame(res).rename(columns={"SEC_CODE": "code", "TOT_VOL": "shares_sse", "STAT_DATE": "stat_date"})
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["shares_sse"] = pd.to_numeric(df["shares_sse"], errors="coerce")
    df["stat_date"] = df["stat_date"].astype(str)
    df[["code", "shares_sse", "stat_date"]].to_csv(out, index=False)
    return df[["code", "shares_sse", "stat_date"]]


# ---------------------------------------------------------------------------
# 4. SZSE ETF 列表快照（含上市日期 + 当前规模）
# ---------------------------------------------------------------------------
def fetch_szse_snapshot(ttl_s: float = 3 * 86400) -> pd.DataFrame:
    out = _cached("szse_snapshot.csv")
    meta = _cached("szse_snapshot.meta.json")
    if _fresh(out, ttl_s) and _fresh(meta, ttl_s):
        return pd.read_csv(out, dtype={"code": str})
    params = {"SHOWTYPE": "xlsx", "CATALOGID": "1000_lf", "TABKEY": "tab1", "random": "0.076"}
    headers = {"Referer": "https://fund.szse.cn/marketdata/fundslist/index.html", "User-Agent": C.UA}
    try:
        r = requests.get(C.SZSE_LIST_URL, params=params, headers=headers, timeout=60)
        df = pd.read_excel(io.BytesIO(r.content), engine="openpyxl", dtype={"基金代码": str})
    except ImportError:
        log("  🔴 当前 python 无 openpyxl ⇒ 请用 ak 环境跑一次："
            "/home/huangzhe/anaconda3/envs/ak/bin/python manu/etf_rotation/v5/data/fetch_szse_snapshot.py")
        return pd.DataFrame(columns=["code", "name_szse", "listed_date", "shares_szse_snapshot"])
    except Exception as exc:
        log("  SZSE 快照失败：%s" % str(exc)[:140])
        return pd.DataFrame(columns=["code", "name_szse", "listed_date", "shares_szse_snapshot"])
    df = df.rename(columns={
        "基金代码": "code", "基金简称": "name_szse", "上市日期": "listed_date",
        "当前规模(份)": "shares_szse_snapshot", "净值": "nav_szse"})
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["shares_szse_snapshot"] = pd.to_numeric(
        df["shares_szse_snapshot"].astype(str).str.replace(",", "", regex=False), errors="coerce")
    df["listed_date"] = df["listed_date"].astype(str)
    keep = ["code", "name_szse", "listed_date", "shares_szse_snapshot", "nav_szse"]
    df[keep].to_csv(out, index=False)
    meta.write_text(json.dumps({"fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S")}, ensure_ascii=False))
    log("SZSE 快照：%d 只" % df["code"].nunique())
    return df[keep]


# ---------------------------------------------------------------------------
# 5. SSE ETF 列表（上市日期）
# ---------------------------------------------------------------------------
def fetch_sse_list(ttl_s: float = 30 * 86400) -> pd.DataFrame:
    out = _cached("sse_etf_list.csv")
    if _fresh(out, ttl_s):
        return pd.read_csv(out, dtype={"code": str})
    params = {"sqlId": "COMMON_SSE_FUND_ETFLB_L", "pageHelp.pageSize": "5000",
              "pageHelp.pageNo": "1", "pageHelp.beginPage": "1", "pageHelp.endPage": "1"}
    headers = {"Referer": "https://www.sse.com.cn/", "User-Agent": C.UA}
    try:
        j = requests.get(C.SSE_SCALE_URL, params=params, headers=headers, timeout=40).json()
        res = j.get("result") or []
        if not res:
            return pd.DataFrame(columns=["code", "name_sse"])
        df = pd.DataFrame(res)
        code_col = "SEC_CODE" if "SEC_CODE" in df.columns else df.columns[0]
        name_col = "SEC_NAME" if "SEC_NAME" in df.columns else df.columns[1]
        keep = {"code": df[code_col].astype(str).str.zfill(6), "name_sse": df[name_col].astype(str)}
        if "LIST_DATE" in df.columns:
            keep["listed_date_sse"] = df["LIST_DATE"].astype(str)
        res_df = pd.DataFrame(keep)
        res_df.to_csv(out, index=False)
        return res_df
    except Exception as exc:
        log("  SSE 列表失败：%s" % str(exc)[:140])
        return pd.DataFrame(columns=["code", "name_sse"])


# ---------------------------------------------------------------------------
# 6. 东财日线（换手率）—— 有 IP 限流 ⇒ 节流 + 退避
# ---------------------------------------------------------------------------
def fetch_hist_em(code: str, start: str, end: str, adjust: str = "") -> pd.DataFrame:
    global _LAST_EM_CALL
    out = _cached("hist_%s_%s.csv" % (code, adjust or "raw"))
    if _fresh(out, 30 * 86400):
        return pd.read_csv(out, dtype={"code": str})
    try:
        import akshare as ak
    except Exception as exc:
        log("  akshare 不可用（%s）⇒ 跳过换手率" % str(exc)[:100])
        return pd.DataFrame(columns=["date", "code", "open", "high", "low", "close",
                                     "volume", "amount", "turnover_rate"])
    for attempt in range(C.EM_CALL_MAX_RETRY):
        wait = C.EM_CALL_MIN_INTERVAL_S - (time.time() - _LAST_EM_CALL)
        if wait > 0:
            time.sleep(wait)
        try:
            _LAST_EM_CALL = time.time()
            h = ak.fund_etf_hist_em(symbol=code, period="daily", adjust=adjust,
                                    start_date=start.replace("-", ""), end_date=end.replace("-", ""))
            if h is None or len(h) == 0:
                break
            df = h.rename(columns={
                "日期": "date", "开盘": "open", "收盘": "close", "最高": "high", "最低": "low",
                "成交量": "volume", "成交额": "amount", "换手率": "turnover_rate"})
            df["code"] = code
            df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
            for c in ("open", "high", "low", "close", "volume", "amount", "turnover_rate"):
                df[c] = pd.to_numeric(df[c], errors="coerce")
            df.to_csv(out, index=False)
            return df
        except Exception as exc:
            log("  换手率取数 %s 第 %d 次失败：%s" % (code, attempt + 1, str(exc)[:110]))
            time.sleep(C.EM_CALL_BACKOFF_S * (attempt + 1))
    return pd.DataFrame(columns=["date", "code", "open", "high", "low", "close",
                                 "volume", "amount", "turnover_rate"])


# ---------------------------------------------------------------------------
# 7. 组装宽表
# ---------------------------------------------------------------------------
BACKFILLED: list[str] = []


def assemble(universe: list[dict], panel_dates: list[str], with_turnover: bool, skip_backfill: bool = False) -> pd.DataFrame:
    codes = [u["code"] for u in universe]
    px = load_local_prices()
    px = px[px["code"].isin(codes)].copy()
    # 本地面板没有的代码（V5 新增的跨资产/新发品种）⇒ 东财回溯（前复权 qfq，与本地面板同复权基准）
    missing = [] if skip_backfill else sorted(set(codes) - set(px["code"].unique()))
    if missing:
        log("本地面板缺失 %d 只 ⇒ 东财回溯补数（qfq）：%s" % (len(missing), ",".join(missing)))
        parts, backfilled = [], []
        for code in missing:
            h = fetch_hist_em(code, C.PANEL_START, time.strftime("%Y-%m-%d"), adjust="qfq")
            if len(h):
                parts.append(h)
                backfilled.append(code)
        if parts:
            extra = pd.concat(parts, ignore_index=True)
            extra = extra[["date", "code", "open", "high", "low", "close", "volume", "amount"]]
            px = pd.concat([px, extra], ignore_index=True)
            BACKFILLED.extend(backfilled)
            log("回溯补齐 %d 只（%d 行）" % (len(backfilled), len(extra)))

    nav_parts = []
    for i, code in enumerate(codes, 1):
        nav_parts.append(fetch_nav(code))
        if i % 10 == 0:
            log("NAV 进度 %d/%d" % (i, len(codes)))
    nav = pd.concat(nav_parts, ignore_index=True) if nav_parts else pd.DataFrame()
    if len(nav):
        nav = nav[nav["code"].isin(codes)]
        nav = nav[nav["date"] >= C.PANEL_START]

    sse_parts = []
    for i, d in enumerate(panel_dates, 1):
        sse_parts.append(fetch_sse_scale(d))
        if i % 100 == 0:
            log("SSE 份额进度 %d/%d" % (i, len(panel_dates)))
    sse = pd.concat(sse_parts, ignore_index=True) if sse_parts else pd.DataFrame()
    if len(sse):
        sse["date"] = sse["stat_date"].astype(str).str.slice(0, 10)
        sse = sse[["code", "date", "shares_sse"]]
    else:
        sse = pd.DataFrame(columns=["code", "date", "shares_sse"])

    szse = fetch_szse_snapshot()
    sse_list = fetch_sse_list()

    df = px
    if len(nav):
        df = df.merge(nav[["date", "code", "nav", "nav_note"]], on=["date", "code"], how="left")
    raw_close = load_raw_close()
    df = df.merge(raw_close, on=["date", "code"], how="left")
    df = df.merge(sse, on=["date", "code"], how="left")
    df = df.merge(szse[["code", "listed_date", "shares_szse_snapshot"]].rename(
        columns={"listed_date": "listed_date_szse"}), on="code", how="left")
    if len(sse_list):
        df = df.merge(sse_list, on="code", how="left")

    # 🔴 **P0 口径修复**：折溢价必须用**不复权收盘价 / 单位净值**（同日配对）
    df["premium_proxy"] = (df["close_raw"] / df["nav"] - 1.0) * 100.0

    if with_turnover:
        parts = []
        for i, code in enumerate(codes, 1):
            parts.append(fetch_hist_em(code, C.PANEL_START, time.strftime("%Y-%m-%d")))
            if i % 5 == 0:
                log("换手率进度 %d/%d" % (i, len(codes)))
        h = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
        if len(h):
            df = df.merge(h[["date", "code", "turnover_rate", "volume", "amount"]]
                          .rename(columns={"volume": "volume_em", "amount": "amount_em"}),
                          on=["date", "code"], how="left")
    if "turnover_rate" in df.columns:
        df["shares_implied"] = df["volume_em"] / (df["turnover_rate"] / 100.0)
        df["shares_implied"] = df["shares_implied"].replace([float("inf"), float("-inf")], pd.NA)
    else:
        df["shares_implied"] = pd.NA

    # 上市日期：SZSE 官方（快照 xlsx）优先；SSE 无公开列表接口 ⇒ 用**面板首个有行情日**作代理
    df["listed_date_source"] = "none"
    if "listed_date_szse" in df.columns:
        m = df["listed_date_szse"].notna()
        df.loc[m, "listed_date"] = df.loc[m, "listed_date_szse"]
        df.loc[m, "listed_date_source"] = "szse_official"
    proxy = df["listed_date"].isna()
    df.loc[proxy, "listed_date"] = df.loc[proxy, "date"]
    df.loc[proxy, "listed_date_source"] = "panel_first_date_proxy"
    if "listed_date_sse" in df.columns:
        m2 = df["listed_date_sse"].notna()
        df.loc[m2, "listed_date"] = df.loc[m2, "listed_date_sse"]
        df.loc[m2, "listed_date_source"] = "sse_official"
    df = df.merge(pd.DataFrame(universe)[["code", "name", "bucket", "track"]], on="code", how="left")
    # 🔴 换手率**代理**（仅沪市代码有官方日频份额）：turnover% = 100 * k * volume_hand / shares_wan
    if "shares_sse" in df.columns and "volume" in df.columns:
        df["turnover_rate_calc"] = (df["volume"] / df["shares_sse"] * 100.0
                                     * C.VOL_TURNOVER_CALIB).round(4)
    else:
        df["turnover_rate_calc"] = pd.NA
    df["shares_source"] = "none"
    df.loc[df["shares_sse"].notna(), "shares_source"] = "sse_daily"
    df.loc[(df["shares_sse"].isna()) & df["shares_szse_snapshot"].notna(), "shares_source"] = "szse_snapshot"
    return df.sort_values(["code", "date"]).reset_index(drop=True)


def add_pit_mask(df: pd.DataFrame) -> pd.DataFrame:
    """PIT 入池掩码（规范 §2.1 A）：已上市交易日 >=120 且 过去 20 日日均成交额 >=5000 万。"""
    df = df.sort_values(["code", "date"]).copy()
    df["listed_trading_days"] = df.groupby("code").cumcount() + 1
    df["avg_amount_20d"] = df.groupby("code")["amount"].transform(
        lambda s: s.rolling(20, min_periods=20).mean())
    df["pit_eligible"] = ((df["listed_trading_days"] >= C.MIN_LISTED_TRADING_DAYS)
                           & (df["avg_amount_20d"] >= C.MIN_AVG_AMOUNT_20D_YUAN))
    return df


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 原生 ETF 宽表构建器")
    ap.add_argument("--stage", default="all", choices=["all", "panel"])
    ap.add_argument("--codes", default="")
    ap.add_argument("--skip-backfill", action="store_true", help="跳过东财回溯补数（限流期用；缺数只会在审计里如实登记）")
    ap.add_argument("--with-turnover", action="store_true",
                    help="额外从东财取换手率（**会触发 IP 限流**，默认关）")
    args = ap.parse_args(argv)

    C.ensure_dirs()
    universe = C.load_universe()
    log("候选池：%d 只（%s）" % (len(universe),
        ", ".join("%s=%d" % (b, sum(1 for u in universe if u["bucket"] == b))
                  for b in sorted({u["bucket"] for u in universe}))))

    px = load_local_prices()
    codes = {u["code"] for u in universe}
    px = px[px["code"].isin(codes)]
    if args.codes:
        want = {c.strip().zfill(6) for c in args.codes.split(",") if c.strip()}
        px = px[px["code"].isin(want)]
    panel_dates = sorted(px["date"].unique())
    log("面板交易日：%d 天（%s→%s）" % (len(panel_dates), panel_dates[0], panel_dates[-1]))
    df = assemble(universe, panel_dates, args.with_turnover, args.skip_backfill)
    df = add_pit_mask(df)
    out = C.PANEL_CSV
    df.to_csv(out, index=False)
    manifest = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "panel_csv": str(out),
        "panel_md5": md5_of(out),
        "rows": int(len(df)),
        "codes": int(df["code"].nunique()),
        "date_min": str(df["date"].min()),
        "date_max": str(df["date"].max()),
        "universe_size": len(universe),
        "backfilled_from_eastmoney_qfq": list(BACKFILLED),
        "sources": {
            "ohlcv": str(C.LOCAL_PRICE_PANEL),
            "nav": "fund.eastmoney.com/pingzhongdata/<code>.js (Data_netWorthTrend)",
            "shares_sse_daily": "query.sse.com.cn COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
            "shares_szse": "fund.szse.cn ShowReport (snapshot only)",
            "turnover_rate": "eastmoney fund_etf_hist_em" if args.with_turnover else "NOT fetched",
            "close_raw": "sina fund_etf_hist_sina (不复权) —— 见 data/fetch_raw_close.py",
            "premium": ("close_raw(不复权)/nav(单位净值)-1，同日配对；"
                        "🔴 非真 IOPV（历史 IOPV 无公开源）"),
        },
        "pit_masks": {
            "min_listed_trading_days": C.MIN_LISTED_TRADING_DAYS,
            "min_avg_amount_20d_yuan": C.MIN_AVG_AMOUNT_20D_YUAN,
        },
        "coverage": {
            "nav_rate": float(df["nav"].notna().mean()),
            "close_raw_rate": float(df["close_raw"].notna().mean()),
            "premium_proxy_rate": float(df["premium_proxy"].notna().mean()),
            "shares_sse_rate": float(df["shares_sse"].notna().mean()),
            "shares_szse_snapshot_rate": float(df["shares_szse_snapshot"].notna().mean()),
            "pit_eligible_rate": float(df["pit_eligible"].mean()),
        },
        "log_tail": LOG[-40:],
    }
    C.PANEL_MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    log("宽表落盘：%s（%d 行，md5 %s）" % (out, len(df), manifest["panel_md5"][:12]))
    log("覆盖率：nav=%.3f shares_sse=%.3f pit=%.3f"
        % (manifest["coverage"]["nav_rate"], manifest["coverage"]["shares_sse_rate"],
           manifest["coverage"]["pit_eligible_rate"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
