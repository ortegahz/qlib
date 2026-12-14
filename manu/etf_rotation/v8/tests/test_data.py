"""v8 数据层单测：确定性 / cn_data 实测口径 / PIT 可交易池原因码。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

运行（服务器）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest \
        manu/etf_rotation/v8/tests/test_data.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from v8.data.mock_source import MockSource  # noqa: E402
from v8.data.poison import PoisonAfterDate  # noqa: E402
from v8.data.universe import (  # noqa: E402
    REASON_CODES,
    REASON_DELISTED,
    REASON_LISTED_LT_60D,
    REASON_NAN_OHLC,
    REASON_NOT_LISTED_YET,
    REASON_SUSPENDED,
    ST_DISCLOSURE,
    ST_FILTER_APPLIED,
    build_universe,
    universe_summary,
)

SEED = 20261210
OHLC = ["open", "high", "low", "close"]


@pytest.fixture(scope="module")
def src() -> MockSource:
    return MockSource(n_symbols=40, n_days=420, seed=SEED)


@pytest.fixture(scope="module")
def cal(src) -> pd.DatetimeIndex:
    return src.calendar()


@pytest.fixture(scope="module")
def raw(src, cal) -> pd.DataFrame:
    return src.fetch(src.symbols(), cal[0], cal[-1])


@pytest.fixture(scope="module")
def inst(src) -> pd.DataFrame:
    return src.instruments().set_index("symbol")


@pytest.fixture(scope="module")
def universe(src, cal) -> pd.DataFrame:
    return build_universe(src, start=cal[0], end=cal[-1])


# ---------------------------------------------------------------- 确定性
def test_two_constructions_are_byte_identical(src, cal):
    other = MockSource(n_symbols=40, n_days=420, seed=SEED)
    syms = src.symbols()
    a = src.fetch_reindexed(syms, cal[0], cal[-1])
    b = other.fetch_reindexed(syms, cal[0], cal[-1])
    assert a.to_numpy(dtype=float).tobytes() == b.to_numpy(dtype=float).tobytes()
    ia = src.instruments()
    ib = other.instruments()
    assert ia.to_csv(index=False).encode() == ib.to_csv(index=False).encode()


# ---------------------------------------------------------------- cn_data 实测口径
def test_amount_over_volume_equals_0_1_close(raw):
    liq = raw.dropna(subset=["close", "volume", "amount"])
    liq = liq[(liq["volume"] > 0) & (liq["amount"] > 0)]
    assert len(liq) > 0
    ratio = float((liq["amount"] / liq["volume"] / liq["close"]).median())
    assert ratio == pytest.approx(0.1, rel=1e-9)


def test_suspension_is_missing_row(src, raw, cal, inst):
    rows = raw.groupby(level="symbol").size()
    short = [s for s in rows.index if rows[s] < len(cal)]
    assert short, "至少要有一只标的行数 < 日历长度（停牌缺行）"
    # 缺口必须落在该标的的 [start_date, end_date] 之内 ⇒ 才是真停牌而不是未上市/已退市
    true_susp = []
    for s in short:
        sd, ed = inst.loc[s, "start_date"], inst.loc[s, "end_date"]
        present = set(raw.xs(s, level="symbol").index)
        window = [d for d in cal if sd <= d <= ed]
        if len(window) > len(present):
            true_susp.append(s)
    assert true_susp, "要有标的在上市区间内缺行"


def test_has_nan_ohlc_rows(raw):
    assert int(raw[OHLC].isna().any(axis=1).sum()) > 0


def test_instruments_contain_delisted(inst, cal):
    delisted = inst[inst["end_date"] < cal[-1]]
    assert len(delisted) > 0, "instruments 必须含已退市标的（无幸存者偏差）"


# ---------------------------------------------------------------- 投毒器（零泄漏夹具）
def test_poison_keeps_past_bytes_and_changes_future(src, cal):
    cutoff = cal[len(cal) // 2]
    syms = src.symbols()
    clean = src.fetch_reindexed(syms, cal[0], cal[-1])
    poisoned = PoisonAfterDate(src, cutoff=cutoff).fetch_reindexed(syms, cal[0], cal[-1])
    past = clean.index.get_level_values("date") <= cutoff
    assert clean.loc[past].to_numpy(dtype=float).tobytes() == poisoned.loc[past].to_numpy(dtype=float).tobytes()
    future = clean.index.get_level_values("date") > cutoff
    assert future.sum() > 0
    changed = not np.array_equal(
        clean.loc[future].to_numpy(dtype=float), poisoned.loc[future].to_numpy(dtype=float)
    )
    assert changed, ">cutoff 的数据必须被篡改（否则泄漏门禁是假阳性）"


# ---------------------------------------------------------------- PIT 可交易池
def _reason(universe: pd.DataFrame, date, symbol) -> str:
    return universe.loc[(pd.Timestamp(date), symbol), "reason"]


def test_universe_reason_not_listed_yet(universe, cal, inst, raw):
    late = [s for s in inst.index if inst.loc[s, "start_date"] > cal[0]]
    assert late
    s = late[0]
    sd = inst.loc[s, "start_date"]
    before = cal[cal < sd]
    if len(before) == 0:
        pytest.skip("该标的没有上市前的交易日")
    assert _reason(universe, before[-1], s) == REASON_NOT_LISTED_YET


def test_universe_reason_listed_lt_60d(universe, cal, inst, raw):
    late = [s for s in inst.index if inst.loc[s, "start_date"] > cal[0]]
    picked = None
    for s in late:
        sd = inst.loc[s, "start_date"]
        if (sd, s) in raw.index:  # 上市当日有行 ⇒ 排除「停牌缺行」干扰
            picked = (s, sd)
            break
    assert picked is not None, "要有一只晚上市且上市当日有行情的标的"
    s, sd = picked
    assert _reason(universe, sd, s) == REASON_LISTED_LT_60D


def test_universe_reason_suspended(universe, cal, inst, raw):
    cal_pos = {d: i for i, d in enumerate(cal)}
    picked = None
    for s in inst.index:
        sd, ed = inst.loc[s, "start_date"], inst.loc[s, "end_date"]
        present = set(raw.xs(s, level="symbol").index)
        for d in cal:
            if not (sd <= d <= ed) or d in present:
                continue
            if cal_pos[d] - cal_pos[sd] + 1 >= 60:  # 已上市满 60 个交易日
                picked = (s, d)
                break
        if picked:
            break
    assert picked is not None, "要有一只停牌且已满 60 个交易日的标的"
    s, d = picked
    assert _reason(universe, d, s) == REASON_SUSPENDED


def test_universe_reason_nan_ohlc(universe, cal, inst, raw):
    cal_pos = {d: i for i, d in enumerate(cal)}
    bad = raw[OHLC].isna().any(axis=1)
    picked = None
    for (d, s) in raw.index[bad]:
        sd = inst.loc[s, "start_date"]
        if cal_pos[d] - cal_pos[sd] + 1 >= 60:
            picked = (s, d)
            break
    assert picked is not None, "要有 NaN-OHLC 行且已满 60 个交易日"
    s, d = picked
    assert _reason(universe, d, s) == REASON_NAN_OHLC


def test_universe_reason_delisted(universe, cal, inst):
    delisted = inst[inst["end_date"] < cal[-1]]
    assert len(delisted) > 0
    s = delisted.index[0]
    ed = inst.loc[s, "end_date"]
    after = cal[cal > ed]
    assert len(after) > 0
    assert _reason(universe, after[0], s) == REASON_DELISTED


def test_universe_flags_are_consistent(universe):
    assert (universe["tradable"] == (universe["reason"] == "")).all()


def test_universe_summary_discloses_unapplied_st_filter(universe):
    s = universe_summary(universe)
    assert s["st_filter_applied"] is False
    assert s["st_status_available"] is True  # 外部 PIT 源可用；本调用未传 st_status
    assert "ST" in s["st_disclosure"]
    assert set(s["reason_counts"]) == set(REASON_CODES)
    assert 0.0 < s["tradable_ratio"] < 1.0
    assert ST_FILTER_APPLIED is False
    assert "ST" in ST_DISCLOSURE
