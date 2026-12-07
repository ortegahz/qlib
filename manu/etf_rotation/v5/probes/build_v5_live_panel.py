#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 实盘执行卡专用 · 用**刷新后的行情**重建宽表与特征表（**不碰**冻结件）。

🔴 **为什么要独立入口（而不是直接重跑 build_native_etf_panel.py）**
    阶段 5 的开盲验收建立在**冻结的**面板/特征表 md5 上（见 stage5/_pre_unseal_frozen.json）。
    本脚本把 `config_v5` 的四个**路径型**常量在**运行期**重定向到 `<V5_DATASET_ROOT>/live/`，
    ⇒ 冻结面板与冻结特征表**逐字节不变**，阶段 5 结论可继续被复验。

🔴 **live 侧唯一额外的口径处理：缺口段 `shares_sse` 的 PIT 前向填充**
    上交所日频份额 **T+1 披露**（实测 2026-12-04 查询返回 0 行，2026-12-03 有 940 行）。
    若不处理，信号日当天**全部沪市标的**的 `share_chg_5d/20d` 会变成 NaN ⇒ 截面 Rank 填 0.5
    ⇒ **当天彻底丢掉「机构净申赎」这条真 Alpha**（arm0→arm1 已证它贡献 +1.88pp 年化）。
    🔴 正确口径 = **用最新可得值**（PIT）：把 `shares_sse` 在**缺口段**（> 封存日）按 code 前向填充
       ⇒ `share_chg_k` 在信号日等于「最新披露日 vs k 个交易日前」—— 与历史口径一致。
    🔴 **只填缺口段**：封存日及之前**一个字节都不改** ⇒ 历史特征与冻结件完全一致。
    🔴 深市（159xxx）**仍然恒 NaN**（用户拍板，不造假代理）。

用法（服务器端，env ql）：
    python manu/etf_rotation/v5/probes/build_v5_live_panel.py --asof 2026-12-04
退出码：0 = 成功；1 = 失败（fail-closed）。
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

LIVE_DIR = C.V5_DATASET_ROOT / "live"
LIVE_PRICES = LIVE_DIR / "etf_prices_qfq_live.csv"
LIVE_RAW = LIVE_DIR / "etf_raw_close_live.csv"
LIVE_PANEL = LIVE_DIR / "etf_native_panel_live.csv"
LIVE_PANEL_MANIFEST = LIVE_DIR / "etf_native_panel_live.manifest.json"
LIVE_FEATURES = LIVE_DIR / "features" / "features_daily_live.csv"
LIVE_FEATURES_MANIFEST = LIVE_DIR / "features" / "features_daily_live.manifest.json"

LOG: list[str] = []


def log(msg: str) -> None:
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    LOG.append(line)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 实盘执行卡 · 重建 live 宽表与特征表")
    ap.add_argument("--asof", required=True)
    ap.add_argument("--sealed-date", default="2026-11-10",
                    help="封存面板最后一日（该日及之前零改动）")
    ap.add_argument("--skip-features", action="store_true")
    args = ap.parse_args(argv)

    for p in (LIVE_PRICES, LIVE_RAW):
        if not p.is_file():
            log("🔴 缺刷新后的行情：%s（先跑 data/refresh_live_prices.py）" % p)
            return 1

    # ---- 运行期重定向（只改路径，不改任何口径常量）----
    orig = (C.LOCAL_PRICE_PANEL, C.RAW_CLOSE_CSV, C.PANEL_CSV, C.PANEL_MANIFEST)
    C.LOCAL_PRICE_PANEL = LIVE_PRICES
    C.RAW_CLOSE_CSV = LIVE_RAW
    C.PANEL_CSV = LIVE_PANEL
    C.PANEL_MANIFEST = LIVE_PANEL_MANIFEST
    log("路径重定向：LOCAL_PRICE_PANEL=%s" % C.LOCAL_PRICE_PANEL)

    try:
        _data_dir = str(_V5_DIR / "data")
        if _data_dir not in sys.path:
            sys.path.insert(0, _data_dir)
        import build_native_etf_panel as BNP  # noqa: PLC0415  (data/ 不是包 ⇒ 按目录加载)
        rc = BNP.main(["--stage", "all", "--skip-backfill"])
        if rc != 0:
            log("🔴 宽表构建失败 rc=%d" % rc)
            return 1
    finally:
        C.LOCAL_PRICE_PANEL, C.RAW_CLOSE_CSV, C.PANEL_CSV, C.PANEL_MANIFEST = orig

    # ---- 缺口段 shares_sse 的 PIT 前向填充 ----
    df = pd.read_csv(LIVE_PANEL, dtype={"code": str}, low_memory=False)
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    df = df.sort_values(["code", "date"]).reset_index(drop=True)
    sealed = str(args.sealed_date)
    n_fill = 0
    filled_codes: list[str] = []
    for code, g in df.groupby("code", sort=False):
        idx = g.index
        s = g["shares_sse"].copy()
        ff = s.ffill()
        m = (g["date"] > sealed) & s.isna() & ff.notna()
        if m.any():
            df.loc[idx[m], "shares_sse"] = ff[m].values
            n_fill += int(m.sum())
            filled_codes.append(code)
    # 深市恒 NaN 自证（用户拍板）
    sz = df[df["code"].str.startswith("159")]
    if sz["shares_sse"].notna().any():
        log("🔴 深市 shares_sse 非空 %d 行 —— 违反「深市不造假代理」拍板" % int(sz["shares_sse"].notna().sum()))
        return 1
    df.to_csv(LIVE_PANEL, index=False)
    log("缺口段 shares_sse PIT 前向填充：%d 行 / %d 只（深市恒 NaN 自证通过）"
        % (n_fill, len(filled_codes)))

    man = json.loads(LIVE_PANEL_MANIFEST.read_text())
    man["live_note"] = {
        "sealed_date": sealed,
        "shares_sse_pit_ffill_rows": n_fill,
        "shares_sse_pit_ffill_codes": filled_codes,
        "shares_sse_pit_ffill_reason": (
            "上交所日频份额 T+1 披露（2026-12-04 查询返回 0 行）⇒ 信号日用最新可得值，"
            "否则当天全部沪市标的的 share_chg_* 变 NaN ⇒ 截面 Rank 填 0.5 ⇒ 丢掉机构申赎信号。"
            "只填封存日之后的缺口段，封存日及之前零改动。"),
        "nav_note": "东财 pingzhongdata 的单位净值最新到 2026-12-03（12-04 尚未披露）；"
                    "prem_used 国内取 T-1、QDII 取 T-2 ⇒ 12-04 信号不受影响。",
    }
    man["log_tail"] = (man.get("log_tail") or [])[-30:] + LOG[-20:]
    LIVE_PANEL_MANIFEST.write_text(json.dumps(man, ensure_ascii=False, indent=2))

    if args.skip_features:
        return 0

    from features.build_features import main as feat_main  # noqa: PLC0415
    LIVE_FEATURES.parent.mkdir(parents=True, exist_ok=True)
    rc = feat_main(["--panel", str(LIVE_PANEL), "--out", str(LIVE_FEATURES),
                    "--manifest", str(LIVE_FEATURES_MANIFEST)])
    if rc != 0:
        log("🔴 特征表构建失败 rc=%d" % rc)
        return 1
    log("live 特征表：%s" % LIVE_FEATURES)
    return 0


if __name__ == "__main__":
    sys.exit(main())
