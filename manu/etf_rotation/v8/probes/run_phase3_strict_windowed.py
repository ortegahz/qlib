"""v8 **窗口化**严格口径跑批：训练侧「按滚动窗口按需读盘」（用户 2026-12-10 第 2 项拍板）。

🔴 隔离纪律：本脚本**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`；产物只落 `/mnt/data`。

为什么需要窗口化（实测口径）：
  * 全市场 `6,178 只 × 6,521 日 = 4,029 万行`；因子矩阵 29 列 ⇒ **≈9.4 GB**，
    再加 `concat` 临时量与中性化输出，整段装配峰值 **>20 GB**；
  * 本脚本把 `(因子, 标签, 辅助列)` **按 symbol 分片落盘**，训练时**只读本折窗口**
    （504 训练 + embargo 7 + 63 测试 = 574 日 ⇒ ≈3,546 万格 ⇒ ≈0.8 GB）⇒ 内存由**窗口**决定。
  * 数值口径与整段内存路径**逐位一致**（因子按 symbol 分片计算、标签前视按面板日期轴、
    标准化与中性化都是**逐日截面**变换）⇒ `--validate-in-memory` 做逐位比对自证。

用法（服务器 ql env）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python \
        manu/etf_rotation/v8/probes/run_phase3_strict_windowed.py \
        --out /mnt/data/siping/runs/etf_rotation_results/v8/phase3_strict_full.json \
        --feat-dir /mnt/data/siping/datasets/manu/etf_rotation/datasets/v8/features_full
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.backtest.engine import BacktestEngine  # noqa: E402
from v8.backtest.metrics import performance_report  # noqa: E402
from v8.config_v8 import (  # noqa: E402
    EMBARGO_DAYS,
    H_DAYS,
    HOLD_BUFFER_RANK,
    INITIAL_CAPITAL,
    PREDICT_DAYS,
    TOP_K,
    TRAIN_DAYS,
    board_of,
)
from v8.data.external import (  # noqa: E402
    bare_code,
    build_industry_series,
    build_log_mktcap_series,
    build_st_series,
    ext_root,
    load_industry_pit,
    load_industry_sw_fallback,
    load_shares_pit,
    load_st_coverage,
    load_st_pit,
)
from v8.data.provider import DataSource, QlibSource  # noqa: E402
from v8.data.universe import build_universe, universe_summary  # noqa: E402
from v8.evaluation.metrics import decile_analysis, ic_statistics  # noqa: E402
from v8.features.chunked import (  # noqa: E402
    DEFAULT_SYMBOL_CHUNK,
    compute_market_return,
    read_features,
    read_meta,
    write_features_chunked,
)
from v8.features.factors import compute_factors, feature_nan_gate  # noqa: E402
from v8.features.label import build_labels, winsorize_mad, zscore  # noqa: E402
from v8.features.neutralize import neutralize  # noqa: E402
from v8.features.split import make_splits  # noqa: E402
from v8.models.bagging import BaggedModel  # noqa: E402
from v8.models.gbdt import GBDTModel  # noqa: E402
from v8.probes.run_phase3_ablation import _jsonable, _res, _write, _yearly, sample_symbols  # noqa: E402
from v8.probes.run_phase3_strict import _is_index_like, _perf_row  # noqa: E402

DEFAULT_OUT = "/mnt/data/siping/runs/etf_rotation_results/v8/phase3_strict_full.json"
DEFAULT_FEAT_DIR = "/mnt/data/siping/datasets/manu/etf_rotation/datasets/v8/features_full"
#: 🔴 2026-12-14 用户拍板（`rules.md §十四.199` 第 2 条 ①）：全量严格口径起点 **S=2012-09-06**
#: （逐日截面厚度体检 T=100 档 ⇒ 46 折）⇒ 写成默认值；严格 embargo 后的 OOS 起止日
#: 以**下一次全量重跑产物**为准，旧基线日期不再当作现役口径。
#: 旧默认 `2000-01-04`（95 折）在 2004-06-30~2011-08-23 有 **334 个 strict fail-closed 日** ⇒ 不可作默认。
DEFAULT_START = "2012-09-06"
DEFAULT_END = "2026-12-01"

# =================================================================== Milestone 0（2026-12-11）
# 只加能力、不改既有口径：warmup 前缀 / 北交所剔除 / PIT 缺口披露 / 尾部惩罚压力测试。

#: 北交所剔除原因码。🔴 **不写进** `v8.data.universe.REASON_CODES`（既有原因码与计数口径不变），
#: 由本探针在 universe/tradable 层施加，并在 `payload.stages.universe.reason_counts` 里单独披露。
REASON_BSE_EXCLUDED = "bse_excluded"

#: 尾部惩罚压力测试默认参数（**披露性**，不改基准回测的 NAV / 指标）
STRESS_DEFAULT_P: float = 0.05
STRESS_DEFAULT_L: float = 0.40
STRESS_DEFAULT_P_GRID: str = "0.02,0.05,0.10"

#: `params` 口径（用户 2026-12-11 拍板：含截距 K+1 = 现有代码行为，**不改 neutralize**）
PARAMS_CONVENTION: str = (
    "含截距 K+1：strict 中性化逐日×逐列的设计矩阵 X = [1, 行业哑变量, log_mktcap]"
    " ⇒ 参数数 = 1 + 行业哑变量数 + 1；fail-closed 闸门按 `n_obs <= n_params` 判定"
    "（口径源 = v8/features/neutralize.py，本轮未改动）"
)

#: Phase 4 交付件清单（缺一即报未完成）
REQUIRED_EXPERIMENTS: tuple[str, ...] = (
    "Exp-1_topk",
    "Exp-2_hold_buffer",
    "Exp-3_optimized_strict",
)
REQUIRED_PERF_KEYS: tuple[str, ...] = (
    "total_return",
    "annual_return",
    "volatility",
    "sharpe",
    "max_drawdown",
    "calmar",
    "final_nav",
)
REQUIRED_EXP_KEYS: tuple[str, ...] = ("fees", "fee_drag", "failures", "summary", "yearly")

_NEVER = np.iinfo(np.int64).max


def resolve_fetch_start(calendar, start, warmup_days: int) -> tuple[pd.Timestamp, int]:
    """面板起点 = `start` 之前 `warmup_days` 个**交易日**（用数据源日历回退）。

    返回 `(fetch_start, warmup_effective)`；`warmup_days <= 0` ⇒ `(start, 0)`（= 现有行为）。
    日历不足 ⇒ 截到日历首日，`warmup_effective < warmup_days` **如实披露**（不静默）。
    """
    n = int(warmup_days)
    start_ts = pd.Timestamp(start)
    if n <= 0:
        return start_ts, 0
    cal = pd.DatetimeIndex(calendar)
    if len(cal) == 0:
        raise ValueError("数据源日历为空：无法回退 warmup")
    pos = int(np.searchsorted(cal.values, np.datetime64(start_ts, "ns"), side="left"))
    lo = max(0, pos - n)
    return pd.Timestamp(cal[lo]), int(pos - lo)


def fold_calendar(panel_dates, start) -> pd.DatetimeIndex:
    """折日历：面板日期里 **≥ start** 的部分 ⇒ warmup 前缀**不进任何折**。"""
    d = pd.DatetimeIndex(sorted(pd.unique(pd.DatetimeIndex(panel_dates))))
    return d[d >= pd.Timestamp(start)]


def exchange_of(symbol) -> str:
    """SH / SZ / BJ / OTHER（v8 标的形如 `SH600000` / `SZ000001` / `BJ430017`）。"""
    s = str(symbol).strip().upper()
    if s[:2] in ("SH", "SZ", "BJ"):
        return s[:2]
    code = bare_code(s)
    if code[:1] == "6":
        return "SH"
    if code[:1] in ("0", "3", "2"):
        return "SZ"
    if code[:2] in ("43", "83", "87", "88", "92"):
        return "BJ"
    return "OTHER"


def _bse_mask(universe: pd.DataFrame) -> tuple[np.ndarray, int]:
    """`(北交所行掩码, 北交所标的数)`；用 `index.levels[1]` 取唯一标的（不逐行跑 `board_of`）。"""
    syms = universe.index.get_level_values("symbol")
    lvl = universe.index.levels[1] if isinstance(universe.index, pd.MultiIndex) else pd.unique(syms)
    bse_syms = {str(s) for s in lvl if board_of(s) == "bse"}
    return np.asarray(syms.isin(bse_syms), dtype=bool), len(bse_syms)


def apply_bse_exclusion(universe: pd.DataFrame) -> dict:
    """在 **universe/tradable 层**把北交所标的置为不可交易（原因码 `bse_excluded`）。

    🔴 只覆盖「剔除前本来可交易」的行 ⇒ 其余原因码（未上市 / 退市 / 上市不足 60 日 / 停牌 /
    NaN-OHLC / ST）的计数**一条不变**；北交所行无论原先原因是什么，剔除后都不可交易。
    🔴 **原地修改**（全市场 universe ≈ 2,000 万行，复制一份会白吃内存）。
    """
    mask, n_bse_syms = _bse_mask(universe)
    tradable = universe["tradable"].to_numpy(dtype=bool)
    hit = mask & tradable
    n_hit = int(hit.sum())
    new_reason = universe["reason"].to_numpy().copy()
    new_reason[hit] = REASON_BSE_EXCLUDED
    universe["tradable"] = tradable & ~mask
    universe["reason"] = new_reason
    return {
        "exclude_bse": True,
        "reason_code": REASON_BSE_EXCLUDED,
        "bse_excluded_rows": n_hit,
        "bse_rows_total": int(mask.sum()),
        "bse_symbols": int(n_bse_syms),
        "bse_tradable_before": n_hit,
        "policy": "只覆盖剔除前可交易的北交所行 ⇒ 其余原因码计数不变；北交所行剔除后全部不可交易",
    }


def drop_index_like(symbols) -> tuple[list[str], int]:
    """剔除 cn_data `instruments/all.txt` 里混进的**指数**代码（SH000300 / SZ399300 / SH000852…）。

    🔴 2026-12-14（`rules.md §十四.199` 第 1 条 ⑤）：`board_counts` 必须在剔除**之后**统计
    ⇒ `sum(board_counts.values()) == n_symbols`。旧口径先统计后剔除 ⇒ 6,178 vs 6,172 **差 6 只**
    （实测差的就是这 6 个指数：SH000300 / SH000852 / SH000905 / SH000906 / SH000985 / SZ399300）。
    """
    out = [s for s in symbols if not _is_index_like(s)]
    return out, len(symbols) - len(out)


def board_counts_of(symbols) -> dict[str, int]:
    """板块计数（main / chinext / star / bse）—— 只数**已剔除指数**的标的。"""
    return {b: sum(1 for s in symbols if board_of(s) == b) for b in ("main", "chinext", "star", "bse")}


def allow_current_industry_snapshot(args) -> bool:
    """当前行业快照含前视成分：默认关，只有显式 opt-in 才允许。"""
    return bool(getattr(args, "allow_current_industry_snapshot", False) and not getattr(args, "no_bulk_industry_fallback", False))


def build_stage1_universe(
    src: DataSource,
    panel: pd.DataFrame,
    symbols,
    fetch_start,
    end,
    st_status,
    *,
    exclude_bse: bool,
):
    """阶段 1：可交易池 + 市场收益代理 ⇒ `(universe_candidate, market_ret, bse_info)`。

    🔴 **市场收益代理口径不变**：永远按**剔除北交所之前**的全市场可交易池计算（含北交所行）；
    北交所剔除只作用于**候选池**（训练 / 预测 / 回测）。
    """
    universe = build_universe(_PanelSource(src, panel), symbols, fetch_start, end, st_status=st_status)
    mkt = compute_market_return(panel[["close"]], tradable=universe)
    if exclude_bse:
        info = apply_bse_exclusion(universe)
    else:
        mask, n_bse_syms = _bse_mask(universe)
        info = {
            "exclude_bse": False,
            "reason_code": REASON_BSE_EXCLUDED,
            "bse_excluded_rows": 0,
            "bse_rows_total": int(mask.sum()),
            "bse_symbols": int(n_bse_syms),
            "bse_tradable_before": int((mask & universe["tradable"].to_numpy(dtype=bool)).sum()),
            "policy": "--include-bse：候选池保留北交所（市场收益代理与剔除版逐位一致）",
        }
    return universe, mkt, info


def tradable_rows_by_year(universe: pd.DataFrame) -> dict[int, int]:
    """逐日可交易行数 → 按自然年汇总（用 MultiIndex 的 codes/levels，**不复制** 2,000 万行索引）。"""
    if not len(universe):
        return {}
    codes = universe.index.codes[0]
    levels = pd.DatetimeIndex(universe.index.levels[0])
    tr = universe["tradable"].to_numpy(dtype=bool)
    per_date = np.bincount(codes, weights=tr, minlength=len(levels))
    s = pd.Series(per_date, index=levels)
    return {int(y): int(v) for y, v in s.groupby(s.index.year).sum().items()}


def pit_coverage_report(
    dates,
    symbols,
    inst: pd.DataFrame,
    root,
    *,
    tradable_by_year: dict[int, int] | None = None,
) -> dict:
    """PIT 缺口逐年披露（**只读外部表 + 逐标的首次 PIT 日期**，不做 2,000 万行逐行 as-of 对齐）。

    口径与 `v8.data.external._asof_values` **数学等价**：`effective_date/announce_date ≤ date` 即有值
    ⇒ 「该标的首次 PIT 日期 ≤ 当日」⇔ 有 PIT 覆盖（行业表已剔除 `industry_l1` 为空的记录，
    股本表只取 `总股本` 非空的记录）。ST 源覆盖按**标的**判定（与 `external.coverage_report` 同口径）。
    """
    dates = pd.DatetimeIndex(dates)
    syms = [str(s) for s in symbols]
    n_sym = len(syms)
    n_dates = int(len(dates))
    bare = np.array([bare_code(s) for s in syms], dtype=object)

    ind_recs = load_industry_pit(root)
    ind_first = ind_recs.groupby("symbol")["effective_date"].min()
    shr_recs = load_shares_pit(root)
    if "总股本" not in shr_recs.columns:
        raise ValueError(f"shares_pit.csv 缺列 总股本（实际列：{list(shr_recs.columns)}）")
    shr_first = shr_recs[shr_recs["总股本"].notna()].groupby("symbol")["announce_date"].min()
    st_recs = load_st_pit(root)
    st_syms = {str(s) for s in st_recs["symbol"].astype(str).unique()}

    def _first_ns(first: pd.Series) -> np.ndarray:
        v = first.reindex(bare).to_numpy()
        out = np.full(n_sym, _NEVER, dtype=np.int64)
        ok = pd.notna(v)
        if ok.any():
            out[ok] = pd.DatetimeIndex(v[ok]).values.astype("datetime64[ns]").astype(np.int64)
        return out

    ind_f = _first_ns(ind_first)
    shr_f = _first_ns(shr_first)
    # 🔴 2026-12-15 修（缺陷登记见 v8_summary.md §9.9）：退市股行业覆盖率此前**只统计主表**
    # （实测 `delisted.industry_pit_symbol_ratio = 1.17%`），未计申万 PIT 兜底
    # ⇒ 与 `build_industry_series` 的实际口径不一致。兜底**只给主表完全没有的标的**（不覆盖既有 PIT）。
    fb_recs = load_industry_sw_fallback(root)
    if len(fb_recs):
        fb_recs = fb_recs[~fb_recs["symbol"].isin(set(ind_recs["symbol"].unique()))]
        if len(fb_recs):
            fb_first = fb_recs.groupby("symbol")["effective_date"].min()
            ind_f = np.where(ind_f == _NEVER, _first_ns(fb_first), ind_f)
    st_has = np.asarray([str(b) in st_syms for b in bare], dtype=bool)
    ex = np.array([exchange_of(s) for s in syms], dtype=object)

    d_ns = dates.values.astype("datetime64[ns]").astype(np.int64)
    years_out: list[dict] = []
    for year in sorted({int(y) for y in dates.year}):
        sel = np.asarray(dates.year == year, dtype=bool)
        d = d_ns[sel]
        n_days = int(sel.sum())
        n_rows = n_days * n_sym
        ind_rows = int((n_days - np.searchsorted(d, ind_f, side="left")).clip(min=0).sum())
        shr_rows = int((n_days - np.searchsorted(d, shr_f, side="left")).clip(min=0).sum())
        st_rows = int(n_days * int(st_has.sum()))
        row = {
            "year": int(year),
            "n_days": n_days,
            "n_symbols": int(n_sym),
            "n_rows": int(n_rows),
            "industry_pit_ratio": float(ind_rows / n_rows) if n_rows else float("nan"),
            "shares_pit_ratio": float(shr_rows / n_rows) if n_rows else float("nan"),
            "st_pit_ratio": float(st_rows / n_rows) if n_rows else float("nan"),
        }
        if tradable_by_year is not None:
            row["n_tradable_rows"] = int(tradable_by_year.get(int(year), 0))
        years_out.append(row)

    def _block(mask: np.ndarray, extra: dict | None = None) -> dict:
        n = int(mask.sum())
        out = {
            "n_symbols": n,
            "symbol_ratio": float(n / n_sym) if n_sym else float("nan"),
            "n_rows": int(n * n_dates),
            "row_ratio": float(n / n_sym) if n_sym else float("nan"),
        }
        if extra:
            out.update(extra)
        return out

    last_date = pd.Timestamp(dates[-1]) if n_dates else pd.NaT
    inst2 = inst.copy()
    inst2["symbol"] = inst2["symbol"].astype(str)
    inst2 = inst2[inst2["symbol"].isin(set(syms))]
    end_dt = pd.to_datetime(inst2["end_date"], errors="coerce")
    delisted = np.zeros(n_sym, dtype=bool)
    if n_dates and len(inst2):
        del_syms = set(inst2.loc[end_dt < last_date, "symbol"].astype(str))
        delisted = np.asarray([s in del_syms for s in syms], dtype=bool)

    def _sym_cov(mask: np.ndarray) -> dict:
        n = int(mask.sum())
        if n == 0:
            return {
                "industry_pit_symbol_ratio": float("nan"),
                "shares_pit_symbol_ratio": float("nan"),
                "st_pit_symbol_ratio": float("nan"),
            }
        return {
            "industry_pit_symbol_ratio": float((ind_f[mask] != _NEVER).sum() / n),
            "shares_pit_symbol_ratio": float((shr_f[mask] != _NEVER).sum() / n),
            "st_pit_symbol_ratio": float(st_has[mask].sum() / n),
        }

    # 🔴 2026-12-15 修：沪 / 北重建**覆盖名单**内无 ST 事件 ＝ 已知非 ST（与跑批 unknown_bare 同口径），
    # 不得再算进「缺口」（旧口径把「不在 ST 表里」一律算缺口 ⇒ sh_historical_st_gap=2,035 与 unknown_st=13 自相矛盾）。
    ann_covered = load_st_coverage(root)
    covered_mask = (
        np.asarray([str(b) in ann_covered for b in bare], dtype=bool)
        if ann_covered
        else np.zeros(n_sym, dtype=bool)
    )
    st_missing = ~st_has & ~covered_mask
    st_gap = {
        "sh": _block(st_missing & (ex == "SH")),
        "sz": _block(st_missing & (ex == "SZ")),
        "bse": _block(st_missing & (ex == "BJ")),
        "other": _block(st_missing & (ex == "OTHER")),
        "total": _block(st_missing),
    }
    return {
        "n_dates": n_dates,
        "n_symbols": int(n_sym),
        "window": [str(pd.Timestamp(dates[0]).date()) if n_dates else None,
                   str(pd.Timestamp(dates[-1]).date()) if n_dates else None],
        "years": years_out,
        "delisted": _block(delisted, _sym_cov(delisted)),
        "sh_historical_st_gap": st_gap["sh"],
        "st_gap_by_exchange": st_gap,
        "st_source_note": (
            "深市真值 + 已通过深市校验的巨潮公告重建表（沪 / 北）；覆盖名单内无 ST 事件 ＝ 已知非 ST"
            if (ext_root(root) / "st_status_pit_ann.csv").exists()
            else "仅深市 PIT（深交所简称变更 bulk）；沪市 / 北交所历史 ST 无 akshare 源 ⇒ 未施加"
        ),
        "definitions": {
            "n_rows": "面板网格行数 = 当年交易日数 × 标的数（`fetch_reindexed` 补齐后的完整网格）",
            "industry_pit_ratio": "有 PIT 行业的行占比 ⇔ 该标的首次 effective_date ≤ 当日（等价于 _asof_values）；含申万 PIT 兜底（只给主表完全没有的标的）",
            "shares_pit_ratio": "有 PIT 股本的行占比 ⇔ 该标的首次「总股本非空」公告日 ≤ 当日",
            "st_pit_ratio": "ST 源覆盖行占比 = 该标的在 load_st_pit() 合并表（深市真值 + 沪/北重建）里出现过（**按标的判定**）",
            "st_gap": "ST 缺口 = 既不在合并 ST 表、也不在沪/北重建覆盖名单里的标的（与跑批 unknown_bare 同口径）",
            "row_ratio": "面板是完整网格 ⇒ 行占比与标的占比数值相同",
            "delisted": "instruments 的 end_date < 面板末日 ⇒ 视为退市股",
        },
    }


def daily_unknown_weights(positions: pd.DataFrame, nav: pd.Series, unknown_bare: set[str]) -> pd.Series:
    """逐日「ST 状态未知（无 PIT ST 覆盖）」标的的持仓权重 `w_unk_t = Σ market_value / nav_t`。"""
    nav = pd.Series(nav, dtype=float)
    w = pd.Series(0.0, index=nav.index, name="w_unk")
    if positions is None or len(positions) == 0 or not len(nav):
        return w
    pos = positions.copy()
    pos["date"] = pd.to_datetime(pos["date"])
    mask = pos["symbol"].astype(str).map(bare_code).isin(set(unknown_bare))
    if not bool(mask.any()):
        return w
    agg = pos.loc[mask].groupby("date")["market_value"].sum()
    w = (agg / nav.reindex(agg.index)).reindex(nav.index).fillna(0.0).clip(lower=0.0, upper=1.0)
    w.name = "w_unk"
    return w


def stress_nav(nav: pd.Series, w_unk: pd.Series, *, p: float, loss: float, h: int) -> pd.Series:
    """压力 NAV = 基准 NAV × Π(1 − w_unk_t · p · L / H)（**日频惩罚**，不改基准序列）。"""
    nav = pd.Series(nav, dtype=float)
    rate = (pd.Series(w_unk, dtype=float).reindex(nav.index).fillna(0.0) * float(p) * float(loss) / float(h))
    rate = rate.clip(lower=0.0, upper=1.0)
    out = nav * (1.0 - rate).cumprod()
    out.name = "nav_stress"
    return out


def stress_block(
    res,
    base_rep: dict,
    *,
    unknown_bare: set[str],
    p_grid,
    loss: float,
    h: int,
    initial_capital: float,
) -> dict:
    """base vs stress 的费后年化 / 夏普 / MDD / 卡玛（+ 全部 7 项绩效键）。"""
    w = daily_unknown_weights(res.positions, res.nav, unknown_bare)
    base = (base_rep or {}).get("fee_post", {}) or {}
    scenarios: dict[str, dict] = {}
    for p in p_grid:
        sn = stress_nav(res.nav, w, p=p, loss=loss, h=h)
        post = performance_report(sn, initial_capital=initial_capital)["fee_post"]
        scenarios[f"p={float(p):g}"] = {
            "p": float(p),
            "L": float(loss),
            "H": int(h),
            "metrics": {k: post.get(k) for k in REQUIRED_PERF_KEYS},
            "delta_vs_base": {
                k: (
                    None
                    if post.get(k) is None or base.get(k) is None
                    else float(post[k]) - float(base[k])
                )
                for k in ("annual_return", "sharpe", "max_drawdown", "calmar")
            },
        }
    return {
        "w_unk": {
            "n_days": int(len(w)),
            "mean": float(w.mean()) if len(w) else 0.0,
            "max": float(w.max()) if len(w) else 0.0,
            "n_days_positive": int((w > 0).sum()) if len(w) else 0,
        },
        "base": {k: base.get(k) for k in REQUIRED_PERF_KEYS},
        "scenarios": scenarios,
    }


def deliverables_check(payload: dict, *, validate_in_memory: bool) -> dict:
    """Phase 4 交付件齐全性自检（**缺一即报未完成**，不静默）。"""
    missing: list[str] = []
    sig = payload.get("signal", {}) or {}
    if not sig.get("ic_statistics"):
        missing.append("signal.ic_statistics")
    if not sig.get("decile"):
        missing.append("signal.decile")
    for name in REQUIRED_EXPERIMENTS:
        exp = (payload.get("ablation", {}) or {}).get(name)
        if not isinstance(exp, dict) or exp.get("skipped"):
            missing.append(f"ablation.{name}")
            continue
        perf = exp.get("performance", {}) or {}
        for side in ("fee_pre", "fee_post"):
            blk = perf.get(side, {}) or {}
            for k in REQUIRED_PERF_KEYS:
                if k not in blk:
                    missing.append(f"ablation.{name}.performance.{side}.{k}")
        if "annualized_two_sided" not in (exp.get("turnover", {}) or {}):
            missing.append(f"ablation.{name}.turnover.annualized_two_sided")
        for k in REQUIRED_EXP_KEYS:
            if k not in exp:
                missing.append(f"ablation.{name}.{k}")
    if not payload.get("pit_coverage"):
        missing.append("pit_coverage")
    if not payload.get("stress"):
        missing.append("stress")
    if validate_in_memory and not payload.get("validation"):
        missing.append("validation")
    return {
        "complete": not missing,
        "missing": missing,
        "required_experiments": list(REQUIRED_EXPERIMENTS),
        "required_perf_keys": list(REQUIRED_PERF_KEYS),
    }


class _PanelSource(DataSource):
    """把**已补齐**的面板当作 `fetch` 结果喂给 `build_universe`（省掉第二次全市场拉数）。

    🔴 语义等价性：补齐后的面板里「上市前 / 退市后」是 NaN 行 ⇒ `has_row` 恒 True，
    但 `not_listed_yet` / `delisted` / `listed_lt_60d` 三个原因码由 instruments 日期优先判定，
    真正停牌仍由 `nan_ohlc` 命中 ⇒ **可交易口径与原始行版本一致**（实测：上市区间内缺行 = 0）。
    """

    name = "panel_source"

    def __init__(self, src: DataSource, panel: pd.DataFrame):
        self._src = src
        self._panel = panel

    def calendar(self) -> pd.DatetimeIndex:
        return self._src.calendar()

    def instruments(self) -> pd.DataFrame:
        return self._src.instruments()

    def fetch(self, symbols, start, end) -> pd.DataFrame:
        return self._panel


def _fit_predict_fold(X_tr, y_tr, d_tr, X_te, seeds, num_threads):
    bag = BaggedModel(
        lambda seed: GBDTModel(seed=int(seed), num_threads=int(num_threads)),
        seeds=seeds,
    ).fit(X_tr, y_tr, d_tr)
    return pd.Series(np.asarray(bag.predict(X_te), dtype=float).ravel(), index=X_te.index)


def _folds_in_memory(panel, universe, mkt, dates_all, splits, args, root):
    """整段内存路径（用于与窗口化路径**逐位比对**）。"""
    factors = compute_factors(panel, market_ret=mkt)
    ind, _ = build_industry_series(
        factors.index, root=root, allow_bulk_fallback=allow_current_industry_snapshot(args)
    )
    mc = build_log_mktcap_series(panel, root=root, index=factors.index)
    has_ext = (ind.notna() & mc.notna()).to_numpy()
    frame = factors[has_ext]
    neut = neutralize(frame, industry_map=ind[has_ext], log_mktcap=mc[has_ext], mode="strict")
    y_raw = build_labels(panel, h=int(args.h))
    y_std = zscore(winsorize_mad(y_raw))
    idx = neut.index
    date_level = pd.DatetimeIndex(idx.get_level_values("date"))
    tradable = universe["tradable"].reindex(idx).fillna(False).to_numpy(dtype=bool)
    y_raw_al = y_raw.reindex(idx)
    base_ok = tradable & y_raw_al.notna().to_numpy()
    gate_keep, gate_bad = feature_nan_gate(frame, str(args.feature_nan_gate))
    ok = base_ok & gate_keep
    preds: list[pd.Series] = []
    labels: list[pd.Series] = []
    for tr_idx, te_idx in splits:
        tr_dates, te_dates = dates_all[tr_idx], dates_all[te_idx]
        m_tr = ok & np.asarray(date_level.isin(tr_dates), dtype=bool)
        m_te = ok & np.asarray(date_level.isin(te_dates), dtype=bool)
        if str(args.feature_nan_gate) == "assert_only":
            selected = base_ok & gate_bad & np.asarray(date_level.isin(tr_dates) | date_level.isin(te_dates), dtype=bool)
            if selected.any():
                raise ValueError(f"第 {len(preds)} 折入选行含 60 日因子全 NaN：{int(selected.sum())} 行（assert_only）")
        X_tr, X_te = neut[m_tr], neut[m_te]
        preds.append(
            _fit_predict_fold(
                X_tr,
                y_std.reindex(idx)[m_tr],
                date_level[m_tr].to_numpy(),
                X_te,
                tuple(int(s) for s in str(args.seeds).split(",") if s.strip()),
                args.num_threads,
            )
        )
        labels.append(y_raw_al[m_te])
    return preds, labels


def _folds_windowed(feat_dir, dates_all, splits, args, root, payload):
    """窗口化路径：每折只读 `[训练首, 测试末]` 的 `(因子, 标签, 辅助列)`。"""
    preds: list[pd.Series] = []
    labels: list[pd.Series] = []
    seeds = tuple(int(s) for s in str(args.seeds).split(",") if s.strip())
    for k, (tr_idx, te_idx) in enumerate(splits):
        t_f = time.perf_counter()
        tr_dates, te_dates = dates_all[tr_idx], dates_all[te_idx]
        win_start, win_end = pd.Timestamp(tr_dates[0]), pd.Timestamp(te_dates[-1])
        f_win, y_win = read_features(feat_dir, start=win_start, end=win_end)
        m_win = read_meta(feat_dir, start=win_start, end=win_end)
        ind_w, _ = build_industry_series(
            f_win.index, root=root, allow_bulk_fallback=allow_current_industry_snapshot(args)
        )
        mc_w = build_log_mktcap_series(
            m_win[["close", "factor"]], root=root, index=f_win.index
        )
        has_ext = (ind_w.notna() & mc_w.notna()).to_numpy()
        # 🔴 标签标准化必须落在**未剔除**的窗口上（逐日截面 ⇒ 与整段路径逐位一致）
        y_std_w = zscore(winsorize_mad(y_win))
        frame = f_win[has_ext]
        neut = neutralize(frame, industry_map=ind_w[has_ext], log_mktcap=mc_w[has_ext], mode="strict")
        idx = neut.index
        date_level = pd.DatetimeIndex(idx.get_level_values("date"))
        tradable = m_win["tradable"].reindex(idx).fillna(False).to_numpy(dtype=bool)
        y_raw_al = y_win.reindex(idx)
        base_ok = tradable & y_raw_al.notna().to_numpy()
        gate_keep, gate_bad = feature_nan_gate(frame, str(args.feature_nan_gate))
        ok = base_ok & gate_keep
        m_tr = ok & np.asarray(date_level.isin(tr_dates), dtype=bool)
        m_te = ok & np.asarray(date_level.isin(te_dates), dtype=bool)
        if str(args.feature_nan_gate) == "assert_only":
            selected = base_ok & gate_bad & np.asarray(date_level.isin(tr_dates) | date_level.isin(te_dates), dtype=bool)
            if selected.any():
                raise ValueError(f"第 {k} 折入选行含 60 日因子全 NaN：{int(selected.sum())} 行（assert_only）")
        payload["stages"]["walk_forward"]["feature_nan_excluded_rows_fold_sum"] = int(
            payload["stages"]["walk_forward"].get("feature_nan_excluded_rows_fold_sum", 0)
            + int((base_ok & ~gate_keep).sum())
        )
        X_tr, X_te = neut[m_tr], neut[m_te]
        preds.append(_fit_predict_fold(X_tr, y_std_w.reindex(idx)[m_tr], date_level[m_tr].to_numpy(), X_te, seeds, args.num_threads))
        labels.append(y_raw_al[m_te])
        payload["stages"]["walk_forward"]["folds_done"] = k + 1
        print(
            f"[fold {k:03d}] win {win_start.date()}~{win_end.date()} | 窗口 {len(f_win)} 行 → 训练 {len(X_tr)} / 测试 {len(X_te)}"
            f" | {time.perf_counter() - t_f:.1f}s",
            flush=True,
        )
        payload["timing"] = {"elapsed_sec": round(time.perf_counter() - payload["_t_all"], 3)}
        payload["resources"]["after"] = _res()
        _write(Path(args.out), payload)
    return preds, labels


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--feat-dir", default=DEFAULT_FEAT_DIR)
    ap.add_argument("--n-stocks", type=int, default=0, help="0 = 全市场（默认）")
    ap.add_argument("--symbols-file", default="")
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    ap.add_argument("--seed", type=int, default=20261210)
    ap.add_argument("--h", type=int, default=H_DAYS)
    ap.add_argument("--num-threads", type=int, default=8)
    ap.add_argument("--seeds", default="0,1,2,3,4")
    ap.add_argument("--symbol-chunk", type=int, default=DEFAULT_SYMBOL_CHUNK)
    ap.add_argument(
        "--split-mode",
        choices=["walk_forward", "fixed_blocks", "drop_previous_test"],
        default="drop_previous_test",
        help="折几何；🔴 2026-12-14 用户拍板 = drop_previous_test（训练窗不许含上一折测试期，rules.md §十四.199 第 2 条 ③）",
    )
    ap.add_argument(
        "--feature-nan-gate",
        choices=["none", "all_60d", "any", "assert_only"],
        default="all_60d",
        help="特征 NaN 门禁；🔴 2026-12-14 用户拍板 = all_60d（60 日因子全 NaN 的行剔除，§十四.199 第 2 条 ⑤）；"
        "assert_only 实测在真实面板上 fail-closed 抛错（第 0 折 534 行）⇒ 不可作默认",
    )
    ap.add_argument(
        "--same-source-sample",
        action="store_true",
        help="n_stocks 抽样先剔指数与北交所，使其与全量候选池同口径",
    )
    ap.add_argument("--deadline-sec", type=float, default=0.0, help="0 = 不设截止")
    ap.add_argument("--ext-root", default="")
    ap.add_argument(
        "--allow-current-industry-snapshot",
        action="store_true",
        help="显式允许用乐咕乐股**当前**行业快照兜底（含前视成分；默认关）",
    )
    ap.add_argument("--no-bulk-industry-fallback", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--no-st-filter", action="store_true")
    ap.add_argument(
        "--validate-in-memory",
        action="store_true",
        help="小样本校验：同时跑整段内存路径并与窗口化路径**逐位比对**预测分",
    )
    ap.add_argument("--skip-backtest", action="store_true", help="只跑到预测分（校验用）")
    ap.add_argument(
        "--dump-series",
        action="store_true",
        help="把每组的 NAV / NAV_费前 / 逐笔成交落成 CSV，供 `probes/verify_metrics.py` **独立重算**（2026-12-14）",
    )
    ap.add_argument("--dump-dir", default="", help="序列落盘目录；缺省 = <out 去后缀>_series/")
    # ---------------- Milestone 0（2026-12-11）新增开关 ----------------
    ap.add_argument(
        "--warmup-days",
        type=int,
        default=60,
        help="面板从 start 之前 N 个**交易日**开始拉（折日历仍从 start 起）；"
        "🔴 2026-12-14 用户拍板默认 **60**（`rules.md §十四.199` 第 2 条 ⑤）；0 = 关闭 warmup 前缀",
    )
    _bse = ap.add_mutually_exclusive_group()
    _bse.add_argument(
        "--exclude-bse",
        dest="exclude_bse",
        action="store_true",
        default=True,
        help="候选池剔除北交所（**默认开**）；市场收益代理口径不变",
    )
    _bse.add_argument(
        "--include-bse",
        dest="exclude_bse",
        action="store_false",
        help="候选池保留北交所（关闭剔除）",
    )
    ap.add_argument("--stress-p", type=float, default=STRESS_DEFAULT_P, help="尾部惩罚：持有期内发生 ST/退市事件的假设概率")
    ap.add_argument("--stress-l", type=float, default=STRESS_DEFAULT_L, help="尾部惩罚：事件损失幅度")
    ap.add_argument("--stress-h", type=int, default=0, help="尾部惩罚：持有天数 H；0 = 用 --h")
    ap.add_argument("--stress-p-grid", default=STRESS_DEFAULT_P_GRID, help="敏感性：逗号分隔的 p 列表")
    args = ap.parse_args()

    out = Path(args.out)
    root = ext_root(args.ext_root or None)
    t_all = time.perf_counter()
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)

    src = QlibSource()
    warmup_n = int(args.warmup_days)
    # 🔴 warmup=0 时**不**碰日历（保持现有行为：连 qlib.init 都不提前触发）
    fetch_start, warmup_eff = resolve_fetch_start(
        src.calendar() if warmup_n > 0 else pd.DatetimeIndex([]), start, warmup_n
    )
    stress_h = int(args.stress_h) if int(args.stress_h) > 0 else int(args.h)
    p_grid = sorted(
        {float(x) for x in str(args.stress_p_grid).split(",") if str(x).strip()} | {float(args.stress_p)}
    )

    inst = src.instruments()
    sample_counts = None
    if args.symbols_file:
        symbols = [
            ln.strip()
            for ln in Path(args.symbols_file).read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
    elif int(args.n_stocks) > 0:
        symbols, sample_counts = sample_symbols(
            inst,
            start,
            end,
            int(args.n_stocks),
            args.seed,
            exclude_bse=bool(args.same_source_sample),
            exclude_index_like=bool(args.same_source_sample),
        )
    else:
        symbols = sorted({str(s) for s in inst["symbol"].astype(str)})
    # 🔴 先剔指数、再统计板块 ⇒ sum(board_counts) == n_symbols（2026-12-14 修「差 6 只」）
    symbols, n_index_like = drop_index_like(symbols)
    board_counts = board_counts_of(symbols)
    print(
        f"[windowed] provider={src.provider_uri} | {start.date()}~{end.date()} | 标的 {len(symbols)} 只 {board_counts}"
        f" | threads={args.num_threads} | feat_dir={args.feat_dir}"
        f" | warmup_days={int(args.warmup_days)}（fetch_start={fetch_start.date()}）"
        f" | exclude_bse={bool(args.exclude_bse)}",
        flush=True,
    )

    payload: dict = {
        "meta": {
            "provider_uri": str(src.provider_uri),
            "start": str(start.date()),
            "end": str(end.date()),
            "fetch_start": str(fetch_start.date()),
            "warmup_days": int(args.warmup_days),
            "warmup_days_effective": int(warmup_eff),
            "warmup_note": "面板从 fetch_start 拉取；折日历 dates_all / splits 仍从 start 起 ⇒ 首折训练窗不含 warmup 行",
            "exclude_bse": bool(args.exclude_bse),
            "params_convention": PARAMS_CONVENTION,
            "n_symbols": len(symbols),
            "board_counts": board_counts,
            "n_index_like_excluded": int(n_index_like),
            "same_source_sample": bool(args.same_source_sample),
            "sample_board_counts": sample_counts if int(args.n_stocks) > 0 else None,
            "split_mode": str(args.split_mode),
            "feature_nan_gate": str(args.feature_nan_gate),
            "seed": args.seed,
            "h_days": int(args.h),
            "top_k": TOP_K,
            "hold_buffer_rank": HOLD_BUFFER_RANK,
            "initial_capital": INITIAL_CAPITAL,
            "train_days": TRAIN_DAYS,
            "predict_days": PREDICT_DAYS,
            "embargo_days": EMBARGO_DAYS,
            "signal_model": "BaggedModel(GBDTModel(huber), seeds)",
            "bagging_seeds": [int(s) for s in str(args.seeds).split(",") if s.strip()],
            "num_threads": args.num_threads,
            "external_root": str(root),
            "current_industry_snapshot_fallback": allow_current_industry_snapshot(args),
            "bulk_industry_fallback": allow_current_industry_snapshot(args),  # 向后兼容字段名
            "st_filter": not args.no_st_filter,
            "windowed": True,
            "symbol_chunk": int(args.symbol_chunk),
            "note": "训练侧按滚动窗口按需读盘；口径与整段内存路径逐位一致（见 validation 段）",
        },
        "resources": {"before": _res()},
        "stages": {},
        "ablation": {},
        "_t_all": t_all,
    }

    # ---------- 阶段 1：面板 + 可交易池 + 市场收益代理 ----------
    t0 = time.perf_counter()
    panel = src.fetch_reindexed(symbols, fetch_start, end)
    t_fetch = time.perf_counter() - t0
    print(f"[stage1] 面板 {len(panel)} 行 × {panel.shape[1]} 列 | {t_fetch:.1f}s", flush=True)
    t0 = time.perf_counter()
    st_sample = None if args.no_st_filter else build_st_series(panel.index, root=root)
    universe, mkt, bse_info = build_stage1_universe(
        src,
        panel,
        symbols,
        fetch_start,
        end,
        st_sample,
        exclude_bse=bool(args.exclude_bse),
    )
    usum = universe_summary(universe)
    usum["reason_counts"] = {**dict(usum.get("reason_counts", {})), REASON_BSE_EXCLUDED: int(bse_info["bse_excluded_rows"])}
    payload["stages"]["universe"] = {
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "fetch_sec": round(t_fetch, 3),
        **{k: v for k, v in usum.items() if k != "st_disclosure"},
        "st_disclosure": usum["st_disclosure"],
        "bse_exclusion": bse_info,
    }
    payload["stages"]["market_return"] = {
        "n_days": int(len(mkt)),
        "mean": float(mkt.mean()),
        "std": float(mkt.std()),
        "definition": "当日**可交易**全市场等权平均收益率（剔除指数；不可交易行不参与均值）",
        "bse_disclosure": "市场收益代理按**剔除北交所之前**的全市场可交易池计算（含北交所行）⇒ 口径不变",
    }
    print(
        f"[stage1] 可交易率={usum['tradable_ratio']:.4f} | 市场收益 {len(mkt)} 日 "
        f"mean={float(mkt.mean()):.6f} std={float(mkt.std()):.6f} | 北交所剔除 {bse_info['bse_excluded_rows']} 行",
        flush=True,
    )

    dates_all = fold_calendar(panel.index.get_level_values("date").unique(), start)
    splits = make_splits(dates_all, str(args.split_mode), TRAIN_DAYS, PREDICT_DAYS, EMBARGO_DAYS)
    payload["stages"]["walk_forward"] = {
        "n_folds": len(splits),
        "folds_done": 0,
        "split_mode": str(args.split_mode),
        "feature_nan_gate": str(args.feature_nan_gate),
        "feature_nan_excluded_rows_fold_sum": 0,
        "train_lengths": sorted({int(len(tr)) for tr, _te in splits}),
    }
    print(
        f"[stage1] 折数 = {len(splits)}（mode={args.split_mode}/train={TRAIN_DAYS}/embargo={EMBARGO_DAYS}/predict={PREDICT_DAYS}"
        f"/nan_gate={args.feature_nan_gate}）",
        flush=True,
    )

    # ---------- 阶段 1b：PIT 缺口逐年披露（退市股 / 沪市历史 ST 缺口单列） ----------
    t0 = time.perf_counter()
    payload["pit_coverage"] = pit_coverage_report(
        dates_all,
        symbols,
        inst,
        root,
        tradable_by_year=tradable_rows_by_year(universe),
    )
    st_symbols = set(load_st_pit(root)["symbol"].astype(str).unique())
    # 🔴 2026-12-14：沪 / 北重建**覆盖名单**内无 ST 事件 ＝ 已知非 ST（不再算「未知」）
    ann_covered = load_st_coverage(root)
    unknown_bare = {bare_code(s) for s in symbols if bare_code(s) not in st_symbols and bare_code(s) not in ann_covered}
    n_ann_covered = len({bare_code(s) for s in symbols} & ann_covered)
    print(
        f"[stage1b] PIT 缺口披露 {len(payload['pit_coverage']['years'])} 年 | "
        f"退市股 {payload['pit_coverage']['delisted']['n_symbols']} 只 | "
        f"沪市 ST 缺口 {payload['pit_coverage']['sh_historical_st_gap']['n_symbols']} 只 | "
        f"ST 状态未知标的 {len(unknown_bare)} 只 | {time.perf_counter() - t0:.1f}s",
        flush=True,
    )

    # ---------- 阶段 2：整段内存路径（仅校验时） ----------
    preds_mem = labels_mem = None
    if args.validate_in_memory:
        t0 = time.perf_counter()
        preds_mem, labels_mem = _folds_in_memory(panel, universe, mkt, dates_all, splits, args, root)
        payload["stages"]["in_memory"] = {"elapsed_sec": round(time.perf_counter() - t0, 3)}
        print(f"[stage2] 整段内存路径完成 {payload['stages']['in_memory']['elapsed_sec']}s", flush=True)

    # ---------- 阶段 3：分片落盘（因子 / 标签 / 辅助列） ----------
    t0 = time.perf_counter()
    meta = pd.DataFrame(
        {
            "close": panel["close"],
            "factor": panel["factor"] if "factor" in panel.columns else 1.0,
            "tradable": universe["tradable"].reindex(panel.index).fillna(False).astype(bool),
        },
        index=panel.index,
    )
    manifest = write_features_chunked(
        panel,
        args.feat_dir,
        h=int(args.h),
        symbol_chunk=int(args.symbol_chunk),
        market_ret=mkt,
        meta=meta,
    )
    payload["stages"]["write_features"] = {
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "n_chunks": int(manifest["n_chunks"]),
        "symbol_chunk": int(manifest["symbol_chunk"]),
        "feat_dir": str(args.feat_dir),
        "meta_columns": ["close", "factor", "tradable"],
    }
    print(
        f"[stage3] 分片落盘 {manifest['n_chunks']} 片 | {payload['stages']['write_features']['elapsed_sec']}s → {args.feat_dir}",
        flush=True,
    )
    del panel, universe, meta

    # ---------- 阶段 4：窗口化训练 ----------
    preds, labels = _folds_windowed(args.feat_dir, dates_all, splits, args, root, payload)
    if not preds:
        payload["ablation"]["_empty"] = "没有样本外预测，无法回测"
        _write(out, {k: v for k, v in payload.items() if k != "_t_all"})
        return 0

    # ---------- 阶段 5：与整段内存路径逐位比对（校验） ----------
    if preds_mem is not None:
        a = pd.concat(preds).sort_index()
        b = pd.concat(preds_mem).sort_index()
        same_index = bool(a.index.equals(b.index))
        diff = float(np.nanmax(np.abs(a.to_numpy() - b.to_numpy()))) if same_index and len(a) else float("nan")
        nan_equal = bool((a.isna().to_numpy() == b.isna().to_numpy()).all()) if same_index else False
        payload["validation"] = {
            "in_memory_rows": int(len(b)),
            "windowed_rows": int(len(a)),
            "index_identical": same_index,
            "max_abs_diff": diff,
            "nan_mask_identical": nan_equal,
            "bitwise_identical": bool(same_index and nan_equal and diff == 0.0),
        }
        print(f"[stage5] 逐位比对：{payload['validation']}", flush=True)

    pred_all = pd.concat(preds)
    y_all = pd.concat(labels)
    d_all = y_all.index.get_level_values("date").to_numpy()
    stats = ic_statistics(pred_all.to_numpy(), y_all.to_numpy(), d_all)
    dec = decile_analysis(pred_all.to_numpy(), y_all.to_numpy(), d_all, n_groups=10)
    payload["signal"] = {
        "model": "gbdt_bagged_strict_windowed",
        "ic_statistics": {k: (None if isinstance(v, float) and np.isnan(v) else v) for k, v in stats.items()},
        "decile": {
            "group_mean_return": {int(i): float(v) for i, v in dec["group_mean_return"].items()},
            "monotonicity": float(dec["monotonicity"]),
            "top_bottom": float(dec["top_bottom"]),
            "n_days": int(dec["n_days"]),
        },
        "n_pred_rows": int(len(pred_all)),
    }
    print(f"[signal] {payload['signal']['ic_statistics']}", flush=True)

    scores = pred_all.unstack(level="symbol").sort_index()
    oos_first, oos_last = scores.index[0], scores.index[-1]
    payload["meta"].update(
        {
            "oos_first": str(pd.Timestamp(oos_first).date()),
            "oos_last": str(pd.Timestamp(oos_last).date()),
            "n_oos_days_with_scores": int(len(scores)),
            "n_pred_rows": int(len(pred_all)),
        }
    )
    _write(out, {k: v for k, v in payload.items() if k != "_t_all"})
    if args.skip_backtest:
        payload["deliverables"] = deliverables_check(payload, validate_in_memory=bool(args.validate_in_memory))
        _write(out, {k: v for k, v in payload.items() if k != "_t_all"})
        print(f"[deliverables] {payload['deliverables']}", flush=True)
        print(f"[done] --skip-backtest ⇒ {out}", flush=True)
        return 0

    # ---------- 阶段 6：回测（需要 OOS 面板 ⇒ 重新拉一次） ----------
    t0 = time.perf_counter()
    panel_oos = src.fetch_reindexed(symbols, oos_first, oos_last)
    st_oos = None if args.no_st_filter else build_st_series(panel_oos.index, root=root)
    ind_oos, _ = build_industry_series(
        panel_oos.index, root=root, allow_bulk_fallback=allow_current_industry_snapshot(args)
    )
    payload["stages"]["panel_oos"] = {
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "n_rows": int(len(panel_oos)),
    }
    print(f"[stage6] OOS 面板 {len(panel_oos)} 行 | {payload['stages']['panel_oos']['elapsed_sec']}s", flush=True)

    exps = [
        ("Exp-1_topk", {"mode": "topk"}),
        ("Exp-2_hold_buffer", {"mode": "hold_buffer", "hold_buffer_rank": HOLD_BUFFER_RANK}),
        ("Exp-3_optimized_strict", {"mode": "optimized", "industry_map": ind_oos, "strict_industry": True}),
    ]
    payload["stress"] = {
        "definition": (
            "逐日 w_unk_t = Σ「ST 状态未知（无 PIT ST 覆盖）」持仓市值 / NAV_t；"
            "日频惩罚 = w_unk_t × p × L / H；压力 NAV = 基准费后 NAV × Π(1 − 惩罚)"
        ),
        "params": {
            "p": float(args.stress_p),
            "L": float(args.stress_l),
            "H": int(stress_h),
            "p_grid": [float(p) for p in p_grid],
            "p_grid_requested": str(args.stress_p_grid),
        },
        "unknown_st": {
            "n_symbols": int(len(unknown_bare)),
            "n_covered_by_ann_reconstruction": int(n_ann_covered),
            "note": "标的既不在 st_status_pit.csv（深市真值）也不在沪/北重建覆盖名单 ⇒ ST 状态未知；覆盖名单内无 ST 事件 ＝ 已知非 ST",
        },
        "per_experiment": {},
        "disclosure": "只做**披露性**压力测试：基准回测的 NAV / 指标未做任何改动",
    }
    for name, kw in exps:
        if float(args.deadline_sec) > 0 and time.perf_counter() - t_all > float(args.deadline_sec):
            payload["ablation"][name] = {"skipped": "deadline"}
            continue
        t_e = time.perf_counter()
        eng = BacktestEngine(
            panel_oos,
            scores,
            initial_capital=INITIAL_CAPITAL,
            h_days=int(args.h),
            rebalance_offset=0,
            top_k=TOP_K,
            st_status=st_oos,
            **kw,
        )
        res = eng.run()
        if args.dump_series:
            dump_dir = Path(args.dump_dir) if args.dump_dir else Path(str(out)).parent / (Path(str(out)).stem + "_series")
            dump_dir.mkdir(parents=True, exist_ok=True)
            res.nav.rename("nav").to_csv(dump_dir / f"{name}_nav.csv", index_label="date")
            res.nav_gross.rename("nav_gross").to_csv(dump_dir / f"{name}_nav_gross.csv", index_label="date")
            res.trades.to_csv(dump_dir / f"{name}_trades.csv", index=False)
            payload["meta"]["series_dir"] = str(dump_dir)
        rep = performance_report(
            res.nav,
            nav_gross=res.nav_gross,
            trades=res.trades,
            initial_capital=INITIAL_CAPITAL,
            fees=res.fees,
            turnover=res.turnover,
        )
        payload["ablation"][name] = {
            "config": {
                k: (str(v) if not isinstance(v, (int, float, str, bool, type(None))) else v)
                for k, v in kw.items()
            },
            "elapsed_sec": round(time.perf_counter() - t_e, 3),
            "performance": _jsonable(rep),
            "fees": _jsonable(res.fees),
            "turnover": _jsonable(res.turnover),
            "failures": _jsonable(res.failures),
            "summary": _jsonable(res.summary),
            "n_trades": int(len(res.trades)),
            "n_rebalance_days": int(len(res.rebalance_targets)),
            "nav_first_last": [float(res.nav.iloc[0]), float(res.nav.iloc[-1])],
            "nav_gross_first_last": [float(res.nav_gross.iloc[0]), float(res.nav_gross.iloc[-1])],
            "yearly": {"fee_post": _yearly(res.nav), "fee_pre": _yearly(res.nav_gross)},
            "row": _perf_row(rep),
            "fee_drag": _jsonable(rep.get("fee_drag", {})),
        }
        payload["stress"]["per_experiment"][name] = stress_block(
            res,
            rep,
            unknown_bare=unknown_bare,
            p_grid=p_grid,
            loss=float(args.stress_l),
            h=int(stress_h),
            initial_capital=INITIAL_CAPITAL,
        )
        print(
            f"[{name}] {payload['ablation'][name]['elapsed_sec']}s | NAV {res.nav.iloc[-1]:,.2f}"
            f"（费前 {res.nav_gross.iloc[-1]:,.2f}）| 成交 {len(res.trades)} 笔"
            f" | w_unk 均值 {payload['stress']['per_experiment'][name]['w_unk']['mean']:.4f}",
            flush=True,
        )
        payload["timing"] = {"elapsed_sec": round(time.perf_counter() - t_all, 3)}
        payload["resources"]["after"] = _res()
        _write(out, {k: v for k, v in payload.items() if k != "_t_all"})

    payload["timing"] = {"elapsed_sec": round(time.perf_counter() - t_all, 3)}
    payload["resources"]["after"] = _res()
    payload["deliverables"] = deliverables_check(payload, validate_in_memory=bool(args.validate_in_memory))
    _write(out, {k: v for k, v in payload.items() if k != "_t_all"})
    if not payload["deliverables"]["complete"]:
        print(f"❌ Phase 4 交付件**未完成**：{payload['deliverables']['missing']}", flush=True)
    else:
        print("[deliverables] Phase 4 交付件齐全", flush=True)
    print(f"[done] {payload['timing']['elapsed_sec']}s -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
