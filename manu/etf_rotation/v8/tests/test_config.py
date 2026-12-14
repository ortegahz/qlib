"""v8 硬约束单测：把需求书的每条不可协商约束钉成断言。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`。

运行（服务器）：
    cd /tmp/pycharm_project_3b68a403 && \
      /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest \
        manu/etf_rotation/v8/tests/test_config.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from v8 import config_v8 as C  # noqa: E402


# ---------------------------------------------------------------- 1. 资金与持仓粒度
def test_capital_and_top_k():
    assert C.INITIAL_CAPITAL == 1_000_000.00
    assert C.TOP_K_MIN == 25
    assert C.TOP_K_MAX == 30
    assert C.TOP_K_MIN <= C.TOP_K <= C.TOP_K_MAX
    assert C.TOP_K_MAX < 200, "需求书严禁 200 只持仓"
    assert C.HOLD_BUFFER_RANK == 45
    assert C.LOT_SIZE == 100


# ---------------------------------------------------------------- 2. 费税与滑点（分项实算）
def test_friction_components():
    assert C.COMMISSION_RATE == 0.00025
    assert C.COMMISSION_MIN == 5.0
    assert C.TRANSFER_FEE_RATE == 0.00001
    assert C.STAMP_DUTY_RATE == 0.0005
    assert C.SLIPPAGE_RATE == 0.0005


def test_friction_aggregates():
    assert pytest.approx(0.00076) == C.BUY_FRICTION_RATE
    assert pytest.approx(0.00126) == C.SELL_FRICTION_RATE
    assert pytest.approx(0.00202) == C.ROUND_TRIP_FRICTION_RATE
    # 🔴 需求书「双边摩擦合计约 0.18%」是约数 ⇒ 以分项实算 0.202% 为准（差距必须披露）
    assert pytest.approx(0.0018, abs=1e-6) != C.ROUND_TRIP_FRICTION_RATE


# ---------------------------------------------------------------- 3. 买卖摩擦函数
def test_buy_cost_has_min_commission():
    small = C.buy_cost(1_000.0)
    assert small == pytest.approx(C.COMMISSION_MIN + 1_000.0 * (C.TRANSFER_FEE_RATE + C.SLIPPAGE_RATE))
    assert small == pytest.approx(5.51)
    big = C.buy_cost(100_000.0)
    assert big == pytest.approx(25.0 + 100_000.0 * (C.TRANSFER_FEE_RATE + C.SLIPPAGE_RATE))
    assert big == pytest.approx(76.0)


def test_sell_cost_adds_stamp_duty():
    assert C.sell_cost(100_000.0) == pytest.approx(
        25.0 + 100_000.0 * (C.STAMP_DUTY_RATE + C.TRANSFER_FEE_RATE + C.SLIPPAGE_RATE)
    )
    assert C.sell_cost(100_000.0) == pytest.approx(126.0)
    assert C.sell_cost(100_000.0) - C.buy_cost(100_000.0) == pytest.approx(50.0)
    assert C.sell_cost(1_000.0) == pytest.approx(
        C.COMMISSION_MIN + 1_000.0 * (C.STAMP_DUTY_RATE + C.TRANSFER_FEE_RATE + C.SLIPPAGE_RATE)
    )


def test_round_down_lots():
    assert C.round_down_lots(150) == 100
    assert C.round_down_lots(99) == 0
    assert C.round_down_lots(250) == 200
    assert C.round_down_lots(100) == 100
    assert C.round_down_lots(0) == 0


# ---------------------------------------------------------------- 4. 周期 / 标签 / 切分
def test_horizon_and_rolling_split():
    assert C.H_DAYS == 5
    assert C.H_DAYS_MIN == 3
    assert C.H_DAYS_MAX == 5
    assert C.H_DAYS_MIN <= C.H_DAYS <= C.H_DAYS_MAX
    assert C.EMBARGO_DAYS == C.H_DAYS + 2
    assert C.EMBARGO_DAYS == 7
    assert C.TRAIN_DAYS == 504
    assert C.PREDICT_DAYS == 63


# ---------------------------------------------------------------- 5. A 股制度
def test_limit_pct_table():
    assert C.LIMIT_PCT["main"] == 0.10
    assert C.LIMIT_PCT["chinext"] == 0.20
    assert C.LIMIT_PCT["star"] == 0.20
    assert C.LIMIT_PCT["bse"] == 0.30, "北交所 30% 是需求书未提、按制度补齐的"
    assert C.ST_LIMIT_PCT == 0.05
    assert C.T_PLUS_1 is True
    assert C.MIN_LISTED_DAYS == 60
    assert pytest.approx(1e-6) == C.LIMIT_TOLERANCE


@pytest.mark.parametrize(
    "symbol,board",
    [
        ("SH600000", "main"),
        ("SZ000001", "main"),
        ("SZ300001", "chinext"),
        ("SZ301001", "chinext"),
        ("SH688001", "star"),
        ("SH689001", "star"),
        ("BJ430047", "bse"),
        ("SZ430047", "bse"),
    ],
)
def test_board_of(symbol, board):
    assert C.board_of(symbol) == board


def test_limit_pct_mapping():
    assert C.limit_pct("SH600000") == 0.10
    assert C.limit_pct("SZ300001") == 0.20
    assert C.limit_pct("SH688001") == 0.20
    assert C.limit_pct("BJ430047") == 0.30


def test_is_limit_up_boundary():
    assert C.is_limit_up(110.0, 100.0, "SH600000") is True
    assert C.is_limit_up(109.99, 100.0, "SH600000") is False
    assert C.is_limit_up(120.0, 100.0, "SZ300001") is True
    assert C.is_limit_up(119.99, 100.0, "SZ300001") is False
    assert C.is_limit_up(130.0, 100.0, "BJ430047") is True
    assert C.is_limit_up(129.99, 100.0, "BJ430047") is False


def test_is_limit_down_boundary():
    assert C.is_limit_down(90.0, 100.0, "SH600000") is True
    assert C.is_limit_down(90.01, 100.0, "SH600000") is False
    assert C.is_limit_down(80.0, 100.0, "SZ300001") is True
    assert C.is_limit_down(70.0, 100.0, "BJ430047") is True
    assert C.is_limit_down(70.01, 100.0, "BJ430047") is False


# ---------------------------------------------------------------- 6. 数据口径常量
def test_data_conventions():
    assert C.PRICE_SPACE == "backward_adjusted"
    assert C.RAW_PRICE_EXPR == "close / factor"
    assert C.TURNOVER_KYUAN_EXPR == "amount / factor"
    assert C.VOLUME_UNIT == "lot_100_shares"
    assert C.AMOUNT_OVER_VOLUME_EQ == "0.1 * close"
    assert C.ADJCLOSE_FORBIDDEN is True
    assert C.CHANGE_FIELD_FORBIDDEN is True
    # 🔴 实测口径（2026-12-10，probe_cn_data.py 取证）：停牌 = **行存在但 OHLC 全 NaN**（1/213~1/566）；
    #    上市区间内**缺行 = 0** ⇒ 缺行只出现在未上市 / 已退市区间 ⇒ 停牌**不是**缺行。
    assert C.SUSPENSION_REPRESENTATION == "nan_ohlc_row"
    assert C.SUSPENSION_IS_MISSING_ROW is False
    assert C.NAN_OHLC_ROWS_TREATED_AS_UNTRADABLE is True


# ---------------------------------------------------------------- 7. 缺口必须显式披露
def test_external_pit_sources_are_available():
    """2026-12-14：行业 / 股本 / ST 外部 PIT 源已落盘；缺表仍由 loader fail-closed。"""
    assert C.INDUSTRY_MAP_AVAILABLE is True
    assert C.SHARES_OUTSTANDING_AVAILABLE is True
    assert C.ST_STATUS_AVAILABLE is True
