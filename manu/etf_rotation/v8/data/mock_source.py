"""确定性合成数据源（无数据环境自检 / 单测夹具）。

🔴 隔离纪律：不 import / 不读 / 不写 `manu/etf_rotation/v5|v6`。

刻意复刻 cn_data 的实测口径（见 `v8/config_v8.py` 第 7 节）：
  * close/open/high/low/vwap = **后复权**（上市首日 = 1.0）
  * factor = close / 未复权价（含分红/送转跳变）
  * volume = 手；amount = 0.1 * volume * close（实测恒等式）
  * 停牌 = **缺行**；另有少量 NaN-OHLC 行；含晚上市与已退市标的
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .provider import RAW_FIELDS, DataSource

_BOARD_PREFIXES = ("SH60", "SZ00", "SZ300", "SH688", "BJ43")


class MockSource(DataSource):
    """固定种子 ⇒ 两次构造得到逐字节相同的面板（bit-identical 可测）。"""

    name = "mock"

    def __init__(
        self,
        n_symbols: int = 40,
        n_days: int = 420,
        seed: int = 20261210,
        start: str = "2020-01-02",
        n_late_listings: int = 5,
        n_delisted: int = 3,
        n_suspended: int = 6,
        n_nan_rows: int = 4,
    ) -> None:
        rng = np.random.RandomState(seed)
        self.seed = seed
        self._cal = pd.DatetimeIndex(pd.bdate_range(start, periods=n_days), name="date")
        syms = [f"{_BOARD_PREFIXES[i % len(_BOARD_PREFIXES)]}{1000 + i:04d}" for i in range(n_symbols)]
        self._symbols = syms
        n = len(syms)

        list_idx = np.zeros(n, dtype=int)
        delist_idx = np.full(n, n_days - 1, dtype=int)
        if n_late_listings:
            pick = rng.choice(n, size=min(n_late_listings, n), replace=False)
            list_idx[pick] = rng.randint(30, max(31, n_days // 2), size=len(pick))
        if n_delisted:
            pick = rng.choice(n, size=min(n_delisted, n), replace=False)
            delist_idx[pick] = rng.randint(n_days // 2, max(n_days // 2 + 1, n_days - 10), size=len(pick))

        self._inst = pd.DataFrame(
            {
                "symbol": syms,
                "start_date": self._cal[list_idx],
                "end_date": self._cal[delist_idx],
            }
        )

        susp = set(rng.choice(n, size=min(n_suspended, n), replace=False).tolist()) if n_suspended else set()
        nan_syms = set(rng.choice(n, size=min(n_nan_rows, n), replace=False).tolist()) if n_nan_rows else set()

        frames = []
        for si, s in enumerate(syms):
            a, b = int(list_idx[si]), int(delist_idx[si])
            days = self._cal[a : b + 1]
            m = len(days)
            if m < 30:
                continue
            ret = rng.normal(0.0002, 0.02, size=m)
            ret[0] = 0.0
            close = np.cumprod(1.0 + ret)
            close[0] = 1.0                                  # 后复权：上市首日归一 1.0
            events = rng.rand(m) < 0.01                      # 分红 / 送转
            events[0] = False
            jumps = np.where(events, rng.uniform(1.003, 1.35, size=m), 1.0)
            factor = rng.uniform(0.05, 0.8) * np.cumprod(jumps)
            intraday = np.abs(rng.normal(0.0, 0.008, size=m))
            open_ = close * (1.0 + rng.normal(0.0, 0.004, size=m))
            high = np.maximum(open_, close) * (1.0 + intraday)
            low = np.minimum(open_, close) * (1.0 - intraday)
            volume = np.exp(rng.normal(13.0, 0.6, size=m))    # 手
            amount = 0.1 * volume * close                     # 实测恒等式
            vwap = np.clip(close * (1.0 + rng.normal(0.0, 0.003, size=m)), low, high)
            df = pd.DataFrame(
                {
                    "open": open_,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": volume,
                    "amount": amount,
                    "factor": factor,
                    "vwap": vwap,
                },
                index=pd.MultiIndex.from_product([days, [s]], names=["date", "symbol"]),
            )
            if si in susp:                                   # 停牌 = 缺行
                k = int(rng.randint(5, 16))
                st = int(rng.randint(10, max(11, m - k - 5)))
                df = df.drop(df.index[st : st + k])
            if si in nan_syms:                               # 少量 NaN-OHLC 行
                pos = int(rng.randint(5, max(6, len(df) - 5)))
                df.iloc[pos, df.columns.get_indexer(["open", "high", "low", "close"])] = np.nan
            frames.append(df)

        self._panel = pd.concat(frames).sort_index()[list(RAW_FIELDS)]

    # ---- DataSource 接口 ----
    def calendar(self) -> pd.DatetimeIndex:
        return self._cal

    def instruments(self) -> pd.DataFrame:
        return self._inst.copy()

    def symbols(self) -> list[str]:
        return list(self._symbols)

    def fetch(self, symbols, start, end) -> pd.DataFrame:
        df = self._panel
        syms = sorted(set(symbols))
        if syms:
            df = df[df.index.get_level_values("symbol").isin(syms)]
        d = df.index.get_level_values("date")
        df = df[(d >= pd.Timestamp(start)) & (d <= pd.Timestamp(end))]
        return df.copy()
