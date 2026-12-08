#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 实盘执行卡专用 · 行情**增量刷新**（把 V5 面板从封存日补到最新交易日）。

🔴 **为什么需要它**
    V5 的 qfq 事实源 `<DATASET_ROOT>/etf_ext_qfq_merged/etf_prices.csv` 是**派生件**，
    其 base 段（封存面板）`date_max = 2026-11-10` ⇒ V5 特征表在 2026-11-11 之后只剩
    7 只东财回溯标的（其余 37 只最后数据日 = 2026-11-10）⇒ **无法出当日执行卡**。
    本脚本只补**缺口段**，**绝不覆盖**既有历史行。

🔴 **数据源（腾讯，绕开东财 push2 限流）**
    `ak.stock_zh_a_hist_tx(symbol=sh|sz+code, adjust="qfq"|"")`
    —— 实测不受东财限流影响；列 `date, open, close, high, low, volume, turnover, amount`。
    🔴 **单位换算**：腾讯 `volume` 单位是**股**，本地面板 `volume` 单位是**手**（实测比值恒 = 100）
       ⇒ 落盘前 **÷100**；`amount` 单位（元）两源一致（实测比值 = 1.0000）。

🔴 **前复权锚点处理（最容易出错的一步，务必读懂）**
    本地面板的 qfq 锚在**封存日 A**（= 该 code 面板最后一日）。前复权定义 ⇒ **t > A 时 qfq_A(t) = raw(t)**。
    若缺口段内发生**除权除息**（实测 510050@2026-12-02、513530@2026-11-16），
    腾讯返回的 qfq 锚在**今天 A'** ⇒ 对 t < 除权日 有 `qfq_A'(t) = qfq_A(t) × F`（F = 该次除权的调整因子）。
    ⇒ 若直接拼接腾讯 qfq，会在除权日造出 **+1.8% 的假跳变**；
      若直接拼 raw，则会在除权日造出 **-1.8% 的假跌幅**。
    🔴 **本脚本的做法（唯一自洽解）**：把该 code 的**全部历史行**（t < 除权日）的
      open/high/low/close **统一乘以 F**，使其与腾讯 qfq 同锚（= 今天），
      再追加缺口段 ⇒ 全序列同锚、无假跳变。
      F 取 `median(qfq_tx(t)/raw_tx(t))`（t < 除权日；3 位小数价格 ⇒ 相对噪声 ~0.005%）。
      🔴 V5 的 qfq 特征（mom_*/rsv_60/realized_vol_20/ma60/vol_price_corr_20）**全部是比值或比值的差**
         ⇒ 统一乘常数 **不改变任何特征值**（尺度不变）；只改变 `close` 的**绝对水平**。

用法（**必须 ak env** —— ql env 没装 akshare）：
    /home/huangzhe/anaconda3/envs/ak/bin/python \
        manu/etf_rotation/v5/data/refresh_live_prices.py --asof 2026-12-04
退出码：0 = 成功且全部校验通过；1 = 有校验失败（fail-closed）。
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402

LOG: list[str] = []

#: 校验判据
RATIO_TOL = 2e-3          #: qfq 源间比值容差（3 位小数价格的舍入噪声）
VOLUME_RATIO = 100.0      #: 腾讯 volume(股) / 本地面板 volume(手)
AMOUNT_RATIO_TOL = 2e-3   #: amount 源间比值容差
EXDIV_RATIO_JUMP = 5e-3   #: qfq/raw 比值在缺口内跳变 > 0.5% ⇒ 判定为缺口内除权
OVERLAP_START = "2026-10-01"

PRICE_COLS = ["date", "code", "open", "high", "low", "close", "volume", "amount"]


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


def tx_symbol(code: str) -> str:
    c = str(code).zfill(6)
    return ("sh" if c[0] in ("5", "6") else "sz") + c


def fetch_tx(code: str, start: str, end: str, adjust: str) -> pd.DataFrame:
    import akshare as ak
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        df = ak.stock_zh_a_hist_tx(symbol=tx_symbol(code), start_date=start,
                                   end_date=end, adjust=adjust)
    if df is None or not len(df):
        return pd.DataFrame()
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    df["code"] = str(code).zfill(6)
    return df


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 实盘执行卡 · 行情增量刷新（腾讯源）")
    ap.add_argument("--asof", required=True, help="目标最新交易日 YYYY-MM-DD")
    ap.add_argument("--out-dir", default="", help="落盘目录（缺省 <V5_DATASET_ROOT>/live）")
    ap.add_argument("--sleep", type=float, default=0.15, help="每次请求间隔秒（限速）")
    args = ap.parse_args(argv)

    asof = str(args.asof)
    out_dir = Path(args.out_dir) if args.out_dir else (C.V5_DATASET_ROOT / "live")
    out_dir.mkdir(parents=True, exist_ok=True)
    C.ensure_dirs()

    universe = C.load_universe()
    codes = [str(u["code"]).zfill(6) for u in universe]
    log("候选池 %d 只；目标最新交易日 %s" % (len(codes), asof))

    # ---------------- 1. 既有事实源 ----------------
    base = pd.read_csv(C.LOCAL_PRICE_PANEL, dtype={"code": str})
    base["code"] = base["code"].astype(str).str.zfill(6)
    base["date"] = pd.to_datetime(base["date"]).dt.strftime("%Y-%m-%d")
    base = base[base["code"].isin(set(codes))].copy()
    base = base[PRICE_COLS].drop_duplicates(subset=["date", "code"], keep="last")
    log("本地 qfq 事实源（44 只子集）：%d 行 / %s→%s"
        % (len(base), base["date"].min(), base["date"].max()))

    # 已在 V5 宽表里的行（含东财回溯的 7 只）⇒ 用它当「已有历史」的事实源
    panel = pd.read_csv(C.PANEL_CSV, dtype={"code": str}, low_memory=False)
    panel["code"] = panel["code"].astype(str).str.zfill(6)
    panel["date"] = pd.to_datetime(panel["date"]).dt.strftime("%Y-%m-%d")
    panel = panel[panel["code"].isin(set(codes))].copy()
    have_panel = panel[PRICE_COLS].drop_duplicates(subset=["date", "code"], keep="last")

    # 🔴 **live 侧回溯行不可当「已有历史」（2026-12-08 修 · 缺陷定性）**
    #    V5 宽表里**晚于封存事实源最后一日**（sealed_date = 本地 qfq 面板 date_max）的行，是
    #    2026-12-04 那次 live 侧东财回溯的产物，其中 asof 行是 **14:08 盘中快照**：
    #      实测 159998 面板 0.840 vs 腾讯收盘 0.833（偏差 0.84%）｜
    #           516970 面板 0.958 vs 腾讯收盘 0.955（偏差 0.31%）
    #    后果有两条：① 污染重叠区源间比值（159998 spread 0.0083 > 5e-3 ⇒ fail-closed 整轮跑不了）；
    #    ② 更糟 —— 盘中价会被当收盘价写进 live 面板（516970 偏差 0.31% < 5e-3 ⇒ 旧判据抓不到，
    #    属**静默错数据**）。原逻辑只在 `hist.max == asof` 时丢 asof 行 ⇒ **asof 一旦晚于宽表最后一日
    #    就整段漏掉**（12-07 那轮就是这么挂的）。
    #    ⇒ 一律丢弃「晚于 sealed_date 的宽表行」，这段缺口全部改由腾讯收盘提供（实测 11-11~12-03
    #      的东财回溯行与腾讯逐日一致，替换不改变数值）。
    sealed_date = str(base["date"].max()) if len(base) else ""
    live_mask = have_panel["date"] > sealed_date if sealed_date else False
    n_live_rows = int(live_mask.sum()) if sealed_date else 0
    live_codes = sorted(set(have_panel.loc[live_mask, "code"])) if n_live_rows else []
    if n_live_rows:
        log("🔴 丢弃 V5 宽表里晚于封存日 %s 的 live 侧回溯行：%d 行 / %d 只 %s"
            "（含 12-04 盘中快照 ⇒ 改由腾讯收盘提供）"
            % (sealed_date, n_live_rows, len(live_codes), live_codes))
        have_panel = have_panel[~live_mask].copy()

    # ---------------- 2. 逐只取腾讯 qfq / raw ----------------
    start = OVERLAP_START.replace("-", "")
    end = asof.replace("-", "")
    tx_qfq: dict[str, pd.DataFrame] = {}
    tx_raw: dict[str, pd.DataFrame] = {}
    failed: list[str] = []
    for i, code in enumerate(codes, 1):
        try:
            q = fetch_tx(code, start, end, "qfq")
            r = fetch_tx(code, start, end, "")
        except Exception as exc:
            failed.append("%s:%s" % (code, str(exc)[:80]))
            log("  ✗ %s 取数失败：%s" % (code, str(exc)[:100]))
            continue
        if not len(q) or not len(r):
            failed.append("%s:empty" % code)
            continue
        tx_qfq[code] = q
        tx_raw[code] = r
        if i % 10 == 0:
            log("  腾讯取数进度 %d/%d" % (i, len(codes)))
        time.sleep(float(args.sleep))
    if failed:
        log("🔴 取数失败 %d 只：%s" % (len(failed), failed[:8]))
        return 1
    log("腾讯取数完成：%d 只" % len(tx_qfq))

    # ---------------- 3. 缺口日期（交易日历取并集）----------------
    cal = pd.read_csv(C.DATASET_ROOT / "etf" / "trade_calendar.csv")
    cal["date"] = pd.to_datetime(cal["date"]).dt.strftime("%Y-%m-%d")
    cal_dates = sorted(set(cal["date"]) & set(next(iter(tx_qfq.values()))["date"]))
    log("交易日历与腾讯日期交集：%d 天（末 %s）" % (len(cal_dates), cal_dates[-1]))

    # ---------------- 4. 逐只：校验 + 锚点处理 + 拼缺口 ----------------
    report: list[dict] = []
    out_parts: list[pd.DataFrame] = []
    raw_new_parts: list[pd.DataFrame] = []
    problems: list[str] = []

    for code in codes:
        q = tx_qfq[code].copy()
        r = tx_raw[code].copy()
        for d in (q, r):
            for col in ("open", "close", "high", "low", "volume", "amount"):
                d[col] = pd.to_numeric(d[col], errors="coerce")
        q = q.sort_values("date").reset_index(drop=True)
        r = r.sort_values("date").reset_index(drop=True)

        # 已有历史（本地面板 ∪ V5 宽表）—— 后者覆盖东财回溯的 7 只
        hist = pd.concat([base[base["code"] == code], have_panel[have_panel["code"] == code]],
                         ignore_index=True)
        hist = hist.drop_duplicates(subset=["date"], keep="last").sort_values("date")
        # 🔴 **盘中快照缺陷**：V5 宽表里 7 只东财回溯标的的 asof 行是**盘中抓取**（实测 14:08）
        #    ⇒ 不是收盘价/成交额（159998@2026-12-04 面板 close 0.840 vs 腾讯收盘 0.833，
        #    amount 5.639e7 vs 6.323e7）⇒ **丢弃该行**，改由腾讯收盘数据提供。
        dropped_asof_row = False
        if str(hist["date"].max()) == asof:
            hist = hist[hist["date"] < asof].copy()
            dropped_asof_row = True
        hist_last = str(hist["date"].max())

        # 缺口 = (hist_last, asof] 的交易日
        gap_dates = [d for d in cal_dates if hist_last < d <= asof]
        ov = hist[hist["date"] >= OVERLAP_START][["date", "close", "volume", "amount"]]
        ov = ov.merge(q[["date", "close"]].rename(columns={"close": "close_tx"}), on="date", how="inner")
        ov = ov.merge(r[["date", "close"]].rename(columns={"close": "close_raw_tx"}), on="date", how="inner")
        if not len(ov):
            problems.append("%s: 重叠区为空" % code)
            continue

        # 单位校验
        ov_tx = q[["date", "volume", "amount"]].merge(
            hist[hist["date"] >= OVERLAP_START][["date", "volume", "amount"]], on="date",
            suffixes=("_tx", "_base"))
        if len(ov_tx):
            vr = float((ov_tx["volume_tx"] / ov_tx["volume_base"]).median())
            ar = float((ov_tx["amount_tx"] / ov_tx["amount_base"]).median())
        else:
            vr, ar = float("nan"), float("nan")
        if not (abs(vr - VOLUME_RATIO) / VOLUME_RATIO < 0.02):
            problems.append("%s: volume 单位比值 %.4f != %.1f" % (code, vr, VOLUME_RATIO))
        if not (abs(ar - 1.0) < AMOUNT_RATIO_TOL):
            problems.append("%s: amount 单位比值 %.6f != 1" % (code, ar))

        # 🔴 缺口内除权检测（**重叠区**比值 = 权威判据）：
        #    重叠区所有日期都早于缺口 ⇒ 若缺口内发生过除权，腾讯 qfq（锚今天）与本地面板
        #    qfq（锚 hist_last）之比会是一个**常数** F != 1。缺口段内部的 qfq/raw 比值只用来
        #    **定位除权日**（披露用），不参与换算 —— 避免「除权日恰好落在缺口首日」时漏判。
        ov["ratio_src"] = ov["close_tx"] / ov["close"]
        src_ratio = float(ov["ratio_src"].median())
        src_spread = float(ov["ratio_src"].max() - ov["ratio_src"].min())
        if abs(src_ratio - 1.0) > EXDIV_RATIO_JUMP:
            factor = src_ratio
            reanchored = True
        else:
            factor = 1.0
            reanchored = False
        if src_spread / max(abs(src_ratio), 1e-9) > 5e-3:
            problems.append("%s: 重叠区源间比值不稳定（spread %.6f）" % (code, src_spread))
        if factor <= 0 or not np.isfinite(factor):
            problems.append("%s: 除权因子异常 %.6f" % (code, factor))
            continue

        # 缺口段内部 qfq/raw 比值（仅用于定位除权日 + 披露）
        rr = q[["date", "close"]].merge(r[["date", "close"]], on="date",
                                        suffixes=("_qfq", "_raw"))
        rr["ratio"] = rr["close_qfq"] / rr["close_raw"]
        gap_rr = rr[rr["date"].isin(set(gap_dates))]
        exdiv_date = None
        if reanchored and len(gap_rr):
            near1 = gap_rr[gap_rr["ratio"] > 1.0 - 1e-6]
            exdiv_date = str(near1["date"].min()) if len(near1) else None

        # 历史重锚：缺口内除权 ⇒ **全部**历史行（都 <= hist_last < 除权日）OHLC 统一乘 factor
        hist_out = hist.copy()
        if reanchored:
            for col in ("open", "high", "low", "close"):
                hist_out[col] = hist_out[col] * factor

        # 缺口行（腾讯 qfq；volume ÷100 换算成「手」）
        gq = q[q["date"].isin(set(gap_dates))].copy()
        gq["volume"] = gq["volume"] / VOLUME_RATIO
        gq = gq[PRICE_COLS]
        out_parts.append(hist_out[PRICE_COLS])
        if len(gq):
            out_parts.append(gq)

        # 缺口段不复权收盘价（折溢价的价格侧）
        gr = r[r["date"].isin(set(gap_dates))][["date", "code", "close"]].rename(
            columns={"close": "close_raw"})
        if len(gr):
            raw_new_parts.append(gr)

        report.append({
            "code": code,
            "hist_last_date": hist_last,
            "dropped_intraday_asof_row": dropped_asof_row,
            "n_hist_rows": int(len(hist)),
            "n_gap_rows": int(len(gq)),
            "gap_first": (gap_dates[0] if gap_dates else None),
            "gap_last": (gap_dates[-1] if gap_dates else None),
            "volume_unit_ratio_tx_over_base": round(vr, 4),
            "amount_unit_ratio_tx_over_base": round(ar, 6),
            "src_qfq_ratio_overlap_median": round(src_ratio, 6),
            "src_qfq_ratio_overlap_spread": round(src_spread, 8),
            "reanchored": bool(reanchored),
            "exdiv_date_in_gap": exdiv_date,
            "reanchor_factor": round(factor, 8),
            "close_tx_last": round(float(q["close"].iloc[-1]), 4),
            "close_raw_tx_last": round(float(r["close"].iloc[-1]), 4),
            "last_date_tx": str(q["date"].iloc[-1]),
        })

    if problems:
        log("🔴 校验失败 %d 项：%s" % (len(problems), problems[:10]))
        return 1

    # ---------------- 5. 落盘 ----------------
    prices = pd.concat(out_parts, ignore_index=True)
    prices = prices.drop_duplicates(subset=["date", "code"], keep="last")
    prices = prices.sort_values(["code", "date"]).reset_index(drop=True)
    p_out = out_dir / "etf_prices_qfq_live.csv"
    prices.to_csv(p_out, index=False)
    log("qfq 面板落盘：%s（%d 行 / %d 只 / %s→%s，md5 %s）"
        % (p_out, len(prices), prices["code"].nunique(), prices["date"].min(),
           prices["date"].max(), md5_of(p_out)[:12]))

    rc = pd.read_csv(C.RAW_CLOSE_CSV, dtype={"code": str})
    rc["code"] = rc["code"].astype(str).str.zfill(6)
    rc["date"] = pd.to_datetime(rc["date"]).dt.strftime("%Y-%m-%d")
    rc = rc[["date", "code", "close"]].rename(columns={"close": "close_raw"})
    rc = rc[rc["code"].isin(set(codes))]
    # 与新浪源交叉校验（缺口段里新浪已有的日期）
    new_raw = pd.concat(raw_new_parts, ignore_index=True) if raw_new_parts else pd.DataFrame(
        columns=["date", "code", "close_raw"])
    if len(new_raw):
        chk = new_raw.merge(rc, on=["date", "code"], suffixes=("_tx", "_sina"))
        if len(chk):
            rel = ((chk["close_raw_tx"] - chk["close_raw_sina"]).abs()
                   / chk["close_raw_sina"].where(chk["close_raw_sina"] > 0))
            n_bad = int((rel > 2e-3).sum())
            log("不复权收盘价交叉校验（腾讯 vs 新浪）：%d 行，最大相对差 %.6f，超差 %d 行"
                % (len(chk), float(rel.max()), n_bad))
            if n_bad:
                problems.append("close_raw 源间不一致 %d 行" % n_bad)
    rc_all = pd.concat([rc, new_raw], ignore_index=True)
    rc_all = rc_all.drop_duplicates(subset=["date", "code"], keep="last")
    rc_all = rc_all.sort_values(["code", "date"]).reset_index(drop=True)
    # 🔴 落盘列名必须是 `close`（`build_native_etf_panel.load_raw_close()` 读 `close` 再改名）
    rc_all = rc_all.rename(columns={"close_raw": "close"})
    r_out = out_dir / "etf_raw_close_live.csv"
    rc_all.to_csv(r_out, index=False)
    log("不复权收盘价落盘：%s（%d 行 / %d 只 / %s→%s，md5 %s）"
        % (r_out, len(rc_all), rc_all["code"].nunique(), rc_all["date"].min(),
           rc_all["date"].max(), md5_of(r_out)[:12]))

    if problems:
        log("🔴 落盘前校验失败：%s" % problems[:10])
        return 1

    manifest = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "asof": asof,
        "source": "akshare.stock_zh_a_hist_tx (腾讯) —— 绕开东财 push2 限流",
        "live_backfill_dropped": {
            "sealed_date": sealed_date,
            "rows": n_live_rows,
            "codes": live_codes,
            "reason": ("V5 宽表里晚于封存日的行是 12-04 live 侧东财回溯产物，其中 asof 行是 14:08 "
                       "盘中快照（159998 0.840 vs 腾讯 0.833；516970 0.958 vs 腾讯 0.955）⇒ "
                       "既会污染重叠区源间比值判据，也会把盘中价当收盘价写进 live 面板 ⇒ 一律丢弃，"
                       "缺口段改由腾讯收盘提供。"),
        },
        "volume_unit_note": "腾讯 volume 单位=股；本地面板单位=手 ⇒ 落盘前 ÷100（实测比值恒 100）",
        "amount_unit_note": "两源 amount 单位一致（元），实测比值 1.0000",
        "reanchor_note": ("缺口内发生除权的 code，其全部历史 OHLC 统一乘以该次除权调整因子 F，"
                          "使其与腾讯 qfq 同锚（= 今天）⇒ 全序列无假跳变。"
                          "V5 的 qfq 特征全部是比值/比值的差 ⇒ 尺度不变，特征值不受影响。"),
        "prices_csv": str(p_out),
        "prices_md5": md5_of(p_out),
        "prices_rows": int(len(prices)),
        "prices_date_min": str(prices["date"].min()),
        "prices_date_max": str(prices["date"].max()),
        "raw_close_csv": str(r_out),
        "raw_close_md5": md5_of(r_out),
        "raw_close_rows": int(len(rc_all)),
        "raw_close_date_max": str(rc_all["date"].max()),
        "per_code": report,
        "log_tail": LOG[-60:],
    }
    m_out = out_dir / "refresh_live_prices.manifest.json"
    m_out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    log("manifest 落盘：%s" % m_out)
    log("完成：%d 只，缺口段合计 %d 行，除权重锚 %d 只"
        % (len(report), sum(x["n_gap_rows"] for x in report),
           sum(1 for x in report if x["exdiv_date_in_gap"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
