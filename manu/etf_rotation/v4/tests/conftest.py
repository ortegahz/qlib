"""pytest 夹具：把 V4 目录挂进 ``sys.path``，并提供**按路径**加载 V2 模块的能力。

🔴 **为什么必须显式挂路径**：V4 的模块用**扁平导入**（``import config_v4 as C``、
``import etf_layer_v4``、``import smoothing_v4``），pytest 默认只把**测试文件所在目录**
放进 ``sys.path`` ⇒ 没有本 conftest 时 ``import config_v4`` 会 ImportError。

🔴 **V2 只读引用**：``manu/etf_rotation/v2/`` 挂在 ``sys.path`` 里**只是为了让 V2 模块
内部的扁平导入**（``import config_v2`` / ``import smoothing``）**能解析**；
V4 包本体**不许** import V2 的可执行模块（隔离探针 ``probe_v4_isolation.py`` 判红），
本 conftest 也**只**用 ``importlib.util.spec_from_file_location`` **按路径**加载 V2 模块
（照抄 ``v3/tests/conftest.py::load_v2_module`` 的写法）⇒ **只做口径对拍**。

🔴 本机**没有** qlib 数据集 ⇒ 测试全部用**合成数据**，**不联网**、**不读 /mnt/data**、
**不训练**、**不碰** 2024 年起的单盲段。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd

#: ``manu/etf_rotation/v4/`` 目录（V4 用**扁平导入**）
V4_DIR = Path(__file__).resolve().parents[1]
#: ``manu/etf_rotation/v2/`` 目录（🔴 **只读**引用，只用于与 V2 逐位对拍）
V2_DIR = V4_DIR.parent / "v2"

# 🔴 V2 先插、V4 后插 ⇒ ``sys.path[0]`` 是 **V4** ⇒ ``import config_v4`` 拿到 V4 的；
#    V2 目录在其后 ⇒ V2 模块内部的扁平导入（``import config_v2``）仍能解析。
for _path in (V2_DIR, V4_DIR):
    if str(_path) in sys.path:
        sys.path.remove(str(_path))
    sys.path.insert(0, str(_path))


def load_v2_module(module_name: str, filename: str):
    """按**文件路径**加载 V2 模块（🔴 **只读**，绝不许改 V2 源码）。

    用途只有一个：**口径对拍**（V4 的 E 层 λ=0 必须与 V2 ``build_targets`` 逐位一致）。
    """
    path = V2_DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - 路径写错才会到这
        raise ImportError(f"🔴 无法加载 V2 模块：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def project_root() -> Path:
    """项目根（= 含 ``manu/etf_rotation/v2/config_v2.py`` 的那一层）。"""
    for candidate in [V4_DIR, *V4_DIR.parents]:
        if (candidate / "manu" / "etf_rotation" / "v2" / "config_v2.py").is_file():
            return candidate
    raise FileNotFoundError("🔴 找不到项目根")


# ----------------------------------------------------------------- 合成市场
#: 合成 ETF 池（名称刻意带**同族关键词** ⇒ 逼出 ``allow_theme_cap`` 分支）
ETF_SPEC: tuple[tuple[str, str, tuple[str, ...], tuple[float, ...]], ...] = (
    ("510300.SH", "沪深300ETF", ("SH600000", "SH600001", "SH600002", "SH600003"),
     (40.0, 30.0, 20.0, 10.0)),
    ("510500.SH", "中证500ETF", ("SH600001", "SH600004", "SH600005"), (50.0, 30.0, 20.0)),
    ("512880.SH", "证券ETF", ("SH600002", "SH600006"), (60.0, 40.0)),
    # 🔴 两个**同族**（券商）ETF ⇒ 同族上限必须只留一个
    ("512000.SH", "华宝证券ETF", ("SH600006", "SH600007"), (55.0, 45.0)),
    ("515790.SH", "光伏ETF", ("SH600003", "SH600008"), (55.0, 45.0)),
    ("512690.SH", "白酒ETF", ("SH600004", "SH600008"), (70.0, 30.0)),
    # 🔴 穿透率不足：``SH600009`` 从不打分 ⇒ 覆盖率 0.3 < 0.5 ⇒ 必须被过滤网剔掉
    ("518880.SH", "黄金ETF", ("SH600000", "SH600009"), (70.0, 30.0)),
    ("513100.SH", "纳指ETF", ("SH600005", "SH600007"), (50.0, 50.0)),
)

#: 个股池（``SH600009`` 故意**不出现在打分表** ⇒ 制造穿透率不足的 ETF）
INSTRUMENTS: tuple[str, ...] = tuple(
    sorted({inst for _, _, insts, _ in ETF_SPEC for inst in insts} - {"SH600009"})
)

#: 动量窗口（照抄 V2 ``MOMENTUM_WEIGHTS`` 的键）
MOM_WINDOWS: tuple[int, ...] = (20, 60, 120)


def _build_synthetic_market() -> dict:
    """造一份**确定性的**合成市场（日期 / 行情 / 权重 / 打分 / 特征）。

    🔴 全部由固定种子生成 ⇒ **可复现**；**不读磁盘、不联网**。
    """
    rng = np.random.default_rng(20261203)
    dates = pd.bdate_range("2020-01-02", periods=260)
    codes = [code for code, _, _, _ in ETF_SPEC]
    names = {code: name for code, name, _, _ in ETF_SPEC}

    # ---- ETF 行情（几何随机游走 ⇒ 均线/动量都有区分度）----
    steps = rng.normal(0.0004, 0.011, size=(len(dates), len(codes)))
    close = pd.DataFrame(
        100.0 * np.exp(np.cumsum(steps, axis=0)),
        index=pd.DatetimeIndex(dates),
        columns=codes,
    )
    amount = pd.DataFrame(
        rng.uniform(5.0e6, 5.0e7, size=(len(dates), len(codes))),
        index=pd.DatetimeIndex(dates),
        columns=codes,
    )

    # ---- 特征宽表（mom / ma / amount20d）----
    features: dict[str, pd.DataFrame] = {}
    for win in MOM_WINDOWS:
        features[f"mom{win}"] = close / close.shift(win) - 1.0
    for win in (20, 60):
        features[f"ma{win}"] = close.rolling(win, min_periods=win).mean()
    features["amount20d"] = amount.rolling(20, min_periods=1).mean()

    # ---- S 层打分（日期 × 个股）----
    score_rows = []
    base = rng.normal(0.0, 1.0, size=len(INSTRUMENTS))
    for day in dates:
        noise = rng.normal(0.0, 0.35, size=len(INSTRUMENTS))
        for inst, b, nz in zip(INSTRUMENTS, base, noise):
            score_rows.append({"date": day, "instrument": inst, "score": float(b + nz)})
    scores = pd.DataFrame(score_rows)

    # ---- 成分股权重（W，单快照口径）----
    weights = {
        code: {inst: float(w) for inst, w in zip(insts, ws)}
        for code, _, insts, ws in ETF_SPEC
    }

    # ---- 可交易标记（一天一只不可交易 ⇒ 逼出 ``tradable`` 过滤）----
    tradable = {str(dates[60].date()): {"512880.SH": False}}

    # ---- 信号日栅格（每 10 个交易日一个，与 V2 的 ``SIGNAL_STRIDE_N_DAYS`` 同口径）----
    signal_days = list(pd.DatetimeIndex(dates)[::10])

    return {
        "dates": dates,
        "signal_days": signal_days,
        "scores": scores,
        "weights": weights,
        "close": close,
        "features": features,
        "names": names,
        "tradable": tradable,
        "amount": amount,
    }
