#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 V4 · **路线 B** 的 S 层 handler：Alpha158 ＋ PIT 基本面/资金流列。

【为什么要有这个文件】
路线 B 的做法是：把 V4 的 **PIT 基本面 / 资金流** 因子**并入 Alpha158 宽表**重训 S 层。
本模块提供 **qlib handler**（``Alpha158V4``）＋ **因子面板加载器**（``V4FactorLoader``）。

🔴 **三条工程差异（用户点名）在本模块的落实点**

1. **公告日对齐（禁会计截止日）**：面板已由 ``v4/factors/stock_factors.py`` 用
   ``merge_asof(direction="backward")`` 按 ``NOTICE_DATE`` 向后 ffill ⇒
   **本模块只消费已对齐好的面板**，不做任何再对齐（也不许在此处按 ``REPORTDATE`` 对齐）。
2. **禁全市场 Z-Score**：``val_score`` 入模前就是**个股自身 3 年（750 交易日）历史分位数**
   （``1 - Percentile_750d(PE_TTM)``）⇒ 天然无行业断层。
   🔴 本模块的 ``ZScoreNorm`` 是**训练期时间序列**标准化（qlib 口径：整个 fit 窗求
   mean/std，**不是**逐日截面 Z）⇒ 对每列是**单调仿射变换** ⇒ **不引入行业断层**。
3. **缺失值保留**：V4 因子列的 NaN **原样交给 LightGBM 原生分桶**
   ⇒ 本模块用自定义的 :class:`FillnaKeepNaN`，**只填 Alpha158 列的 NaN**，
   **V4 因子列一个 NaN 都不许填**（🔴 禁全局均值填充）。

🔴 **硬隔离**：本模块**不 import、不改写** V2 的任何可执行模块；
   Alpha158 特征清单直接**只读** qlib 上游的 ``Alpha158DL``（与 V2 ``features.py`` 同源）。

【为什么 V4 因子必须放在 ``feature`` 字段组里】
qlib 的 ``LGBModel`` 训练取 ``col_set=["feature","label"]``、预测取 ``col_set="feature"``
⇒ 只有 ``feature`` 组的列会进 LightGBM ⇒ V4 因子**必须**挂在 ``feature`` 组，
**不能**另开一组（另开一组 ⇒ 模型根本看不到这些因子）。
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

_V4_DIR = Path(__file__).resolve().parent
if str(_V4_DIR) not in sys.path:
    sys.path.insert(0, str(_V4_DIR))

import config_v4 as C  # noqa: E402

#: 🔴 V4 因子列（**入模的顺序固定** ⇒ 训练/打分两端的列序必然一致）
V4_S_FEATURE_COLS: tuple[str, ...] = ("val_score", "sue", "roe_delta", "margin_flow")


# ----------------------------------------------------------------- 特征清单
def alpha158_feature_config(drop: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    """qlib Alpha158 的 ``(name, expression)`` 清单，按 ``drop`` **精确剔名**。

    🔴 **照抄 V2 ``v2/features.py`` 的口径**（只读 qlib 上游 ``Alpha158DL``，
       不手抄清单 ⇒ 不会与上游漂移）；**未知名直接 raise**（不许静默忽略）。
    """
    from qlib.contrib.data.loader import Alpha158DL

    fields, names = Alpha158DL.get_feature_config()
    cfg = [(str(name), str(expr)) for name, expr in zip(names, fields)]
    mapping = dict(cfg)
    if C.REVERSAL_FEATURE not in mapping:
        raise AssertionError(
            f"🔴 Alpha158 清单里没有消融锚点 {C.REVERSAL_FEATURE} ⇒ 上游 Alpha158 已变？")
    drop_set = {str(x) for x in (drop or ())}
    missing = sorted(drop_set - set(mapping))
    if missing:
        raise ValueError(f"🔴 消融组里的特征名在 Alpha158 清单里不存在：{missing}")
    return [(name, expr) for name, expr in cfg if name not in drop_set]


def ablation_report(drop: tuple[str, ...] = ()) -> dict:
    """消融报告（**照抄 V2 ``features.py`` 的形状**）。"""
    full = alpha158_feature_config(())
    kept = alpha158_feature_config(drop)
    full_names = {n for n, _ in full}
    return {
        "n_full": len(full),
        "n_kept": len(kept),
        "dropped": list(drop),
        "dropped_missing": sorted({str(x) for x in (drop or ())} - full_names),
    }


# ----------------------------------------------------------------- 因子面板（宽表）
@dataclass
class V4FactorPanel:
    """V4 个股因子面板的**宽表**形态（行 = 交易日 / 列 = 个股）。

    落盘形态 = 一个 ``.npz``（``dates`` / ``insts`` / 每因子一张 ``float32`` 矩阵）
    ⇒ 加载秒级、内存紧凑（避免每次重读 850MB 的长表 CSV）。
    """

    dates: pd.DatetimeIndex
    insts: pd.Index
    values: dict[str, np.ndarray]

    @property
    def cols(self) -> tuple[str, ...]:
        return tuple(self.values.keys())

    def lookup(self, col: str, datetimes: pd.DatetimeIndex,
               instruments: pd.Index) -> np.ndarray:
        """按 ``(date, instrument)`` 取值（**位置索引**，缺失 ⇒ NaN）。"""
        mat = self.values[col]
        row_pos = self.dates.get_indexer(datetimes)
        col_pos = self.insts.get_indexer(instruments)
        out = np.full(len(datetimes), np.nan, dtype=np.float64)
        ok = (row_pos >= 0) & (col_pos >= 0)
        if ok.any():
            out[ok] = mat[row_pos[ok], col_pos[ok]]
        return out


def _build_wide_from_long(csv_path: Path, cols: tuple[str, ...]) -> V4FactorPanel:
    """长表 ``stock_factors.csv`` → 宽表（一次性；结果落 ``.npz`` 缓存）。"""
    print(f"[V4] 读长表 → 宽表：{csv_path}", flush=True)
    df = pd.read_csv(csv_path, usecols=["instrument", "date", *cols],
                     dtype={"instrument": str})
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.normalize()
    df = df.dropna(subset=["date", "instrument"])
    df = df.drop_duplicates(subset=["date", "instrument"], keep="last")
    wide = df.set_index(["date", "instrument"])[list(cols)].unstack("instrument")
    wide = wide.sort_index(axis=0).sort_index(axis=1)
    dates = pd.DatetimeIndex(wide.index)
    insts = pd.Index([str(c) for c in wide.columns])
    values = {c: np.ascontiguousarray(wide[c].to_numpy(dtype=np.float32)) for c in cols}
    return V4FactorPanel(dates=dates, insts=insts, values=values)


def load_v4_factor_panel(
    csv_path: str | Path | None = None,
    cols: tuple[str, ...] = V4_S_FEATURE_COLS,
    cache_path: str | Path | None = None,
    *,
    rebuild: bool = False,
) -> V4FactorPanel:
    """加载 V4 个股因子宽表（有 ``.npz`` 缓存 ⇒ 秒级；无则从长表现建）。"""
    csv_path = Path(csv_path or C.STOCK_FACTOR_CSV)
    cache_path = Path(cache_path or C.STOCK_FACTOR_WIDE_NPZ)
    if cache_path.is_file() and not rebuild:
        blob = np.load(cache_path, allow_pickle=False)
        dates = pd.DatetimeIndex(pd.to_datetime(blob["dates"].astype("datetime64[ns]")))
        insts = pd.Index(blob["insts"].astype(str))
        values = {c: blob[c] for c in cols if c in blob}
        missing = [c for c in cols if c not in values]
        if missing:
            raise RuntimeError(f"🔴 缓存 {cache_path} 缺因子列：{missing}")
        return V4FactorPanel(dates=dates, insts=insts, values=values)
    panel = _build_wide_from_long(csv_path, cols)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(cache_path,
             dates=panel.dates.values.astype("datetime64[ns]").astype("int64"),
             insts=panel.insts.to_numpy(dtype=object).astype(str),
             **{c: panel.values[c] for c in cols})
    meta = {
        "built_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
        "n_dates": int(len(panel.dates)),
        "n_insts": int(len(panel.insts)),
        "cols": list(cols),
        "date_range": [str(panel.dates.min().date()), str(panel.dates.max().date())],
        "source_csv": str(csv_path),
        "note": "🔴 面板由 v4/factors/build_panel.py 产出（PIT 公告日对齐 + 自身 3 年分位）",
    }
    Path(str(cache_path) + ".meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return panel


# ----------------------------------------------------------------- qlib loader
def _qlib_loader_base():
    from qlib.data.dataset.loader import QlibDataLoader

    return QlibDataLoader


def _make_loader_class():
    """构造 V4 loader 的真实实现（延迟到 qlib 可用时）。

    🔴 **为什么是 ``QlibDataLoader`` 的子类而不是另开一个字段组**：qlib 的
       ``LGBModel`` 训练取 ``col_set=["feature","label"]``、预测取
       ``col_set="feature"`` ⇒ 另开一组 ⇒ 模型**根本看不到** V4 因子
       ⇒ 实验会变成「没加因子」的空跑。
    """
    from qlib.data.dataset.loader import QlibDataLoader

    class _V4FactorLoaderImpl(QlibDataLoader):
        """在 ``QlibDataLoader`` 的基础上多挂 V4 因子列。"""

        def __init__(self, *args: Any, v4_panel: V4FactorPanel | None = None,
                     **kwargs: Any):
            super().__init__(*args, **kwargs)
            self.v4_panel = v4_panel

        def load_group_df(self, instruments, exprs, names, start_time=None,
                          end_time=None, gp_name=None):
            df = super().load_group_df(instruments, exprs, names, start_time,
                                        end_time, gp_name)
            if gp_name != "feature" or self.v4_panel is None or df.empty:
                return df
            idx = df.index
            datetimes = pd.DatetimeIndex(idx.get_level_values("datetime"))
            instruments_lv = pd.Index([str(x) for x in idx.get_level_values("instrument")])
            data = {c: self.v4_panel.lookup(c, datetimes, instruments_lv)
                    for c in self.v4_panel.cols}
            v4 = pd.DataFrame(data, index=idx)
            # 🔴 与 Alpha158 列**同一个 index** ⇒ concat 不新增行（缺 ⇒ NaN）
            return pd.concat([df, v4], axis=1)

    return _V4FactorLoaderImpl


# ----------------------------------------------------------------- 处理器
def fillna_keep_nan_class():
    """🔴 **只填 Alpha158 列的 NaN**、**V4 因子列的 NaN 原样保留**的填充器。

    🔴 qlib 自带 ``Fillna(fields_group="feature")`` 会把**整个 feature 组**的 NaN
       填成 0 ⇒ V4 因子列也会被填 ⇒ **违反「禁全局均值填充、保留 NaN 交给
       LightGBM 原生分桶」** ⇒ 必须用本类顶替。

    🔴 ``keep_nan_cols`` 为空 ⇒ 行为与 qlib ``Fillna`` **完全一致**（对照臂用）。
    """

    from qlib.data.dataset.processor import Processor

    class FillnaKeepNaN(Processor):
        """把「非保留列」的 NaN 填成 ``fill_value``；保留列的 NaN **不动**。"""

        def __init__(self, keep_nan_cols: tuple[str, ...] = (), fill_value: float = 0.0):
            self.keep_nan_cols = tuple(str(c) for c in keep_nan_cols)
            self.fill_value = float(fill_value)

        def __call__(self, df: pd.DataFrame) -> pd.DataFrame:
            if not self.keep_nan_cols:
                # 🔴 与 qlib ``Fillna`` 同写法（同字段组 ⇒ 同 dtype ⇒ 逐位一致）
                df["feature"] = df["feature"].fillna(self.fill_value)
                return df
            cols = df.columns
            last = (cols.get_level_values(-1) if isinstance(cols, pd.MultiIndex)
                    else cols)
            keep = set(self.keep_nan_cols)
            fill_cols = cols[~last.isin(keep)]
            if len(fill_cols) == 0:
                return df
            df.loc(axis=1)[fill_cols] = df[fill_cols].fillna(self.fill_value)
            return df

    return FillnaKeepNaN


def frozen_norm_class():
    """**训练期拟合 → 推理期冻结**的 ``ZScoreNorm``（V2 本地复刻，**不 import V2**）。

    🔴 与 V2 同款：``fit`` 窗若不在数据窗内 ⇒ ``np.nanmean`` 静默返回 NaN
       ⇒ 特征全 NaN ⇒ 分数塌成常数 ⇒ 因此推理期**必须**用训练期冻结的统计量。
    """

    from qlib.data.dataset.processor import ZScoreNorm

    class FrozenZScoreNorm(ZScoreNorm):
        """复用训练期统计量的 ZScoreNorm（推理期不再拟合）。"""

        def fit(self, df: pd.DataFrame = None):
            if getattr(self, "mean_train", None) is None or getattr(self, "std_train", None) is None:
                raise ValueError("FrozenZScoreNorm 尚未注入训练期统计量")
            return self

    return FrozenZScoreNorm


# ----------------------------------------------------------------- handler
def alpha158_v4_handler_class(drop: tuple[str, ...] = ()):
    """返回**按名消融** + **带 V4 因子列**的 handler 类。"""

    from qlib.data.dataset.handler import DataHandlerLP
    from qlib.contrib.data.handler import check_transform_proc

    class Alpha158V4(DataHandlerLP):
        """Alpha158 宽表 ＋ V4 的 PIT 基本面/资金流列。"""

        def __init__(self, instruments="csi300", start_time=None, end_time=None,
                     label=None, infer_processors=(), learn_processors=(),
                     fit_start_time=None, fit_end_time=None,
                     v4_panel: V4FactorPanel | None = None,
                     **kwargs: Any):
            infer_processors = check_transform_proc(list(infer_processors),
                                                   fit_start_time, fit_end_time)
            learn_processors = check_transform_proc(list(learn_processors),
                                                    fit_start_time, fit_end_time)
            loader_cls = _make_loader_class()
            # 🔴 qlib 的 loader config 要求 ``(exprs, names)`` 两个平行 list
            #    （**不是** ``[(name, expr), ...]`` ⇒ 顺序反了会报 "too many values"）
            cfg = alpha158_feature_config(drop)
            exprs = [expr for _, expr in cfg]
            names = [name for name, _ in cfg]
            loader = loader_cls(
                config={"feature": (exprs, names), "label": label},
                v4_panel=v4_panel,
            )
            super().__init__(instruments=instruments, start_time=start_time,
                             end_time=end_time, data_loader=loader,
                             infer_processors=infer_processors,
                             learn_processors=learn_processors, **kwargs)

    return Alpha158V4
