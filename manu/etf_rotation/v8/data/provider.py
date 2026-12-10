"""v8 数据源：自包含解析顺序 + QlibSource（cn_data）。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。
解析顺序（单一事实源）：
    显式参数 > env `V8_QLIB_PROVIDER_URI` > 服务器 `cn_data` > `cn_data_live` > None（⇒ 用 mock）
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Sequence

import pandas as pd

ENV_PROVIDER = "V8_QLIB_PROVIDER_URI"
SERVER_CN_DATA = "/mnt/data/siping/datasets/manu/etf_rotation/datasets/qlib/cn_data"
SERVER_CN_DATA_LIVE = "/mnt/data/siping/datasets/manu/etf_rotation/datasets/qlib/cn_data_live"

#: v8 需要的原始字段（qlib `$field`）；复权由 v8 自己按 factor 计算，不依赖 `$adjclose`
RAW_FIELDS: tuple[str, ...] = (
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "factor",
    "vwap",
)


class DataSource:
    """数据源抽象接口（v8 自包含）。"""

    name: str = "base"

    def calendar(self) -> pd.DatetimeIndex:
        raise NotImplementedError

    def instruments(self) -> pd.DataFrame:
        """返回 columns=[symbol, start_date, end_date]（日期为 Timestamp）。"""
        raise NotImplementedError

    def fetch(self, symbols: Sequence[str], start, end) -> pd.DataFrame:
        """返回 MultiIndex(date, symbol) 的原始字段面板（**只含数据源里真实存在的行**）。"""
        raise NotImplementedError

    def fetch_reindexed(self, symbols: Sequence[str], start, end) -> pd.DataFrame:
        """fetch 后按 (日历 × symbols) 补齐 ⇒ 停牌 / 未上市 / 已退市 显式成为 NaN 行。"""
        df = self.fetch(symbols, start, end)
        cal = self.calendar()
        cal = cal[(cal >= pd.Timestamp(start)) & (cal <= pd.Timestamp(end))]
        idx = pd.MultiIndex.from_product(
            [pd.DatetimeIndex(cal), sorted(set(symbols))], names=["date", "symbol"]
        )
        return df.reindex(idx)


def resolve_provider_uri(explicit: str | Path | None = None) -> Path | None:
    """按 显式 > env > 服务器 cn_data > cn_data_live 解析；都不可用 ⇒ None（调用方改用 mock）。"""
    cands: list[str | Path] = []
    if explicit:
        cands.append(explicit)
    env = os.environ.get(ENV_PROVIDER)
    if env:
        cands.append(env)
    cands += [SERVER_CN_DATA, SERVER_CN_DATA_LIVE]
    for c in cands:
        p = Path(c)
        if (p / "calendars").is_dir() and (p / "features").is_dir():
            return p
    return None


class QlibSource(DataSource):
    """qlib cn_data 数据源。"""

    name = "qlib"

    def __init__(self, provider_uri: str | Path | None = None, region: str = "cn"):
        self.provider_uri = Path(provider_uri) if provider_uri else resolve_provider_uri()
        if self.provider_uri is None:
            raise FileNotFoundError(
                f"找不到 qlib 数据目录（env {ENV_PROVIDER} / {SERVER_CN_DATA} / {SERVER_CN_DATA_LIVE}）"
            )
        self.region = region
        self._inited = False
        self._cal: pd.DatetimeIndex | None = None

    def _ensure(self) -> None:
        if not self._inited:
            import qlib  # 延迟 import：无数据环境也能 import 本模块

            qlib.init(provider_uri=str(self.provider_uri), region=self.region)
            self._inited = True

    def calendar(self) -> pd.DatetimeIndex:
        self._ensure()
        if self._cal is None:
            from qlib.data import D

            self._cal = pd.DatetimeIndex(D.calendar(freq="day"))
        return self._cal

    def instruments(self) -> pd.DataFrame:
        """直接读 `instruments/all.txt`（单一事实源；含退市股 ⇒ 无幸存者偏差）。"""
        f = self.provider_uri / "instruments" / "all.txt"
        df = pd.read_csv(
            f, sep="\t", header=None, names=["symbol", "start_date", "end_date"], dtype={"symbol": str}
        )
        if df["symbol"].isna().any() or df["start_date"].isna().any():
            raise ValueError(f"{f} 格式异常：期望 3 列 symbol/start_date/end_date")
        df["start_date"] = pd.to_datetime(df["start_date"])
        df["end_date"] = pd.to_datetime(df["end_date"])
        return df

    def fetch(self, symbols: Iterable[str], start, end) -> pd.DataFrame:
        self._ensure()
        from qlib.data import D

        syms = sorted(set(symbols))
        if not syms:
            return pd.DataFrame(columns=list(RAW_FIELDS))
        fields = [f"${c}" for c in RAW_FIELDS]
        df = D.features(syms, fields, start_time=str(start), end_time=str(end), freq="day")
        if df is None or len(df) == 0:
            return pd.DataFrame(columns=list(RAW_FIELDS))
        df = df.copy()
        df.columns = [str(c).lstrip("$") for c in df.columns]
        # qlib 返回 (instrument, datetime) ⇒ 换成 v8 约定的 (date, symbol)
        df = df.swaplevel().sort_index()
        df.index.names = ["date", "symbol"]
        return df
