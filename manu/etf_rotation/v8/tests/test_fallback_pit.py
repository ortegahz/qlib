"""退市股 PIT 兜底（申万行业 bulk / 东财股本结构 / 巨潮公告 ST）的加载口径单测 —— 全部 tmp_path 造数。

🔴 核心纪律：**兜底只给「主表完全没有」的标的用**，绝不覆盖 / 混用主表既有 PIT 记录。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.data import external as ext  # noqa: E402
from v8.data.fetch_fallback_pit import announce_lag_days  # noqa: E402


def _grid(dates, symbols) -> pd.MultiIndex:
    return pd.MultiIndex.from_product(
        [pd.DatetimeIndex(dates), [str(s) for s in symbols]], names=["date", "symbol"]
    )


def _write_primary(root: Path) -> None:
    (root / "bulk").mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "symbol": ["600001"],
            "effective_date": ["2020-01-02"],
            "industry_l1": ["银行"],
            "industry_code": ["S480101"],
            "standard_code": ["008003"],
            "source": ["cninfo_p_stock2110_pit"],
        }
    ).to_csv(root / "industry_sw_l1_pit.csv", index=False)
    pd.DataFrame({"股票代码": ["600004.SH"], "申万1级": ["计算机"]}).to_csv(
        root / "bulk" / "sw_l1_current.csv", index=False
    )
    pd.DataFrame(
        {
            "symbol": ["600001"],
            "公告日期": ["2020-01-10"],
            "变动日期": ["2019-12-31"],
            "总股本": [10000.0],
            "已流通股份": [8000.0],
        }
    ).to_csv(root / "shares_pit.csv", index=False)
    pd.DataFrame(
        {
            "symbol": ["000002"],
            "start_date": ["2019-01-02"],
            "end_date": ["2021-01-04"],
            "name": ["ST测试"],
            "is_st": [True],
            "source": ["szse_name_change_pit"],
        }
    ).to_csv(root / "st_status_pit.csv", index=False)


def test_industry_fallback_only_for_symbols_absent_from_primary(tmp_path):
    _write_primary(tmp_path)
    pd.DataFrame(
        {
            # 600001 主表已有 ⇒ 兜底行必须被忽略；600002 / 600003 主表没有 ⇒ 用兜底
            "symbol": ["600001", "600002", "600003"],
            "effective_date": ["2019-01-01", "2018-01-01", "2021-01-01"],
            "industry_code": ["710101", "270101", "370101"],
            "industry_l1": ["计算机", "电子", "医药生物"],
            "source": ["sw_classify_pit_fallback"] * 3,
        }
    ).to_csv(tmp_path / "industry_sw_classify_pit.csv", index=False)
    idx = _grid(["2019-06-03", "2020-06-01", "2021-06-01"], ["SH600001", "SH600002", "SH600003", "SH600004"])
    ind, src = ext.build_industry_series(idx, root=tmp_path, allow_bulk_fallback=True)
    got = {(str(d.date()), s): (ind.loc[(d, s)], src.loc[(d, s)]) for d, s in idx}
    # 主表标的：永远是主表值（兜底不得覆盖）
    assert got[("2019-06-03", "SH600001")] == (None, "missing")  # 早于主表首条 ⇒ 缺失（不外推、不用兜底）
    assert got[("2020-06-01", "SH600001")] == ("银行", "cninfo_pit")
    assert got[("2021-06-01", "SH600001")] == ("银行", "cninfo_pit")
    # 主表没有的标的：兜底生效（且仍遵守 as-of：早于兜底首条 ⇒ 缺失）
    assert got[("2019-06-03", "SH600002")] == ("电子", "sw_classify_pit_fallback")
    assert got[("2020-06-01", "SH600003")] == (None, "missing")
    assert got[("2021-06-01", "SH600003")] == ("医药生物", "sw_classify_pit_fallback")
    # 兜底也没有 ⇒ 落到当前快照兜底
    assert got[("2021-06-01", "SH600004")] == ("计算机", "bulk_current_not_pit")


def test_industry_fallback_absent_file_is_noop(tmp_path):
    _write_primary(tmp_path)
    idx = _grid(["2021-06-01"], ["SH600001", "SH600002"])
    ind, src = ext.build_industry_series(idx, root=tmp_path, allow_bulk_fallback=False)
    assert ind.loc[(pd.Timestamp("2021-06-01"), "SH600001")] == "银行"
    assert src.loc[(pd.Timestamp("2021-06-01"), "SH600002")] == "missing"


def test_current_snapshot_fallback_is_disabled_by_default(tmp_path):
    _write_primary(tmp_path)
    idx = _grid(["2021-06-01"], ["SH600004"])
    ind, src = ext.build_industry_series(idx, root=tmp_path)
    assert ind.iloc[0] is None
    assert src.iloc[0] == "missing"


def test_sw_pit_fallback_beats_current_snapshot(tmp_path):
    _write_primary(tmp_path)
    pd.DataFrame(
        {
            "symbol": ["600002"],
            "effective_date": ["2018-01-01"],
            "industry_l1": ["电子"],
            "source": ["sw_classify_pit_fallback"],
        }
    ).to_csv(tmp_path / "industry_sw_classify_pit.csv", index=False)
    pd.DataFrame({"股票代码": ["600002.SH"], "申万1级": ["计算机"]}).to_csv(
        tmp_path / "bulk" / "sw_l1_current.csv", index=False
    )
    idx = _grid(["2021-06-01"], ["SH600002"])
    ind, src = ext.build_industry_series(idx, root=tmp_path, allow_bulk_fallback=True)
    assert ind.iloc[0] == "电子"
    assert src.iloc[0] == "sw_classify_pit_fallback"


def test_shares_fallback_uses_visibility_date(tmp_path):
    _write_primary(tmp_path)
    pd.DataFrame(
        {
            # 600001 主表已有 ⇒ 忽略；600002 的「公告日期」是**可见日**（变动日 + 滞后）
            "symbol": ["600001", "600002", "600002"],
            "公告日期": ["2019-01-01", "2020-01-10", "2021-06-30"],
            "变动日期": ["2018-12-31", "2019-12-31", "2021-06-30"],
            "总股本": [99999.0, 5000.0, 8000.0],
            "已流通股份": [99999.0, 5000.0, 8000.0],
            "变动原因": ["定期报告", "定期报告", "增发新股上市"],
            "lag_days": [0, 10, 0],
            "source": ["em_gbjg_delisted_lagged"] * 3,
        }
    ).to_csv(tmp_path / "shares_em_delisted.csv", index=False)
    idx = _grid(["2019-06-03", "2020-06-01", "2021-06-01"], ["SH600001", "SH600002"])
    sh = ext.build_shares_series(idx, root=tmp_path)
    # 600001：主表有该标的 ⇒ 兜底 99999 被忽略；2019-06-03 早于主表公告日 2020-01-10 ⇒ NaN（不用兜底顶替）
    assert pd.isna(sh.loc[(pd.Timestamp("2019-06-03"), "SH600001")])
    assert sh.loc[(pd.Timestamp("2020-06-01"), "SH600001")] == 10000.0
    assert pd.isna(sh.loc[(pd.Timestamp("2019-06-03"), "SH600002")])  # 早于可见日 ⇒ NaN
    assert sh.loc[(pd.Timestamp("2020-06-01"), "SH600002")] == 5000.0
    assert sh.loc[(pd.Timestamp("2021-06-01"), "SH600002")] == 5000.0


def test_st_announcement_table_fills_only_missing_symbols(tmp_path):
    _write_primary(tmp_path)
    pd.DataFrame(
        {
            "symbol": ["000002", "600001"],
            "start_date": ["2018-01-01", "2020-01-02"],
            "end_date": ["2019-01-01", "2021-01-04"],
            "name": ["", ""],
            "is_st": [True, True],
            "source": ["cninfo_announcement_title_pit"] * 2,
        }
    ).to_csv(tmp_path / "st_status_pit_ann.csv", index=False)
    (tmp_path / "st_ann_validation.json").write_text(
        json.dumps({"pass": True, "n_with_raw": 867, "metrics": {"precision": 0.98, "recall": 0.99}}),
        encoding="utf-8",
    )
    idx = _grid(["2018-06-01", "2019-06-03", "2020-06-01", "2021-06-01"], ["SZ000002", "SH600001"])
    st = ext.build_st_series(idx, root=tmp_path)
    # 000002：深市真值优先（ann 表里 2018 的区间被忽略）⇒ 2019-06-03 为 True（主表区间 2019-01-02~2021-01-04）
    assert bool(st.loc[(pd.Timestamp("2018-06-01"), "SZ000002")]) is False
    assert bool(st.loc[(pd.Timestamp("2019-06-03"), "SZ000002")]) is True
    # 600001：主表没有 ⇒ ann 区间生效
    assert bool(st.loc[(pd.Timestamp("2019-06-03"), "SH600001")]) is False
    assert bool(st.loc[(pd.Timestamp("2020-06-01"), "SH600001")]) is True
    assert bool(st.loc[(pd.Timestamp("2021-06-01"), "SH600001")]) is False


def test_st_announcement_table_requires_passing_validation(tmp_path):
    _write_primary(tmp_path)
    pd.DataFrame(
        {"symbol": ["600001"], "start_date": ["2020-01-02"], "end_date": [""], "is_st": [True]}
    ).to_csv(tmp_path / "st_status_pit_ann.csv", index=False)
    idx = _grid(["2020-06-01"], ["SH600001"])
    with pytest.raises(RuntimeError, match="缺少深市校验结果"):
        ext.build_st_series(idx, root=tmp_path)
    (tmp_path / "st_ann_validation.json").write_text(json.dumps({"pass": False}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="未通过深市"):
        ext.build_st_series(idx, root=tmp_path)


def test_coverage_report_discloses_sw_and_st_sources(tmp_path):
    _write_primary(tmp_path)
    pd.DataFrame(
        {"symbol": ["600002"], "effective_date": ["2018-01-01"], "industry_l1": ["电子"], "source": ["sw_classify_pit_fallback"]}
    ).to_csv(tmp_path / "industry_sw_classify_pit.csv", index=False)
    idx = _grid(["2021-06-01"], ["SH600001", "SH600002"])
    rep = ext.coverage_report(idx, root=tmp_path)
    assert rep["industry_sw_fallback_ratio"] == pytest.approx(0.5)
    assert rep["st_ann_enabled"] is False
    assert "未施加" in rep["st_source_note"]


@pytest.mark.parametrize(
    "reason,lag",
    [
        ("定期报告", 120),
        ("定期报告,可转债转股", 120),
        ("可转债转股", 15),
        ("期权行权", 15),
        ("其他", 15),
        ("增发新股上市", 5),
        ("股份回购", 5),
        ("限售股份上市", 0),
        ("转增", 0),
        ("送股,转增", 0),
        ("股权分置", 0),
        ("A股上市", 0),
        ("未知原因XYZ", 15),
        ("", 15),
        (None, 15),
    ],
)
def test_announce_lag_days(reason, lag):
    assert announce_lag_days(reason) == lag
