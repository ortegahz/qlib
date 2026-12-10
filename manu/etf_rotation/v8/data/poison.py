"""零泄漏单测用的「未来数据污染器」。

🔴 隔离纪律：不 import / 不读 / 不写 `manu/etf_rotation/v5|v6`。

用法：
    src   = MockSource()  # 或 QlibSource()
    f1    = compute_factors(src.fetch_reindexed(syms, s, e))
    f2    = compute_factors(PoisonAfterDate(src, cutoff=T).fetch_reindexed(syms, s, e))
    assert f1.loc[:T] 与 f2.loc[:T] 逐字节一致   # T 日特征不得受 T+1 及之后数据影响
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .provider import DataSource

_PRICE_LIKE = ("open", "high", "low", "close", "vwap", "factor")


class PoisonAfterDate(DataSource):
    """包装任意 DataSource：把 `date > cutoff` 的所有行情篡改成垃圾值。"""

    name = "poisoned"

    def __init__(self, source: DataSource, cutoff, seed: int = 20261210) -> None:
        self._src = source
        self.cutoff = pd.Timestamp(cutoff)
        self._rng = np.random.RandomState(seed)

    # ---- 透传 ----
    def calendar(self) -> pd.DatetimeIndex:
        return self._src.calendar()

    def instruments(self) -> pd.DataFrame:
        return self._src.instruments()

    # ---- 污染 ----
    def poison_frame(self, df: pd.DataFrame) -> pd.DataFrame:
        if df is None or len(df) == 0:
            return df
        out = df.copy()
        mask = out.index.get_level_values("date") > self.cutoff
        n = int(mask.sum())
        if n == 0:
            return out
        for col in out.columns:
            vals = out.loc[mask, col].to_numpy(dtype=float, copy=True)
            if col in _PRICE_LIKE:
                vals = vals * self._rng.uniform(0.05, 20.0, size=n)
            else:  # volume / amount 等量类
                vals = vals * self._rng.uniform(0.0, 50.0, size=n)
            out.loc[mask, col] = vals
        return out

    def fetch(self, symbols, start, end) -> pd.DataFrame:
        return self.poison_frame(self._src.fetch(symbols, start, end))

    def fetch_reindexed(self, symbols, start, end) -> pd.DataFrame:
        return self.poison_frame(self._src.fetch_reindexed(symbols, start, end))
