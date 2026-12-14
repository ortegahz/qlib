"""v8 滚动前向切分：过去 504 日训练 → embargo 隔离 → 未来 63 日预测。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

切分口径（`config_v8.py` 第 6 节：TRAIN_DAYS=504 / PREDICT_DAYS=63 / EMBARGO_DAYS=H+2=7）：
  * 第 k 折（k = 0, 1, 2, ...）：
      - 训练窗 = `dates[k·predict : k·predict + train]`（长度 504）
      - 训练末日 = `train_end = k·predict + train − 1`
      - 测试窗 = `dates[train_end + embargo + 1 : train_end + embargo + 1 + predict]`（长度 63）
  * ⇒ **训练末 + embargo < 测试首**（严格，不取等号）；被隔离掉的交易日正好是
    `train_end+1 … train_end+embargo`（**完整 7 天**）。这覆盖训练集最后一天的标签
    （T+1 买 / T+1+H 卖）会用到的未来价，并额外留出 1 天 ⇒ 测试集不与训练标签重叠。
  * 训练窗每折向前滑动 `predict` 个交易日 ⇒ 各折测试窗**互不重叠**且连续。

跨折语义（必须知情）：第 k 折的训练窗会包含第 k−1 折的测试期
—— 这是 walk-forward 的正常语义（做第 k 折时那些日子已是历史），但**不等于**
"训练窗与任意测试窗互斥"。要严格互斥请用固定分块推进，代价是丢弃大量历史。

🔴 数据不足 ⇒ **抛错**，绝不静默返回空列表（空 split 会让回测"看起来跑过了"）。
"""

from __future__ import annotations

from typing import Sequence

import numpy as np

from ..config_v8 import EMBARGO_DAYS, PREDICT_DAYS, TRAIN_DAYS

__all__ = [
    "InsufficientHistoryError",
    "SplitValidationError",
    "assert_cross_fold_isolation",
    "assert_no_overlap",
    "drop_previous_test_splits",
    "fixed_block_splits",
    "make_splits",
    "walk_forward_splits",
]


class InsufficientHistoryError(ValueError):
    """历史长度不足以切出至少一折（⇒ 必须报错，不许静默产出空 split）。"""


class SplitValidationError(ValueError):
    """切分校验失败（训练/测试重叠、隔离带不足、索引非法等）。"""


def _as_sorted_dates(dates: Sequence) -> list:
    """校验日期轴：非空 + 严格递增（不排序、不去重，静默改写会毁掉切分口径）。"""
    seq = list(dates)
    if not seq:
        raise InsufficientHistoryError("dates 为空：无法切分")
    for prev, cur in zip(seq, seq[1:]):
        if not prev < cur:
            raise ValueError(f"dates 必须严格递增（发现 {prev!r} >= {cur!r}）")
    return seq


def walk_forward_splits(
    dates: Sequence,
    train: int = TRAIN_DAYS,
    predict: int = PREDICT_DAYS,
    embargo: int = EMBARGO_DAYS,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """滚动前向切分 ⇒ `list[(train_idx, test_idx)]`（下标是 `dates` 的**位置**）。

    参数
    ----
    dates : 交易日序列（Timestamp / ISO 字符串均可），必须非空且严格递增
    train : 训练窗长度（交易日），默认 `TRAIN_DAYS` = 504
    predict : 测试窗长度（交易日），默认 `PREDICT_DAYS` = 63
    embargo : 训练末与测试首之间的强制隔离带（交易日），默认 `EMBARGO_DAYS` = H+2 = 7

    返回
    ----
    `[(train_idx, test_idx), ...]`，每个都是 `np.ndarray`（int64 位置下标），
    可直接 `dates[train_idx]` 取日期、或用作面板 `date` 层的掩码。

    Raises
    ------
    InsufficientHistoryError : 历史长度不足以切出**至少一折**
    ValueError : 参数非法（train/predict/embargo <= 0）或 dates 非严格递增
    """
    train, predict, embargo = int(train), int(predict), int(embargo)
    if train <= 0 or predict <= 0:
        raise ValueError(f"train/predict 必须为正，实际 train={train}, predict={predict}")
    if embargo < 0:
        raise ValueError(f"embargo 不能为负，实际 {embargo}")
    seq = _as_sorted_dates(dates)
    total = len(seq)
    # 第 0 折需要 train + embargo 个完整隔离日 + predict 个测试日
    need = train + embargo + predict
    if total < need:
        raise InsufficientHistoryError(
            f"历史长度不足：{total} 个交易日，切不出 train={train} + embargo={embargo} + "
            f"predict={predict} 的一折（至少需要 {need} 个交易日）"
        )
    splits: list[tuple[np.ndarray, np.ndarray]] = []
    k = 0
    while True:
        train_start = k * predict
        train_end = train_start + train - 1
        test_start = train_end + embargo + 1
        if test_start + predict > total:
            break
        splits.append(
            (
                np.arange(train_start, train_start + train, dtype=np.int64),
                np.arange(test_start, test_start + predict, dtype=np.int64),
            )
        )
        k += 1
    return splits


def fixed_block_splits(
    dates: Sequence,
    train: int = TRAIN_DAYS,
    predict: int = PREDICT_DAYS,
    embargo: int = EMBARGO_DAYS,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """固定分块推进：任一折训练窗与**所有更早折测试窗**互斥。

    下一折训练起点 = 上一折测试末日之后，因此每折消耗
    `train + embargo + predict` 个交易日。代价是 OOS 覆盖显著缩短。
    """
    train, predict, embargo = int(train), int(predict), int(embargo)
    if train <= 0 or predict <= 0 or embargo < 0:
        raise ValueError(f"非法切分参数 train={train}, predict={predict}, embargo={embargo}")
    seq = _as_sorted_dates(dates)
    total = len(seq)
    need = train + embargo + predict
    if total < need:
        raise InsufficientHistoryError(f"历史长度不足：{total} < {need}")
    step = train + predict + embargo
    splits: list[tuple[np.ndarray, np.ndarray]] = []
    k = 0
    while True:
        train_start = k * step
        train_end = train_start + train - 1
        test_start = train_end + embargo + 1
        if test_start + predict > total:
            break
        splits.append(
            (
                np.arange(train_start, train_start + train, dtype=np.int64),
                np.arange(test_start, test_start + predict, dtype=np.int64),
            )
        )
        k += 1
    return splits


def drop_previous_test_splits(
    dates: Sequence,
    train: int = TRAIN_DAYS,
    predict: int = PREDICT_DAYS,
    embargo: int = EMBARGO_DAYS,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """滚动折，但每折训练窗剔除**上一折测试期**（训练下标允许不连续）。

    只满足「训练窗不含上一折测试期」；更早折测试期仍可能留在训练窗内。
    """
    base = walk_forward_splits(dates, train, predict, embargo)
    out: list[tuple[np.ndarray, np.ndarray]] = []
    for k, (tr, te) in enumerate(base):
        if k == 0:
            out.append((tr, te))
            continue
        prev_test = base[k - 1][1]
        keep = ~np.isin(tr, prev_test)
        if not keep.any():
            raise SplitValidationError(f"第 {k} 折剔除上一折测试期后训练窗为空")
        out.append((tr[keep], te))
    return out


def assert_cross_fold_isolation(
    splits: Sequence[tuple[np.ndarray, np.ndarray]],
    *,
    all_prior: bool,
) -> None:
    """校验训练窗是否与此前测试窗互斥。

    `all_prior=True`  ⇒ 任意更早折（固定分块）；
    `all_prior=False` ⇒ 只看上一折（drop-previous-test）。
    """
    if not splits:
        raise SplitValidationError("splits 为空：没有可校验的切分")
    for k, (tr, _te) in enumerate(splits):
        if k == 0:
            continue
        prior = range(0, k) if all_prior else range(k - 1, k)
        for j in prior:
            overlap = np.intersect1d(np.asarray(tr), np.asarray(splits[j][1]))
            if overlap.size:
                raise SplitValidationError(
                    f"第 {k} 折训练窗与第 {j} 折测试窗重叠 {overlap.size} 日：{overlap[:5].tolist()}"
                )


def make_splits(
    dates: Sequence,
    mode: str = "walk_forward",
    train: int = TRAIN_DAYS,
    predict: int = PREDICT_DAYS,
    embargo: int = EMBARGO_DAYS,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """按显式模式构造并校验切分。

    * `walk_forward`：现行滚动折（训练窗会含更早折测试期）
    * `fixed_blocks`：训练窗与所有更早测试窗互斥
    * `drop_previous_test`：只剔上一折测试期
    """
    if mode == "walk_forward":
        splits = walk_forward_splits(dates, train, predict, embargo)
        assert_no_overlap(splits, dates, embargo)
        return splits
    if mode == "fixed_blocks":
        splits = fixed_block_splits(dates, train, predict, embargo)
        assert_no_overlap(splits, dates, embargo)
        assert_cross_fold_isolation(splits, all_prior=True)
        return splits
    if mode == "drop_previous_test":
        splits = drop_previous_test_splits(dates, train, predict, embargo)
        assert_no_overlap(splits, dates, embargo, require_contiguous=False, require_equal_lengths=False)
        assert_cross_fold_isolation(splits, all_prior=False)
        return splits
    raise ValueError(f"未知 split mode: {mode!r}")


def assert_no_overlap(
    splits: Sequence[tuple[np.ndarray, np.ndarray]],
    dates: Sequence,
    embargo: int = EMBARGO_DAYS,
    *,
    require_contiguous: bool = True,
    require_equal_lengths: bool = True,
) -> None:
    """校验切分：训练/测试不重叠、隔离带足够、索引合法。**不合格即抛错**。

    逐折检查：
      1. 训练窗与测试窗**无交集**；
      2. **训练末 + embargo < 测试首**（严格 embargo）；
      3. 下标在 `dates` 范围内、严格递增且连续（滚动窗的形状不变量）；
      4. 训练窗与测试窗长度一致（各折之间自洽）。

    Raises
    ------
    SplitValidationError : 任意一条不满足（**包括 splits 为空** ⇒ 不许静默通过）
    """
    if not splits:
        raise SplitValidationError("splits 为空：没有可校验的切分（不许静默通过）")
    total = len(dates)
    embargo = int(embargo)
    for fold, (train_idx, test_idx) in enumerate(splits):
        train_idx = np.asarray(train_idx)
        test_idx = np.asarray(test_idx)
        if train_idx.size == 0 or test_idx.size == 0:
            raise SplitValidationError(f"第 {fold} 折存在空窗口（train={train_idx.size}, test={test_idx.size}）")
        for name, idx in (("train", train_idx), ("test", test_idx)):
            if idx.min() < 0 or idx.max() >= total:
                raise SplitValidationError(
                    f"第 {fold} 折 {name} 下标越界：[{idx.min()}, {idx.max()}]，dates 长度 {total}"
                )
            if require_contiguous and idx.size > 1 and not np.all(np.diff(idx) == 1):
                raise SplitValidationError(f"第 {fold} 折 {name} 窗口不连续/非递增：{idx[:5]}…")
            if not require_contiguous and idx.size > 1 and not np.all(np.diff(idx) > 0):
                raise SplitValidationError(f"第 {fold} 折 {name} 窗口不是严格递增：{idx[:5]}…")
        overlap = np.intersect1d(train_idx, test_idx)
        if overlap.size:
            raise SplitValidationError(f"第 {fold} 折训练/测试重叠：{overlap[:5].tolist()}…（共 {overlap.size} 个）")
        train_end = int(train_idx[-1])
        test_start = int(test_idx[0])
        if train_end + embargo >= test_start:
            raise SplitValidationError(
                f"第 {fold} 折隔离带不足：训练末 {train_end} + embargo {embargo} >= 测试首 {test_start}"
            )
    lengths = {(len(t), len(s)) for t, s in splits}
    if require_equal_lengths and len(lengths) > 1:
        raise SplitValidationError(f"各折窗口长度不一致：{sorted(lengths)}")
