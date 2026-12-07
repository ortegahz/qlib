#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 V4 · **路线 B** 的时间切分 + embargo 硬隔离（**照抄 V2 ``v2/splits.py`` 口径**）。

🔴 **为什么不 import V2**：``rules.md §十四.184`` 铁律四 —— V4 包**不许 import 旧分支的
   可执行模块** ⇒ 这里**逐字复刻** V2 的切分逻辑与常量（数值全部来自
   :mod:`config_v4`，后者又逐项照抄 V2）⇒ **行为等价、代码独立**。

【复刻的三条硬红线】（与 V2 一致）

1. 训练名义段 ``2016-01-01 ~ 2021-12-31``，**末段按 embargo 裁剪**；
2. 验证段 ``2022-01-01 ~ 2023-12-31``（**起点不裁**）；
3. 测试段 ``2024-01-01 ~ 2026-11-03``（**单盲已消耗 ⇒ V4 绝不触碰**）。

🔴 **embargo 取 25 而不是 20（诚实披露，不藏）**：V2 标签退出窗口是 ``t+15 ~ t+25``
   ⇒ 只裁 20 个交易日时，最后一个训练样本的标签窗口会伸进验证段 ⇒ **结构性泄露**
   ⇒ ``effective_embargo = max(EMBARGO_DAYS, LABEL_HORIZON_DAYS) = 25``。
"""

from __future__ import annotations

import datetime as _dt
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import config_v4 as C


# ----------------------------------------------------------------- 交易日历
@lru_cache(maxsize=8)
def trading_calendar(start: str = "", end: str = "") -> tuple[_dt.date, ...]:
    """交易日历（来自 qlib ``cn_data/calendars/day.txt``，**只读**、不联网）。"""
    path = Path(C.CALENDAR_FILE)
    if not path.is_file():
        raise FileNotFoundError(f"交易日历不存在：{path}")
    out: list[_dt.date] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            day = _dt.date.fromisoformat(line)
            if start and day < _dt.date.fromisoformat(start):
                continue
            if end and day > _dt.date.fromisoformat(end):
                continue
            out.append(day)
    return tuple(out)


def _d(text: str) -> _dt.date:
    """把 ISO 字符串转成 ``date``（口径统一）。"""
    return _dt.date.fromisoformat(text)


def trading_days_before(day: _dt.date, n: int) -> _dt.date:
    """`day` 之前第 `n` 个**交易日**（不含 `day` 本身）。"""
    if n <= 0:
        raise ValueError(f"n 必须 ≥ 1（n={n}）")
    cal = trading_calendar()
    prior = [d for d in cal if d < day]
    if len(prior) < n:
        raise ValueError(f"日历里 {day} 之前不足 {n} 个交易日")
    return prior[-n]


def label_window_end(sample_day: _dt.date, horizon: int | None = None) -> _dt.date:
    """样本日 `sample_day` 的**标签窗口结束日**（= t+horizon 的那个交易日）。"""
    h = int(horizon if horizon is not None else C.LABEL_HORIZON_DAYS)
    cal = trading_calendar()
    idx = None
    for i, d in enumerate(cal):
        if d == sample_day:
            idx = i
            break
    if idx is None:
        raise ValueError(f"{sample_day} 不在交易日历里")
    end_idx = idx + h
    if end_idx >= len(cal):
        return cal[-1]
    return cal[end_idx]


def effective_embargo_days() -> int:
    """实际 embargo（交易日）= max(规格下限 20, 标签窗口末端 25) = **25**。"""
    return max(int(C.EMBARGO_DAYS), int(C.LABEL_HORIZON_DAYS))


# ----------------------------------------------------------------- 默认切分
@dataclass(frozen=True)
class SplitSpec:
    """默认切分规格（**训练末样本日已被 embargo 裁剪**）。"""

    start_time: str
    train_start: str
    train_end_raw: str
    train_end: str
    valid_start: str
    valid_end: str
    test_start: str
    test_end: str
    fit_start: str
    fit_end: str
    embargo_days: int

    def as_dict(self) -> dict:
        return {
            "start_time": self.start_time, "train_start": self.train_start,
            "train_end_raw": self.train_end_raw, "train_end": self.train_end,
            "valid_start": self.valid_start, "valid_end": self.valid_end,
            "test_start": self.test_start, "test_end": self.test_end,
            "fit_start": self.fit_start, "fit_end": self.fit_end,
            "embargo_days": self.embargo_days,
        }


def build_split(embargo_days: int | None = None) -> SplitSpec:
    """按真实交易日历构造默认切分规格（embargo 裁剪训练末段）。"""
    emb = effective_embargo_days() if embargo_days is None else int(embargo_days)
    train_end_raw = _d(C.TRAIN[1])
    train_end = trading_days_before(train_end_raw, emb)
    return SplitSpec(
        start_time=C.START_TIME,
        train_start=C.TRAIN[0],
        train_end_raw=train_end_raw.isoformat(),
        train_end=train_end.isoformat(),
        valid_start=C.VALID[0],
        valid_end=C.VALID[1],
        test_start=C.TEST[0],
        test_end=C.TEST[1],
        fit_start=C.FIT_START,
        fit_end=train_end.isoformat(),
        embargo_days=emb,
    )


def assert_split_discipline(spec: SplitSpec) -> None:
    """全套切分红线断言（顺序性 + embargo + fit 窗落在训练段内）。"""
    assert _d(spec.train_start) < _d(spec.train_end) <= _d(spec.train_end_raw), "训练段顺序异常"
    assert _d(spec.train_end) < _d(spec.valid_start), "训练段与验证段必须不相交"
    assert _d(spec.valid_start) <= _d(spec.valid_end) < _d(spec.test_start), "验证/测试段顺序异常"
    assert _d(spec.fit_start) >= _d(spec.train_start), "fit_start 必须落在训练段内"
    assert _d(spec.fit_end) <= _d(spec.train_end), "fit_end 必须落在（裁剪后的）训练段内"
    assert _d(spec.fit_end) == _d(spec.train_end), "fit_end 必须与裁剪后的训练末日一致"
    assert_no_label_overlap(spec)


def assert_no_label_overlap(spec: SplitSpec) -> None:
    """🔴 硬断言：训练末样本的**标签窗口结束日**必须 **< 验证集首样本日**。"""
    last_train = _d(spec.train_end)
    val_start = _d(spec.valid_start)
    lbl_end = label_window_end(last_train)
    if lbl_end >= val_start:
        raise AssertionError(
            f"🔴 embargo 失效：训练末样本 {last_train} 的标签窗口结束日 {lbl_end} "
            f"**不早于**验证集首样本日 {val_start} ⇒ 标签跨界泄露")
    if last_train > trading_days_before(_d(spec.train_end_raw), int(C.EMBARGO_DAYS)):
        raise AssertionError(
            f"🔴 embargo 不足：训练末样本 {last_train} 晚于"
            f"「{spec.train_end_raw} 前第 {C.EMBARGO_DAYS} 个交易日」")


def split() -> SplitSpec:
    """默认切分（embargo = 25）+ 全套断言。"""
    spec = build_split()
    assert_split_discipline(spec)
    return spec


# ----------------------------------------------------------------- 5 折滚动前推
@dataclass(frozen=True)
class FoldSpec:
    """滚动前推（expanding window）的一折切分规格（**照抄 V2 ``FoldSpec``**）。"""

    fold_id: int
    start_time: str
    train_start: str
    train_end_raw: str
    train_end: str
    valid_start: str
    valid_end: str
    test_start: str
    test_end: str
    fit_start: str
    fit_end: str
    embargo_days: int

    def as_dict(self) -> dict:
        return {
            "fold_id": self.fold_id, "start_time": self.start_time,
            "train_start": self.train_start, "train_end_raw": self.train_end_raw,
            "train_end": self.train_end, "valid_start": self.valid_start,
            "valid_end": self.valid_end, "test_start": self.test_start,
            "test_end": self.test_end, "fit_start": self.fit_start,
            "fit_end": self.fit_end, "embargo_days": self.embargo_days,
        }


def build_fold_spec(fold_id: int, embargo_days: int | None = None) -> FoldSpec:
    """构造第 ``fold_id`` 折的切分规格（**照抄 V2**）。"""
    table = {int(f[0]): f for f in C.WALK_FORWARD_FOLDS}
    fid = int(fold_id)
    if fid not in table:
        raise ValueError(
            f"🔴 折号非法：{fold_id}（合法 = {[int(f[0]) for f in C.WALK_FORWARD_FOLDS]}）")
    _, train_end_raw, valid_start, valid_end = table[fid]
    emb = effective_embargo_days() if embargo_days is None else int(embargo_days)
    train_end = trading_days_before(_d(valid_start), emb + 1)
    return FoldSpec(
        fold_id=fid,
        start_time=C.START_TIME,
        train_start=C.WALK_FORWARD_TRAIN_START,
        train_end_raw=train_end_raw,
        train_end=train_end.isoformat(),
        valid_start=valid_start,
        valid_end=valid_end,
        test_start=valid_start,
        test_end=valid_end,
        fit_start=C.WALK_FORWARD_TRAIN_START,
        fit_end=train_end.isoformat(),
        embargo_days=emb,
    )


def assert_fold_discipline(spec: FoldSpec) -> None:
    """🔴 折级切分红线断言（顺序性 + embargo + **绝不触碰测试段**）。"""
    if _d(spec.train_start) >= _d(spec.train_end):
        raise AssertionError(f"🔴 折 {spec.fold_id}：训练段顺序异常")
    if _d(spec.train_end) > _d(spec.train_end_raw):
        raise AssertionError(
            f"🔴 折 {spec.fold_id}：训练末日 {spec.train_end} 晚于名义末日 {spec.train_end_raw}")
    if _d(spec.train_end) >= _d(spec.valid_start):
        raise AssertionError(f"🔴 折 {spec.fold_id}：训练段与验证段相交")
    if _d(spec.valid_start) > _d(spec.valid_end):
        raise AssertionError(f"🔴 折 {spec.fold_id}：验证段倒挂")
    # 🔴🔴 **绝不触碰测试段**（单盲已消耗）
    if _d(spec.valid_end) >= _d(C.TEST[0]):
        raise AssertionError(
            f"🔴 折 {spec.fold_id}：验证段末日 {spec.valid_end} 触碰测试段"
            f"（{C.TEST[0]} 起）⇒ 滚动前推**只许**在 2019~2023 做")
    if _d(spec.fit_start) < _d(spec.train_start):
        raise AssertionError(f"🔴 折 {spec.fold_id}：fit_start 落在训练段之外")
    if _d(spec.fit_end) != _d(spec.train_end):
        raise AssertionError(f"🔴 折 {spec.fold_id}：fit_end 必须等于裁剪后的训练末日")
    lbl_end = label_window_end(_d(spec.train_end))
    if lbl_end >= _d(spec.valid_start):
        raise AssertionError(
            f"🔴 折 {spec.fold_id} embargo 失效：训练末样本 {spec.train_end} 的标签窗口"
            f"结束日 {lbl_end} **不早于**验证段首日 {spec.valid_start} ⇒ 标签跨界泄露")
    upper = trading_days_before(_d(spec.train_end_raw), int(C.EMBARGO_DAYS))
    if _d(spec.train_end) > upper:
        raise AssertionError(
            f"🔴 折 {spec.fold_id} embargo 不足：训练末样本 {spec.train_end} 晚于"
            f"「{spec.train_end_raw} 前第 {C.EMBARGO_DAYS} 个交易日」（{upper}）")


def assert_fold_only(fold_id: int) -> FoldSpec:
    """构造 + 断言第 ``fold_id`` 折（**唯一入口** ⇒ 漏断言会直接报错）。"""
    spec = build_fold_spec(fold_id)
    assert_fold_discipline(spec)
    return spec


def val_end_without_label_leak() -> str:
    """🔴 val 打分窗口的**末日**（标签窗口末端 ≤ val 段末日 ⇒ 绝不伸进测试段）。

    🔴 **照抄 V2 ``run_v2.py::_val_end_without_label_leak``** —— 这是 V2 消融判定
       打出 ``n=46`` 个截面（2022-01-11 ~ 2023-11-21）的那把尺子。
    """
    cal = trading_calendar()
    valid_end = str(C.VALID[1])
    cut = max((i for i, d in enumerate(cal) if d.isoformat() <= valid_end), default=-1)
    idx = cut - int(C.LABEL_HORIZON_DAYS)
    if idx < 0:
        raise RuntimeError(
            f"🔴 交易日历里 {valid_end} 之前不足 {C.LABEL_HORIZON_DAYS} 个交易日 ⇒ 无法裁剪标签泄露")
    return cal[idx].isoformat()


def walk_forward_summary() -> dict:
    """5 折滚动前推的口径摘要（写进报告）。"""
    folds = []
    for fid, train_end_raw, valid_start, valid_end in C.WALK_FORWARD_FOLDS:
        spec = build_fold_spec(fid)
        folds.append({
            **spec.as_dict(),
            "last_train_label_window_end": label_window_end(_d(spec.train_end)).isoformat(),
        })
    return {
        "mode": "expanding_window_walk_forward",
        "n_folds": len(folds),
        "folds": folds,
        "oos_window": list(C.OOS_WINDOW),
        "embargo_days_spec_min": int(C.EMBARGO_DAYS),
        "embargo_days_effective": effective_embargo_days(),
        "label_horizon_days": int(C.LABEL_HORIZON_DAYS),
        "train_start": C.WALK_FORWARD_TRAIN_START,
        "test_window_sealed": list(C.TEST),
        "note": (
            "5 折 OOS 拼成 2019–2023 的纯样本外验证段；测试段（2024–2026）单盲已消耗，"
            "**任何新候选参数都不得回头用它验收**。"),
    }
