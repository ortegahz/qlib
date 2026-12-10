#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""deterministic_ops —— qlib 表达式 / DataFrame 处理的「确定性 RNG 隔离层」（自研层 `manu/`）。

【为什么要有这个模块（2026-12-09）】
本工程的可复现纪律（`manu/memory/rules.md` 铁律五「受控 A/B」、铁律十二「种子纪律」）要求：
**同一份代码跑两次必须得到同一份数字**。而 numpy 的 legacy 全局 RNG（`np.random.*`）是
**进程级单例**：任何一处 `np.random.random()`、任何一次没给 `random_state` 的 `df.sample()`
都会把它的状态推进一格 ⇒ 后面的算子 / 模型初始化拿到的随机数就变了 ⇒ A/B 不可比、
「重跑一次」也不可复现。

上游 `qlib/data/ops.py` 是**冻结区**（`manu/AGENTS.md` 铁律六：禁止改 `qlib/`）⇒ 本模块用
**mixin + 作用域**的方式，在**不改上游**的前提下把这条约束补上：

| 构件 | 作用 |
|:--|:--|
| `RNGScope` | 严格 RNG 作用域：进出全局 RNG 状态**逐位一致** |
| `DeterministicOpsMixin` | 算子 mixin：`_load_internal` 自动跑在作用域里 |
| `deterministic_ops(cls)` | 把任意算子类**包**成确定性版本（不改原类） |
| `register_deterministic_ops(...)` | 把确定性版本注册进 `qlib.data.ops.Operators` |
| `register_all_ops_deterministic(...)` | 上游全量算子的确定性注册（对齐 `register_all_ops`） |
| `@rng_isolated` | 给任意函数（尤其处理 DataFrame/Series 的 processor）加作用域 |

【两种作用域模式】
| 模式 | 语义 | 线程安全 |
|:--|:--|:--|
| `isolate`（默认） | 框架**从不写**全局 RNG；只快照 + 退出时核对；发现作用域内有人动过全局 RNG ⇒ 抛 `RNGStateLeakError`（并先修复污染） | ✅ 并发安全 |
| `restore` | 进入时 `np.random.seed(seed)`、退出时 `set_state(快照)` ⇒ 作用域外完全无感；作用域内 legacy `np.random.*` 也可复现 | ⚠️ 作用域期间独占全局 RNG（模块级锁串行化） |

【作用域内怎么拿随机数】
用 `scope.generator`（本地 `np.random.Generator`，**不碰全局**）或算子的 `self.rng`；
**不要**用 legacy `np.random.*` —— `isolate` + 严格模式会当场抓住（`RNGStateLeakError`）。

【用法】
```python
from manu.qlib_ext.deterministic_ops import deterministic_ops, rng_isolated

DetMean = deterministic_ops(Mean)          # 上游算子 ⇒ 确定性版本（不改 Mean 本身）

@rng_isolated                               # 处理 DataFrame 的函数
def my_processor(df):
    return df.sample(frac=1.0, random_state=42)   # 显式 random_state ⇒ 不碰全局 RNG
```

【已知边界（务必知道）】
* **缓存键**：qlib 的表达式缓存键是 `str(expr)`（见 `qlib/data/base.py::Expression.load`）
  ⇒ 确定性版本与原版**共用同一条缓存条目** ⇒ 同一个进程里**不要混用两版**
  （要么全用确定性版，要么全用原版），否则先算的那一版会喂给另一版。
* **并发**：`isolate` 模式下框架从不写全局 RNG ⇒ 天然并发安全；但「作用域期间有人
  在别的线程用了全局 RNG」会被本作用域的严格核对**误判为泄漏**（此时请用
  `strict=False` 或改用 `mode="restore"`——后者靠模块级锁串行化，作用域期间独占全局 RNG）。
* **性能**：`restore` 模式把作用域体串行化 ⇒ 并行加载表达式的吞吐会掉；
  `isolate` 模式无锁、无写 ⇒ 无此代价。

【自测口径】
```bash
python -m pytest manu/tests/test_deterministic_ops.py -v
```
"""

from __future__ import annotations

import functools
import hashlib
import threading
from typing import Any, Callable, List, Optional, Sequence, Union

import numpy as np

__all__ = [
    "DeterministicOpsMixin",
    "RNGScope",
    "RNGScopeError",
    "RNGStateError",
    "RNGStateLeakError",
    "assert_global_rng_unchanged",
    "derive_seed",
    "deterministic_ops",
    "global_rng_fingerprint",
    "global_rng_state",
    "isolated_rng",
    "register_all_ops_deterministic",
    "register_deterministic_ops",
    "rng_isolated",
]


#: 「restore」模式用的模块级锁：legacy 全局 RNG 是**进程级单例**，不加锁时
#: 「快照-还原」在并发下会互相覆盖（A 还原成 S0、B 还原成 A 的中间态）⇒ 反而污染全局状态。
_GLOBAL_RNG_LOCK = threading.RLock()

#: numpy legacy RNG 的种子取值上限（`np.random.seed` 要求 0 <= seed < 2**32）
_SEED_MODULUS = 2**32


class RNGStateError(RuntimeError):
    """RNG 状态相关错误的基类。"""


class RNGScopeError(RNGStateError):
    """RNG 作用域用法错误（模式非法 / 类型不对等）。"""


class RNGStateLeakError(RNGStateError):
    """作用域内的代码改动了全局 numpy legacy RNG 状态。

    严格模式（`strict=True`）下抛出。抛出前作用域会**先把全局状态还原**回进入前的快照
    （修复污染）⇒ 报错的同时全局 RNG 仍是干净的。
    """


def global_rng_state() -> tuple:
    """返回全局 numpy legacy RNG 状态的**原生快照**（可直接喂回 `np.random.set_state`）。

    🔴 要**比较**两个状态请用 `global_rng_fingerprint()`：原生快照里含 ndarray，
    直接 `==` 比较会得到逐元素数组（真值判断会抛异常）。

    Returns
    -------
    tuple
        `np.random.get_state()` 的原样返回（`(name, keys, pos, has_gauss, cached_gaussian)`）。
    """
    return np.random.get_state()


def global_rng_fingerprint() -> str:
    """全局 numpy legacy RNG 状态的 sha256 指纹（十六进制字符串）。

    用途：断言「某段代码跑完之后全局 RNG 状态一字未变」。
    """
    state = np.random.get_state()
    h = hashlib.sha256()
    h.update(str(state[0]).encode("utf-8"))
    h.update(np.asarray(state[1], dtype=np.uint32).tobytes())
    h.update(str(int(state[2])).encode("ascii"))
    h.update(str(int(state[3])).encode("ascii"))
    h.update(np.float64(state[4]).tobytes())
    return h.hexdigest()


def assert_global_rng_unchanged(expected_fingerprint: str, message: Optional[str] = None) -> str:
    """断言全局 numpy RNG 状态仍等于给定指纹，否则抛 `RNGStateLeakError`。

    Parameters
    ----------
    expected_fingerprint : str
        期望的指纹（一般由 `global_rng_fingerprint()` 在「干净时」取得）。
    message : str, optional
        自定义报错文案。
    """
    actual = global_rng_fingerprint()
    if actual != expected_fingerprint:
        raise RNGStateLeakError(
            message
            or "全局 numpy RNG 状态已被改动：期望 {}…，实际 {}…".format(expected_fingerprint[:12], actual[:12])
        )
    return actual


def derive_seed(*parts: Any) -> int:
    """由任意「可字符串化」的片段派生一个**稳定**的 32 位种子。

    🔴 用 sha256 而**不是**内置 `hash()`：内置 hash 对 `str` 做了 PYTHONHASHSEED 随机化
    ⇒ 跨进程不稳定 ⇒ 「同种子复现」会时灵时不灵（本工程铁律十二「种子纪律」的硬要求）。

    Parameters
    ----------
    *parts : Any
        参与派生的片段（常见用法：算子类名 + 算子签名 `str(op)`）。

    Returns
    -------
    int
        `0 <= seed < 2**32` 的整数。
    """
    h = hashlib.sha256()
    for part in parts:
        h.update(str(part).encode("utf-8"))
        h.update(b"\x1f")  # 分隔符，避免 "ab"+"c" 与 "a"+"bc" 撞车
    return int.from_bytes(h.digest()[:4], "big")


class RNGScope:
    """严格 RNG 作用域（模式语义见模块 docstring 的模式表）。

    Examples
    --------
    >>> with isolated_rng(seed=42) as scope:      # doctest: +SKIP
    ...     values = scope.generator.normal(size=3)  # 本地发生器 ⇒ 不碰全局
    """

    def __init__(
        self,
        seed: Optional[int] = None,
        mode: str = "isolate",
        strict: bool = True,
        name: Optional[str] = None,
    ) -> None:
        """
        Parameters
        ----------
        seed : int, optional
            作用域种子；`None` ⇒ 按 `name` 派生（稳定 ⇒ 同名同种子）。
        mode : str
            `'isolate'`（默认，框架从不写全局 RNG）或 `'restore'`（写完还原）。
        strict : bool
            `True` ⇒ 作用域内有人动过全局 RNG 就抛 `RNGStateLeakError`。
        name : str, optional
            作用域名（报错文案 + 派生子名用）。
        """
        if mode not in ("isolate", "restore"):
            raise RNGScopeError("未知的作用域模式：{!r}（只支持 'isolate' / 'restore'）".format(mode))
        self.mode = mode
        self.strict = bool(strict)
        self.seed: Optional[int] = None if seed is None else int(seed) % _SEED_MODULUS
        self.name = name or mode
        self.generator: Optional[np.random.Generator] = None
        #: 作用域期间全局 RNG 状态**是否被改动过**（isolate 模式 ⇒ 即「泄漏」；
        #: restore 模式 ⇒ 属正常，退出时会整体还原）
        self.leaked = False
        self._saved_state: Optional[tuple] = None  # 原生 get_state() 形态 ⇒ 可直接 set_state 回去
        self._entry_fingerprint: Optional[str] = None
        self._lock_held = False

    # ------------------------------------------------------------------ 上下文协议
    def __enter__(self) -> "RNGScope":
        if self.mode == "restore":
            # restore 模式会写全局 RNG ⇒ 作用域期间必须独占（否则并发下互相覆盖）
            _GLOBAL_RNG_LOCK.acquire()
            self._lock_held = True
        self._saved_state = np.random.get_state()
        self._entry_fingerprint = global_rng_fingerprint()
        if self.seed is None:
            self.seed = derive_seed("rng-scope", self.name)
        # 本地发生器：作用域内的随机数应当走它 ⇒ 天然不污染全局状态
        self.generator = np.random.default_rng(self.seed)
        if self.mode == "restore":
            try:
                # 让作用域内的 legacy np.random.* 也可复现；退出时整体还原
                np.random.seed(self.seed)
            except BaseException:
                # 🔴 seeding 失败 ⇒ 必须先放锁，否则作用域外的线程全被卡死
                _GLOBAL_RNG_LOCK.release()
                self._lock_held = False
                raise
            # 🔴 框架自己的 seeding **不算泄漏** ⇒ 重新取基准指纹
            #    （否则 restore 模式永远「泄漏」）
            self._entry_fingerprint = global_rng_fingerprint()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        leaked = global_rng_fingerprint() != self._entry_fingerprint
        self.leaked = leaked
        # 还原：把全局状态掰回进入前的快照 ⇒ 作用域外完全无感（含「泄漏即修复」）
        if (self.mode == "restore" or leaked) and self._saved_state is not None:
            np.random.set_state(self._saved_state)
        if self._lock_held:
            _GLOBAL_RNG_LOCK.release()
            self._lock_held = False
        # 🔴 restore 模式的契约是「退出时逐位还原」（legacy 算子照常跑）⇒ 不因「动过」而报错；
        #    isolate 模式才是「动了就是错」。
        if leaked and self.strict and exc_type is None and self.mode != "restore":
            raise RNGStateLeakError(
                "作用域 {name!r} 内的代码改动了全局 numpy RNG 状态（已自动还原）。".format(name=self.name)
                + "作用域内请用 scope.generator / 算子的 self.rng 取随机数，勿用 legacy np.random.*"
            )
        return False  # 不吞异常


def isolated_rng(
    seed: Optional[int] = None,
    mode: str = "isolate",
    strict: bool = True,
    name: Optional[str] = None,
) -> RNGScope:
    """`RNGScope` 的函数式入口（`with isolated_rng(...) as scope:`）。

    语义与 `RNGScope` 完全一致；单独拆一个函数是为了让调用点读起来像「开一个隔离区」。
    """
    return RNGScope(seed=seed, mode=mode, strict=strict, name=name)


def rng_isolated(
    func: Optional[Callable] = None,
    *,
    seed: Optional[int] = None,
    mode: str = "isolate",
    strict: bool = True,
    name: Optional[str] = None,
) -> Callable:
    """给任意函数加一层 RNG 作用域（处理 DataFrame/Series 的 processor 常用）。

    Examples
    --------
    >>> @rng_isolated                                  # doctest: +SKIP
    ... def proc(df):
    ...     return df.sample(frac=1.0, random_state=42)  # 显式 random_state ⇒ 不碰全局
    """

    def _decorate(fn: Callable) -> Callable:
        scope_name = name or getattr(fn, "__qualname__", getattr(fn, "__name__", "rng_isolated"))
        scope_seed = seed
        if scope_seed is None:
            scope_seed = derive_seed("rng_isolated", scope_name)

        @functools.wraps(fn)
        def _wrapper(*args, **kwargs):
            with RNGScope(seed=scope_seed, mode=mode, strict=strict, name=scope_name):
                return fn(*args, **kwargs)

        _wrapper.rng_scope_seed = scope_seed  # type: ignore[attr-defined]
        _wrapper.rng_scope_mode = mode  # type: ignore[attr-defined]
        return _wrapper

    if func is None:
        return _decorate
    return _decorate(func)


class DeterministicOpsMixin:
    """确定性算子 mixin：`_load_internal` 自动跑在严格 RNG 作用域里。

    典型用法（**不改上游 `qlib/data/ops.py`**）::

        from manu.qlib_ext.deterministic_ops import DeterministicOpsMixin, deterministic_ops

        DetMean = deterministic_ops(Mean)                 # 包一层
        class MyOp(DeterministicOpsMixin, MyOpBase): ... # 或直接继承

    作用域内的随机数请用 `self.rng`（本地 `np.random.Generator`）⇒
    **结果可复现**（同一算子签名 ⇒ 同一随机流）且**不污染全局 numpy RNG 状态**。
    """

    #: 显式种子（`None` ⇒ 按算子签名派生 ⇒ 同一算子恒得同一随机流）
    deterministic_seed: Optional[int] = None
    #: 作用域模式（`'isolate'` / `'restore'`）
    deterministic_mode: str = "isolate"
    #: 严格模式：作用域内有人动过全局 RNG ⇒ 抛 `RNGStateLeakError`
    deterministic_strict: bool = True

    # ------------------------------------------------------------------ 种子 / 发生器
    def _deterministic_seed(self) -> int:
        """本算子的确定性种子（显式优先；否则按「类名 + 算子签名」派生）。"""
        if self.deterministic_seed is not None:
            return int(self.deterministic_seed) % _SEED_MODULUS
        return derive_seed(type(self).__name__, str(self))

    @property
    def rng(self) -> np.random.Generator:
        """算子可用的**本地**随机数发生器（**不碰全局 numpy RNG 状态**）。

        * 在 `_load_internal` 作用域内 ⇒ 返回作用域的发生器（作用域结束即失效）；
        * 在作用域外 ⇒ 返回按算子签名派生、**按实例缓存**的发生器
          （同一签名的两个实例 ⇒ 初始随机流相同 ⇒ 可复现）。
        """
        scope = getattr(self, "_active_rng_scope", None)
        if scope is not None and scope.generator is not None:
            return scope.generator
        generator = getattr(self, "_rng_generator", None)
        if generator is None:
            generator = np.random.default_rng(self._deterministic_seed())
            self._rng_generator = generator
        return generator

    def _rng_scope(self) -> RNGScope:
        """构造本算子的 RNG 作用域。"""
        return RNGScope(
            seed=self._deterministic_seed(),
            mode=self.deterministic_mode,
            strict=self.deterministic_strict,
            name="op:{}".format(type(self).__name__),
        )

    # ------------------------------------------------------------------ 表达式求值入口
    def _load_internal(self, instrument, start_index, end_index, *args):
        """在严格 RNG 作用域里跑原始算子的计算（**不改变计算语义**）。"""
        with self._rng_scope() as scope:
            self._active_rng_scope = scope
            try:
                return super()._load_internal(instrument, start_index, end_index, *args)
            finally:
                self._active_rng_scope = None


def deterministic_ops(
    cls: type,
    seed: Optional[int] = None,
    mode: str = "isolate",
    strict: bool = True,
    name: Optional[str] = None,
) -> type:
    """把算子类**包**成「确定性版本」（**不改原类**，上游冻结区零改动）。

    Parameters
    ----------
    cls : type
        原算子类（须是 `qlib.data.base.Expression` 的子类才能注册进 `Operators`）。
    seed : int, optional
        显式种子（`None` ⇒ 按算子签名派生）。
    mode : str
        作用域模式（`'isolate'` / `'restore'`）。
    strict : bool
        严格模式开关。
    name : str, optional
        新类名（默认沿用原类名 ⇒ 注册进 `Operators` 后**键名不变**，表达式解析不受影响）。

    Returns
    -------
    type
        `DeterministicOpsMixin` + `cls` 的新子类（MRO：mixin 在前 ⇒ 作用域生效）。
    """
    if not isinstance(cls, type):
        raise RNGScopeError("deterministic_ops 只接受类（收到 {!r}）".format(cls))
    if issubclass(cls, DeterministicOpsMixin):
        return cls  # 已经是确定性版本 ⇒ 不重复包装
    attrs = {
        "deterministic_seed": None if seed is None else int(seed) % _SEED_MODULUS,
        "deterministic_mode": mode,
        "deterministic_strict": bool(strict),
        "deterministic_variant_of": cls,
        "__doc__": cls.__doc__,
        "__module__": cls.__module__,
        # 新类名沿用原名 ⇒ 注册进 Operators 后键名不变（否则表达式解析会找不到算子）
        "__qualname__": name or "Deterministic{}".format(cls.__name__),
    }
    return type(cls.__name__, (DeterministicOpsMixin, cls), attrs)


def register_deterministic_ops(
    ops_list: Sequence[Union[type, dict]],
    operators: Any = None,
    seed: Optional[int] = None,
    mode: str = "isolate",
    strict: bool = True,
) -> Any:
    """把算子（类 / 配置 dict）以「确定性版本」注册进 `Operators`。

    Parameters
    ----------
    ops_list : Sequence[Union[type, dict]]
        与 `qlib.data.ops.OpsWrapper.register` 同构的算子列表。
    operators : OpsWrapper, optional
        目标注册器；默认取上游全局单例 `qlib.data.ops.Operators`。
        🔴 注册进**全局** `Operators` 会影响整个进程 ⇒ 只在确实需要时调用。
    seed, mode, strict
        透传给 `deterministic_ops`。

    Returns
    -------
    OpsWrapper
        目标注册器（便于链式调用）。
    """
    # 延迟导入：让本模块在没有 qlib 运行时的环境里也能 import（纯作用域部分照常用）
    from qlib.data.ops import Operators as _default_operators  # pylint: disable=C0415
    from qlib.utils import get_callable_kwargs  # pylint: disable=C0415

    operators = _default_operators if operators is None else operators
    deterministic: List[Union[type, dict]] = []
    for item in ops_list:
        if isinstance(item, dict):
            cfg = dict(item)
            op_cls, _kwargs = get_callable_kwargs(cfg)
            cfg["class"] = deterministic_ops(op_cls, seed=seed, mode=mode, strict=strict)
            deterministic.append(cfg)
        else:
            deterministic.append(deterministic_ops(item, seed=seed, mode=mode, strict=strict))
    operators.register(deterministic)
    return operators


def register_all_ops_deterministic(
    C: Any = None,
    operators: Any = None,
    seed: Optional[int] = None,
    mode: str = "isolate",
    strict: bool = True,
) -> Any:
    """把上游**全量算子**以「确定性版本」注册进 `Operators`（对齐 `qlib.data.ops.register_all_ops`）。

    Parameters
    ----------
    C : QlibConfig, optional
        qlib 配置对象；给了就顺带注册 `C.custom_ops`（与上游行为一致）。
    operators : OpsWrapper, optional
        目标注册器；默认取上游全局单例 `qlib.data.ops.Operators`。
    """
    from qlib.data.ops import OpsList  # pylint: disable=C0415
    from qlib.data.pit import P, PRef  # pylint: disable=C0415

    operators.reset()  # 与上游 register_all_ops 对齐：先清空再注册
    operators = register_deterministic_ops(
        list(OpsList) + [P, PRef], operators=operators, seed=seed, mode=mode, strict=strict
    )
    if C is not None and getattr(C, "custom_ops", None) is not None:
        register_deterministic_ops(C.custom_ops, operators=operators, seed=seed, mode=mode, strict=strict)
    return operators
