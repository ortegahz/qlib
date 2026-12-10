"""外部数据 PIT 口径单测（**不依赖真实外部文件**：全部用 tmp_path 造数）。

覆盖：
  1. `bare_code` 代码归一；
  2. 行业 PIT as-of（早于首条 ⇒ 缺失；兜底快照标 source）；
  3. 股本 PIT（以**公告日**为准，不是变动日）；
  4. ST 区间 `[start, end)`；
  5. `neutralize(mode="strict")` 接受 **PIT 面板**并逐日正交；
  6. `compute_market_return(tradable=...)` 只用可交易行。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.data import external as ext  # noqa: E402
from v8.features.chunked import compute_market_return  # noqa: E402
from v8.features.neutralize import MissingNeutralizationData, neutralize  # noqa: E402


def _grid(dates, symbols) -> pd.MultiIndex:
    return pd.MultiIndex.from_product(
        [pd.DatetimeIndex(dates), [str(s) for s in symbols]], names=["date", "symbol"]
    )


def _write_external(root: Path) -> None:
    (root / "bulk").mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "symbol": ["600001", "600001", "000002"],
            "effective_date": ["2020-01-02", "2021-01-04", "2019-01-02"],
            "industry_l1": ["银行", "非银金融", "电子"],
            "source": ["cninfo_p_stock2110_pit"] * 3,
        }
    ).to_csv(root / "industry_sw_l1_pit.csv", index=False)
    pd.DataFrame(
        {
            "股票代码": ["600003.SH", "000004.SZ"],
            "申万1级": ["计算机", "医药生物"],
        }
    ).to_csv(root / "bulk" / "sw_l1_current.csv", index=False)
    pd.DataFrame(
        {
            "symbol": ["600001", "600001", "000002"],
            "公告日期": ["2020-01-10", "2021-06-30", "2019-01-05"],
            "变动日期": ["2019-12-31", "2021-06-30", "2018-12-31"],
            "总股本": [10000.0, 20000.0, 5000.0],
            "已流通股份": [8000.0, 20000.0, 5000.0],
        }
    ).to_csv(root / "shares_pit.csv", index=False)
    pd.DataFrame(
        {
            "symbol": ["000002", "000002"],
            "start_date": ["2019-01-02", "2021-01-04"],
            "end_date": ["2021-01-04", ""],
            "name": ["ST测试", "测试股份"],
            "is_st": [True, False],
            "source": ["szse_name_change_pit"] * 2,
        }
    ).to_csv(root / "st_status_pit.csv", index=False)


def test_bare_code():
    assert ext.bare_code("SH600000") == "600000"
    assert ext.bare_code("600000") == "600000"
    assert ext.bare_code("600419.SH") == "600419"
    assert ext.bare_code("000005") == "000005"


def test_industry_pit_asof_and_fallback(tmp_path):
    _write_external(tmp_path)
    idx = _grid(["2019-06-03", "2020-06-01", "2021-06-01"], ["SH600001", "SZ000002", "SH600003"])
    ind, src = ext.build_industry_series(idx, root=tmp_path, allow_bulk_fallback=True)
    # 600001：2019-06 早于首条 PIT（2020-01-02）⇒ 缺失（不许向前外推）
    assert pd.isna(ind.loc[(pd.Timestamp("2019-06-03"), "SH600001")])
    assert src.loc[(pd.Timestamp("2019-06-03"), "SH600001")] == "missing"
    # 2020-06 → 银行；2021-06 → 非银金融（PIT 切换）
    assert ind.loc[(pd.Timestamp("2020-06-01"), "SH600001")] == "银行"
    assert ind.loc[(pd.Timestamp("2021-06-01"), "SH600001")] == "非银金融"
    # 000002 全程电子（PIT）
    assert ind.loc[(pd.Timestamp("2019-06-03"), "SZ000002")] == "电子"
    assert src.loc[(pd.Timestamp("2019-06-03"), "SZ000002")] == "cninfo_pit"
    # 600003 无 PIT ⇒ 兜底当前快照，且 source 必须标清楚
    assert ind.loc[(pd.Timestamp("2020-06-01"), "SH600003")] == "计算机"
    assert src.loc[(pd.Timestamp("2020-06-01"), "SH600003")] == "bulk_current_not_pit"


def test_industry_no_fallback_is_missing(tmp_path):
    _write_external(tmp_path)
    idx = _grid(["2020-06-01"], ["SH600003"])
    ind, src = ext.build_industry_series(idx, root=tmp_path, allow_bulk_fallback=False)
    assert pd.isna(ind.iloc[0])
    assert src.iloc[0] == "missing"


def test_shares_pit_uses_announce_date(tmp_path):
    _write_external(tmp_path)
    idx = _grid(["2020-01-09", "2020-01-10", "2021-06-29", "2021-06-30"], ["SH600001"])
    s = ext.build_shares_series(idx, root=tmp_path)
    # 公告日 2020-01-10 之前 ⇒ 缺失（**不是**用变动日 2019-12-31）
    assert pd.isna(s.loc[(pd.Timestamp("2020-01-09"), "SH600001")])
    assert s.loc[(pd.Timestamp("2020-01-10"), "SH600001")] == 10000.0
    assert s.loc[(pd.Timestamp("2021-06-29"), "SH600001")] == 10000.0
    assert s.loc[(pd.Timestamp("2021-06-30"), "SH600001")] == 20000.0


def test_st_intervals(tmp_path):
    _write_external(tmp_path)
    idx = _grid(["2019-06-03", "2021-01-04", "2021-06-01"], ["SZ000002", "SH600001"])
    st = ext.build_st_series(idx, root=tmp_path)
    assert bool(st.loc[(pd.Timestamp("2019-06-03"), "SZ000002")]) is True
    assert bool(st.loc[(pd.Timestamp("2021-01-04"), "SZ000002")]) is False  # end_date 当天已摘帽
    assert bool(st.loc[(pd.Timestamp("2021-06-01"), "SZ000002")]) is False
    assert bool(st.loc[(pd.Timestamp("2019-06-03"), "SH600001")]) is False  # 无记录 ⇒ 不伪造


def test_log_mktcap_uses_raw_price(tmp_path):
    _write_external(tmp_path)
    idx = _grid(["2020-06-01"], ["SH600001"])
    panel = pd.DataFrame({"close": [20.0], "factor": [2.0]}, index=idx)  # 后复权 20 ⇒ 未复权 10
    mc = ext.build_log_mktcap_series(panel, root=tmp_path, index=idx)
    assert mc.iloc[0] == pytest.approx(np.log(10000.0 * 1e4 * 10.0))


def test_neutralize_strict_accepts_pit_panels():
    dates = pd.date_range("2022-01-03", periods=3, freq="B")
    syms = [f"SH6000{i:02d}" for i in range(12)]
    idx = _grid(dates, syms)
    rng = np.random.RandomState(7)
    base = rng.normal(size=len(idx))
    ind = pd.Series(
        [("A" if s[-1] in "0123" else "B") for _d, s in idx], index=idx, dtype=object
    )
    mc = pd.Series(rng.normal(size=len(idx)), index=idx)
    y = pd.Series(base + ind.map({"A": 2.0, "B": -2.0}).to_numpy() + 0.5 * mc.to_numpy(), index=idx)
    out = neutralize(y.to_frame("factor"), industry_map=ind, log_mktcap=mc, mode="strict")
    rep = out.attrs["neutralize_report"]
    assert rep["mode"] == "strict" and rep["industry_applied"] and rep["log_mktcap_applied"]
    assert rep["pit_industry"] and rep["pit_log_mktcap"]
    # 残差应对行业哑变量与对数市值正交（逐日）
    for d in dates:
        sub = out.xs(d, level="date")["factor"]
        ind_d = ind.xs(d, level="date")
        mc_d = mc.xs(d, level="date")
        assert abs(float(sub[ind_d == "A"].mean()) - float(sub[ind_d == "B"].mean())) < 1e-8
        assert abs(float(np.corrcoef(sub.to_numpy(), mc_d.to_numpy())[0, 1])) < 1e-8


def test_neutralize_strict_fail_closed_on_pit_gap():
    dates = pd.date_range("2022-01-03", periods=2, freq="B")
    syms = [f"SH6000{i:02d}" for i in range(6)]
    idx = _grid(dates, syms)
    y = pd.Series(np.arange(len(idx), dtype=float), index=idx)
    ind = pd.Series(["A"] * len(idx), index=idx, dtype=object)
    mc = pd.Series(np.linspace(1, 2, len(idx)), index=idx)
    mc.iloc[0] = np.nan  # 制造 PIT 缺口
    with pytest.raises(MissingNeutralizationData):
        neutralize(y, industry_map=ind, log_mktcap=mc, mode="strict")


def test_market_return_respects_tradable():
    dates = pd.date_range("2022-01-03", periods=2, freq="B")
    syms = ["A", "B", "C"]
    idx = _grid(dates, syms)
    close = pd.Series([10.0, 10.0, 10.0, 11.0, 12.0, 10.0], index=idx)
    panel = pd.DataFrame({"close": close})
    tradable = pd.Series([True, True, False, True, True, False], index=idx)
    mkt = compute_market_return(panel, tradable=tradable)
    # 第 2 日：A 收益 0.1、B 收益 0.2、C 不可交易 ⇒ 均值 0.15
    assert mkt.iloc[1] == pytest.approx(0.15)
    mkt_all = compute_market_return(panel)
    assert mkt_all.iloc[1] == pytest.approx((0.1 + 0.2 + 0.0) / 3)
