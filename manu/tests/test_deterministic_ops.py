"""`deterministic_ops` 单测：严格 RNG scope 控制。

【被测对象】
`manu/qlib_ext/deterministic_ops.py`（自研层 manu/；上游 `qlib/` 冻结区零改动）。

【测什么】
本模块的唯一硬承诺：**DataFrame/Series 操作不得污染全局 numpy random 状态**。
拆成四组断言：

1. **作用域**：进出作用域后全局 RNG 状态**逐位一致**（指纹相同）；
   作用域内若有人动了全局 RNG ⇒ 严格模式当场报错，**且状态已被修复**。
2. **可复现**：同一 seed ⇒ 同一随机流；派生种子**跨进程稳定**（钉死字面量，
   防止有人改回内置 `hash()` —— 那玩意儿带 PYTHONHASHSEED 随机化）。
3. **算子 mixin**：`_load_internal` 自动跑在作用域里 ⇒ 算子内部（哪怕是嵌套的
   子表达式）用全局 RNG 也会被抓住；且**不改变计算语义**（结果与上游算子逐位相同）。
4. **注册**：确定性版本注册进 `Operators` 后**键名不变** ⇒ 表达式解析不受影响。

【不依赖 qlib 运行时的部分】
作用域 / 派生种子 / 装饰器 / mixin 全部用纯 numpy+pandas 就能测；
真正吃 qlib 的用例用 `pytest.importorskip` 兜底（上游 Cython 扩展没编的机器上自动跳过）。

【跑法】
    python -m pytest manu/tests/test_deterministic_ops.py -v
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


def _find_module() -> Path:
    """向上找 `manu/qlib_ext/deterministic_ops.py`（不写死 parents[N]）。"""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "manu" / "qlib_ext" / "deterministic_ops.py"
        if candidate.is_file():
            return candidate
    raise AssertionError("找不到 manu/qlib_ext/deterministic_ops.py")


MODULE_PATH = _find_module()


def _load():
    """按路径加载被测模块（`manu/qlib_ext/` 不在默认 `sys.path` 上）。"""
    spec = importlib.util.spec_from_file_location("deterministic_ops_under_test", MODULE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # 🔴 先登记进 sys.modules：被测模块用了 `from __future__ import annotations`
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


DET = _load()


# ====================================================================== 夹具
@pytest.fixture(autouse=True)
def _restore_global_rng():
    """每个用例前后都把全局 numpy RNG 状态还原 ⇒ 用例之间互不污染。"""
    before = np.random.get_state()  # 原生形态 ⇒ 直接喂回 set_state（跨 numpy 版本安全）
    yield
    np.random.set_state(before)


@pytest.fixture()
def df() -> pd.DataFrame:
    return pd.DataFrame({"x": np.arange(20, dtype=float), "y": np.arange(20, dtype=float) * 2})


# ====================================================================== 1. 作用域
def test_isolate_scope_leaves_global_state_untouched():
    """isolate 模式：框架从不写全局 RNG ⇒ 进出一致。"""
    before = DET.global_rng_fingerprint()
    with DET.isolated_rng(seed=42, name="clean") as scope:
        assert scope.generator is not None
        assert DET.global_rng_fingerprint() == before
    assert DET.global_rng_fingerprint() == before


def test_isolate_scope_detects_and_repairs_global_rng_leak():
    """作用域内动了全局 RNG ⇒ 严格模式报错，**且状态已被修复**（不污染外层）。"""
    before = DET.global_rng_fingerprint()
    with pytest.raises(DET.RNGStateLeakError), DET.isolated_rng(seed=1, name="leaky"):
        np.random.random()  # legacy 全局 RNG ⇒ 泄漏
    assert DET.global_rng_fingerprint() == before


def test_isolate_scope_non_strict_records_leak_without_raising():
    """strict=False ⇒ 不抛错，但 `scope.leaked` 为真，且状态照样被修复。"""
    before = DET.global_rng_fingerprint()
    with DET.isolated_rng(seed=1, strict=False, name="leaky") as scope:
        np.random.random()
    assert scope.leaked is True
    assert DET.global_rng_fingerprint() == before


def test_scope_generator_does_not_consume_global_stream():
    """本地发生器不碰全局 ⇒ 用它取随机数不会推进全局状态。"""
    before = DET.global_rng_fingerprint()
    with DET.isolated_rng(seed=3) as scope:
        values = scope.generator.random(5)
    assert values.shape == (5,)
    assert DET.global_rng_fingerprint() == before


def test_restore_mode_restores_state_and_is_reproducible():
    """restore 模式：作用域外完全无感；作用域内 legacy np.random.* 也可复现。"""
    before = DET.global_rng_fingerprint()
    with DET.isolated_rng(seed=7, mode="restore") as scope:
        legacy = np.random.random(3)
        local = scope.generator.random(3)
        assert local.shape == (3,)
        assert DET.global_rng_fingerprint() != before  # 作用域内确实动过
    assert DET.global_rng_fingerprint() == before  # 退出后逐位还原

    with DET.isolated_rng(seed=7, mode="restore"):
        legacy_again = np.random.random(3)
    assert np.allclose(legacy, legacy_again)  # 同 seed ⇒ 同结果


def test_scope_rejects_unknown_mode():
    with pytest.raises(DET.RNGScopeError):
        DET.isolated_rng(mode="whatever")


def test_scope_restores_state_even_when_body_raises():
    """体内抛异常 ⇒ 异常照抛，但全局状态仍被还原。"""
    before = DET.global_rng_fingerprint()
    with pytest.raises(ValueError), DET.isolated_rng(seed=1, name="boom"):
        np.random.random()
        raise ValueError("boom")
    assert DET.global_rng_fingerprint() == before


# ====================================================================== 2. 可复现
def test_derive_seed_is_stable_across_processes():
    """🔴 钉死字面量：派生种子必须跨进程稳定（内置 hash() 带 PYTHONHASHSEED 随机化）。"""
    assert DET.derive_seed("a", "b") == 37453913


def test_derive_seed_is_order_and_boundary_sensitive():
    assert DET.derive_seed("a", "b") != DET.derive_seed("b", "a")
    assert DET.derive_seed("ab", "c") != DET.derive_seed("a", "bc")  # 分隔符防撞车
    assert 0 <= DET.derive_seed("x") < 2**32


def test_global_rng_fingerprint_tracks_state():
    before = DET.global_rng_fingerprint()
    np.random.random()
    assert DET.global_rng_fingerprint() != before
    with pytest.raises(DET.RNGStateLeakError):
        DET.assert_global_rng_unchanged(before)


# ====================================================================== 3. 装饰器（DataFrame/Series 侧）
def test_rng_isolated_catches_dataframe_sample_leak(df):
    """没给 random_state 的 `df.sample()` ⇒ 用全局 RNG ⇒ 必须被抓住。"""

    @DET.rng_isolated
    def leaky_processor(frame: pd.DataFrame) -> pd.DataFrame:
        return frame.sample(frac=1.0)

    before = DET.global_rng_fingerprint()
    with pytest.raises(DET.RNGStateLeakError):
        leaky_processor(df)
    assert DET.global_rng_fingerprint() == before


def test_rng_isolated_allows_deterministic_dataframe_ops(df):
    """显式 `random_state` ⇒ 不碰全局 ⇒ 正常跑完且状态不变。"""

    @DET.rng_isolated
    def clean_processor(frame: pd.DataFrame) -> pd.DataFrame:
        return frame.sample(frac=1.0, random_state=42)

    before = DET.global_rng_fingerprint()
    out = clean_processor(df)
    assert len(out) == len(df)
    assert DET.global_rng_fingerprint() == before


def test_rng_isolated_supports_parameterised_form(df):
    """`@rng_isolated(mode="restore")` 这种带参写法也要能用。"""

    @DET.rng_isolated(mode="restore", seed=5)
    def proc(frame: pd.DataFrame) -> pd.DataFrame:
        return frame.sample(frac=1.0)  # 用全局 RNG，但 restore 模式会还原

    before = DET.global_rng_fingerprint()
    out = proc(df)
    assert len(out) == len(df)
    assert DET.global_rng_fingerprint() == before


def test_rng_isolated_restores_state_on_exception(df):
    before = DET.global_rng_fingerprint()

    @DET.rng_isolated
    def boom(frame: pd.DataFrame):
        np.random.random()
        raise ValueError("boom")

    with pytest.raises(ValueError):
        boom(df)
    assert DET.global_rng_fingerprint() == before


# ====================================================================== 4. 算子 mixin
class _PureOp:
    """纯算子（不碰 RNG）——用来验「mixin 不改语义」。"""

    def __init__(self, tag: str = "x"):
        self.tag = tag

    def __str__(self) -> str:
        return "PureOp({})".format(self.tag)

    def _load_internal(self, instrument, start_index, end_index, *args):
        return pd.Series([1.0, 2.0, 3.0])


class _LeakyOp:
    """故意污染全局 RNG 的算子。"""

    def __str__(self) -> str:
        return "LeakyOp()"

    def _load_internal(self, instrument, start_index, end_index, *args):
        np.random.random()
        return pd.Series([1.0, 2.0])


def test_deterministic_ops_does_not_mutate_original_class():
    Det = DET.deterministic_ops(_PureOp)
    assert Det is not _PureOp
    assert issubclass(Det, DET.DeterministicOpsMixin)
    assert issubclass(Det, _PureOp)
    assert not issubclass(_PureOp, DET.DeterministicOpsMixin)
    # 类名沿用原名 ⇒ 注册进 Operators 后键名不变（表达式解析不受影响）
    assert Det.__name__ == _PureOp.__name__ == "_PureOp"


def test_deterministic_ops_is_idempotent():
    Det = DET.deterministic_ops(_PureOp)
    assert DET.deterministic_ops(Det) is Det


def test_mixin_does_not_change_computation_semantics():
    """确定性版本与原算子的输出必须**逐位相同**。"""
    Det = DET.deterministic_ops(_PureOp)
    before = DET.global_rng_fingerprint()
    det_out = Det("x")._load_internal("SH600000", "2020-01-01", "2020-01-10")
    plain_out = _PureOp("x")._load_internal("SH600000", "2020-01-01", "2020-01-10")
    assert det_out.equals(plain_out)
    assert DET.global_rng_fingerprint() == before


def test_mixin_detects_leak_inside_operator_and_repairs_state():
    """算子内部用全局 RNG ⇒ 被抓住；**且全局状态被修复**。"""
    Det = DET.deterministic_ops(_LeakyOp)
    before = DET.global_rng_fingerprint()
    with pytest.raises(DET.RNGStateLeakError):
        Det()._load_internal("SH600000", "2020-01-01", "2020-01-10")
    assert DET.global_rng_fingerprint() == before


def test_mixin_rng_is_deterministic_per_signature():
    """同一签名的两个实例 ⇒ 初始随机流相同；不同签名 ⇒ 不同流。"""
    Det = DET.deterministic_ops(_PureOp)
    a, b, c = Det("x"), Det("x"), Det("y")
    assert a.rng.random() == b.rng.random()
    assert a.rng.random() != c.rng.random()


def test_mixin_seed_is_derived_from_signature():
    Det = DET.deterministic_ops(_PureOp)
    assert Det("x")._deterministic_seed() == Det("x")._deterministic_seed()
    assert Det("x")._deterministic_seed() != Det("y")._deterministic_seed()


def test_mixin_explicit_seed_wins():
    Det = DET.deterministic_ops(_PureOp, seed=1234)
    assert Det("x")._deterministic_seed() == 1234


def test_module_has_no_toplevel_qlib_dependency():
    """🔴 模块顶层不得 import qlib ⇒ 没有 qlib 运行时也能 import（作用域部分离线可用）。"""
    source = MODULE_PATH.read_text(encoding="utf-8")
    for line in source.splitlines():
        stripped = line.strip()
        assert not (
            stripped.startswith(("import qlib", "from qlib")) and not line.startswith((" ", chr(9)))
        ), "顶层出现 qlib 依赖：{}".format(stripped)


# ====================================================================== 5. 与上游 qlib 的集成
def _stub_feature_cls():
    """造一个「不依赖数据源」的 qlib 表达式（返回固定序列）。"""
    base = pytest.importorskip("qlib.data.base")

    class StubFeature(base.Expression):
        def __init__(self, name: str, values):
            self._name = name
            self._values = list(values)

        def __str__(self) -> str:
            return "StubFeature({})".format(self._name)

        def _load_internal(self, instrument, start_index, end_index, *args):
            return pd.Series(self._values, dtype=float)

        def get_longest_back_rolling(self):
            return 0

        def get_extended_window_size(self):
            return (0, 0)

    return StubFeature


def test_real_qlib_operator_output_unchanged_and_state_clean():
    """真实上游算子（Mean）⇒ 确定性版本输出与上游**逐位相同**，且全局状态不变。"""
    ops = pytest.importorskip("qlib.data.ops")
    StubFeature = _stub_feature_cls()

    feature = StubFeature("x", [1.0, 2.0, 3.0, 4.0])
    DetMean = DET.deterministic_ops(ops.Mean)

    before = DET.global_rng_fingerprint()
    det_out = DetMean(feature, 2)._load_internal("SH600000", "2020-01-01", "2020-01-04")
    plain_out = ops.Mean(feature, 2)._load_internal("SH600000", "2020-01-01", "2020-01-04")
    assert det_out.equals(plain_out)
    assert DET.global_rng_fingerprint() == before


def test_real_qlib_public_load_path_is_clean():
    """走真实 qlib 的公开入口 `Expression.load()`（带缓存）⇒ 数值正确 + 全局状态不变。"""
    ops = pytest.importorskip("qlib.data.ops")
    StubFeature = _stub_feature_cls()

    feature = StubFeature("y", [1.0, 2.0, 3.0, 4.0])
    DetMean = DET.deterministic_ops(ops.Mean)

    before = DET.global_rng_fingerprint()
    loaded = DetMean(feature, 2).load("SH600000", "2020-01-01", "2020-01-04")
    # 上游 Rolling 用 min_periods=1 ⇒ [1,2,3,4] 的 2 日均值 = [1.0, 1.5, 2.5, 3.5]
    assert list(loaded.values) == [1.0, 1.5, 2.5, 3.5]
    assert DET.global_rng_fingerprint() == before


def test_real_qlib_operator_subtree_leak_is_caught():
    """子表达式里用全局 RNG ⇒ 整个算子树的泄漏都要被抓住。"""
    ops = pytest.importorskip("qlib.data.ops")
    base = pytest.importorskip("qlib.data.base")

    class LeakyFeature(base.Expression):
        def __str__(self) -> str:
            return "LeakyFeature()"

        def _load_internal(self, instrument, start_index, end_index, *args):
            np.random.random()
            return pd.Series([1.0, 2.0])

        def get_longest_back_rolling(self):
            return 0

        def get_extended_window_size(self):
            return (0, 0)

    DetAdd = DET.deterministic_ops(ops.Add)
    before = DET.global_rng_fingerprint()
    with pytest.raises(DET.RNGStateLeakError):
        DetAdd(LeakyFeature(), LeakyFeature())._load_internal("SH600000", "2020-01-01", "2020-01-10")
    assert DET.global_rng_fingerprint() == before


def test_register_deterministic_ops_keeps_operator_key():
    """注册进 `Operators` 后**键名不变** ⇒ 表达式解析（`Mean(...)`）不受影响。"""
    ops = pytest.importorskip("qlib.data.ops")
    base = pytest.importorskip("qlib.data.base")

    class StubOp(base.Expression):
        def __str__(self) -> str:
            return "StubOp()"

        def _load_internal(self, instrument, start_index, end_index, *args):
            return pd.Series([1.0])

        def get_longest_back_rolling(self):
            return 0

        def get_extended_window_size(self):
            return (0, 0)

    wrapper = ops.OpsWrapper()
    DET.register_deterministic_ops([StubOp], operators=wrapper)
    registered = wrapper.get_operator("StubOp")
    assert issubclass(registered, DET.DeterministicOpsMixin)
    assert registered.__name__ == "StubOp"


def test_register_all_ops_deterministic_covers_upstream_ops():
    """全量算子注册后，每个算子都带确定性 mixin。"""
    ops = pytest.importorskip("qlib.data.ops")
    wrapper = ops.OpsWrapper()
    DET.register_all_ops_deterministic(operators=wrapper)
    for name in ("Mean", "Ref", "Add", "Std"):
        registered = wrapper.get_operator(name)
        assert issubclass(registered, DET.DeterministicOpsMixin), name
        assert registered.__name__ == name  # 键名不变
