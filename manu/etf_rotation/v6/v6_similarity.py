#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V6 持仓相似度（穿透成分重叠度 ＋ 滚动相关性）—— **V6 闸门的唯一实现**。

🔴 **口径**
* 重叠度 `overlap(A,B) = Σ_i min(w_A,i, w_B,i) / min(Σw_A, Σw_B)`（与 V2 `engine.filters._weight_overlap` **同式**）；
  成分键 = `etf_holdings.csv` 的 `stock_code` **原样**（大写去空格，**不做** qlib instrument 归一）
  ⇒ 天然规避 V2 时代「归一失败 ⇒ 伪成分 ⇒ 伪重叠 1.0」缺陷（2026-12-02 实测 159501×159502）。
* 相关性 `corr{W}(A,B)` = `asof` **及之前**最后 W 个交易日日收益相关系数（`pct_change(fill_method=None)`，
  `min_periods = max(2, W//2)`）；样本不足 / 方差为 0 ⇒ **NaN**（不填 0 ⇒ 不 fail-open）。
* **无未来函数**：先 `date <= asof` 截断，再取窗口。

🔴 **判据**（"高于阈值" = 严格大于，与 V2 `diversity.py` 同）
* `conflict` = `(ready and overlap > ov_thr) or (corr is not None and corr > corr_thr)`
* `unverifiable` = `(not ready) and (corr is None)` ⇒ 新开仓 **fail-closed**（由调用方决定）
"""
from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Iterable, Optional

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V6_DIR = _HERE.parent
if str(_V6_DIR) not in sys.path:
    sys.path.insert(0, str(_V6_DIR))

import config_v6 as C6  # noqa: E402


def _f(x, d=None):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return d
    if not math.isfinite(v):
        return d
    return v


def load_holdings_weight_map(path: Path | str | None = None) -> tuple[dict, dict]:
    """读成分权重表 ⇒ `({etf_code: {stock_code: weight_pct}}, meta)`。

    🔴 **只读**；缺件 ⇒ 返回 `({}, {"available": False, ...})`（**不编数据**；调用方按「不可核验」处理）。
    🔴 成分键用 `stock_code` 原样（大写去空格）⇒ 境外/商品成分也参与重叠度（V2 口径把它们丢了 ⇒ 低估）。
    """
    p = Path(path or C6.ETF_HOLDINGS_CSV)
    meta: dict = {"available": False, "path": str(p), "n_etf": 0,
                  "fetch_dates": [], "n_rows": 0, "reason": ""}
    if not p.is_file():
        meta["reason"] = "成分表不存在"
        return {}, meta
    try:
        df = pd.read_csv(p, dtype={"etf_code": str, "stock_code": str})
    except Exception as exc:  # noqa: BLE001
        meta["reason"] = "成分表读取失败：%r" % (exc,)
        return {}, meta
    need = {"etf_code", "stock_code", "weight_pct"}
    if not need.issubset(set(df.columns)):
        meta["reason"] = "成分表缺列：%s" % sorted(need - set(df.columns))
        return {}, meta
    #: 🔴 NaN 安全：空字段读成 NaN ⇒ astype(str) 会变字面量 "nan" ⇒ 必须先 fillna("")
    df["etf_code"] = df["etf_code"].fillna("").astype(str).str.strip().str.zfill(6)
    df["stock_code"] = df["stock_code"].fillna("").astype(str).str.strip().str.upper()
    df["weight_pct"] = pd.to_numeric(df["weight_pct"], errors="coerce").fillna(0.0)
    #: 🔴 键为空 / 伪键（nan/none/nat）的行丢弃（否则会造出「共享伪成分」⇒ 伪重叠 1.0）
    bad = df["stock_code"].isin({"", "NAN", "NONE", "NAT", "<NA>"}) | (df["stock_code"].str.len() == 0)
    bad = bad | (df["etf_code"].str.len() == 0) | df["etf_code"].isin({"000000", "NAN", "NONE"})
    if bad.any():
        df = df.loc[~bad].copy()
    wmap: dict = {}
    for code, g in df.groupby("etf_code", sort=False):
        wmap[str(code)] = dict(zip(g["stock_code"].tolist(), g["weight_pct"].astype(float).tolist()))
    meta.update({
        "available": True,
        "n_etf": int(len(wmap)),
        "n_rows": int(len(df)),
        "fetch_dates": sorted({str(x) for x in df["fetch_date"].unique()}) if "fetch_date" in df.columns else [],
    })
    return wmap, meta


def weight_overlap(a: dict, b: dict) -> float:
    """`Σ min(w_a,w_b) / min(Σw_a, Σw_b)`（与 V2 同式；任一侧为空 ⇒ 0.0）。"""
    if not a or not b:
        return 0.0
    common = set(a) & set(b)
    if not common:
        return 0.0
    num = sum(min(float(a[s]), float(b[s])) for s in common)
    den = min(sum(float(v) for v in a.values()), sum(float(v) for v in b.values()))
    return float(num / den) if den > 0 else 0.0


class SimilarityProvider:
    """按 `(asof, policy)` 给出两两相似度判据（**只读**，不写任何产物）。"""

    def __init__(self, feat: pd.DataFrame, holdings_path: Path | str | None = None,
                 price_field: str | None = None, corr_window: int | None = None):
        self.price_field = str(price_field or C6.SIMILARITY_PRICE_FIELD)
        self.corr_window = int(corr_window or C6.SIMILARITY_CORR_WINDOW)
        if self.price_field not in feat.columns:
            raise KeyError("🔴 特征表缺价格列 %s ⇒ 相似度算不出来（fail-closed）" % self.price_field)
        px = feat[["date", "code", self.price_field]].copy()
        px["date"] = px["date"].astype(str)
        px["code"] = px["code"].astype(str).str.zfill(6)
        px[self.price_field] = pd.to_numeric(px[self.price_field], errors="coerce")
        self.pivot = (px.pivot_table(index="date", columns="code", values=self.price_field,
                                     aggfunc="last").sort_index())
        self.dates = [str(d) for d in self.pivot.index]
        self.wmap, self.holdings_meta = load_holdings_weight_map(holdings_path)
        self._corr_cache: dict = {}
        self._pair_cache: dict = {}

    # ------------------------------------------------------------------ #
    def codes(self) -> list:
        return [str(c) for c in self.pivot.columns]

    def coverage(self, codes: Iterable[str]) -> dict:
        """成分覆盖诊断（报告披露用）。"""
        cs = [str(c).zfill(6) for c in codes]
        have = [c for c in cs if self.wmap.get(c)]
        miss = [c for c in cs if not self.wmap.get(c)]
        return {"n_codes": len(cs), "n_with_holdings": len(have), "missing": miss,
                "holdings_meta": dict(self.holdings_meta)}

    # ------------------------------------------------------------------ #
    def corr_matrix(self, asof, codes: Iterable[str] | None = None) -> pd.DataFrame:
        """`asof` 及之前最后 W 个交易日日收益相关矩阵（NaN = 算不出来）。"""
        cs = [str(c).zfill(6) for c in (codes if codes is not None else self.codes())]
        key = (str(asof), tuple(cs), self.corr_window, self.price_field)
        if key in self._corr_cache:
            return self._corr_cache[key]
        win = int(self.corr_window)
        out = pd.DataFrame(float("nan"), index=cs, columns=cs)
        if win < 2 or not self.dates:
            self._corr_cache[key] = out
            return out
        sub = self.pivot[self.pivot.index <= str(asof)]
        if len(sub) < 3:
            self._corr_cache[key] = out
            return out
        sub = sub.tail(win + 1)
        rets = sub.pct_change(fill_method=None).iloc[1:]
        if rets.empty:
            self._corr_cache[key] = out
            return out
        rets = rets.reindex(columns=[c for c in cs if c in rets.columns])
        min_obs = max(2, win // 2)
        corr = rets.corr(min_periods=min_obs)
        corr = corr.reindex(index=cs, columns=cs)
        self._corr_cache[key] = corr
        return corr

    # ------------------------------------------------------------------ #
    def overlap_pair(self, a: str, b: str) -> tuple[float, bool]:
        """`(overlap, ready)`；`ready=False` ＝ 成分表里查不到任一侧。"""
        wa = self.wmap.get(str(a).zfill(6)) or {}
        wb = self.wmap.get(str(b).zfill(6)) or {}
        return float(weight_overlap(wa, wb)), bool(wa) and bool(wb)

    def pair(self, a: str, b: str, asof, *, overlap_thresh: float, corr_thresh: float) -> dict:
        """一对的完整判据（**唯一口径**）。"""
        a = str(a).zfill(6)
        b = str(b).zfill(6)
        ov, ready = self.overlap_pair(a, b)
        corr = None
        if a != b:
            cm = self.corr_matrix(asof, [a, b])
            try:
                corr = _f(cm.at[a, b])
            except (KeyError, TypeError, ValueError):
                corr = None
        else:
            corr = 1.0
        reasons: list[str] = []
        conflict = False
        if ready and ov > float(overlap_thresh):
            conflict = True
            reasons.append("穿透成分重叠度 %.2f%% > %.0f%%" % (ov * 100.0, float(overlap_thresh) * 100.0))
        if corr is not None and corr > float(corr_thresh):
            conflict = True
            reasons.append("%d 日相关性 %.3f > %.2f" % (self.corr_window, corr, float(corr_thresh)))
        unverifiable = (not ready) and (corr is None)
        return {
            "a": a, "b": b,
            "weight_overlap": round(float(ov), 6),
            "weight_overlap_ready": bool(ready),
            "corr": None if corr is None else round(float(corr), 6),
            "corr_window": int(self.corr_window),
            "conflict": bool(conflict),
            "conflict_reason": "；".join(reasons),
            "unverifiable": bool(unverifiable),
        }

    def pair_index(self, asof, codes: Iterable[str], *, overlap_thresh: float,
                   corr_thresh: float) -> dict:
        """`{(a,b): pair_dict}`（双向都放；按 `(asof, codes, 阈值)` 缓存）。"""
        cs = []
        seen = set()
        for c in codes:
            k = str(c).zfill(6)
            if k and k not in seen:
                seen.add(k)
                cs.append(k)
        key = (str(asof), tuple(cs), float(overlap_thresh), float(corr_thresh), self.corr_window)
        if key in self._pair_cache:
            return self._pair_cache[key]
        idx: dict = {}
        for i, a in enumerate(cs):
            for b in cs[i + 1:]:
                p = self.pair(a, b, asof, overlap_thresh=overlap_thresh, corr_thresh=corr_thresh)
                idx[(a, b)] = p
                idx[(b, a)] = p
        self._pair_cache[key] = idx
        return idx


__all__ = ["SimilarityProvider", "load_holdings_weight_map", "weight_overlap"]
