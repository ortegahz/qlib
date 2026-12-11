"""v8 全市场分片管线：**按 symbol 分片**算因子/标签 ＋ **按日期分片**做逐日截面变换。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6`。

为什么因子/标签按 **symbol** 分片（而不是按日期）
--------------------------------------------------
* 因子里的滚动窗口是 `groupby(level="symbol")` + `rolling(window, min_periods=window)`；
  **pandas 的 rolling 用增量累加器** ⇒ 同一个窗口的结果会随「序列从哪里开始」产生 **末位浮点差异**。
  🔴 实测（`tests/test_chunked.py` 早期版本）：按日期块分片时，21 个含 rolling 的因子出现
  **11,510 个单元格末位不一致**（`DataFrame.equals` = False）⇒ **日期分片拿不到逐位一致**。
  按 **symbol** 分片时每只标的的整条历史完整保留 ⇒ 累加器状态与整段完全相同 ⇒ **逐位一致**。
* 唯一的跨 symbol 因子是 `ivol_60`（市场收益 = 同日截面收益均值，`cross_sectional=True`）⇒
  先用**整段面板**算一次市场收益（`compute_market_return`，与 `prepare_panel` 同算子同顺序），
  再通过 `compute_factors(..., market_ret=...)` 注入 ⇒ 截面口径不变。
* 标签 `y(T)=open(T+1+h)/open(T+1)-1` 是**逐 symbol** 的 ⇒ symbol 分片天然等价。
* 逐日截面变换（`winsorize_mad` / `zscore` / `neutralize`）必须**按 date** 分片（`map_date_blocks`）——
  它们本来就是按 date 分组的，且不涉及滚动累加器 ⇒ 分片与整段逐位一致（已单测）。

等价性（必须由单测 + 真实数据探针证明，不许口头声称）
------------------------------------------------------
分片结果与整段一次性计算**逐位一致（含 NaN 位置）**——见
`tests/test_chunked.py`（mock）与 `probes/smoke_chunked.py`（真实 cn_data 子集，双进程各报峰值内存）。
"""

from __future__ import annotations

from typing import Callable, Sequence

import numpy as np
import pandas as pd

from ..config_v8 import H_DAYS
from .factors import FACTORS, compute_factors, factor_names
from .label import build_labels

__all__ = [
    "DEFAULT_BLOCK_DAYS",
    "DEFAULT_SYMBOL_CHUNK",
    "DEFAULT_ROW_GROUP_SIZE",
    "LOOKBACK_MARGIN",
    "max_factor_window",
    "iter_blocks",
    "compute_market_return",
    "compute_factors_chunked",
    "build_labels_chunked",
    "write_features_chunked",
    "read_features",
    "read_meta",
    "map_date_blocks",
]

#: 逐日截面变换的日期块大小（交易日）
DEFAULT_BLOCK_DAYS: int = 250
#: 因子/标签的 symbol 分片大小（只数）
DEFAULT_SYMBOL_CHUNK: int = 500
#: 落 parquet 的 row group 大小（行）。数据按 `(date, symbol)` 升序 ⇒ **每个 row group 覆盖一段连续日期**，
#: 窗口读时 pyarrow 能靠 row-group 统计量整组跳过 ⇒ 实测（`probes/bench_parquet_window.py`，326 万行 × 29 列，
#: 574 日窗口）读盘 **11.7×** 加速（`row_group_size=100_000`）vs 默认 1,048,576 的 5.0×。
DEFAULT_ROW_GROUP_SIZE: int = 100_000
#: 仅用于文档/自检：最大滚动窗口（交易日）
LOOKBACK_MARGIN: int = 5


def max_factor_window(factors: Sequence[str] | None = None) -> int:
    """因子族里最大的滚动窗口（交易日）⇒ 分片 lookback 的下界。"""
    names = list(factor_names()) if factors is None else [str(n) for n in factors]
    if not names:
        return 1
    return max(int(FACTORS[n].window or 1) for n in names)


def iter_blocks(n_dates: int, block_days: int) -> list[tuple[int, int]]:
    """把 `[0, n_dates)` 切成 `[b0, b1)` 块（确定性、顺序固定）。"""
    if int(block_days) <= 0:
        raise ValueError(f"block_days 必须 > 0，实际 {block_days!r}")
    out: list[tuple[int, int]] = []
    b0 = 0
    while b0 < int(n_dates):
        b1 = min(int(n_dates), b0 + int(block_days))
        out.append((b0, b1))
        b0 = b1
    return out


def _check_panel(panel: pd.DataFrame) -> None:
    if not isinstance(panel, pd.DataFrame) or not isinstance(panel.index, pd.MultiIndex):
        raise TypeError("panel 必须是 MultiIndex(date, symbol) 的 DataFrame")
    if list(panel.index.names) != ["date", "symbol"]:
        raise ValueError(f"panel 索引名必须是 ['date','symbol']，实际 {list(panel.index.names)}")


def _pos(dates_arr: np.ndarray, ts, side: str) -> int:
    """在已按日期升序的 `datetime64` 数组上定位 `ts`（`np.searchsorted` 要求同类型入参）。"""
    return int(np.searchsorted(dates_arr, np.datetime64(pd.Timestamp(ts), "ns"), side=side))


def compute_market_return(panel: pd.DataFrame, tradable=None) -> pd.Series:
    """逐日截面收益均值（`ivol_60` 的市场代理），**与 `prepare_panel` + `transform("mean")` 逐位一致**。

    返回 index = date 的 Series（每天一个值）。整段面板只跑一次，内存 ≈ 5 × close 列。

    参数
    ----
    tradable : 可选的可交易掩码（`Series` / 含 `tradable` 列的 `DataFrame`，索引 MultiIndex(date, symbol)）
        🔴 用户 2026-12-10 锁定口径：`ivol_60` 的市场收益代理 = **当日可交易全市场等权平均收益率**
        （不依赖外部指数文件）。传入掩码后，停牌 / 未上市 / 已退市 / ST 等**不可交易行不参与均值**。
        缺省 `None` ⇒ 沿用旧口径（面板全部行，含不可交易行）——**只用于复现旧结果**。
    """
    _check_panel(panel)
    close = panel["close"]
    s = close.sort_index(level=["symbol", "date"])
    prev = s.groupby(level="symbol", sort=False).shift(1)
    ret = s / prev.where(prev != 0) - 1.0
    if tradable is not None:
        if isinstance(tradable, pd.DataFrame):
            if "tradable" not in tradable.columns:
                raise ValueError("tradable DataFrame 必须含 tradable 列")
            t = tradable["tradable"]
        else:
            t = tradable
        mask = pd.Series(t).reindex(ret.index).fillna(False).astype(bool)
        ret = ret.where(mask)
    mkt_full = ret.groupby(level="date", sort=False).transform("mean")
    out = mkt_full.reset_index(level="symbol", drop=True)
    out = out[~out.index.duplicated(keep="first")].sort_index()
    out.name = "market_ret"
    return out


def _symbol_chunks(panel: pd.DataFrame, symbol_chunk: int) -> list[list[str]]:
    if int(symbol_chunk) <= 0:
        raise ValueError(f"symbol_chunk 必须 > 0，实际 {symbol_chunk!r}")
    uniq = sorted({str(x) for x in pd.unique(panel.index.get_level_values("symbol"))})
    return [uniq[i : i + int(symbol_chunk)] for i in range(0, len(uniq), int(symbol_chunk))]


def compute_factors_chunked(
    panel: pd.DataFrame,
    *,
    symbol_chunk: int = DEFAULT_SYMBOL_CHUNK,
    factors: Sequence[str] | None = None,
    market_ret: pd.Series | None = None,
) -> pd.DataFrame:
    """按 **symbol 分片**计算因子矩阵，与整段一次性计算**逐位一致**（含 NaN 位置）。

    `market_ret` 缺省时用**整段面板**现算一次（`compute_market_return`）⇒ 截面因子口径不变。
    返回索引 = `(date, symbol)` 升序；`attrs["chunked"]` 记录分片数与每片行数，便于产物自证。
    """
    _check_panel(panel)
    mr = compute_market_return(panel) if market_ret is None else pd.Series(market_ret)
    symbols = panel.index.get_level_values("symbol")
    parts: list[pd.DataFrame] = []
    meta: list[dict] = []
    for i, chunk in enumerate(_symbol_chunks(panel, symbol_chunk)):
        mask = symbols.isin(set(chunk))
        sub = panel[mask]
        f = compute_factors(sub, factors, market_ret=mr)
        parts.append(f)
        meta.append({"chunk": i, "n_symbols": len(chunk), "rows": int(len(sub))})
    out = pd.concat(parts).sort_index()
    out.attrs["factor_names"] = list(parts[0].columns) if parts else []
    out.attrs["chunked"] = {
        "axis": "symbol",
        "symbol_chunk": int(symbol_chunk),
        "n_chunks": len(meta),
        "market_ret_injected": True,
        "chunks": meta,
    }
    return out


def build_labels_chunked(
    panel: pd.DataFrame,
    *,
    h: int = H_DAYS,
    symbol_chunk: int = DEFAULT_SYMBOL_CHUNK,
) -> pd.Series:
    """按 **symbol 分片**计算标签（逐 symbol 前视收益）⇒ 与整段计算**逐位一致**。"""
    _check_panel(panel)
    symbols = panel.index.get_level_values("symbol")
    parts: list[pd.Series] = []
    for chunk in _symbol_chunks(panel, symbol_chunk):
        sub = panel[symbols.isin(set(chunk))]
        parts.append(build_labels(sub, h=h))
    out = pd.concat(parts).sort_index()
    out.name = "label"
    return out


def write_features_chunked(
    panel: pd.DataFrame,
    out_dir,
    *,
    h: int = H_DAYS,
    symbol_chunk: int = DEFAULT_SYMBOL_CHUNK,
    factors: Sequence[str] | None = None,
    market_ret: pd.Series | None = None,
    meta: pd.DataFrame | None = None,
    row_group_size: int = DEFAULT_ROW_GROUP_SIZE,
) -> dict:
    """逐片把 `(因子, 标签)` 落 parquet（每片一对文件）＋ `manifest.json`。

    🔴 用途：全市场跑的时候**不要**把 4,029 万 × 29 的矩阵整段装配在内存里（≈9.4 GB，
    再加 `concat` 临时量 ≈9.4 GB）。逐片落盘后，`read_features(start=..., end=...)` 只读训练窗 ⇒
    内存由**窗口**决定，而不是由**全历史**决定。

    参数
    ----
    meta : 可选的**辅助列**（与 `panel` 同索引的 DataFrame，如 `close` / `factor` / `tradable`）
        逐片落 `meta_{i:04d}.parquet`，供窗口化训练时**按需读盘**（例如算 PIT 市值要用
        未复权价 ＝ `close / factor`；算训练掩码要用 `tradable`）⇒ 不必把整段面板留在内存里。
    row_group_size : parquet row group 行数（<=0 ⇒ 用引擎默认）。
        🔴 窗口读性能靠它：数据按 date 升序，row group 越小 ⇒ 谓词下推能跳过的组越多。
        实测见 `probes/bench_parquet_window.py`（100k ⇒ 11.7×，默认 1M ⇒ 5.0×）。
    """
    import json
    from pathlib import Path

    _check_panel(panel)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    mr = compute_market_return(panel) if market_ret is None else pd.Series(market_ret)
    symbols = panel.index.get_level_values("symbol")
    files: list[dict] = []
    for i, chunk in enumerate(_symbol_chunks(panel, symbol_chunk)):
        sub = panel[symbols.isin(set(chunk))]
        f = compute_factors(sub, factors, market_ret=mr)
        y = build_labels(sub, h=h)
        f_path = out / f"factors_{i:04d}.parquet"
        y_path = out / f"labels_{i:04d}.parquet"
        rg = int(row_group_size) if int(row_group_size) > 0 else None
        f.to_parquet(f_path, **({"row_group_size": rg} if rg else {}))
        y.to_frame("label").to_parquet(y_path, **({"row_group_size": rg} if rg else {}))
        rec = {
            "chunk": i,
            "n_symbols": len(chunk),
            "rows": int(len(sub)),
            "factors_file": f_path.name,
            "labels_file": y_path.name,
        }
        if meta is not None:
            m_path = out / f"meta_{i:04d}.parquet"
            meta.reindex(f.index).to_parquet(m_path, **({"row_group_size": rg} if rg else {}))
            rec["meta_file"] = m_path.name
            rec["meta_columns"] = [str(c) for c in meta.columns]
        files.append(rec)
    manifest = {
        "axis": "symbol",
        "symbol_chunk": int(symbol_chunk),
        "row_group_size": int(row_group_size),
        "h": int(h),
        "n_chunks": len(files),
        "factor_names": list(factor_names()) if factors is None else [str(x) for x in factors],
        "files": files,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def _date_index_column(path) -> str | None:
    """从 parquet 的 pandas metadata 里取 **date 索引层的物理列名**（取不到 ⇒ `None`）。

    pandas 落 MultiIndex 时会把索引层写成普通列（本工程实测物理列名就是 `date` / `symbol`，
    写在 schema 末尾），并把层顺序记在 metadata 的 `index_columns` 里。
    """
    import json

    try:
        import pyarrow.parquet as pq

        pf = pq.ParquetFile(path)
        meta = pf.schema_arrow.metadata or {}
        if b"pandas" not in meta:
            return None
        pm = json.loads(meta[b"pandas"].decode("utf-8"))
        cols: list[str] = []
        for item in pm.get("index_columns", []):
            if isinstance(item, dict):
                cols.append(str(item.get("field_name") or item.get("name")))
            else:
                cols.append(str(item))
        if not cols:
            return None
        cand = cols[0]
        return cand if cand in set(pf.schema_arrow.names) else None
    except Exception:  # noqa: BLE001 —— 任何异常都退回「整片读 + 内存过滤」
        return None


def _read_parquet_window(path, lo, hi, *, pushdown: bool = True) -> pd.DataFrame:
    """按日期窗口读一个分片 parquet：**优先谓词下推**，失败则整片读 + 内存过滤。

    🔴 两条路径**逐位一致**（实测 `probes/bench_parquet_window.py`：index / 数值 / NaN 掩码全等）。
    下推命中 row-group 统计量时能整组跳过 ⇒ 窗口读只解码窗口覆盖的 row group。
    """
    if lo is None and hi is None:
        return pd.read_parquet(path)
    if pushdown:
        date_col = _date_index_column(path)
        if date_col is not None:
            conds = []
            if lo is not None:
                conds.append((date_col, ">=", lo))
            if hi is not None:
                conds.append((date_col, "<=", hi))
            try:
                return pd.read_parquet(path, filters=conds)
            except Exception:  # noqa: BLE001 —— 退回内存过滤（口径不变）
                pass
    df = pd.read_parquet(path)
    d = df.index.get_level_values("date")
    keep = np.ones(len(df), dtype=bool)
    if lo is not None:
        keep &= np.asarray(d >= lo, dtype=bool)
    if hi is not None:
        keep &= np.asarray(d <= hi, dtype=bool)
    return df[keep]


def read_features(out_dir, *, start=None, end=None, pushdown: bool = True) -> tuple[pd.DataFrame, pd.Series]:
    """按 `manifest.json` 读回 `(因子, 标签)`；可按日期过滤（内存由窗口决定）。

    `pushdown=True`（默认）⇒ 用 pyarrow 谓词下推只解码窗口覆盖的 row group；
    `pushdown=False` ⇒ 旧行为（整片读 + 内存过滤），**结果逐位一致**，仅用于对照/排障。
    """
    import json
    from pathlib import Path

    out = Path(out_dir)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    lo = pd.Timestamp(start) if start is not None else None
    hi = pd.Timestamp(end) if end is not None else None
    f_parts: list[pd.DataFrame] = []
    y_parts: list[pd.Series] = []
    for item in manifest["files"]:
        f = _read_parquet_window(out / item["factors_file"], lo, hi, pushdown=pushdown)
        y = _read_parquet_window(out / item["labels_file"], lo, hi, pushdown=pushdown)["label"]
        f_parts.append(f)
        y_parts.append(y)
    factors = pd.concat(f_parts).sort_index() if f_parts else pd.DataFrame()
    labels = pd.concat(y_parts).sort_index() if y_parts else pd.Series(dtype=float)
    labels.name = "label"
    return factors, labels


def read_meta(out_dir, *, start=None, end=None, pushdown: bool = True) -> pd.DataFrame:
    """按 `manifest.json` 读回 `write_features_chunked(..., meta=...)` 落盘的辅助列；可按日期过滤。

    🔴 与 `read_features` 同口径（只读窗口）⇒ 窗口化训练时**不**需要把整段面板留在内存里。
    没有 meta 的旧目录 ⇒ 返回空 DataFrame（调用方自行判断）。
    """
    import json
    from pathlib import Path

    out = Path(out_dir)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    lo = pd.Timestamp(start) if start is not None else None
    hi = pd.Timestamp(end) if end is not None else None
    parts: list[pd.DataFrame] = []
    for item in manifest["files"]:
        name = item.get("meta_file")
        if not name:
            continue
        parts.append(_read_parquet_window(out / name, lo, hi, pushdown=pushdown))
    return pd.concat(parts).sort_index() if parts else pd.DataFrame()


def map_date_blocks(
    frame: pd.DataFrame | pd.Series,
    fn: Callable[[pd.DataFrame | pd.Series], pd.DataFrame | pd.Series],
    *,
    block_days: int = DEFAULT_BLOCK_DAYS,
) -> pd.DataFrame | pd.Series:
    """对「按 date 分组」的变换（如 `neutralize` / `winsorize_mad` / `zscore`）做日期分片。

    🔴 只适用于**逐日截面**变换；任何跨日期的统计量（全局均值 / 全样本 rank）**不许**用本函数分片。
    """
    if not isinstance(frame.index, pd.MultiIndex):
        raise TypeError("frame 必须是 MultiIndex(date, symbol)")
    dates = frame.index.get_level_values("date")
    if not dates.is_monotonic_increasing:
        frame = frame.sort_index()
        dates = frame.index.get_level_values("date")
    dates_arr = np.asarray(dates)
    cal = pd.DatetimeIndex(pd.unique(dates_arr))
    parts = []
    for b0, b1 in iter_blocks(len(cal), block_days):
        lo = _pos(dates_arr, cal[b0], "left")
        hi = _pos(dates_arr, cal[b1 - 1], "right")
        parts.append(fn(frame.iloc[lo:hi]))
    out = pd.concat(parts).sort_index()
    return out
