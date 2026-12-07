#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 4 · P0：取「**不复权**」收盘价（折溢价口径修复的价格侧）。

🔴 **为什么必须有这一步**
    面板的 `close` 是**前复权(qfq)**，而 `nav` 是东财 `Data_netWorthTrend` 的**单位净值**
    ⇒ 两者**不是同一口径** ⇒ `close/nav-1` 在分红/拆分过的标的上系统性失真
    （实测 512800@2018-01-02：qfq close 0.515 / raw close 1.029 ⇒ 比值 0.5005）。
    ⇒ 折溢价必须用 **同日「不复权收盘价 / 单位净值」**；
      动量/波动/MA60 等**继续用 qfq**（不动）。

🔴 **数据源（两个，都不是东财 push2 ⇒ 不撞 IP 限流）**
    ① 新浪不复权：`ak.fund_etf_hist_sina(symbol="sh511260")` ⇒ 列 date/open/high/low/close/volume/amount
       （**不复权**；覆盖 V5 池 44 只）
    ② 服务器本地 RAW 面板：`<DATASET_ROOT>/etf_ext/etf_prices_RAW_UNADJUST_DO_NOT_USE.csv`
       （覆盖 37/44）⇒ **只作逐日交叉校验**（新浪 vs 本地，同日同 code 的 close）

用法（**必须用 ak env** —— ql env 没装 akshare）：
    /home/huangzhe/anaconda3/envs/ak/bin/python manu/etf_rotation/v5/data/fetch_raw_close.py
退出码：0 = 44 只全部取到且交叉校验通过；1 = 有失败/校验不过（**fail-closed**）。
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

#: 🔴 交叉校验判据（两层）：
#:   ① **逐代码比值中位数 ≈ 1**（新浪/本地 RAW 的 close 比值）—— 这是**口径一致性**的强判据：
#:      若新浪给的是 qfq 而本地是 raw，比值会是 0.3~0.7 ⇒ 立刻判红。
#:   ② **逐行相对差 > 1%** 才算不一致（实测两源都是 3 位小数 ⇒ 末位四舍五入会带来 1e-3 级差异，
#:      那是正常的；实测 4305 行里仅 13 行有差异，其中 2 行在本地 RAW 的**最后一天**（抓取当日数据不全））。
CROSS_CHECK_RATIO_LO = 0.98
CROSS_CHECK_RATIO_HI = 1.02
CROSS_CHECK_REL_TOL = 0.01


def log(msg: str) -> None:
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def md5_of(path: Path) -> str:
    import hashlib
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sina_symbol(code: str) -> str:
    """新浪 ETF 代码前缀：**沪市 5xxxxx/6xxxxx ⇒ sh；深市 1xxxxx ⇒ sz**。"""
    c = str(code).zfill(6)
    return ("sh" if c[0] in ("5", "6") else "sz") + c


def _cache_path(code: str) -> Path:
    C.CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    return C.CACHE_ROOT / ("raw_sina_%s.csv" % code)


def fetch_one(code: str, ttl_s: float = 30 * 86400) -> pd.DataFrame:
    """取单只的不复权日线（带缓存；**失败不重试** ⇒ 避免把限流窗口拉长）。"""
    out = _cache_path(code)
    if out.is_file() and (time.time() - out.stat().st_mtime) < ttl_s:
        return pd.read_csv(out, dtype={"code": str})
    try:
        import akshare as ak
    except Exception as exc:
        raise SystemExit("🔴 需要 akshare（**请用 ak env 跑**）：%s" % str(exc)[:140])
    sym = sina_symbol(code)
    try:
        h = ak.fund_etf_hist_sina(symbol=sym)
    except Exception as exc:
        log("  %s(%s) 取数失败：%s" % (code, sym, str(exc)[:110]))
        return pd.DataFrame(columns=["date", "code", "close"])
    if h is None or len(h) == 0:
        log("  %s(%s) 返回空表" % (code, sym))
        return pd.DataFrame(columns=["date", "code", "close"])
    df = h.rename(columns={"日期": "date", "收盘": "close"})[["date", "close"]].copy()
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df["code"] = str(code).zfill(6)
    df = df.dropna(subset=["close"]).drop_duplicates(subset=["date"], keep="last")
    df = df[["date", "code", "close"]].sort_values("date").reset_index(drop=True)
    df.to_csv(out, index=False)
    return df


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 取不复权收盘价（折溢价口径修复 · P0）")
    ap.add_argument("--codes", default="", help="逗号分隔；缺省＝候选池全部")
    ap.add_argument("--force", action="store_true", help="忽略缓存重取")
    args = ap.parse_args(argv)

    C.ensure_dirs()
    universe = C.load_universe()
    codes = [u["code"] for u in universe]
    if args.codes:
        want = {c.strip().zfill(6) for c in args.codes.split(",") if c.strip()}
        codes = [c for c in codes if c in want]
    if args.force:
        for c in codes:
            p = _cache_path(c)
            if p.is_file():
                p.unlink()

    log("目标 %d 只（新浪不复权源）" % len(codes))
    parts, failed, per_code = [], [], {}
    for i, code in enumerate(codes, 1):
        df = fetch_one(code)
        if len(df) == 0:
            failed.append(code)
            per_code[code] = {"rows": 0, "first": None, "last": None}
        else:
            parts.append(df)
            per_code[code] = {"rows": int(len(df)), "first": str(df["date"].iloc[0]),
                               "last": str(df["date"].iloc[-1]),
                               "symbol": sina_symbol(code)}
        if i % 10 == 0 or i == len(codes):
            log("进度 %d/%d（失败 %d）" % (i, len(codes), len(failed)))

    if not parts:
        log("🔴 一只都没取到 ⇒ 中止")
        return 1
    raw = pd.concat(parts, ignore_index=True).sort_values(["code", "date"]).reset_index(drop=True)

    # ---- 交叉校验：新浪 vs 服务器本地 RAW 面板（同日同 code 的 close）----
    cross = {"local_raw_available": False, "n_compared": 0, "max_abs_diff": None,
             "median_abs_diff": None, "n_mismatch": 0, "worst": []}
    if C.RAW_CLOSE_LOCAL.is_file():
        lr = pd.read_csv(C.RAW_CLOSE_LOCAL, dtype={"code": str}, usecols=["date", "code", "close"])
        lr["code"] = lr["code"].astype(str).str.zfill(6)
        lr["date"] = lr["date"].astype(str).str.slice(0, 10)
        lr["close"] = pd.to_numeric(lr["close"], errors="coerce")
        lr = lr[lr["code"].isin(raw["code"].unique())]
        # 🔴 **剔除本地 RAW 的最后一天**：那份文件是 2026-11-18 当天抓的快照，
        #    最后一行是**当日未走完的实时值**（实测 159915 当日 sina 2.328 vs 本地 2.300）
        #    ⇒ 拿它做逐行比对会假红；**逐代码比值判据不受影响**（少数几行不影响中位数）。
        local_last_date = str(lr["date"].max())
        lr_cmp = lr[lr["date"] < local_last_date]
        m = raw.merge(lr_cmp, on=["date", "code"], suffixes=("_sina", "_local"))
        if len(m):
            d = (m["close_sina"] - m["close_local"]).abs()
            rel = d / m["close_local"].abs()
            ratio = m["close_sina"] / m["close_local"].where(m["close_local"] != 0)
            per_code_ratio = ratio.groupby(m["code"]).median()
            bad_codes = per_code_ratio[(per_code_ratio < CROSS_CHECK_RATIO_LO)
                                       | (per_code_ratio > CROSS_CHECK_RATIO_HI)]
            cross = {"local_raw_available": True, "n_compared": int(len(m)),
                     "n_codes_compared": int(m["code"].nunique()),
                     "n_exact_match": int((d <= 1e-9).sum()),
                     "n_within_rounding": int((d <= 0.0011).sum()),
                     "max_abs_diff": float(d.max()), "median_abs_diff": float(d.median()),
                     "max_rel_diff": float(rel.max()),
                     "n_row_mismatch": int((rel > CROSS_CHECK_REL_TOL).sum()),
                     "per_code_median_ratio": {str(k): float(v) for k, v in per_code_ratio.items()},
                     "codes_ratio_out_of_band": {str(k): float(v) for k, v in bad_codes.items()},
                     "rel_tol": CROSS_CHECK_REL_TOL,
                     "local_raw_last_date_excluded": local_last_date,
                     "local_raw_last_date_reason": "本地 RAW 抓取当日快照，末行是未走完的实时值 ⇒ 不参与逐行比对",
                     "ratio_band": [CROSS_CHECK_RATIO_LO, CROSS_CHECK_RATIO_HI],
                     "worst": [{"date": r["date"], "code": r["code"],
                                "sina": float(r["close_sina"]), "local": float(r["close_local"]),
                                "abs_diff": float(abs(r["close_sina"] - r["close_local"])),
                                "rel_diff": float(abs(r["close_sina"] - r["close_local"]) / abs(r["close_local"]))}
                               for _, r in m.assign(_d=d).sort_values("_d", ascending=False).head(5).iterrows()]}
            log("交叉校验：比对 %d 行 / %d 只 / 逐位相同 %d 行 / 末位四舍五入内 %d 行 / 相对差>1%% %d 行"
                % (cross["n_compared"], cross["n_codes_compared"], cross["n_exact_match"],
                   cross["n_within_rounding"], cross["n_row_mismatch"]))
            log("逐代码比值中位数：min %.4f / max %.4f（口径一致应在 1.00 附近）"
                % (min(per_code_ratio), max(per_code_ratio)))
        else:
            cross["note"] = "本地 RAW 与新浪无重叠日期"
    else:
        log("⚠️ 本地 RAW 面板不存在：%s ⇒ 跳过交叉校验" % C.RAW_CLOSE_LOCAL)

    C.V5_DATASET_ROOT.mkdir(parents=True, exist_ok=True)
    raw.to_csv(C.RAW_CLOSE_CSV, index=False)
    manifest = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "source": "sina fund_etf_hist_sina (不复权) + 本地 RAW 面板交叉校验",
        "adjust": "raw(不复权)",
        "out_csv": str(C.RAW_CLOSE_CSV),
        "out_md5": md5_of(C.RAW_CLOSE_CSV),
        "rows": int(len(raw)),
        "codes": int(raw["code"].nunique()),
        "date_min": str(raw["date"].min()),
        "date_max": str(raw["date"].max()),
        "requested_codes": len(codes),
        "failed_codes": failed,
        "per_code": per_code,
        "cross_check_vs_local_raw": cross,
    }
    C.RAW_CLOSE_MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    log("落盘：%s（%d 行 / %d 只）＋ manifest" % (C.RAW_CLOSE_CSV, len(raw), raw["code"].nunique()))

    if failed:
        log("🔴 失败 %d 只（%s）⇒ fail-closed（rc=1）" % (len(failed), ",".join(failed)))
        return 1
    if cross.get("local_raw_available"):
        if cross.get("n_row_mismatch", 0) > 0:
            log("🔴 交叉校验：%d 行相对差 > %.0f%% ⇒ 口径不一致 ⇒ fail-closed（rc=1）"
                % (cross["n_row_mismatch"], CROSS_CHECK_REL_TOL * 100))
            return 1
        if cross.get("codes_ratio_out_of_band"):
            log("🔴 交叉校验：%d 只的逐代码比值中位数越界 ⇒ 口径不一致 ⇒ fail-closed（rc=1）"
                % len(cross["codes_ratio_out_of_band"]))
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
