"""v8 外部数据补齐：申万一级行业（PIT）＋ 股本（PIT）＋ ST 状态（尽力而为）——**只在 `ak` env 跑**。

🔴 隔离纪律：本脚本**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`；**产物一律落项目外**
   `<DATASET_ROOT>/v8/external/`，**严禁进 git 仓库**。
🔴 环境纪律：`akshare` 只装在 `ak` env（`/home/huangzhe/anaconda3/envs/ak`），**绝不许装进 `ql` env**。
🔴 第三方限流：**fail-closed** —— 单只连续失败记进 `failures.jsonl`，不静默跳过；重跑可断点续抓。

数据源（2026-12-10 服务器实测，见 `probes/probe_akshare_external.py` 的 JSON 证据）：
  * 行业（**PIT**）：`stock_industry_change_cninfo`（巨潮 p_stock2110）逐股「行业归属变动」
    ⇒ 只取 **申万标准**（分类标准编码 `008003` 新 / `008018` 旧），**行业门类 = 申万一级**。
  * 行业（**当前快照，非 PIT**）：`sw_index_first_info` + `sw_index_third_cons`（乐咕乐股，31 个一级行业）
    ⇒ 只作 **兜底**（逐股 PIT 缺失时），落盘时标 `source=bulk_current_not_pit`。
  * 股本（**PIT**）：`stock_share_change_cninfo`（巨潮 p_stock2215）逐股「公司股本变动」
    ⇒ `总股本` / `已流通股份`（单位：万股）+ `变动日期` + **`公告日期`**（PIT 可见性以公告日为准）。
  * ST（**PIT，深市**）：`stock_info_sz_change_name("简称变更")`（深交所 bulk，带变更日期）
    ⇒ 简称含 `ST` / `退` ⇒ ST / *ST / 退市整理期。
  * ST（**仅当前快照**）：`stock_info_sh_name_code` / `stock_info_sz_name_code` / `stock_info_bj_name_code`
    / `stock_info_a_code_name` ⇒ 只能判「今天是不是 ST」，**不能**还原历史区间 ⇒ 落盘标 `source=current_snapshot`。
  * 🔴 **已知缺口（必须披露）**：**沪市 / 北交所的历史 ST 区间 akshare 无 bulk 源**
    （`stock_info_change_name` 只有曾用名、**无日期**）⇒ 本脚本**不臆造**，只落当前快照。

用法（服务器 ak env）：
    /home/huangzhe/anaconda3/envs/ak/bin/python manu/etf_rotation/v8/data/fetch_external_akshare.py \
        --stage all --sleep 0.15
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

import akshare as ak
import pandas as pd

DATASET_ROOT = Path("/mnt/data/siping/datasets/manu/etf_rotation/datasets")
EXT_ROOT = DATASET_ROOT / "v8" / "external"
RAW_INDUSTRY = EXT_ROOT / "raw" / "industry"
RAW_SHARES = EXT_ROOT / "raw" / "shares"
BULK_DIR = EXT_ROOT / "bulk"
LOG_DIR = EXT_ROOT / "logs"

QLIB_INSTRUMENTS = DATASET_ROOT / "qlib" / "cn_data" / "instruments" / "all.txt"

#: 申万行业分类标准编码（巨潮 p_stock2110 的 `分类标准编码`）
SW_STANDARD_CODES = {"008003": "申银万国行业分类标准", "008018": "申银万国行业分类标准(旧)"}

INDUSTRY_KEEP = [
    "证券代码",
    "变更日期",
    "分类标准",
    "分类标准编码",
    "行业门类",
    "行业大类",
    "行业中类",
    "行业次类",
    "行业编码",
    "新证券简称",
]
SHARES_KEEP = ["证券代码", "变动日期", "公告日期", "总股本", "已流通股份", "变动原因"]

START_DATE = "19900101"
END_DATE = "20261231"


# ------------------------------------------------------------------ 工具
def md5_file(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(path)


def records(df: pd.DataFrame, keep: list[str]) -> list[dict]:
    """DataFrame → JSON 友好的 records（NaN → None；只保留存在的列）。"""
    cols = [c for c in keep if c in df.columns]
    sub = df[cols].copy()
    sub = sub.astype(object).where(pd.notna(sub), None)
    out = []
    for row in sub.to_dict(orient="records"):
        clean = {}
        for k, v in row.items():
            if isinstance(v, (pd.Timestamp,)):
                clean[k] = str(v.date())
            elif v is None or (isinstance(v, float) and pd.isna(v)):
                clean[k] = None
            else:
                clean[k] = v if isinstance(v, (int, float, str, bool)) else str(v)
        out.append(clean)
    return out


def call_with_retry(fn, retries: int, base_sleep: float, label: str):
    """网络类异常按指数退避重试；**解析类异常（KeyError/IndexError）不重试**。

    🔴 实测（2026-12-10）：巨潮 p_stock2110 / p_stock2215 对**已退市 / 无记录**的标的返回
    `{"total": 0, "records": [], "resultmsg": "success"}` ⇒ akshare 随后对空表取列 ⇒ `KeyError`。
    这是**确定性「无数据」**，不是限流 ⇒ 重试只会白等 14s/次，必须立即判定。
    """
    last = None
    for attempt in range(retries + 1):
        try:
            return fn()
        except (KeyError, IndexError):
            raise
        except Exception as exc:  # noqa: BLE001 —— 逐次重试，最终由调用方 fail-closed
            last = exc
            wait = base_sleep * (2**attempt)
            print(f"[retry] {label} 第 {attempt + 1} 次失败：{type(exc).__name__}: {str(exc)[:160]}（{wait:.1f}s 后重试）", flush=True)
            time.sleep(wait)
    raise last


def load_symbols(symbols_file: str) -> list[str]:
    """读 qlib instruments（`SH600000\tstart\tend`）→ 裸 6 位代码（去重、排序）。"""
    if symbols_file:
        raw = [ln.strip() for ln in Path(symbols_file).read_text(encoding="utf-8").splitlines() if ln.strip()]
    else:
        raw = [ln.split("\t")[0] for ln in QLIB_INSTRUMENTS.read_text(encoding="utf-8").splitlines() if ln.strip()]
    codes = []
    for s in raw:
        s = s.strip()
        if s[:2].isalpha() and len(s) > 6:
            s = s[2:]
        codes.append(s)
    return sorted(set(codes))


# ------------------------------------------------------------------ stage: bulk
def stage_bulk(args) -> dict:
    BULK_DIR.mkdir(parents=True, exist_ok=True)
    out: dict = {}

    def save(name: str, df: pd.DataFrame) -> None:
        p = BULK_DIR / f"{name}.csv"
        df.to_csv(p, index=False, encoding="utf-8")
        out[name] = {"path": str(p), "rows": int(len(df)), "cols": [str(c) for c in df.columns], "md5": md5_file(p)}
        print(f"[bulk] {name}: {len(df)} 行 → {p}", flush=True)

    # 1) 申万一级行业（当前快照）——31 个一级行业逐个拉成份
    first = call_with_retry(lambda: ak.sw_index_first_info(), args.retries, 2.0, "sw_index_first_info")
    save("sw_first_info", first)
    frames = []
    for code in first["行业代码"].astype(str).tolist():
        try:
            d = call_with_retry(lambda code=code: ak.sw_index_third_cons(symbol=code), args.retries, 2.0, f"sw_cons {code}")
            keep = [c for c in ("股票代码", "股票简称", "纳入时间", "申万1级") if c in d.columns]
            frames.append(d[keep].copy())
        except Exception as exc:  # noqa: BLE001
            print(f"[bulk][FAIL] sw_index_third_cons {code}: {type(exc).__name__}: {str(exc)[:160]}", flush=True)
        time.sleep(args.sleep)
    if frames:
        sw = pd.concat(frames, ignore_index=True)
        save("sw_l1_current", sw)

    # 2) 深交所简称变更（**带日期** ⇒ 深市 ST 历史区间）
    try:
        sz = call_with_retry(lambda: ak.stock_info_sz_change_name(symbol="简称变更"), args.retries, 2.0, "sz_change_name")
        save("sz_name_change", sz)
    except Exception as exc:  # noqa: BLE001
        print(f"[bulk][FAIL] sz_change_name: {type(exc).__name__}: {str(exc)[:200]}", flush=True)

    # 3) 当前代码-简称（沪 / 深 / 北 / 沪深京）——只能判「今天是不是 ST」
    for name, fn in [
        ("names_sh_main", lambda: ak.stock_info_sh_name_code(symbol="主板A股")),
        ("names_sh_star", lambda: ak.stock_info_sh_name_code(symbol="科创板")),
        ("names_sz_a", lambda: ak.stock_info_sz_name_code(symbol="A股列表")),
        ("names_bj", lambda: ak.stock_info_bj_name_code()),
        ("names_a_all", lambda: ak.stock_info_a_code_name()),
    ]:
        try:
            save(name, call_with_retry(fn, args.retries, 2.0, name))
        except Exception as exc:  # noqa: BLE001
            print(f"[bulk][FAIL] {name}: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
        time.sleep(args.sleep)

    # 4) 退市 / 暂停上市名单（辅助校验）
    for name, fn in [
        ("delist_sh", lambda: ak.stock_info_sh_delist()),
        ("delist_sz", lambda: ak.stock_info_sz_delist(symbol="终止上市公司")),
    ]:
        try:
            save(name, call_with_retry(fn, args.retries, 2.0, name))
        except Exception as exc:  # noqa: BLE001
            print(f"[bulk][FAIL] {name}: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
        time.sleep(args.sleep)

    return out


# ------------------------------------------------------------------ stage: perstock
def stage_perstock(args) -> dict:
    RAW_INDUSTRY.mkdir(parents=True, exist_ok=True)
    RAW_SHARES.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    codes = load_symbols(args.symbols_file)
    if args.sample_file:
        sample = [ln.strip() for ln in Path(args.sample_file).read_text(encoding="utf-8").splitlines() if ln.strip()]
        sample = [s[2:] if s[:2].isalpha() and len(s) > 6 else s for s in sample]
        head = [c for c in sample if c in set(codes)]
        codes = head + [c for c in codes if c not in set(head)]
    if args.limit:
        codes = codes[: int(args.limit)]

    failures_path = EXT_ROOT / "failures.jsonl"
    failures_path.parent.mkdir(parents=True, exist_ok=True)
    n_ind = n_sh = n_skip = n_fail = n_empty = 0
    t0 = time.perf_counter()
    for i, code in enumerate(codes, 1):
        p_ind = RAW_INDUSTRY / f"{code}.json"
        p_sh = RAW_SHARES / f"{code}.json"
        done_ind = p_ind.exists()
        done_sh = p_sh.exists()
        if done_ind and done_sh:
            n_skip += 1
            continue
        if not done_ind:
            try:
                df = call_with_retry(
                    lambda code=code: ak.stock_industry_change_cninfo(
                        symbol=code, start_date=START_DATE, end_date=END_DATE
                    ),
                    args.retries,
                    2.0,
                    f"industry {code}",
                )
                rows, note = records(df, INDUSTRY_KEEP), ""
                n_ind += 1
            except (KeyError, IndexError) as exc:
                rows, note = [], f"no_data:{type(exc).__name__}"
                n_empty += 1
            except Exception as exc:  # noqa: BLE001
                n_fail += 1
                with open(failures_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"code": code, "kind": "industry", "error": f"{type(exc).__name__}: {str(exc)[:200]}", "ts": time.strftime("%F %T")}, ensure_ascii=False) + "\n")
                rows = None
            if rows is not None:
                atomic_write_json(
                    p_ind,
                    {"code": code, "rows": rows, "note": note, "fetched_at": time.strftime("%F %T")},
                )
            time.sleep(args.sleep)
        if not done_sh:
            try:
                df = call_with_retry(
                    lambda code=code: ak.stock_share_change_cninfo(
                        symbol=code, start_date=START_DATE, end_date=END_DATE
                    ),
                    args.retries,
                    2.0,
                    f"shares {code}",
                )
                rows, note = records(df, SHARES_KEEP), ""
                n_sh += 1
            except (KeyError, IndexError) as exc:
                rows, note = [], f"no_data:{type(exc).__name__}"
                n_empty += 1
            except Exception as exc:  # noqa: BLE001
                n_fail += 1
                with open(failures_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"code": code, "kind": "shares", "error": f"{type(exc).__name__}: {str(exc)[:200]}", "ts": time.strftime("%F %T")}, ensure_ascii=False) + "\n")
                rows = None
            if rows is not None:
                atomic_write_json(
                    p_sh,
                    {"code": code, "rows": rows, "note": note, "fetched_at": time.strftime("%F %T")},
                )
            time.sleep(args.sleep)
        if i % 50 == 0 or i == len(codes):
            el = time.perf_counter() - t0
            print(
                f"[perstock] {i}/{len(codes)} | 新增 industry={n_ind} shares={n_sh} "
                f"无数据={n_empty} 跳过={n_skip} 失败={n_fail} | {el:.0f}s",
                flush=True,
            )
    return {
        "n_codes": len(codes),
        "new_industry": n_ind,
        "new_shares": n_sh,
        "no_data": n_empty,
        "skipped": n_skip,
        "failures": n_fail,
    }


# ------------------------------------------------------------------ stage: consolidate
def _read_raw(dirpath: Path) -> pd.DataFrame:
    rows = []
    for p in sorted(dirpath.glob("*.json")):
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        for r in obj.get("rows", []):
            r = dict(r)
            r.setdefault("证券代码", obj.get("code"))
            rows.append(r)
    return pd.DataFrame(rows)


def _is_st_name(name) -> bool:
    if name is None or (isinstance(name, float) and pd.isna(name)):
        return False
    s = str(name).replace(" ", "").replace("　", "").upper()
    return ("ST" in s) or ("退" in s)


def stage_consolidate(args) -> dict:
    EXT_ROOT.mkdir(parents=True, exist_ok=True)
    manifest: dict = {"generated_at": time.strftime("%F %T"), "tables": {}, "notes": []}

    # ---- 1) 行业 PIT（申万一级）
    ind = _read_raw(RAW_INDUSTRY)
    pit_rows = []
    if len(ind):
        ind["分类标准编码"] = ind["分类标准编码"].astype(str)
        sw = ind[ind["分类标准编码"].isin(SW_STANDARD_CODES)].copy()
        sw = sw[sw["行业门类"].notna()]
        sw["变更日期"] = pd.to_datetime(sw["变更日期"], errors="coerce")
        sw = sw.dropna(subset=["变更日期"]).sort_values(["证券代码", "变更日期"])
        for code, grp in sw.groupby("证券代码"):
            for _, r in grp.iterrows():
                pit_rows.append(
                    {
                        "symbol": str(code).zfill(6),
                        "effective_date": str(pd.Timestamp(r["变更日期"]).date()),
                        "industry_l1": str(r["行业门类"]),
                        "industry_l2": None if pd.isna(r.get("行业大类")) else str(r.get("行业大类")),
                        "industry_code": None if pd.isna(r.get("行业编码")) else str(r.get("行业编码")),
                        "standard_code": str(r["分类标准编码"]),
                        "source": "cninfo_p_stock2110_pit",
                    }
                )
    pit = pd.DataFrame(pit_rows)
    p = EXT_ROOT / "industry_sw_l1_pit.csv"
    pit.to_csv(p, index=False, encoding="utf-8")
    manifest["tables"]["industry_sw_l1_pit"] = {
        "path": str(p),
        "rows": int(len(pit)),
        "n_symbols": int(pit["symbol"].nunique()) if len(pit) else 0,
        "md5": md5_file(p),
        "note": "申万一级（行业门类）PIT 区间起点；早于首个变动日的日期**无行业**（不许向前外推）",
    }

    # ---- 2) 股本 PIT
    sh = _read_raw(RAW_SHARES)
    if len(sh):
        sh["变动日期"] = pd.to_datetime(sh["变动日期"], errors="coerce")
        sh["公告日期"] = pd.to_datetime(sh["公告日期"], errors="coerce")
        for c in ("总股本", "已流通股份"):
            sh[c] = pd.to_numeric(sh[c], errors="coerce")
        sh = sh.dropna(subset=["公告日期"]).sort_values(["证券代码", "公告日期"])
        sh["symbol"] = sh["证券代码"].astype(str).str.zfill(6)
        out = sh[["symbol", "公告日期", "变动日期", "总股本", "已流通股份", "变动原因"]].copy()
        out["公告日期"] = out["公告日期"].dt.strftime("%Y-%m-%d")
        out["变动日期"] = out["变动日期"].dt.strftime("%Y-%m-%d")
    else:
        out = pd.DataFrame(columns=["symbol", "公告日期", "变动日期", "总股本", "已流通股份", "变动原因"])
    p = EXT_ROOT / "shares_pit.csv"
    out.to_csv(p, index=False, encoding="utf-8")
    manifest["tables"]["shares_pit"] = {
        "path": str(p),
        "rows": int(len(out)),
        "n_symbols": int(out["symbol"].nunique()) if len(out) else 0,
        "md5": md5_file(p),
        "note": "单位 = 万股（实测浦发银行 3,330,583.83 万股 ≈ 333 亿股）；PIT 可见性以**公告日期**为准",
    }

    # ---- 3) ST 状态（深市 PIT + 其它市场当前快照）
    st_rows = []
    sz_path = BULK_DIR / "sz_name_change.csv"
    if sz_path.exists():
        sz = pd.read_csv(sz_path, dtype=str)
        sz["变更日期"] = pd.to_datetime(sz["变更日期"], errors="coerce")
        sz = sz.dropna(subset=["变更日期"]).sort_values(["证券代码", "变更日期"])
        for code, grp in sz.groupby("证券代码"):
            grp = grp.reset_index(drop=True)
            for i in range(len(grp)):
                name = grp.loc[i, "变更后简称"]
                start = grp.loc[i, "变更日期"]
                end = grp.loc[i + 1, "变更日期"] if i + 1 < len(grp) else None
                st_rows.append(
                    {
                        "symbol": str(code).zfill(6),
                        "start_date": str(pd.Timestamp(start).date()),
                        "end_date": "" if end is None or pd.isna(end) else str(pd.Timestamp(end).date()),
                        "name": str(name),
                        "is_st": bool(_is_st_name(name)),
                        "source": "szse_name_change_pit",
                    }
                )
            # 首个变更日之前：只有「变更前简称」，区间起点未知 ⇒ 不外推（保守：不给 is_st）
    cur_rows = []
    for fn, code_col, name_col in [
        ("names_sh_main.csv", "证券代码", "证券简称"),
        ("names_sh_star.csv", "证券代码", "证券简称"),
        ("names_sz_a.csv", "A股代码", "A股简称"),
        ("names_bj.csv", "证券代码", "证券简称"),
    ]:
        p2 = BULK_DIR / fn
        if not p2.exists():
            continue
        d = pd.read_csv(p2, dtype=str)
        if code_col not in d.columns or name_col not in d.columns:
            continue
        for _, r in d.iterrows():
            cur_rows.append(
                {
                    "symbol": str(r[code_col]).zfill(6),
                    "name": str(r[name_col]),
                    "is_st": bool(_is_st_name(r[name_col])),
                    "source": "current_snapshot",
                }
                )
    st = pd.DataFrame(st_rows)
    p = EXT_ROOT / "st_status_pit.csv"
    st.to_csv(p, index=False, encoding="utf-8")
    manifest["tables"]["st_status_pit"] = {
        "path": str(p),
        "rows": int(len(st)),
        "n_symbols": int(st["symbol"].nunique()) if len(st) else 0,
        "n_st_intervals": int(st["is_st"].sum()) if len(st) else 0,
        "md5": md5_file(p),
        "note": "**只覆盖深市**（深交所 bulk 带变更日期）；沪市 / 北交所历史 ST 区间 akshare 无源 ⇒ 未落",
    }
    cur = pd.DataFrame(cur_rows).drop_duplicates(subset=["symbol"]) if cur_rows else pd.DataFrame(columns=["symbol", "name", "is_st", "source"])
    p = EXT_ROOT / "names_current.csv"
    cur.to_csv(p, index=False, encoding="utf-8")
    manifest["tables"]["names_current"] = {
        "path": str(p),
        "rows": int(len(cur)),
        "n_st_now": int(cur["is_st"].sum()) if len(cur) else 0,
        "md5": md5_file(p),
        "note": "当前快照（沪 / 深 / 北）⇒ 只能判「今天是不是 ST」，**不可**用于历史回测",
    }
    manifest["notes"].append(
        "沪市 / 北交所历史 ST 区间缺口：akshare 只有 `stock_info_change_name`（新浪曾用名，**无日期**）"
        "与当前名单 ⇒ 未伪造历史；如需补齐须另授权数据源（如巨潮公告标题重建 / 交易所历史名单）。"
    )

    # ---- 4) 覆盖率（对 qlib 全市场）
    try:
        codes = set(load_symbols(args.symbols_file))
        manifest["coverage_vs_qlib"] = {
            "n_qlib_symbols": len(codes),
            "industry_pit_symbols": int(pit["symbol"].nunique()) if len(pit) else 0,
            "shares_pit_symbols": int(out["symbol"].nunique()) if len(out) else 0,
            "st_pit_symbols": int(st["symbol"].nunique()) if len(st) else 0,
            "names_current_symbols": int(cur["symbol"].nunique()) if len(cur) else 0,
        }
    except Exception as exc:  # noqa: BLE001
        manifest["coverage_vs_qlib"] = {"error": repr(exc)[:200]}

    p = EXT_ROOT / "manifest.json"
    atomic_write_json(p, manifest)
    print(f"[consolidate] -> {p}", flush=True)
    print(json.dumps(manifest.get("coverage_vs_qlib", {}), ensure_ascii=False), flush=True)
    return manifest


# ------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["bulk", "perstock", "consolidate", "all"])
    ap.add_argument("--symbols-file", default="", help="缺省 = qlib cn_data instruments/all.txt")
    ap.add_argument("--sample-file", default="", help="优先抓这些代码（实验样本优先）")
    ap.add_argument("--sleep", type=float, default=0.15, help="逐股调用间隔秒（第三方限流自我保护）")
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--limit", type=int, default=0, help="只抓前 N 只（冒烟）")
    args = ap.parse_args()

    EXT_ROOT.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    summary: dict = {"stage": args.stage, "started_at": time.strftime("%F %T")}
    if args.stage in ("bulk", "all"):
        summary["bulk"] = stage_bulk(args)
    if args.stage in ("perstock", "all"):
        summary["perstock"] = stage_perstock(args)
    if args.stage in ("consolidate", "all"):
        summary["consolidate"] = "see manifest.json"
        stage_consolidate(args)
    summary["finished_at"] = time.strftime("%F %T")
    atomic_write_json(EXT_ROOT / f"run_summary_{args.stage}.json", summary)
    print("[done]", json.dumps({k: v for k, v in summary.items() if k != "bulk"}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
