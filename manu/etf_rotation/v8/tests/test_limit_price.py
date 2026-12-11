"""涨跌停价**制度口径**单测（2026-12-11 新增）。

背景：需求书给的是保守近似（`open >= prev_close × 1.098` / 创业板科创板 `1.198`）。
它能覆盖多数「涨停价被 0.01 元取整后略低于 1.10」的情形，但：
  * 旧实现 `open >= prev_close × 1.10` **会漏判**取整后的真涨停（例：前收 3.33 → 涨停价 3.66，比值 1.0991）；
  * 需求书的 1.098 **会漏判低价股**（例：前收 1.03 → 涨停价 1.13，比值 1.0971 < 1.098）。
制度正确口径 = 未复权除权参考价 × (1±幅度) → **四舍五入到 0.01 元**。本文件逐条钉死。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.config_v8 import (  # noqa: E402
    LIMIT_CHECK_MODE,
    _round_to_tick,
    is_limit_down,
    is_limit_down_ex,
    is_limit_up,
    is_limit_up_ex,
    limit_down_price,
    limit_up_price,
    reference_price,
)

MAIN = "SH600000"
CHINEXT = "SZ300001"
STAR = "SH688001"
BSE = "BJ430047"


def test_round_to_tick_is_half_up():
    assert _round_to_tick(1.005) == 1.01
    assert _round_to_tick(2.675) == 2.68
    assert _round_to_tick(3.663) == 3.66
    assert _round_to_tick(3.666) == 3.67


def test_reference_price_converts_adjusted_to_raw():
    assert reference_price(6.66, 2.0) == pytest.approx(3.33)
    assert reference_price(6.66, None) == 6.66
    assert reference_price(6.66, 0.0) == 6.66


def test_exchange_rounded_catches_tick_rounding_that_multiplier_misses():
    """前收 3.33（未复权）→ 涨停价 3.66（比值 1.0991）：旧 multiplier 判不出，制度口径判得出。"""
    assert limit_up_price(3.33, MAIN, factor=1.0) == 3.66
    assert is_limit_up_ex(3.66, 3.33, MAIN, factor=1.0, mode="exchange_rounded") is True
    assert is_limit_up_ex(3.65, 3.33, MAIN, factor=1.0, mode="exchange_rounded") is False
    # 旧口径漏判（3.66 < 3.33 × 1.10 = 3.663）
    assert is_limit_up_ex(3.66, 3.33, MAIN, factor=1.0, mode="multiplier") is False
    # 需求书字面阈值能覆盖这一档
    assert is_limit_up_ex(3.66, 3.33, MAIN, factor=1.0, mode="spec_multiplier") is True


def test_low_price_spec_threshold_misses_but_exchange_catches():
    """前收 1.03 → 涨停价 1.13（比值 1.0971 < 1.098）⇒ 需求书阈值漏判，制度口径不漏。"""
    assert limit_up_price(1.03, MAIN, factor=1.0) == 1.13
    assert is_limit_up_ex(1.13, 1.03, MAIN, factor=1.0, mode="exchange_rounded") is True
    assert is_limit_up_ex(1.13, 1.03, MAIN, factor=1.0, mode="spec_multiplier") is False
    assert is_limit_up_ex(1.12, 1.03, MAIN, factor=1.0, mode="exchange_rounded") is False


def test_exchange_rounded_uses_today_factor_space():
    """后复权空间输入：prev_close_adj=6.66 / open_adj=7.32，factor=2.0 ⇒ 未复权 3.33 → 3.66。"""
    assert is_limit_up_ex(7.32, 6.66, MAIN, factor=2.0, mode="exchange_rounded") is True
    assert is_limit_up_ex(7.30, 6.66, MAIN, factor=2.0, mode="exchange_rounded") is False


def test_limit_down_rounded():
    assert limit_down_price(3.33, MAIN, factor=1.0) == 3.00  # 2.997 → 3.00
    assert is_limit_down_ex(3.00, 3.33, MAIN, factor=1.0, mode="exchange_rounded") is True
    assert is_limit_down_ex(3.01, 3.33, MAIN, factor=1.0, mode="exchange_rounded") is False


def test_board_limits_rounded():
    assert limit_up_price(10.0, CHINEXT, factor=1.0) == 12.00
    assert limit_up_price(10.0, STAR, factor=1.0) == 12.00
    assert limit_up_price(10.0, BSE, factor=1.0) == 13.00
    assert limit_down_price(10.0, CHINEXT, factor=1.0) == 8.00


def test_st_five_percent_rounded():
    assert limit_up_price(10.0, MAIN, is_st=True, factor=1.0) == 10.50
    assert limit_down_price(10.0, MAIN, is_st=True, factor=1.0) == 9.50
    assert is_limit_up_ex(10.50, 10.0, MAIN, is_st=True, factor=1.0) is True
    assert is_limit_up_ex(10.49, 10.0, MAIN, is_st=True, factor=1.0) is False


def test_default_mode_and_fallback_without_factor():
    assert LIMIT_CHECK_MODE == "exchange_rounded"
    # factor 缺省 ⇒ 退化为 multiplier（与旧行为逐位一致）
    assert is_limit_up_ex(110.0, 100.0, MAIN) is True
    assert is_limit_up_ex(109.99, 100.0, MAIN) is False
    assert is_limit_down_ex(90.0, 100.0, MAIN) is True
    assert is_limit_down_ex(90.01, 100.0, MAIN) is False


def test_legacy_signatures_unchanged():
    """旧签名必须保持 multiplier 语义（既有单测与历史产物依赖它）。"""
    assert is_limit_up(110.0, 100.0, MAIN) is True
    assert is_limit_up(109.99, 100.0, MAIN) is False
    assert is_limit_down(90.0, 100.0, MAIN) is True
    assert is_limit_down(90.01, 100.0, MAIN) is False
