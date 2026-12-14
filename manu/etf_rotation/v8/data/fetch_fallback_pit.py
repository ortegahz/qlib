"""v8 **退市股 PIT 兜底数据**（**只在 `ak` env 跑**）：行业 ＋ 股本。

🔴 背景（2026-12-14 实测）：巨潮 `stock_industry_change_cninfo` / `stock_share_change_cninfo`
对**已退市**标的返回 `total=0` ⇒ 主表 `industry_sw_l1_pit.csv` / `shares_pit.csv` 缺 **594 只**
（＝ 592 只退市股〔BJ 250 / SH 150 / SZ 192〕＋ 2 个指数）。本脚本补两块：

1. **行业** ＝ 申万宏源「个股行业分类变动历史」bulk（`StockClassifyUse_stock.xls`）。
   * 覆盖实测：5,946 只、12,944 行；**594 只缺失标的全覆盖**（含 2 个指数外的 592 只）；
   * 🔴 **只给「主表完全没有」的标的兜底**（`external.py::build_industry_series` 里按 symbol 过滤），
     不改既有 PIT 口径；与巨潮 PIT 在重叠标的的变动日一致率 **80.5%**（旧标准重编日期所致）⇒ 不混用；
   * 🔴 下载：swsresearch.com 证书链**缺中间证书**（GeoTrust G2 TLS CN RSA4096 SHA256 2022 CA1）
     ⇒ 裸 `curl`/akshare 会 SSL 失败；需 `--cacert <系统 CA + 中间证书>` ＋ 浏览器 UA（实测 508 = 反爬）。
     服务器取不到时：在**能验证证书的机器**下载后 `--sw-file` 传入（md5 记进 manifest）。

2. **股本** ＝ 东财「股本结构」`stock_zh_a_gbjg_em`（退市股仍有历史；北交所返回空）。
   * 🔴 **只有变动日、没有公告日** ⇒ 直接当可见日会前视（实测巨潮表里 70.5% 的行「公告日晚于变动日」，
     定期报告类中位滞后 61 天、p95 = 119 天）⇒ **按变动原因加公告滞后**（`announce_lag_days`）才可见；
   * 单位换算：东财「总股本」是**股** ⇒ ÷1e4 转成**万股**（与主表一致）。

用法（服务器 `ak` env，项目根）：
    python manu/etf_rotation/v8/data/fetch_fallback_pit.py --stage swclassify --sw-file <xls 路径>
    python manu/etf_rotation/v8/data/fetch_fallback_pit.py --stage emgbjg --workers 2 --sleep 0.3
    python manu/etf_rotation/v8/data/fetch_fallback_pit.py --stage emgbjg-consolidate
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

DATASET_ROOT = Path("/mnt/data/siping/datasets/manu/etf_rotation/datasets")
EXT_ROOT = DATASET_ROOT / "v8" / "external"
RAW_EM = EXT_ROOT / "raw" / "shares_em"
INSTRUMENTS = DATASET_ROOT / "qlib" / "cn_data" / "instruments" / "all.txt"
PRIMARY_IND = EXT_ROOT / "industry_sw_l1_pit.csv"
PRIMARY_SHARES = EXT_ROOT / "shares_pit.csv"
OUT_IND = EXT_ROOT / "industry_sw_classify_pit.csv"
OUT_SHARES = EXT_ROOT / "shares_em_delisted.csv"
SW_URL = "https://www.swsresearch.com/swindex/pdf/SwClass2021/StockClassifyUse_stock.xls"

SOURCE_IND = "sw_classify_pit_fallback"
SOURCE_SHARES = "em_gbjg_delisted_lagged"


def md5_file(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_json(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def bare(symbol) -> str:
    s = str(symbol).strip().upper()
    if "." in s:
        s = s.split(".")[0]
    if len(s) > 6 and s[:2].isalpha():
        s = s[2:]
    return s.zfill(6)


def announce_lag_days(reason) -> int:
    """变动原因 → **公告滞后天数**（可见日 ＝ 变动日 ＋ 滞后）。

    实测依据（巨潮主表 237,849 行，「公告日 − 变动日」分位）：
      定期报告 p50=61 / p95=119（100% 晚于变动日）⇒ 120；
      可转债转股 / 期权行权 / 其他 p95 ≤ 15 ⇒ 15；
      增发新股上市 / 股份回购 p95 ≤ 5 ⇒ 5；
      限售股份上市 / 转增 / 送股 / 配股 / 股权分置 / A股上市 / 职工股上市 / 激励股份解禁
        （公告**早于**变动日，p95 ≤ 0）⇒ 0；
      未知原因 ⇒ 15（保守）。
    """
    r = str(reason or "")
    if "定期报告" in r:
        return 120
    if any(k in r for k in ("可转债转股", "期权行权", "其他")):
        return 15
    if any(k in r for k in ("增发", "回购")):
        return 5
    if any(k in r for k in ("限售股份上市", "转增", "送股", "配股", "股权分置", "A股上市", "职工股上市", "激励股份解禁", "首发")):
        return 0
    return 15


# ------------------------------------------------------------------ 行业（申万 bulk）
def stage_swclassify(args) -> dict:
    sw = pd.read_excel(args.sw_file, dtype=str)
    sw["symbol"] = sw["股票代码"].map(bare)
    sw["effective_date"] = pd.to_datetime(sw["计入日期"], errors="coerce")
    sw["industry_code"] = sw["行业代码"].astype(str).str.strip()
    sw = sw.dropna(subset=["effective_date"]).sort_values(["symbol", "effective_date"])
    # 行业代码 → industry_l1：优先用**主表里同标准**的 code→名 映射；否则按前缀（先 008003 新标准，再 008018 旧标准）
    pit = pd.read_csv(PRIMARY_IND, dtype=str)
    pit["bare_code"] = pit["industry_code"].astype(str).str.lstrip("S")
    pit["pre"] = pit["bare_code"].str[:2]
    by_code = pit.groupby("bare_code")["industry_l1"].agg(lambda s: s.value_counts().index[0]).to_dict()
    pre_new = pit[pit["standard_code"] == "008003"].groupby("pre")["industry_l1"].agg(lambda s: s.value_counts().index[0]).to_dict()
    pre_old = pit[pit["standard_code"] == "008018"].groupby("pre")["industry_l1"].agg(lambda s: s.value_counts().index[0]).to_dict()
    have = set(pit["symbol"].map(bare))
    ins = pd.read_csv(INSTRUMENTS, sep="\t", header=None, names=["sym", "start", "end"], dtype=str)
    ins["code"] = ins["sym"].map(bare)
    missing = set(ins["code"]) - have

    def resolve(code: str):
        if code in by_code:
            return by_code[code]
        pre = code[:2]
        return pre_new.get(pre) or pre_old.get(pre)

    sw["industry_l1"] = sw["industry_code"].map(resolve)
    n_unresolved = int(sw["industry_l1"].isna().sum())
    out = sw.dropna(subset=["industry_l1"])[["symbol", "effective_date", "industry_code", "industry_l1"]].copy()
    out["source"] = SOURCE_IND
    out["effective_date"] = out["effective_date"].dt.strftime("%Y-%m-%d")
    out.to_csv(OUT_IND, index=False, encoding="utf-8")
    cov = sorted(missing & set(out["symbol"]))
    uncov = sorted(missing - set(out["symbol"]))
    res = {
        "stage": "swclassify",
        "generated_at": time.strftime("%F %T"),
        "source_url": SW_URL,
        "input_file": str(args.sw_file),
        "input_md5": md5_file(Path(args.sw_file)),
        "table": {"path": str(OUT_IND), "rows": int(len(out)), "n_symbols": int(out["symbol"].nunique()), "md5": md5_file(OUT_IND), "source": SOURCE_IND},
        "n_primary_missing": len(missing),
        "n_missing_covered": len(cov),
        "n_missing_not_covered": len(uncov),
        "not_covered_examples": uncov[:15],
        "n_rows_industry_unresolved": n_unresolved,
        "policy": "只给主表完全没有的标的兜底（external.py 按 symbol 过滤）；不覆盖主表既有 PIT 记录",
    }
    atomic_write_json(EXT_ROOT / "sw_classify_manifest.json", res)
    print(json.dumps({k: res[k] for k in ("table", "n_primary_missing", "n_missing_covered", "n_missing_not_covered", "n_rows_industry_unresolved")}, ensure_ascii=False, indent=1), flush=True)
    return res


# ------------------------------------------------------------------ 股本（东财 股本结构）
def _em_targets() -> list[str]:
    """主表缺股本、且**不是北交所**的标的（东财对北交所返回空表）。"""
    prim = pd.read_csv(PRIMARY_SHARES, dtype=str)
    have = set(prim["symbol"].map(bare))
    ins = pd.read_csv(INSTRUMENTS, sep="\t", header=None, names=["sym", "start", "end"], dtype=str)
    ins["code"] = ins["sym"].map(bare)
    miss = sorted(set(ins["code"]) - have)
    return [c for c in miss if not c.startswith(("43", "83", "87", "88", "92"))]


def _fetch_em_one(code: str, retries: int, sleep: float):
    import akshare as ak

    last = None
    for attempt in range(retries + 1):
        try:
            df = ak.stock_zh_a_gbjg_em(symbol=code)
            rows = [] if df is None or len(df) == 0 else [{k: _jsonable(v) for k, v in r.items()} for r in df.to_dict("records")]
            return {"code": code, "fetched_at": time.strftime("%F %T"), "rows": rows}
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(2.0 * (2**attempt))
    raise last


def _jsonable(v):
    """akshare 返回的 `datetime.date` / `Timestamp` / NaN ⇒ JSON 安全值（实测 2026-12-14：直接 dump 会 TypeError）。"""
    import datetime as dt

    if isinstance(v, (dt.date, dt.datetime, pd.Timestamp)):
        return pd.Timestamp(v).strftime("%Y-%m-%d")
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


def stage_emgbjg(args) -> dict:
    RAW_EM.mkdir(parents=True, exist_ok=True)
    codes = _em_targets()
    if args.limit:
        codes = codes[: args.limit]
    todo = [c for c in codes if args.force or not (RAW_EM / f"{c}.json").exists()]
    print(f"[emgbjg] 目标 {len(codes)} 只，待抓 {len(todo)} 只，workers={args.workers}", flush=True)
    t0 = time.time()
    done = {"ok": 0, "empty": 0, "error": 0, "rows": 0}

    def work(code: str):
        try:
            obj = _fetch_em_one(code, args.retries, args.sleep)
            atomic_write_json(RAW_EM / f"{code}.json", obj)
            return obj
        except Exception as exc:  # noqa: BLE001
            with open(EXT_ROOT / "em_gbjg_failures.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"code": code, "ts": time.strftime("%F %T"), "error": f"{type(exc).__name__}: {str(exc)[:200]}"}, ensure_ascii=False) + "\n")
            return None

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        for i, obj in enumerate(ex.map(work, todo), 1):
            if obj is None:
                done["error"] += 1
            else:
                done["ok"] += 1
                done["rows"] += len(obj["rows"])
                if not obj["rows"]:
                    done["empty"] += 1
            if i % 50 == 0 or i == len(todo):
                el = time.time() - t0
                print(f"[emgbjg] {i}/{len(todo)} ok={done['ok']} empty={done['empty']} err={done['error']} rows={done['rows']} | {el:.0f}s", flush=True)
    summary = {"stage": "emgbjg", "n_targets": len(codes), "n_fetched": len(todo), **done, "finished_at": time.strftime("%F %T")}
    atomic_write_json(EXT_ROOT / "run_summary_emgbjg.json", summary)
    return summary


def stage_emgbjg_consolidate(args) -> dict:
    codes = _em_targets()
    rows, missing = [], []
    for code in codes:
        p = RAW_EM / f"{code}.json"
        if not p.exists():
            missing.append(code)
            continue
        obj = json.loads(p.read_text(encoding="utf-8"))
        for r in obj.get("rows", []):
            chg = pd.to_datetime(r.get("变更日期"), errors="coerce")
            total = pd.to_numeric(r.get("总股本"), errors="coerce")
            if pd.isna(chg) or pd.isna(total) or total <= 0:
                continue
            lag = announce_lag_days(r.get("变动原因"))
            vis = chg + pd.Timedelta(days=lag)
            float_sh = pd.to_numeric(r.get("已流通股份"), errors="coerce")
            rows.append(
                {
                    "symbol": code,
                    "公告日期": vis.strftime("%Y-%m-%d"),  # 🔴 可见日 ＝ 变动日 ＋ 公告滞后
                    "变动日期": chg.strftime("%Y-%m-%d"),
                    "总股本": float(total) / 1e4,  # 股 → 万股
                    "已流通股份": (float(float_sh) / 1e4) if pd.notna(float_sh) else float("nan"),
                    "变动原因": str(r.get("变动原因") or ""),
                    "lag_days": lag,
                    "source": SOURCE_SHARES,
                }
            )
    df = pd.DataFrame(rows, columns=["symbol", "公告日期", "变动日期", "总股本", "已流通股份", "变动原因", "lag_days", "source"])
    if len(df):
        df = df.sort_values(["symbol", "公告日期"])
    df.to_csv(OUT_SHARES, index=False, encoding="utf-8")
    res = {
        "stage": "emgbjg-consolidate",
        "generated_at": time.strftime("%F %T"),
        "table": {"path": str(OUT_SHARES), "rows": int(len(df)), "n_symbols": int(df["symbol"].nunique()) if len(df) else 0, "md5": md5_file(OUT_SHARES), "source": SOURCE_SHARES},
        "n_targets": len(codes),
        "n_missing_raw": len(missing),
        "lag_days_distribution": df["lag_days"].value_counts().sort_index().to_dict() if len(df) else {},
        "note": "可见日 = 变动日 + announce_lag_days(变动原因)；单位万股；只给主表缺股本且非北交所的标的兜底",
    }
    atomic_write_json(EXT_ROOT / "em_gbjg_manifest.json", res)
    print(json.dumps({k: res[k] for k in ("table", "n_targets", "n_missing_raw", "lag_days_distribution")}, ensure_ascii=False, indent=1), flush=True)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True, choices=["swclassify", "emgbjg", "emgbjg-consolidate"])
    ap.add_argument("--sw-file", default="", help="申万 StockClassifyUse_stock.xls 本地路径（stage=swclassify 必填）")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--sleep", type=float, default=0.3)
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    EXT_ROOT.mkdir(parents=True, exist_ok=True)
    if args.stage == "swclassify":
        if not args.sw_file:
            raise SystemExit("--sw-file 必填")
        stage_swclassify(args)
    elif args.stage == "emgbjg":
        stage_emgbjg(args)
    else:
        stage_emgbjg_consolidate(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
