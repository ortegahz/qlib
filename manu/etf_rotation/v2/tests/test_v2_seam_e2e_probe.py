# -*- coding: utf-8 -*-
"""🔴 **接缝端到端探针的常驻回归网**（2026-11-18 续六）

【为什么要有这个文件】
  ``manu/tools/v2_seam_e2e_probe.py`` 是 V2 冻结件 → 每日实盘链的**端到端联调探针**：
  它用**同一份真实快照**跑三档（``A_v1`` 接缝关 / ``B_frozen`` 接缝开 / ``C_brake`` 急跌刹车），
  真的起 ``analyze.py`` / ``recommend.py`` / ``final_rebalance_plan.py`` **三个子进程**，
  再逐项断言「冻结件口径真的落到每日链」。

  🔴 2026-11-18 之前，这个探针**只能人手跑** ⇒ 它的一致性判定
     （``brake_chain_rc`` / ``brake_defensive_only`` / ``control_not_in_brake`` …）
     **全都没有回归网** ⇒ 谁把其中一条判定删掉、把 rc 判定改恒真、把 C 臂删掉，
     **pytest 一声不响** ⇒ 「接缝还通不通」这件事**没有任何自动化证据**。
  ⇒ 本文件把「探针**必须**守住哪些判定」变成**常驻断言**。

【两层结构（分工明确）】
  **第 1 层 · 常驻契约守卫**（秒级，永远跑，不需要任何数据）
      断言探针源码**必须**包含哪些一致性判定、必须跑哪三个臂、必须真的起哪几个子进程、
      一致性不通过**必须**返回非零退出码。
      ⇒ 它的作用是「**探针不许被悄悄阉割**」。
  **第 2 层 · 真跑端到端**（需要服务器侧真实快照 + qlib 数据 ⇒ **有数据就默认跑**）
      服务器上只要**有输入完整的快照**，这两条就会真的起探针 ⇒ 断言 ``rc == 0``
      ＋ ``seam_conformance_all_ok`` ＋ 逐项 ``ok`` 为 True。
      🔴 **没有它，第 1 层只是「字符串在不在」** ⇒ 它才是「接缝真的通」的**链级证据**。
      🔴 **设 ``ETF_ROTATION_E2E_SEAM=0`` 可以关掉**（本地没数据时无所谓；
         那里本来就因为「找不到完整快照」而 skip）。

【怎么跑第 2 层（服务器）】
    cd /tmp/pycharm_project_3b68a403
    export ETF_ROTATION_E2E_SEAM=1
    python -m pytest manu/etf_rotation/v2/tests/test_v2_seam_e2e_probe.py -q
  ⇒ 约 2~4 分钟（要起 6 次子进程）。

【🔴 口径边界（如实披露）】
  * 第 2 层测的是**接缝 + 刹车的因果链**（参数不变 ⇒ 行为变 ⇒ 行为只因刹车而变），
    **不是**在评估「真实市场里刹车救不救得回来」；
  * ``C_brake`` 档是**人为把净值打到峰值一半**造出来的急跌场景；
  * 阶段 5 的**最终名单** = 规则层候选池 × TradingAgents 决策件
    ⇒ 快照**无决策件**时阶段 5 整段跑不了 ⇒ 该档两项判定**标记为不适用**（不是 FAIL）。
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

#: 仓库根（``manu/etf_rotation/v2/tests/`` → 上溯四级）
REPO_ROOT = Path(__file__).resolve().parents[4]
#: 结果根（与 ``daily/daily_config.py`` 同口径：环境变量优先）
RESULTS_ROOT = Path(
    os.environ.get("ETF_ROTATION_RESULTS_ROOT", "/mnt/data/siping/runs/etf_rotation_results")
)
#: 🔴 被守卫的探针（**不许**另写一份探针 ⇒ 守卫的就是**生产用**那一份）
PROBE = REPO_ROOT / "manu" / "tools" / "v2_seam_e2e_probe.py"

#: 第 2 层的显式开关（**默认不跑** ⇒ 没有服务器数据时必须 skip，不许假绿）
E2E_ENV = "ETF_ROTATION_E2E_SEAM"


def _expected_equity_cap(base_cap, ta_pct, band_top, stance, neutral_cap) -> float:
    """生产契约（`_apply_macro_derisk_band` ⓪①②⓬）推出的**期望生效权益上限**。

    ⓪ 🔴 2026-12-01（用户拍板 §二.2）：**TA 中性/持有（``stance="neutral"`）**
       ⇒ **不参与**「宏观避险带」（带的语义 = 看空/避险时把上限压进 25%~35%
       ⇒ Hold 不是避险）⇒ 生效上限 ＝ ``min(base_cap, ta_pct, 中性兜底上限)``
       （``ta_pct`` 为 None ⇒ ``min(base_cap, 中性兜底上限)``）；
    ① **没有** TA 压降建议 ⇒ 生效上限**完全不变** ＝ ``base_cap``（带不参与）；
    ⓬ **TA 建议 ≥ 规则层硬上限** ⇒ 规则层**已忽略**（``at_or_above_base_cap``）
       ⇒ 本轮**没有**压降 ⇒ 带**不参与** ⇒ 生效上限 ＝ ``base_cap``；
    ② **有** TA 压降建议 ⇒ 生效上限 ＝ ``min(base_cap, ta_pct, band_max)``。

    🔴 **判据顺序必须与生产逐条同序**（生产 `manu/final_rebalance_plan.py:2315-2331`）：
       ⓪ 判立场 → ① 判有无数字 → ⓬ 判 ≥ 硬上限 → 带开关 → 落带内 min。
       ⇒ **中性分支（⓪）必须排在最前**（生产先判立场）
       ⇒ 中性时即使 ``ta_pct >= base_cap``，仍走 ⓪ 的 ``min(base_cap, ta_pct, 中性兜底)``，
         **不许**被 ⓬ 抢走。
    🔴 ⓬ 的判据**必须用生产同款容差** ``ta_pct >= base_cap - 1e-12``
       （生产 `manu/final_rebalance_plan.py:2324`）⇒ 不许写严格版 ``>= base_cap``
       （否则 ``base_cap - 1e-13`` 这类边界值两边会判成不同分支）。
    🔴 ``neutral_cap`` **必须由调用方从单一事实源传入**
       （``final_rebalance_plan._NEUTRAL_STANCE_EQUITY_CAP``）
       ⇒ 本文件**不许**把 48% 写死成字面量（生产常量一改 ⇒ 本守卫必须跟着变）。
    🔴 这是**单一事实源**：探针 `manu/tools/v2_seam_e2e_probe.py` 用同一条公式
       ⇒ 探针与本守卫不许各写一套口径（否则会分叉，§十四.159）。
    """
    if str(stance or "unknown") == "neutral":
        if ta_pct is None:
            return min(float(base_cap), float(neutral_cap))
        return min(float(base_cap), float(ta_pct), float(neutral_cap))
    if ta_pct is None:
        return float(base_cap)
    if float(ta_pct) >= float(base_cap) - 1e-12:
        return float(base_cap)
    return min(float(base_cap), float(ta_pct), float(band_top))


def _load_research_config():
    """按**路径**加载研究链 ``manu/etf_rotation/config.py``（单一事实源：宏观降仓带硬顶）。

    🔴 必须用 importlib 按路径加载：仓库里有两个同名 ``config.py``
       ⇒ 直接 ``import config`` 会命中别处那个 ⇒ 期望值会取错口径。
    """
    path = REPO_ROOT / "manu" / "etf_rotation" / "config.py"
    spec = importlib.util.spec_from_file_location("etf_rotation_config_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


#: 🔴 2026-12-01（用户拍板 §二.2）：按路径加载的研究链规则层模块（缓存一次）。
_FINAL_PLAN_MODULE: object | None = None


def _load_final_rebalance_plan():
    """按**路径**加载研究链 ``manu/etf_rotation/final_rebalance_plan.py``。

    🔴 单一事实源：中性兜底权益上限 ``_NEUTRAL_STANCE_EQUITY_CAP``（48%）
       **不许**在本文件写死字面量 ⇒ 生产常量一改 ⇒ 本守卫必须跟着变。
    🔴 按路径加载（不 ``import final_rebalance_plan``）：仓库里 ``manu/`` 与
       ``manu/etf_rotation/`` 各有一份（镜像对）⇒ 直接 import 会命中不可控的那份。
    """
    global _FINAL_PLAN_MODULE
    if _FINAL_PLAN_MODULE is None:
        path = REPO_ROOT / "manu" / "etf_rotation" / "final_rebalance_plan.py"
        spec = importlib.util.spec_from_file_location(
            "etf_rotation_final_plan_under_test", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        #: 🔴 该模块 import 时会把**研究链根**塞进 ``sys.path``
        #:    （`manu/etf_rotation/final_rebalance_plan.py:36-38`，它要 import 同目录的
        #:    `config` / `engine.*`）⇒ 加载完**还原** `sys.path`
        #:    ⇒ 不许给同批次的其它 v2 用例留下「模块解析被改道」的副作用。
        _saved_path = list(sys.path)
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path[:] = _saved_path
        _FINAL_PLAN_MODULE = module
    return _FINAL_PLAN_MODULE


#: 探针**必须**做的一致性判定：判定名 ⇒ 源码里必须出现的证据片段
#: 🔴 每一条都对应接缝链上一条**曾经出过问题**的不变量 ⇒ 少一条就少一道防线。
_REQUIRED_CONFORMANCE: tuple[tuple[str, tuple[str, ...]], ...] = (
    # 🔴 急跌日 analyze/recommend **不许崩**（V1 缺陷 B：急跌日整轮 TypeError）
    ("brake_chain_rc", ('"brake_chain_rc"', "rc_ok = cb_rc == (0, 0)")),
    # 🔴 急跌 ⇒ 切防守资产，**不许退化成 100% 现金**（V1 缺陷 A：入选 = []）
    ("brake_defensive_only", ('"brake_defensive_only"',)),
    # 🔴 对照组**不许**刹车（同参数同峰值、只因净值没跌）⇒ 证明差异来自刹车而非参数
    ("control_not_in_brake", ('"control_not_in_brake"',)),
    # 🔴 刹车**必须**改变入选（否则上面几条全是恒真）
    ("brake_changes_selection", ('"brake_changes_selection"',)),
    # 🔴 刹车状态**必须**真的触发（nav_state 落到规则层）
    ("brake_in_brake_true", ('"brake_in_brake_true"',)),
    ("brake_mode_flag", ('"brake_mode_flag"',)),
    # 🔴 阶段 5 规则层对账 rc / TA 宏观降仓带（接缝必须**穿到阶段 5**）
    ("stage5_rc", ('"stage5_rc"',)),
    ("macro_derisk_band", ('"macro_derisk_band"',)),
)

#: 探针**必须**跑满的三档（接缝关 / 接缝开 / 急跌刹车）
_REQUIRED_ARMS: tuple[str, ...] = ("A_v1", "B_frozen", "C_brake")
#: 探针**必须**真的起的子进程（不许只读产物、不许自己模拟）
_REQUIRED_SUBPROCESSES: tuple[str, ...] = ("analyze.py", "recommend.py", "final_rebalance_plan.py")
#: 一致性不通过 ⇒ **必须**返回非零退出码（否则 CI 拿不到信号）
_REQUIRED_EXIT = "return 0 if all_ok else 1"
#: JSON 产物里**必须**有这两个键（测试要读它们）
_REQUIRED_JSON_KEYS: tuple[str, ...] = ("seam_conformance", "seam_conformance_all_ok")

#: 🔴 2026-12-01（fail-closed 修复）：探针**不许**在「缺生产依赖」时**静默放行**。
#:    旧口径两处 fail-open 写法 ⇒ 必须从源码里**消失**：
#:      ① 「本自检**不适用**」＋ rc 0（`--self-check-stance` 在缺依赖时给假绿）；
#:      ② ``prod_neutral is not None and ...``（拿不到生产常量 ⇒ ``cap_drift`` 恒 False
#:         ⇒ 唯一能抓住生产常量被改坏的交叉核对被静默跳过）。
_FORBIDDEN_FAIL_OPEN: tuple[str, ...] = (
    "本自检**不适用**",
    "prod_neutral is not None",
)
#: 🔴 fail-closed 必须**在源码里看得见**的证据（不许「悄悄改回来」）：
#:    ① ``_FRP_IMPORT_ERROR``：import 失败原因**留痕**（能说清**缺哪个依赖**）；
#:    ② ``_production_cap_check``：交叉核对独立成函数（fail-closed 判据）；
#:    ③ ``production_cap_check``：产物里**始终**有这一项（阶段 5 跳过时也在）。
_REQUIRED_FAIL_CLOSED: tuple[str, ...] = (
    "_FRP_IMPORT_ERROR",
    "_production_cap_check",
    '"production_cap_check"',
)
#: 🔴 变异反证用的**唯一锚点**：把探针的 fail-closed 分支改回 rc 0
#:    （⇒ 缺依赖时静默放行）必须被守卫抓到。
_FAIL_CLOSED_ANCHOR = (
    '              " ⇒ **本自检判 FAIL**（缺依赖 ⇒ 不许静默 rc 0）")\n        return 1\n'
)
_FAIL_OPEN_MUTATION = (
    '              " ⇒ **本自检判 FAIL**（缺依赖 ⇒ 不许静默 rc 0）")\n        return 0\n'
)


def _code_only(src: str) -> str:
    """把源码**还原成纯代码**（去注释、去 docstring）⇒ fail-open 检查只看**可执行代码**。

    🔴 为什么需要：源码里的**注释**会引用旧口径的字面量（说明「以前是这么错的」）
       ⇒ 直接做子串匹配会把**说明文字**误判成「代码里还留着 fail-open」。
    🔴 ``ast.unparse`` 天然丢注释；docstring 单独摘掉（否则函数说明里写的
       旧口径字面量同样会被误判）。
    """
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.FunctionDef,
                                 ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        body = node.body
        if (body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            node.body = body[1:] or [ast.Pass()]
    return ast.unparse(tree)


def _contract_violations(src: str) -> list[str]:
    """探针源码**必须**满足的契约；返回违规项清单（**空 = 满足**）。

    🔴 做成**函数**而不是写死在一堆 ``assert`` 里 ⇒ 变异反证可以拿**改坏的副本**
       喂进来 ⇒ 证明守卫**真的咬得住**（而不是恒真）。
    """
    out: list[str] = []
    for item, needles in _REQUIRED_CONFORMANCE:
        for needle in needles:
            if needle not in src:
                out.append(f"{item}: 探针源码缺少 {needle!r}")
    for arm in _REQUIRED_ARMS:
        if f'"{arm}"' not in src:
            out.append(f"探针缺少档位 {arm!r}（接缝关/接缝开/急跌刹车 必须三档都在）")
    for script in _REQUIRED_SUBPROCESSES:
        if script not in src:
            out.append(f"探针没有真的起 {script!r} 子进程（不许只读产物）")
    if _REQUIRED_EXIT not in src:
        out.append("一致性不通过时必须返回非零退出码（找不到 " + _REQUIRED_EXIT + "）")
    for key in _REQUIRED_JSON_KEYS:
        if f'"{key}"' not in src:
            out.append(f"探针 JSON 产物缺少键 {key!r}")
    _code = _code_only(src)
    for needle in _FORBIDDEN_FAIL_OPEN:
        if needle in _code:
            out.append(f"探针源码仍含 **fail-open** 写法 {needle!r}"
                       "（缺生产依赖时静默放行 ⇒ 假绿）")
    for needle in _REQUIRED_FAIL_CLOSED:
        if needle not in src:
            out.append(f"探针源码缺少 **fail-closed** 证据 {needle!r}")
    return out


def _probe_src() -> str:
    assert PROBE.is_file(), f"🔴 接缝探针不存在：{PROBE}（守卫失效 ⇒ 必须报红）"
    return PROBE.read_text(encoding="utf-8")


def _load_probe_module(src: str) -> types.ModuleType:
    """按**给定源码**加载探针模块（⇒ 变异反证可以喂「改坏的副本」）。

    🔴 与 ``_load_final_rebalance_plan`` 同款纪律：加载完**还原** ``sys.path``
       （探针自己会往 ``sys.path`` 里插 ``daily/`` 与研究链根）
       ⇒ 不许给同批次的其它用例留下「模块解析被改道」的副作用。
    🔴 ``__name__`` **不许**是 ``"__main__"`` ⇒ 不许把 ``main()`` 跑起来。
    """
    name = "v2_seam_probe_under_test"
    module = types.ModuleType(name)
    module.__file__ = str(PROBE)
    module.__name__ = name
    _saved_path = list(sys.path)
    try:
        exec(compile(src, str(PROBE), "exec"), module.__dict__)
    finally:
        sys.path[:] = _saved_path
    return module


# =============================================================================
# 第 1 层 · 常驻契约守卫（永远跑）
# =============================================================================
def test_接缝探针必须守住全部一致性判定() -> None:
    """🔴 探针**必须**保留接缝链上每一条曾出过问题的不变量判定。"""
    violations = _contract_violations(_probe_src())
    assert not violations, (
        "🔴 接缝探针被削弱了（一致性判定缺失 ⇒ 探针会「绿着但没测」）：\n  "
        + "\n  ".join(violations)
    )


def test_接缝探针必须真的起三个子进程且跑满三档() -> None:
    """🔴 探针必须**起子进程**跑 ``analyze.py`` / ``recommend.py`` / ``final_rebalance_plan.py``。

    🔴 不许退化成「读现成产物假装跑过」⇒ 那样 rc 永远是上一轮的旧值。
    """
    src = _probe_src()
    assert "subprocess.run" in src, "🔴 探针必须真的起子进程"
    for script in _REQUIRED_SUBPROCESSES:
        assert script in src, f"🔴 探针必须起 {script} 子进程"
    for arm in _REQUIRED_ARMS:
        assert f'"{arm}"' in src, f"🔴 探针必须跑满三档，缺 {arm}"


def test_接缝探针一致性不通过必须返回非零退出码() -> None:
    """🔴 一致性判定不通过 ⇒ 探针**必须**返回非零（CI 才有信号）。"""
    assert _REQUIRED_EXIT in _probe_src(), (
        "🔴 探针必须在一致性不通过时返回非零退出码（当前找不到 " + _REQUIRED_EXIT + "）"
    )


def test_探针缺生产依赖时必须报红不许静默rc0() -> None:
    """🔴 生产模块 import 失败 ⇒ 探针**必须**报红（rc ≠ 0 / 该项判 FAIL）。

    🔴 **旧口径（真缺陷）**：`--self-check-stance` 打印「本自检**不适用**」并 **rc 0**
       返回；``cap_drift`` 又是 ``prod_neutral is not None and ...``
       ⇒ 缺依赖环境下**恒为「没漂移」** ⇒ **唯一能抓住生产常量被改坏的交叉核对
       被静默跳过** ⇒ 探针在缺依赖环境里给**假绿**。
    🔴 现在：**拿不到生产常量 ⇒ 判 FAIL**（不许当作「没漂移」放过）。
    """
    mod = _load_probe_module(_probe_src())
    #: 模拟「缺重依赖」的生产环境（pandas 缺失 ⇒ import 失败）
    mod.FRP = None
    mod._FRP_IMPORT_ERROR = "ModuleNotFoundError: No module named 'pandas'"
    rc = mod._self_check_stance()
    assert rc != 0, "🔴 探针在缺生产依赖时静默 rc 0 ⇒ 假绿（必须报红）"
    ok, desc = mod._macro_derisk_band_verdict(
        stance="neutral", ta_pct=None, base_cap=0.8, eff_cap=0.48,
        band_enabled=True, band_max=0.35)
    assert ok is False, f"🔴 交叉核对拿不到生产常量时必须判 FAIL（desc={desc!r}）"
    assert "FAIL" in str(desc), desc


def test_期望公式必须与生产_apply_macro_derisk_band逐条对齐() -> None:
    """🔴 期望公式（探针与本守卫共用的那一条）必须与**生产实现**逐条对齐。

    🔴 为什么要有这条：11-30 与 12-01 两次口径变更都是「**探针/守卫里的期望公式**」
       落后于生产（`_apply_macro_derisk_band` 加了分支）⇒ 把**正常批次**判红（假阳性）
       ⇒ 这里把两条公式**逐点比对**（钉「探针与生产同口径」，不许「碰巧判对」）。
    🔴 2026-12-01（用户拍板 §二.2）：生产**新增中性分支** ⇒ 本式子同步扩成三条
       （中性 / 无 TA 数字 / 有 TA 数字）。
    🔴 2026-12-01（主 agent 复核确认）：生产**还有第 4 条**（「TA 建议 ≥ 规则层硬上限
       ⇒ 规则层已忽略 ⇒ 带不参与 ⇒ 生效上限 = base_cap」）⇒ 本式子同步补成**四条**
       ⇒ 矩阵必须覆盖它（含**边界值** ``base_cap - 1e-13`` ⇒ 钉住容差不许写严格版）。
    """
    frp = _load_final_rebalance_plan()
    neutral_cap = float(frp._NEUTRAL_STANCE_EQUITY_CAP)
    #: 带内上沿走**生产自己那份 config**（`frp.C`）⇒ 与生产实现同一个常量。
    band_top = (float(frp.C.MACRO_DERISK_EQUITY_CAP_MAX)
                if bool(frp.C.MACRO_DERISK_BAND_ENABLED) else 1.0)
    base_cap = float(frp._EQUITY_CAP)
    #: 矩阵覆盖**四条分支**：⓪ 中性（有/无数字）｜① 无 TA 数字｜⓬ ≥ 硬上限｜② 带内 min。
    #:    `base_cap - 1e-13` 是**容差边界值**（生产判 ≥ 硬上限 ⇒ 归 ⓬）
    #:    ⇒ 用它钉住「公式不许写严格版 `>= base_cap`」。
    ta_pct_values = (
        None, 0.0, 0.20, 0.36, 0.48, 0.60, 0.79,
        base_cap - 1e-13, base_cap, 0.85, 0.90, 1.00,
    )
    for stance in ("neutral", "bearish", "bullish", "unknown"):
        for ta_pct in ta_pct_values:
            want = _expected_equity_cap(base_cap, ta_pct, band_top, stance, neutral_cap)
            got, info = frp._apply_macro_derisk_band(
                ta_pct, base_cap, ta_stance=stance)
            assert abs(float(got) - float(want)) <= 1e-9, (
                f"🔴 期望公式与生产实现不一致（stance={stance!r}｜TA={ta_pct!r}）："
                f"公式 {want!r} vs 生产 {got!r}（reason={info.get('reason')!r}）"
            )


# =============================================================================
# 第 1 层 · 变异反证（证明守卫有牙齿，不是恒真）
# =============================================================================
def _mutate(src: str, old: str, new: str) -> str:
    assert old in src, f"🔴 前提不成立：探针源码里找不到 {old!r}（守卫可能已失效）"
    return src.replace(old, new)


def test_变异反证_把rc判定改恒真必须被抓到() -> None:
    """🔴 把 ``rc_ok = cb_rc == (0, 0)`` 改成恒真 ⇒ 守卫必须报红。"""
    src = _probe_src()
    broken = _mutate(src, "rc_ok = cb_rc == (0, 0)", "rc_ok = True")
    violations = _contract_violations(broken)
    assert any("brake_chain_rc" in v for v in violations), (
        f"🔴 变异反证失效：把 rc 判定改恒真后守卫没报红 ⇒ 守卫是摆设；实得 {violations}"
    )


def test_变异反证_删掉防守资产判定必须被抓到() -> None:
    """🔴 删掉 ``brake_defensive_only`` ⇒ 守卫必须报红。"""
    src = _probe_src()
    broken = _mutate(src, '"brake_defensive_only"', '"brake_defensive_only_removed"')
    violations = _contract_violations(broken)
    assert any("brake_defensive_only" in v for v in violations), (
        f"🔴 变异反证失效：实得 {violations}"
    )


def test_变异反证_删掉对照组判定必须被抓到() -> None:
    """🔴 删掉 ``control_not_in_brake`` ⇒ 守卫必须报红。"""
    src = _probe_src()
    broken = _mutate(src, '"control_not_in_brake"', '"control_not_in_brake_removed"')
    violations = _contract_violations(broken)
    assert any("control_not_in_brake" in v for v in violations), (
        f"🔴 变异反证失效：实得 {violations}"
    )


def test_变异反证_删掉刹车档必须被抓到() -> None:
    """🔴 删掉 ``C_brake`` 档 ⇒ 守卫必须报红（否则急跌档根本没人跑）。"""
    src = _probe_src()
    broken = _mutate(src, '"C_brake"', '"C_brake_removed"')
    violations = _contract_violations(broken)
    assert any("C_brake" in v for v in violations), (
        f"🔴 变异反证失效：实得 {violations}"
    )


def test_变异反证_退出码恒零必须被抓到() -> None:
    """🔴 把 ``return 0 if all_ok else 1`` 改成恒零 ⇒ 守卫必须报红。"""
    src = _probe_src()
    broken = _mutate(src, _REQUIRED_EXIT, "return 0")
    violations = _contract_violations(broken)
    assert any("退出码" in v for v in violations), (
        f"🔴 变异反证失效：实得 {violations}"
    )


def test_变异反证_不起子进程必须被抓到() -> None:
    """🔴 把子进程脚本名改掉 ⇒ 守卫必须报红（不许「读产物假装跑过」）。"""
    src = _probe_src()
    broken = _mutate(src, "analyze.py", "analyze_pretend.py")
    violations = _contract_violations(broken)
    assert any("analyze.py" in v for v in violations), (
        f"🔴 变异反证失效：实得 {violations}"
    )


def test_变异反证_探针缺依赖静默rc0必须被抓到() -> None:
    """🔴 把探针的 fail-closed 分支改回 ``return 0`` ⇒ 守卫必须报红。

    🔴 变异构造：把 ``_self_check_stance`` 里「生产模块不可用 ⇒ 报红」的
       ``return 1`` 改成 ``return 0``（＝旧口径的静默放行）。
    ⇒ 变异后 ``_self_check_stance()`` 回到 rc 0 ⇒ 正向用例的 ``rc != 0`` 断言**转红**。
    """
    src = _probe_src()
    broken = _mutate(src, _FAIL_CLOSED_ANCHOR, _FAIL_OPEN_MUTATION)
    mod = _load_probe_module(broken)
    mod.FRP = None
    mod._FRP_IMPORT_ERROR = "ModuleNotFoundError: No module named 'pandas'"
    assert mod._self_check_stance() == 0, (
        "🔴 变异反证失效：改坏的探针在缺依赖时仍报红 ⇒ 正向用例咬不住它")


def test_变异反证_拿不到生产常量当没漂移必须被抓到() -> None:
    """🔴 把交叉核对改回「拿不到生产常量 ⇒ 当作没漂移」⇒ 守卫必须报红。

    🔴 变异构造：把 ``_production_cap_check`` 里「值为 None ⇒ 判不通过」
       改回旧口径（``prod_neutral is not None and ...`` ⇒ None 时恒为「没漂移」）。
    ⇒ 守卫的 ``_FORBIDDEN_FAIL_OPEN`` 必须抓到它。
    """
    src = _probe_src()
    broken = src.replace(
        "    value, src = _production_neutral_cap()",
        "    prod_neutral, src = _production_neutral_cap()\n"
        "    value = prod_neutral if prod_neutral is not None else None",
        1)
    assert broken != src, "🔴 变异构造失败（源码形态变了 ⇒ 本反证失效）"
    violations = _contract_violations(broken)
    assert any("fail-open" in v for v in violations), (
        f"🔴 变异反证失效：实得 {violations}")


# =============================================================================
# 第 2 层 · 真跑端到端（需要服务器侧真实数据 ⇒ 显式开关）
# =============================================================================
def test_真跑接缝探针必须全绿(tmp_path: Path) -> None:
    """🔴 真跑探针 ⇒ ``rc == 0`` ＋ ``seam_conformance_all_ok`` ＋ 每项 ``ok`` 为 True。

    🔴 这一条才是「**接缝真的通**」的链级证据（第 1 层只是「探针没被阉割」）。
    🔴 **服务器上有输入完整的快照就默认跑**（约 100 秒）⇒ 不许依赖「谁记得手动跑」。
    """
    if os.environ.get(E2E_ENV) == "0":
        pytest.skip(f"🔴 {E2E_ENV}=0 ⇒ 显式关掉端到端回归")
    snaps = _complete_snapshots(require_decision=False)
    if not snaps:
        pytest.skip(f"🔴 {RESULTS_ROOT / 'snapshots'} 下没有**输入完整**的快照 ⇒ 本项不适用")
    json_out = tmp_path / "seam_e2e.json"
    cmd = [
        sys.executable, str(PROBE),
        "--snapshot-dir", str(snaps[0]),
        "--json-out", str(json_out),
    ]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, cwd=str(REPO_ROOT), timeout=3600,
    )
    assert proc.returncode == 0, (
        f"🔴 接缝端到端探针返回 {proc.returncode}（一致性判定没过）：\n"
        f"--- stdout 尾部 ---\n{(proc.stdout or '')[-3000:]}\n"
        f"--- stderr 尾部 ---\n{(proc.stderr or '')[-2000:]}"
    )
    assert json_out.is_file(), f"🔴 探针没写 JSON 产物：{json_out}"
    data = json.loads(json_out.read_text(encoding="utf-8"))
    assert data.get("seam_conformance_all_ok") is True, (
        f"🔴 探针自报不一致：{data.get('seam_conformance')}"
    )
    items = {c["item"]: c for c in data.get("seam_conformance", [])}
    for must in (
        "brake_chain_rc", "brake_defensive_only", "control_not_in_brake",
        "brake_changes_selection", "brake_in_brake_true", "brake_mode_flag",
        # 🔴 阶段 5 三项：快照**无决策件**时标记为「不适用」(ok=True)，有决策件时必须是 PASS
        "stage5_rc", "stage5_weights_used", "macro_derisk_band",
    ):
        assert must in items, f"🔴 探针产物缺判定项 {must!r}"
        assert items[must].get("ok") is True, (
            f"🔴 判定项 {must!r} 未通过：got={items[must].get('got')!r}"
        )
    # 🔴 rc 必须**逐项**为 0（急跌日不许崩）
    rc_got = items["brake_chain_rc"].get("got") or {}
    assert rc_got.get("analyze_rc") == 0, f"🔴 急跌档 analyze rc 非 0：{rc_got}"
    assert rc_got.get("recommend_rc") == 0, f"🔴 急跌档 recommend rc 非 0：{rc_got}"


def _complete_snapshots(*, require_decision: bool) -> list[Path]:
    """**输入完整**的快照（新 → 旧）。

    🔴 每日链是**增量写**快照的 ⇒ 刚跑完 / 跑到一半时，**最新那个快照可能是半写的**
       （缺 ``stock_scores.csv`` 或 ``account_snapshot.csv``）⇒ 拿它去跑 ⇒ **假失败**。
    🔴 这里**独立实现**一遍完整性判据（不 import 探针）⇒ 与探针形成**交叉核对**。
    """
    snaps = RESULTS_ROOT / "snapshots"
    if not snaps.is_dir():
        return []
    out: list[Path] = []
    for snap in sorted((p for p in snaps.iterdir() if p.is_dir()), reverse=True):
        if not any(snap.glob("etf_prices_effective_*.csv")):
            continue
        if not (snap / "stock_scores.csv").is_file():
            continue
        if not (snap / "account_snapshot.csv").is_file():
            continue
        if require_decision and not (snap / "tradingagents_decision.md").is_file():
            continue
        out.append(snap)
    return out


def _latest_decision_snapshot() -> Path | None:
    """最新一个**带 TradingAgents 决策件**的快照（阶段 5 才跑得起来）。

    🔴 为什么需要它：快照**没有**决策件 ⇒ 阶段 5 **整段跑不了** ⇒ 那三项判定是
       「**不适用**」⇒ 「**冻结件真的穿到阶段 5**」这件事就**没被验证**。
       ⇒ 必须再跑一档**有决策件**的快照，把阶段 5 真跑一遍。

    🔴 2026-12-02（实跑实测）：判据必须是「**输入完整** ＋ 有决策件」，
       **不能只**看「有没有决策件」——
       **外科式重渲染**目录（``<基线快照>_rerender_<ts>`` / ``<基线快照>_dec2_<ts>``）
       **只重跑步骤 7/8 ＋ 10**（不重跑分析层）⇒ **刻意不带** ``stock_scores.csv``
       （只留 ``stock_scores.fingerprint.json`` 指纹）⇒ 探针拿它跑必然
       「🔴 快照缺输入」⇒ **假失败**（不是产物回归）。
       ⇒ 这里**复用** ``_complete_snapshots(require_decision=True)`` 的同一套判据
       （与探针自己的输入校验、同文件里另一条用例的口径**同一事实源**）。
    """
    complete = _complete_snapshots(require_decision=True)
    return complete[0] if complete else None


def test_带决策件的快照必须真跑到阶段5(tmp_path: Path) -> None:
    """🔴 用**带决策件**的快照再跑一遍 ⇒ 阶段 5 三项**必须是真跑**，不是「不适用」。

    🔴 这一条才是「**V2 冻结件真的穿过阶段 3/4 到达阶段 5**」的**链级证据**：
    只有它能证明**权重口径**（alpha/momentum）与 **TA 宏观降仓带**在阶段 5 同时生效。
    """
    if os.environ.get(E2E_ENV) == "0":
        pytest.skip(f"🔴 {E2E_ENV}=0 ⇒ 显式关掉端到端回归")
    snap = _latest_decision_snapshot()
    if snap is None:
        pytest.skip(
            f"🔴 {RESULTS_ROOT / 'snapshots'} 下没有**输入完整且带决策件**的快照 ⇒ 本项不适用"
        )
    json_out = tmp_path / "seam_e2e_stage5.json"
    cmd = [
        sys.executable, str(PROBE),
        "--snapshot-dir", str(snap),
        "--require-decision",
        "--json-out", str(json_out),
    ]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, cwd=str(REPO_ROOT), timeout=3600,
    )
    assert proc.returncode == 0, (
        f"🔴 带决策件快照（{snap.name}）的接缝端到端返回 {proc.returncode}：\n"
        f"--- stdout 尾部 ---\n{(proc.stdout or '')[-3000:]}\n"
        f"--- stderr 尾部 ---\n{(proc.stderr or '')[-2000:]}"
    )
    data = json.loads(json_out.read_text(encoding="utf-8"))
    assert data.get("seam_conformance_all_ok") is True, (
        f"🔴 探针自报不一致：{data.get('seam_conformance')}"
    )
    items = {c["item"]: c for c in data.get("seam_conformance", [])}
    # 🔴 阶段 5 必须**真的跑了**（got 是数值，不是 {"skipped": True}）
    stage5_rc = items["stage5_rc"].get("got")
    assert stage5_rc == 0, (
        f"🔴 阶段 5 没有真跑（got={stage5_rc!r}）⇒ 本条用例失去意义"
    )
    weights = items["stage5_weights_used"].get("got") or {}
    assert "alpha" in weights and "momentum" in weights, (
        f"🔴 阶段 5 权重口径没落盘：{weights!r}"
    )
    assert weights["alpha"] == 1.0 and weights["momentum"] == 0.0, (
        f"🔴 阶段 5 权重口径不是 V2 冠军的纯 E（alpha=1.0/momentum=0.0）：{weights!r}"
    )
    band = items["macro_derisk_band"].get("got")
    assert isinstance(band, (int, float)), (
        f"🔴 TA 宏观降仓带没有真跑（got={band!r}）"
    )
    # 🔴 2026-11-30（服务器实盘批次归因）：本断言必须与**生产契约**逐条对齐
    #   （`manu/etf_rotation/final_rebalance_plan.py::_apply_macro_derisk_band` 的 ①②）：
    #     ① **没有** TA 压降建议 ⇒ 生效上限**完全不变** ＝ base_cap（带不参与）；
    #     ② **有** TA 压降建议 ⇒ 生效上限 ＝ min(base_cap, ta_pct, band_max)（带启用时）。
    #   🔴 旧断言**无条件**要求「生效上限 ≤ 0.35」⇒ TA=Hold（无数字压降建议）的
    #   **正常批次**（生效上限回落 base 0.80）会被**误判红**（2026-11-30 实盘批次实测）。
    #   ⇒ 改为**等值断言**（比旧的 `<=` 更严：既不许超、也不许低于期望值）。
    #   🔴 硬顶 0.35 的牙齿**不许丢**：带**生效**时（ta_pct 不为空）仍必须被压住（见下断言）。
    # 🔴 2026-12-01（用户拍板 §二.2）：生产契约**多了一条中性分支** ⇒ 期望公式同步扩成**四条**：
    #     ⓪ **TA 中性/持有（``stance="neutral"`）** ⇒ **不参与**「宏观避险带」
    #        （带的语义 = 看空/避险时压降 ⇒ Hold 不是避险）
    #        ⇒ 生效上限 ＝ min(base_cap, ta_pct, 中性兜底上限 48%)。
    #     ⓬ **TA 建议 ≥ 规则层硬上限** ⇒ 规则层**已忽略**（``at_or_above_base_cap``）
    #        ⇒ 本轮**没有**压降 ⇒ 带**不参与** ⇒ 生效上限 ＝ base_cap
    #        （生产 `manu/final_rebalance_plan.py:2320-2324`）。
    #   ⇒ 下一批 TA 评级为 Hold 的实盘批次，`pct` 会是 **0.48**（不再是 None）
    #   ⇒ 旧公式算出 min(base, 0.48, 0.35) = 0.35，生产实际给 **0.48** ⇒ **误判红**（假阳性）。
    #   ⇒ 同理，TA 建议 ≥ 硬上限时旧公式给 0.35，生产给 base_cap 0.80 ⇒ 也会误判红。
    _cfg = _load_research_config()
    _band_max = float(getattr(_cfg, "MACRO_DERISK_EQUITY_CAP_MAX", 1.0))
    _band_on = bool(getattr(_cfg, "MACRO_DERISK_BAND_ENABLED", True))
    _band_top = _band_max if _band_on else 1.0
    #: 🔴 中性兜底上限的**单一事实源**（不许在本文件写死 0.48）。
    _neutral_cap = float(_load_final_rebalance_plan()._NEUTRAL_STANCE_EQUITY_CAP)
    #: 🔴 期望值的**输入**必须与探针断言的**那一次 fresh run 同源**
    #:    ⇒ 只认探针 JSON 里的 fresh `ta_screening`（`variants.B_frozen.stage5_ta`）。
    #: ⚠️ 为什么不只用快照那份：快照里的 `final_rebalance_plan.json` 是**当时那轮**的产物
    #:    ⇒ 12-01 生产口径改了以后（Hold ⇒ 48%）它与 fresh run 已经**不同源**
    #:    ⇒ 拿旧产物去判 fresh run ⇒ **假红**（11-30 Hold 快照实测：旧 0.80 vs fresh 0.48）。
    #: 🔴 「取不到 fresh 产物」**不许静默放过** ⇒ 下面**显式报红**（见 assert）。
    #:    （本条用例已经断言 `stage5_rc == 0` ⇒ stage 5 真跑过 ⇒ fresh 产物**必然**在
    #:      ⇒ 取不到就说明探针产物结构变了 ⇒ 那是**真问题**，不是「可以降级放过」。）
    _plan_path = snap / "final_rebalance_plan.json"
    _plan = (json.loads(_plan_path.read_text(encoding="utf-8-sig"))
             if _plan_path.is_file() else {})
    _fresh_ta = (((data.get("variants") or {}).get("B_frozen") or {}).get("stage5_ta") or {})
    assert _fresh_ta, (
        "🔴 探针 JSON 里没有 fresh 的 ta_screening（variants.B_frozen.stage5_ta）"
        " ⇒ 期望值**无同源输入** ⇒ 显式报红"
        "（不许静默回落到快照里那份旧计划 ⇒ 旧口径断言 ⇒ 假绿）"
        f"；快照里旧计划是否存在 = {bool(_plan.get('ta_screening'))}"
    )
    _ta = _fresh_ta
    _rec = _ta.get("equity_cap_ta_recommendation") or {}
    _ta_pct = _rec.get("pct")
    #: 🔴 立场（`bearish`/`bullish`/`neutral`/`unknown`）：生产写在
    #:    `ta_screening.equity_cap_ta_recommendation.stance`
    #:    （`manu/final_rebalance_plan.py:3563`）⇒ **照着现有读法接**同一个结构体。
    #: ⚠️ 读不到（老批次产物没这个键）⇒ 回落 `unknown` ⇒ **不许**凭空判成中性。
    _stance = str(_rec.get("stance") or "unknown")
    _base_cap = _ta.get("equity_cap")
    assert _base_cap is not None, f"🔴 ta_screening 里没有 equity_cap ⇒ 断言无口径"
    _want_cap = _expected_equity_cap(_base_cap, _ta_pct, _band_top, _stance, _neutral_cap)
    assert abs(float(band) - _want_cap) <= 1e-9, (
        f"🔴 权益上限生效值 {band!r} 与生产契约期望 {_want_cap!r} 不符"
        f"（base={_base_cap!r}｜TA={_ta_pct!r}｜stance={_stance!r}｜band_max={_band_top!r}）"
    )
    # 🔴 硬顶 0.35 的牙齿**不许丢**：带**生效**时（TA 给了数字**且立场非中性**）
    #    仍必须被 `band_max` 压住；**中性立场不参与本带**（Hold 不是避险）
    #    ⇒ 不适用这条；**⓬（TA 建议 ≥ 硬上限 ⇒ 规则层已忽略 ⇒ 带不参与）**
    #    ⇒ 生效上限 = base_cap（0.80）⇒ 同样**不适用**这条硬顶。
    _band_applies = (
        _ta_pct is not None
        and _stance != "neutral"
        and float(_ta_pct) < float(_base_cap) - 1e-12
    )
    if _band_applies:
        assert float(band) <= _band_max + 1e-9, (
            f"🔴 有 TA 压降建议时权益上限必须压进硬顶 {_band_max} 以内，生效值 {band!r} 超了"
        )

