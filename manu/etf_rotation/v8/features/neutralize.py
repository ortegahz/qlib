"""v8 截面中性化：行业 + 对数市值。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

🔴 数据现实（`v8/config_v8.py` 第 8 节，实测）：
  * `INDUSTRY_MAP_AVAILABLE = False`  —— 无「个股 → 行业」映射（只有申万行业**指数**日线）；
  * `SHARES_OUTSTANDING_AVAILABLE = False` —— 无股本 ⇒ 无市值 ⇒ 无对数市值。

因此本模块提供**两种显式模式**，**绝不静默跳过**：
  * `mode="strict"`（默认）：缺行业映射 / 缺对数市值 ⇒ **fail-closed 抛
    `MissingNeutralizationData`**（宁可报错，也不假装已中性化）；
  * `mode="degraded"`：降级为「截面去均值 + 排序标准化（rank z-score）」，
    并在 **返回值 `attrs`** + `warnings.warn` + `logger.warning` **三处显式披露降级**。
"""

from __future__ import annotations

import logging
import warnings
from typing import Any, Mapping

import numpy as np
import pandas as pd

from ..config_v8 import INDUSTRY_MAP_AVAILABLE, SHARES_OUTSTANDING_AVAILABLE

__all__ = [
    "MODE_DEGRADED",
    "MODE_STRICT",
    "MissingNeutralizationData",
    "NeutralizeDegradedWarning",
    "neutralize",
]

logger = logging.getLogger(__name__)

MODE_STRICT = "strict"
MODE_DEGRADED = "degraded"


class MissingNeutralizationData(RuntimeError):
    """strict 模式缺少中性化所需数据（fail-closed）。"""


class NeutralizeDegradedWarning(UserWarning):
    """降级中性化告警（必须被看见，不许静默）。"""


def _to_symbol_map(obj: Any, name: str) -> dict[str, Any]:
    """把 dict / pd.Series（index=symbol）统一成 {symbol: value}。"""
    if obj is None:
        return {}
    if isinstance(obj, pd.Series):
        return {str(k): v for k, v in obj.to_dict().items()}
    if isinstance(obj, Mapping):
        return {str(k): v for k, v in obj.items()}
    raise TypeError(f"{name} 必须是 dict 或 pd.Series(index=symbol)，实际 {type(obj)!r}")


def _resolve_series(obj: Any, index: pd.MultiIndex, name: str, *, dtype) -> pd.Series:
    """把「静态映射」或「**PIT 面板**（MultiIndex(date, symbol)）」统一成与 `index` 同序的 Series。

    🔴 PIT 支持（2026-12-10 新增）：外部数据补齐后，行业 / 对数市值**随日期变化**，
    静态 `{symbol: value}` 会把「今天的行业 / 市值」套到历史截面上（前视）。
    因此本函数接受 `pd.Series(MultiIndex(date, symbol))`，逐 (date, symbol) 精确取值；
    缺失一律 NaN ⇒ strict 模式在当日 fail-closed（不静默用别的日期的值顶替）。
    """
    if obj is None:
        return pd.Series(np.nan, index=index, dtype=dtype)
    if isinstance(obj, pd.Series) and isinstance(obj.index, pd.MultiIndex):
        if list(obj.index.names) != ["date", "symbol"]:
            raise ValueError(f"{name} 的 PIT 索引名必须是 ['date','symbol']，实际 {list(obj.index.names)}")
        if obj.index.has_duplicates:
            raise ValueError(f"{name} 的 PIT 索引有重复 (date, symbol) ⇒ 无法对齐")
        return obj.reindex(index).astype(dtype)
    syms = pd.Index(index.get_level_values("symbol").astype(str))
    if isinstance(obj, pd.Series):
        base = obj.copy()
        base.index = base.index.astype(str)
        return pd.Series(base.reindex(syms).to_numpy(), index=index, dtype=dtype)
    if isinstance(obj, Mapping):
        base = pd.Series({str(k): v for k, v in obj.items()}, dtype=dtype)
        return pd.Series(base.reindex(syms).to_numpy(), index=index, dtype=dtype)
    raise TypeError(f"{name} 必须是 dict / pd.Series(index=symbol) / pd.Series(MultiIndex(date,symbol))，实际 {type(obj)!r}")


def _rank_zscore(y: pd.Series) -> pd.Series:
    """排序标准化（rank z-score）：抗极值 ⇒ degraded 模式的降级口径。

    这是 degraded 口径的**单列参考实现**（逐列 pandas 语义：平均秩 + ddof=0 标准差）。
    生产路径走 :func:`_degraded_frame` 的整块向量化实现；本函数保留为「口径单点定义」，
    单测用它做逐值等价性基准（tests/test_neutralize.py）。
    """
    rank = y.rank(method="average")
    scale = rank.std(ddof=0)
    if not np.isfinite(scale) or scale == 0:
        return pd.Series(np.nan, index=y.index)
    return (rank - rank.mean()) / scale


#: 单块（日期 × 标的）最多处理的格子数 ⇒ 峰值内存 ≈ 16 MB（float64）
_CHUNK_CELLS = 2_000_000


def _average_ranks(block: np.ndarray) -> np.ndarray:
    """逐行平均秩（并列取平均，NaN 保持 NaN）。

    等价于 pandas 的 groupby(...).rank(method="average")：
    并列值取平均秩；**NaN 不参与排名**（pandas 的 na_option="keep"），
    且 NaN 自身**不成组**（否则 NaN 位置会被算进前一个并列组的平均秩里）。
    """
    n_s = block.shape[1]
    order = np.argsort(block, axis=1, kind="stable")
    srt = np.take_along_axis(block, order, axis=1)
    nan = np.isnan(srt)
    pos = np.arange(1, n_s + 1, dtype=np.int64)
    is_start = np.empty(srt.shape, dtype=bool)
    is_start[:, 0] = True
    # 新组起点：与前一个值不同 **或** 本值是 NaN（NaN 不并入前一组）
    is_start[:, 1:] = (srt[:, 1:] != srt[:, :-1]) | nan[:, 1:]
    # 组首位置（前向最大累积）/ 组尾位置（下一个组起点 - 1）
    first = np.maximum.accumulate(np.where(is_start, pos, 0), axis=1)
    nxt = np.minimum.accumulate(np.where(is_start, pos, n_s + 1)[:, ::-1], axis=1)[:, ::-1]
    nxt = np.concatenate([nxt[:, 1:], np.full((nxt.shape[0], 1), n_s + 1, dtype=np.int64)], axis=1)
    ranks = (first + (nxt - 1)) / 2.0
    ranks[nan] = np.nan
    inv = np.argsort(order, axis=1, kind="stable")
    return np.take_along_axis(ranks, inv, axis=1)


def _rank_zscore_rows(block: np.ndarray) -> np.ndarray:
    """逐行（每行 = 一个 date）做「去均值 + 排序标准化」；block 形状 (n_dates, n_symbols)。"""
    cnt = (~np.isnan(block)).sum(axis=1)
    with np.errstate(invalid="ignore"):
        mean = np.where(cnt > 0, np.nansum(block, axis=1) / np.maximum(cnt, 1), np.nan)
        centered = block - mean[:, None]
    ranks = _average_ranks(centered)
    rcnt = np.isfinite(ranks).sum(axis=1)
    with np.errstate(invalid="ignore"):
        rmean = np.where(rcnt > 0, np.nansum(ranks, axis=1) / np.maximum(rcnt, 1), np.nan)
        rsq = np.nansum((ranks - rmean[:, None]) ** 2, axis=1)
    rstd = np.where(rcnt > 0, np.sqrt(rsq / np.maximum(rcnt, 1)), np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        out = (ranks - rmean[:, None]) / rstd[:, None]
    # 秩的标准差为 0 / 非有限（截面只有 1 个有效值、或全部并列）⇒ 整行置 NaN（旧口径一致）
    out[~(np.isfinite(rstd) & (rstd > 0))] = np.nan
    return out


def _degraded_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """degraded 口径的**向量化**实现：逐日截面「去均值 + 排序标准化（rank z-score）」。

    与逐日逐列循环（_rank_zscore 逐列调用）**逐值等价**：
      * 均值：逐（date, 列）对非 NaN 值求均值（NaN 不参与）；
      * 秩：逐（date, 列）对**去均值后**的非 NaN 值取平均秩（并列取平均）；
      * 标准化：(rank - rank.mean()) / rank.std(ddof=0)；秩的标准差为 0
        （截面只有 1 个有效值 / 全部并列）或非有限 ⇒ 该 (date, 列) 整列 NaN。

    🔴 旧实现是「逐日 × 逐列」的 Python 循环 + .loc 标签赋值
    （300 只 × 947 日 × 29 因子 ⇒ 27,463 次标签对齐赋值，占冒烟 97% 耗时）；
    这里改为**按日期分块的 numpy 整块运算**，没有任何逐日逐列的标签赋值。

    口径细节（与旧实现逐位对齐）：
      * 含 ±inf 时均值变 inf ⇒ 去均值后该列变 NaN ⇒ 秩全空 ⇒ 整列 NaN；
      * NaT 日期（旧实现 groupby(level="date") 默认 dropna）整组跳过 ⇒ 保持 NaN。
    """
    dates = frame.index.get_level_values("date")
    syms = frame.index.get_level_values("symbol")
    d_codes, d_uniq = pd.factorize(dates, sort=False)
    s_codes, s_uniq = pd.factorize(syms, sort=False)
    n_d, n_s = len(d_uniq), len(s_uniq)

    # NaT 日期（factorize 记 -1）：旧实现整组跳过 ⇒ 这里整组保持 NaN
    keep = np.flatnonzero(d_codes >= 0)
    if keep.size == 0:
        return pd.DataFrame(np.nan, index=frame.index, columns=frame.columns, dtype=float)
    d_keep = d_codes[keep]
    # NaN 标的（-1）当作独立一员参与截面统计（与旧实现一致：它是截面里的普通一员）
    s_keep = np.where(s_codes[keep] < 0, n_s, s_codes[keep])

    order = np.argsort(d_keep, kind="stable")
    d_sorted = d_keep[order]
    starts = np.searchsorted(d_sorted, np.arange(n_d), side="left")
    ends = np.searchsorted(d_sorted, np.arange(n_d), side="right")

    out = np.full(frame.shape, np.nan)
    chunk = max(1, _CHUNK_CELLS // max(n_s + 1, 1))
    for j in range(frame.shape[1]):
        col = frame.iloc[:, j].to_numpy(dtype=float)[keep]
        for c0 in range(0, n_d, chunk):
            c1 = min(c0 + chunk, n_d)
            lo, hi = starts[c0], ends[c1 - 1]
            if hi <= lo:
                continue
            rows = order[lo:hi]
            local = d_sorted[lo:hi] - c0
            blk = np.full((c1 - c0, n_s + 1), np.nan)
            blk[local, s_keep[rows]] = col[rows]
            res = _rank_zscore_rows(blk)
            out[keep[rows], j] = res[local, s_keep[rows]]
    return pd.DataFrame(out, index=frame.index, columns=frame.columns)


def neutralize(
    factor_df: pd.DataFrame | pd.Series,
    industry_map: Mapping[str, str] | pd.Series | None = None,
    log_mktcap: Mapping[str, float] | pd.Series | None = None,
    mode: str = MODE_STRICT,
) -> pd.DataFrame | pd.Series:
    """逐日截面中性化。

    参数
    ----
    factor_df : MultiIndex(date, symbol) 的因子矩阵（DataFrame）或单因子（Series）
    industry_map : {symbol: 行业标签}；`None` ⇒ strict 模式直接报错
    log_mktcap : {symbol: 对数市值}；`None` ⇒ strict 模式直接报错
    mode : `"strict"`（缺数据 fail-closed）/ `"degraded"`（降级 + 三处披露）

    strict 口径：每日截面回归 `factor ~ 1 + 行业哑变量 + 对数市值`，取**残差**。
    degraded 口径：每日截面「去均值 + 排序标准化（rank z-score）」。
    """
    if mode not in (MODE_STRICT, MODE_DEGRADED):
        raise ValueError(f"mode 只能是 {MODE_STRICT!r} 或 {MODE_DEGRADED!r}，实际 {mode!r}")

    is_series = isinstance(factor_df, pd.Series)
    frame = factor_df.to_frame("factor") if is_series else factor_df
    if not isinstance(frame, pd.DataFrame):
        raise TypeError(f"factor_df 必须是 DataFrame 或 Series，实际 {type(factor_df)!r}")
    if not isinstance(frame.index, pd.MultiIndex) or frame.index.nlevels != 2:
        raise ValueError("factor_df 必须是 MultiIndex(date, symbol) 两层索引")
    if list(frame.index.names) != ["date", "symbol"]:
        raise ValueError(f"factor_df 索引名必须是 ['date', 'symbol']，实际 {list(frame.index.names)}")
    if frame.shape[1] == 0:
        raise ValueError("factor_df 没有列，无从中性化")

    ind_ser = _resolve_series(industry_map, frame.index, "industry_map", dtype=object)
    mc_ser = _resolve_series(log_mktcap, frame.index, "log_mktcap", dtype=float)
    pit_ind = isinstance(industry_map, pd.Series) and isinstance(industry_map.index, pd.MultiIndex)
    pit_mc = isinstance(log_mktcap, pd.Series) and isinstance(log_mktcap.index, pd.MultiIndex)

    report: dict[str, Any] = {
        "mode": mode,
        "degraded": mode == MODE_DEGRADED,
        "industry_applied": False,
        "log_mktcap_applied": False,
        "n_dates": 0,
        "n_symbols": 0,
        "missing_industry_symbols": 0,
        "missing_log_mktcap_symbols": 0,
        "reason": "",
        "config_industry_map_available": INDUSTRY_MAP_AVAILABLE,
        "config_shares_outstanding_available": SHARES_OUTSTANDING_AVAILABLE,
        "pit_industry": bool(pit_ind),
        "pit_log_mktcap": bool(pit_mc),
    }

    if mode == MODE_STRICT:
        missing = []
        if int(ind_ser.notna().sum()) == 0:
            missing.append("industry_map 为空（无个股→行业映射）")
        if int(mc_ser.notna().sum()) == 0:
            missing.append("log_mktcap 为空（无股本 ⇒ 无市值）")
        if missing:
            raise MissingNeutralizationData(
                "strict 中性化缺数据（fail-closed）："
                + "；".join(missing)
                + "。当前 config_v8.INDUSTRY_MAP_AVAILABLE="
                + str(INDUSTRY_MAP_AVAILABLE)
                + " / SHARES_OUTSTANDING_AVAILABLE="
                + str(SHARES_OUTSTANDING_AVAILABLE)
                + " ⇒ 只能显式降级：mode='degraded'（结果会被标注降级）。"
            )
    else:
        report["reason"] = (
            "行业映射与股本缺失（config_v8.INDUSTRY_MAP_AVAILABLE="
            f"{INDUSTRY_MAP_AVAILABLE} / SHARES_OUTSTANDING_AVAILABLE={SHARES_OUTSTANDING_AVAILABLE}"
            "）⇒ 降级为「截面去均值 + 排序标准化」，**未做**行业/市值中性化。"
        )

    all_symbols = set(frame.index.get_level_values("symbol"))
    report["n_symbols"] = len(all_symbols)
    sym_level = frame.index.get_level_values("symbol").astype(str)
    report["missing_industry_symbols"] = len(set(sym_level[ind_ser.isna().to_numpy()]))
    report["missing_log_mktcap_symbols"] = len(set(sym_level[mc_ser.isna().to_numpy()]))

    if mode == MODE_DEGRADED:
        # degraded：向量化一次算完（无逐日逐列的 .loc 标签赋值）
        out = _degraded_frame(frame)
        report["n_dates"] = int(frame.index.get_level_values("date").nunique())
    else:
        # strict：逐日 × 逐列 lstsq（**语义与旧实现逐位一致**：每列各自按自己的 NaN 掩码建设计矩阵）。
        # 🔴 2026-12-10 性能改造（外部数据补齐后 strict 首次可达）：
        #   ① 同一日期内**按 NaN 掩码缓存设计矩阵**（多列常共享同一掩码 ⇒ get_dummies 只算一次）；
        #   ② 用**位置写入 numpy 数组**替代 `out.loc[...] = ...` 标签对齐赋值。
        #   两者都不改变任何数值（同一 X、同一 lstsq、同一残差），只去掉重复计算与标签对齐开销。
        out_arr = np.full(frame.shape, np.nan, dtype=float)
        cols = list(frame.columns)
        for date, sub in frame.groupby(level="date", sort=False):
            report["n_dates"] += 1
            syms = sub.index.get_level_values("symbol")
            sub_pos = frame.index.get_indexer(sub.index)
            inds = ind_ser.loc[sub.index]
            mc = mc_ser.loc[sub.index]
            lack_ind = sorted({str(s) for s, v in zip(syms, inds) if pd.isna(v)})
            lack_mc = sorted({str(s) for s, v in zip(syms, mc) if pd.isna(v)})
            if lack_ind or lack_mc:
                raise MissingNeutralizationData(
                    f"strict 中性化在 {pd.Timestamp(date).date()} 缺数据："
                    f"缺行业标签 {lack_ind[:10]}（共 {len(lack_ind)}）；"
                    f"缺对数市值 {lack_mc[:10]}（共 {len(lack_mc)}）。"
                )
            ind_arr = inds.astype(str).to_numpy()
            mc_arr = mc.to_numpy(dtype=float)
            cache: dict[bytes, np.ndarray] = {}

            for j, col in enumerate(cols):
                yv_full = sub[col].to_numpy(dtype=float)
                mask = ~np.isnan(yv_full)
                n_obs = int(mask.sum())
                if n_obs == 0:
                    continue
                key = mask.tobytes()
                X = cache.get(key)
                if X is None:
                    dummies = pd.get_dummies(pd.Series(ind_arr[mask]), drop_first=True, dtype=float)
                    mcv = mc_arr[mask]
                    mcv = mcv - mcv.mean()
                    X = np.column_stack([np.ones(n_obs), dummies.to_numpy(dtype=float), mcv])
                    if n_obs <= X.shape[1]:
                        raise ValueError(
                            f"strict 中性化在 {pd.Timestamp(date).date()} 观测数 {n_obs} <= 参数数 {X.shape[1]}"
                            "（截面太薄，无法回归）⇒ fail-closed。"
                        )
                    cache[key] = X
                yv = yv_full[mask]
                beta, *_ = np.linalg.lstsq(X, yv, rcond=None)
                out_arr[sub_pos[mask], j] = yv - X @ beta

        out = pd.DataFrame(out_arr, index=frame.index, columns=frame.columns)

    if mode == MODE_DEGRADED:
        msg = "[v8] 中性化已降级：" + report["reason"]
        warnings.warn(msg, NeutralizeDegradedWarning, stacklevel=2)
        logger.warning(msg)
    else:
        report["industry_applied"] = True
        report["log_mktcap_applied"] = True

    out.attrs["neutralize_report"] = report
    if is_series:
        return out["factor"]
    return out
