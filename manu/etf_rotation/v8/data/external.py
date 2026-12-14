"""v8 外部数据加载与 **PIT 对齐**（行业 / 股本 / ST）。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6`。
🔴 数据来源 = `data/fetch_external_akshare.py`（ak env，akshare）落盘的 **项目外** 目录
   `<DATASET_ROOT>/v8/external/`（**严禁进 git 仓库**）。

口径（**PIT 优先，缺失即 NaN，绝不向前/向后外推**）：
  * 行业：逐股「行业归属变动」里 **申万标准**（008003 新 / 008018 旧）的 `行业门类` ＝ 申万一级；
    某 (date, symbol) 取 **effective_date ≤ date 的最后一条**；早于首条 ⇒ NaN。
    🔴 **退市股兜底（2026-12-14）**：巨潮对已退市标的返回 `total=0` ⇒ 主表缺 594 只；
    用申万「个股行业分类变动历史」bulk（`industry_sw_classify_pit.csv`，`source=sw_classify_pit_fallback`）
    **只给「主表完全没有」的标的兜底**（不改既有 PIT 口径、不混用）。
    兜底（可选，默认开）：乐咕乐股 **当前快照** 的一级行业 ⇒ 落 `source="bulk_current_not_pit"`，
    **必须显式披露**（它是「今天的行业」，用在历史截面上有前视成分）。
  * 股本 / 市值：逐股「公司股本变动」的 `总股本`（**万股**），PIT 可见性以 **`公告日期`** 为准
    （`变动日期` 早于公告日 ⇒ 用公告日才可见）；`log_mktcap = ln(总股本×1e4 × 未复权收盘价)`。
    🔴 **退市股兜底（2026-12-14）**：东财「股本结构」`shares_em_delisted.csv`（只有变动日 ⇒
    `公告日期` ＝ 变动日 ＋ 按原因的公告滞后，见 `fetch_fallback_pit.announce_lag_days`），
    同样**只给主表完全没有的标的**。
  * ST：深交所「简称变更」bulk（带变更日期）⇒ 简称含 `ST` / `退` 的区间；
    🔴 **沪市 / 北交所历史 ST 区间 akshare 无 bulk 源** ⇒ 2026-12-14 起用**巨潮公告标题重建**
    （`st_status_pit_ann.csv`，`source=cninfo_announcement_title_pit`；已用深市 ground truth 验精确率 / 召回率，
    达标才允许使用；深市真值优先、不被覆盖）。

所有函数返回 **与传入 index 同序** 的 Series（缺失 = NaN / False），由调用方决定 fail-closed。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

DEFAULT_EXT_ROOT = "/mnt/data/siping/datasets/manu/etf_rotation/datasets/v8/external"
ENV_EXT_ROOT = "V8_EXTERNAL_ROOT"


def ext_root(root: str | Path | None = None) -> Path:
    return Path(root or os.environ.get(ENV_EXT_ROOT) or DEFAULT_EXT_ROOT)


def bare_code(symbol) -> str:
    """`SH600000` / `600000` / `600000.SH` → `600000`。"""
    s = str(symbol).strip().upper()
    if "." in s:
        s = s.split(".")[0]
    if len(s) > 6 and s[:2].isalpha():
        s = s[2:]
    return s.zfill(6)


def _require(path: Path) -> Path:
    if not path.exists():
        raise FileNotFoundError(f"外部数据缺失（fail-closed）：{path}")
    return path


# ------------------------------------------------------------------ 读盘
def load_industry_pit(root: str | Path | None = None) -> pd.DataFrame:
    p = _require(ext_root(root) / "industry_sw_l1_pit.csv")
    df = pd.read_csv(p, dtype={"symbol": str})
    df["symbol"] = df["symbol"].map(bare_code)
    df["effective_date"] = pd.to_datetime(df["effective_date"], errors="coerce")
    df = df.dropna(subset=["effective_date", "industry_l1"])
    return df.sort_values(["symbol", "effective_date"]).reset_index(drop=True)


def load_industry_bulk(root: str | Path | None = None) -> pd.Series:
    """乐咕乐股 **当前** 申万一级（`股票代码` 形如 `600419.SH`）。"""
    p = ext_root(root) / "bulk" / "sw_l1_current.csv"
    if not p.exists():
        return pd.Series(dtype=object)
    df = pd.read_csv(p, dtype=str)
    if "股票代码" not in df.columns or "申万1级" not in df.columns:
        return pd.Series(dtype=object)
    codes = df["股票代码"].map(bare_code)
    s = pd.Series(df["申万1级"].astype(str).to_numpy(), index=codes.to_numpy())
    return s[~s.index.duplicated(keep="first")]


def load_industry_sw_fallback(root: str | Path | None = None) -> pd.DataFrame:
    """申万「个股行业分类变动历史」兜底表（缺文件 ⇒ 空表，**不 fail-closed**：兜底是可选能力）。"""
    p = ext_root(root) / "industry_sw_classify_pit.csv"
    if not p.exists():
        return pd.DataFrame(columns=["symbol", "effective_date", "industry_l1", "source"])
    df = pd.read_csv(p, dtype={"symbol": str})
    df["symbol"] = df["symbol"].map(bare_code)
    df["effective_date"] = pd.to_datetime(df["effective_date"], errors="coerce")
    df = df.dropna(subset=["effective_date", "industry_l1"])
    return df.sort_values(["symbol", "effective_date"]).reset_index(drop=True)


def load_shares_pit(root: str | Path | None = None) -> pd.DataFrame:
    p = _require(ext_root(root) / "shares_pit.csv")
    df = pd.read_csv(p, dtype={"symbol": str})
    # 🔴 退市股兜底（东财股本结构，可见日＝变动日＋公告滞后）：只给**主表完全没有**的标的
    fb_path = ext_root(root) / "shares_em_delisted.csv"
    if fb_path.exists():
        fb = pd.read_csv(fb_path, dtype={"symbol": str})
        if len(fb):
            fb["symbol"] = fb["symbol"].map(bare_code)
            fb = fb[~fb["symbol"].isin(set(df["symbol"].map(bare_code)))]
            df = pd.concat([df, fb], ignore_index=True)
    # 落盘件用中文列名（与 fetch 阶段同源），这里统一成英文键，避免口径漂移
    df = df.rename(
        columns={c: e for c, e in (("公告日期", "announce_date"), ("变动日期", "change_date")) if c in df.columns}
    )
    for need in ("announce_date",):
        if need not in df.columns:
            raise ValueError(f"shares_pit.csv 缺列 {need}（实际列：{list(df.columns)}）")
    df["symbol"] = df["symbol"].map(bare_code)
    df["announce_date"] = pd.to_datetime(df["announce_date"], errors="coerce")
    df["change_date"] = pd.to_datetime(df["change_date"], errors="coerce")
    for c in ("总股本", "已流通股份"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["announce_date"])
    return df.sort_values(["symbol", "announce_date"]).reset_index(drop=True)


def load_st_pit(root: str | Path | None = None) -> pd.DataFrame:
    p = _require(ext_root(root) / "st_status_pit.csv")
    df = pd.read_csv(p, dtype={"symbol": str})
    df["symbol"] = df["symbol"].map(bare_code)
    # 🔴 沪 / 北历史 ST（巨潮公告标题重建）：**深市真值优先**，只补主表没有的标的
    ann = ext_root(root) / "st_status_pit_ann.csv"
    if ann.exists():
        validation = ext_root(root) / "st_ann_validation.json"
        if not validation.exists():
            raise RuntimeError(f"ST 公告重建表存在但缺少深市校验结果（fail-closed）：{validation}")
        verdict = json.loads(validation.read_text(encoding="utf-8"))
        if verdict.get("pass") is not True:
            raise RuntimeError(f"ST 公告重建表未通过深市 precision/recall 校验（fail-closed）：{validation}")
        a = pd.read_csv(ann, dtype={"symbol": str})
        if len(a):
            a["symbol"] = a["symbol"].map(bare_code)
            a = a[~a["symbol"].isin(set(df["symbol"]))]
            df = pd.concat([df, a], ignore_index=True)
    df["start_date"] = pd.to_datetime(df["start_date"], errors="coerce")
    df["end_date"] = pd.to_datetime(df["end_date"], errors="coerce")
    df["is_st"] = df["is_st"].astype(str).str.lower().isin(["true", "1", "yes"])
    return df.dropna(subset=["start_date"]).reset_index(drop=True)


def load_st_coverage(root: str | Path | None = None) -> set[str]:
    """沪 / 北公告重建的**覆盖标的集合**（raw 抓取成功 ＝ 已覆盖；无 ST 事件 ＝ **已知非 ST**）。

    🔴 为什么需要（2026-12-14 实测）：`st_status_pit_ann.csv` 只落**有 ST 事件**的标的（443 只）；
    若把「表里没有」当成「ST 状态未知」，沪 / 北绝大多数**从未 ST** 的标的会被误判为未知
    （12-11 口径 3,088 只）⇒ 压力测试 `w_unk` 虚高、覆盖率被低估。
    覆盖名单与 `st_ann_validation.json` **同一道 fail-closed 门禁**（缺校验 / `pass != true` ⇒ 抛错）。
    """
    p = ext_root(root) / "st_ann_coverage.csv"
    if not p.exists():
        return set()
    validation = ext_root(root) / "st_ann_validation.json"
    if not validation.exists():
        raise RuntimeError(f"ST 覆盖名单存在但缺少深市校验结果（fail-closed）：{validation}")
    verdict = json.loads(validation.read_text(encoding="utf-8"))
    if verdict.get("pass") is not True:
        raise RuntimeError(f"ST 覆盖名单未通过深市 precision/recall 校验（fail-closed）：{validation}")
    df = pd.read_csv(p, dtype={"symbol": str})
    return {bare_code(s) for s in df["symbol"]}


# ------------------------------------------------------------------ PIT 对齐
def _asof_values(
    index: pd.MultiIndex,
    recs: pd.DataFrame,
    date_col: str,
    value_col: str,
    *,
    symbol_col: str = "symbol",
    fill=np.nan,
) -> np.ndarray:
    """对 `index`（MultiIndex(date, symbol)）逐 symbol 取 `date_col ≤ date` 的最后一条 `value_col`。"""
    out = np.full(len(index), fill, dtype=object if fill is None else float)
    if len(recs) == 0:
        return out
    dates = pd.DatetimeIndex(index.get_level_values("date"))
    bare = np.array([bare_code(s) for s in index.get_level_values("symbol")])
    for code, grp in recs.groupby(symbol_col, sort=False):
        mask = bare == code
        if not mask.any():
            continue
        g = grp.sort_values(date_col)
        d = pd.DatetimeIndex(g[date_col]).values.astype("datetime64[ns]")
        v = g[value_col].to_numpy()
        pos = np.searchsorted(d, dates[mask].values.astype("datetime64[ns]"), side="right") - 1
        ok = pos >= 0
        tmp = np.full(int(mask.sum()), fill, dtype=out.dtype)
        tmp[ok] = v[pos[ok]]
        out[mask] = tmp
    return out


def build_industry_series(
    index: pd.MultiIndex,
    *,
    root: str | Path | None = None,
    allow_bulk_fallback: bool = False,
) -> tuple[pd.Series, pd.Series]:
    """返回 `(industry, source)`，均与 `index` 同序。

    `source` ∈ {`cninfo_pit`, `sw_classify_pit_fallback`, `bulk_current_not_pit`, `missing`}。

    🔴 默认 `allow_bulk_fallback=False`：当前行业快照含前视成分，只能显式 opt-in；
    申万 PIT 兜底不受该开关影响，始终优先于当前快照。
    """
    recs = load_industry_pit(root)
    vals = _asof_values(index, recs, "effective_date", "industry_l1", fill=None)
    have_pit = pd.notna(pd.Series(vals, dtype=object)).to_numpy()
    src = np.where(have_pit, "cninfo_pit", "missing")
    have_sw_fallback = np.zeros(len(index), dtype=bool)
    fb = load_industry_sw_fallback(root)
    if len(fb):  # 🔴 只给「主表完全没有」的标的兜底（不覆盖、不混用既有 PIT）
        fb = fb[~fb["symbol"].isin(set(recs["symbol"].unique()))]
        if len(fb):
            fb_vals = _asof_values(index, fb, "effective_date", "industry_l1", fill=None)
            use_fb = (~have_pit) & pd.notna(pd.Series(fb_vals, dtype=object)).to_numpy()
            vals = np.where(use_fb, fb_vals, vals)
            src = np.where(use_fb, "sw_classify_pit_fallback", src)
            have_sw_fallback = use_fb
    if allow_bulk_fallback:
        bulk = load_industry_bulk(root)
        if len(bulk):
            bare = pd.Index([bare_code(s) for s in index.get_level_values("symbol")])
            fallback = pd.Series(bulk.reindex(bare).to_numpy(), dtype=object)
            have_bulk = fallback.notna().to_numpy()
            # 🔴 PIT 兜底优先于「当前快照」：后者含前视成分，绝不能覆盖已命中的 PIT 兜底。
            use = (~have_pit) & (~have_sw_fallback) & have_bulk
            vals = np.where(use, fallback.to_numpy(), vals)
            src = np.where(use, "bulk_current_not_pit", src)
    ind = pd.Series(vals, index=index, dtype=object)
    ind = ind.where(pd.notna(ind), None)
    return ind, pd.Series(src, index=index, dtype=object)


def build_shares_series(index: pd.MultiIndex, *, root: str | Path | None = None) -> pd.Series:
    """PIT 总股本（**万股**；缺失 = NaN）。"""
    recs = load_shares_pit(root)
    vals = _asof_values(index, recs, "announce_date", "总股本", fill=np.nan)
    return pd.Series(vals.astype(float), index=index)


def build_log_mktcap_series(
    panel: pd.DataFrame,
    *,
    root: str | Path | None = None,
    index: pd.MultiIndex | None = None,
) -> pd.Series:
    """`ln(总股本×1e4 × 未复权收盘价)`；未复权价 = `close / factor`（后复权口径见 config_v8 第 7 节）。"""
    idx = panel.index if index is None else index
    shares = build_shares_series(idx, root=root)
    close = panel["close"].reindex(idx)
    if "factor" in panel.columns:
        fac = panel["factor"].reindex(idx)
        raw = close / fac.where(fac > 0)
    else:
        raw = close
    mktcap = shares * 1e4 * raw
    out = np.log(mktcap.where(mktcap > 0))
    out.name = "log_mktcap"
    return out


def build_st_series(index: pd.MultiIndex, *, root: str | Path | None = None) -> pd.Series:
    """PIT ST / *ST / 退市整理期布尔表（区间 `[start_date, end_date)`；end 缺失 = 至今）。"""
    recs = load_st_pit(root)
    out = np.zeros(len(index), dtype=bool)
    if len(recs) == 0:
        return pd.Series(out, index=index)
    dates = pd.DatetimeIndex(index.get_level_values("date"))
    bare = np.array([bare_code(s) for s in index.get_level_values("symbol")])
    st = recs[recs["is_st"]]
    for code, grp in st.groupby("symbol", sort=False):
        mask = bare == code
        if not mask.any():
            continue
        d = dates[mask]
        hit = np.zeros(int(mask.sum()), dtype=bool)
        for _, r in grp.iterrows():
            end = r["end_date"]
            end = pd.Timestamp.max if pd.isna(end) else pd.Timestamp(end)
            hit |= (d >= pd.Timestamp(r["start_date"])) & (d < end)
        out[mask] = hit
    s = pd.Series(out, index=index)
    s.name = "is_st"
    return s


def coverage_report(index: pd.MultiIndex, *, root: str | Path | None = None) -> dict:
    """外部数据在该 index 上的覆盖率（写进产物，供审计）。"""
    ind, src = build_industry_series(index, root=root)
    shares = build_shares_series(index, root=root)
    st = build_st_series(index, root=root)
    try:
        st_recs = load_st_pit(root)
        st_symbols = set(st_recs["symbol"].unique())
    except FileNotFoundError:
        st_symbols = set()
    ann_path = ext_root(root) / "st_status_pit_ann.csv"
    validation_path = ext_root(root) / "st_ann_validation.json"
    validation = json.loads(validation_path.read_text(encoding="utf-8")) if validation_path.exists() else {}
    ann_covered = load_st_coverage(root) if ann_path.exists() else set()
    bare = pd.Index([bare_code(s) for s in index.get_level_values("symbol")])
    n = max(1, len(index))
    return {
        "n_rows": int(len(index)),
        "n_symbols": int(pd.Index(index.get_level_values("symbol")).nunique()),
        "industry_pit_ratio": float((src == "cninfo_pit").sum() / n),
        "industry_sw_fallback_ratio": float((src == "sw_classify_pit_fallback").sum() / n),
        "industry_bulk_fallback_ratio": float((src == "bulk_current_not_pit").sum() / n),
        "industry_missing_ratio": float((src == "missing").sum() / n),
        "shares_pit_ratio": float(shares.notna().sum() / n),
        "st_source_covered_ratio": float(bare.isin(st_symbols).sum() / n),
        "st_ann_covered_ratio": float(bare.isin(ann_covered).sum() / n),
        "st_known_ratio": float(bare.isin(st_symbols | ann_covered).sum() / n),
        "st_flagged_rows": int(st.sum()),
        "st_ann_enabled": bool(ann_path.exists() and validation.get("pass") is True),
        "st_ann_validation": {
            "n_with_raw": validation.get("n_with_raw"),
            "precision": (validation.get("metrics") or {}).get("precision"),
            "recall": (validation.get("metrics") or {}).get("recall"),
            "pass": validation.get("pass"),
        },
        "st_source_note": (
            "深市真值 + 已通过深市校验的巨潮公告重建表（沪 / 北）；"
            "st_known_ratio 把「重建覆盖名单内但无 ST 事件」计为**已知非 ST**（覆盖名单 = raw 抓取成功的全部沪 / 北标的）"
            if ann_path.exists() and validation.get("pass") is True
            else "仅深市 PIT（深交所简称变更 bulk）；沪市 / 北交所历史 ST 未施加"
        ),
    }
