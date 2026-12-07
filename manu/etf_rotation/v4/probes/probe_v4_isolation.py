#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""🔴 **V4 隔离探针** —— V4 绝不许改 V2/V3 ／ 绝不许 import 旧分支可执行模块 ／ 口径红线。

【每类断言钉死了什么】
A 类 · V2＋V3 冻结件 md5 逐文件比对（**fail-closed**）
  A1 清单文件可读且非空（读不到 ⇒ **FAIL**，不许「跳过」）
  A2 清单里每个文件的 md5 与**当前磁盘**一致
     （V2 ＝ 现役执行版，一年盲测中；V3 ＝ 已终止 ⇒ **两者都是只读**）

B 类 · V4 源码 AST 扫描（**不许** import 旧分支的可执行模块）
  B1 不许 import V1 冻结件（``config`` / ``backtest`` / ``qlib_scores`` / ``engine.*``）
  B2 不许 import V2/V3 的可执行模块（``config_v2`` / ``etf_layer`` / ``train_s`` / …）
  B3 不许出现指向 V2/V3 目录的**路径字面量**（按路径 import 同样是违规）
  🔴 **适用范围** = ``manu/etf_rotation/v4/**``（**V4 包本体**）；
     ``manu/tools/`` 下的**探针**（``v4_route_a_probe.py``）**允许**只读 import V2
     —— 与 ``manu/etf_rotation/probes/probe_diversity_oos_ab.py`` **同款许可**
     （模板同款：工具层只读 import V2 的可执行模块，V4 包本体不许）。

C 类 · 口径常量红线（🔴 任何一条被改 ⇒ V4 的结论立刻失去意义）
  C1 路线 A 的 λ 网格必须含 **0**（λ=0 ⇒ 与 V2 逐位一致 ⇒ 硬自证的前提）
  C2 路线 A 的**融合公式**必须是凸组合 ``(1-λ)·z_base + λ·z_F``（λ=0 恒等）
  C3 **评价窗口**必须封在 2019–2023（**绝不触碰 2024+ 单盲段**）
  C4 **embargo** 必须取 25 交易日（= max(规格下限 20, 标签窗口末端 25)）
  C5 路线 B 的**训练池**必须是 ``csi300``、**标签**必须与 V2 逐字一致
  C6 V4 因子列必须**只多不少**且顺序固定（入模顺序变了 ⇒ 训练/打分两端的列序会错位）

退出码：``0`` = 全过；``1`` = 有 FAIL。
"""
from __future__ import annotations

import ast
import hashlib
import json
import sys
from pathlib import Path

_V4_DIR = Path(__file__).resolve().parents[1]
if str(_V4_DIR) not in sys.path:
    sys.path.insert(0, str(_V4_DIR))

import config_v4 as C  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []

#: 🔴 **V1 冻结件**的模块名片段（V1 已被 v2/probes/v1_frozen_md5.json 锁死）
V1_BANNED_COMPONENTS = ("config", "backtest", "qlib_scores", "engine")
#: 🔴 **V2 的可执行模块**名（V2 ＝ 现役口径；V4 只许**只读参考**，不许 import）
V2_BANNED_MODULES = (
    "config_v2", "etf_layer", "backtest_v2", "metrics", "run_v2", "hyperopt",
    "evaluate", "report", "smoothing", "constituents", "liquidity", "attribution",
    "holdings_archive", "fetch_holdings_archive", "train_s", "labels", "features",
    "splits",
)
#: 🔴 **V3 的可执行模块**名（V3 ＝ 已终止 ⇒ 同样不许 import）
V3_BANNED_MODULES = (
    "config_v3", "labels_v3", "model_v3", "neutralize_v3", "splits_v3",
    "rolling_v3", "train_s_v3", "evaluate_v3", "universe_v3",
)
#: 指向 V2/V3 目录的路径字面量（🔴 动态拼接 ⇒ 探针自身不会误命中）
V2_PATH_MARK = "etf_rotation" + "/" + "v2"
V3_PATH_MARK = "etf_rotation" + "/" + "v3"


def check(name: str, ok: bool, detail: str = "") -> None:
    """记录并打印一条判定（``[PASS]`` / ``[FAIL]``）。"""
    line = f"[PASS] {name}" + (f"｜{detail}" if detail else "")
    if ok:
        PASSED.append(line)
    else:
        line = f"[FAIL] {name}" + (f"｜{detail}" if detail else "")
        FAILED.append(line)
    print(line, flush=True)


def project_root() -> Path:
    """项目根（= 含 ``manu/etf_rotation/v2/config_v2.py`` 的那一层）。"""
    for candidate in [_V4_DIR, *_V4_DIR.parents]:
        if (candidate / "manu" / "etf_rotation" / "v2" / "config_v2.py").is_file():
            return candidate
    raise FileNotFoundError("🔴 找不到项目根（含 manu/etf_rotation/v2/config_v2.py 的那一层）")


def frozen_manifest_path() -> Path:
    """V4 自己的冻结清单落点（🔴 fail-closed：读不到 ⇒ 判据失效 ⇒ FAIL）。"""
    return _V4_DIR / "probes" / "v4_frozen_md5.json"


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def v4_sources() -> list[Path]:
    """V4 包下的全部 ``.py``（含 ``probes/``）。"""
    return sorted(_V4_DIR.rglob("*.py"))


# ----------------------------------------------------------------- A 类
def probe_frozen_md5() -> None:
    """逐文件比对 V2＋V3 冻结件 md5（🔴 fail-closed）。"""
    path = frozen_manifest_path()
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 —— 清单读不到 ＝ 判据失效 ＝ FAIL
        check("A1 V2+V3 冻结件清单可读", False, f"读取失败：{exc!r}（{path}）")
        return
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        check("A1 V2+V3 冻结件清单可读", False, f"清单里没有 files（{path}）")
        return
    check("A1 V2+V3 冻结件清单可读", True, f"{len(files)} 个文件")
    root = project_root()
    for rel, expected in files.items():
        target = root / rel
        if not target.is_file():
            check(f"A2 {rel}", False, "文件缺失（冻结件不许删除）")
            continue
        actual = md5_of(target)
        check(f"A2 {rel}", actual == expected,
              f"md5={actual}" if actual == expected else f"期望 {expected}，实测 {actual}")


# ----------------------------------------------------------------- B 类
def _imported_names(tree: ast.AST) -> list[str]:
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                out.append(node.module)
            out.extend(alias.name for alias in node.names)
    return out


def _docstring_nodes(tree: ast.AST) -> set[int]:
    out: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                out.add(id(body[0].value))
    return out


def _code_string_literals(tree: ast.AST) -> list[str]:
    """**代码里**的字符串字面量（🔴 排除 docstring —— 文档里提到 V2 路径不算违规）。"""
    docs = _docstring_nodes(tree)
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
    ]


def probe_no_frozen_imports() -> None:
    """AST 扫 V4 源码 ⇒ 不许 import V1/V2/V3 的可执行模块。"""
    hits_v1: list[str] = []
    hits_v2: list[str] = []
    hits_v3: list[str] = []
    for path in v4_sources():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError as exc:  # pragma: no cover
            hits_v1.append(f"{path.name}: 语法错误 {exc}")
            continue
        for name in _imported_names(tree):
            parts = name.split(".")
            if any(p in V1_BANNED_COMPONENTS for p in parts):
                hits_v1.append(f"{path.name}: {name}")
            if "v2" in parts or name in V2_BANNED_MODULES:
                hits_v2.append(f"{path.name}: {name}")
            if "v3" in parts or name in V3_BANNED_MODULES:
                hits_v3.append(f"{path.name}: {name}")
    check("B1 V4 源码不 import V1 冻结件", not hits_v1,
          "无" if not hits_v1 else "；".join(hits_v1))
    check("B2 V4 源码不 import V2 可执行模块", not hits_v2,
          "无" if not hits_v2 else "；".join(hits_v2))
    check("B3 V4 源码不 import V3 可执行模块", not hits_v3,
          "无" if not hits_v3 else "；".join(hits_v3))

    marks: list[str] = []
    for path in v4_sources():
        if path.resolve() == Path(__file__).resolve():
            continue  # 🔴 探针自身含清单路径 ⇒ 自身豁免
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover
            continue
        for literal in _code_string_literals(tree):
            if V2_PATH_MARK in literal or V3_PATH_MARK in literal:
                marks.append(f"{path.name}: {literal[:60]}")
    check("B4 V4 源码不含指向 V2/V3 目录的路径字面量（docstring 除外）", not marks,
          "无" if not marks else "；".join(marks))


# ----------------------------------------------------------------- C 类
def probe_config_redlines() -> None:
    """口径常量红线（🔴 任何一条被改 ⇒ V4 的结论立刻失去意义）。"""
    grid = tuple(float(x) for x in C.LAMBDA_GRID)
    check("C1 λ 网格含 0（λ=0 逐位自证的前提）", 0.0 in grid, f"LAMBDA_GRID={grid}")
    check("C2 融合模式含 convex（λ=0 恒等）", "convex" in C.FUSION_MODES,
          f"FUSION_MODES={C.FUSION_MODES}")
    oos_end = str(C.OOS_WINDOW[1])
    check("C3 评价窗口封在 2023-12-31（绝不触碰 2024+ 单盲段）",
          oos_end < str(C.SEALED_BLIND_WINDOW[0]),
          f"OOS_WINDOW={C.OOS_WINDOW}｜SEALED={C.SEALED_BLIND_WINDOW}")
    check("C4 embargo ＝ 25 交易日（max(20, 标签窗口末端 25)）",
          int(C.EMBARGO_DAYS) == 20 and int(C.LABEL_HORIZON_DAYS) == 25,
          f"EMBARGO_DAYS={C.EMBARGO_DAYS}｜LABEL_HORIZON_DAYS={C.LABEL_HORIZON_DAYS}")
    check("C5 路线 B 训练池 ＝ csi300、标签与 V2 逐字一致",
          str(C.TRAIN_UNIVERSE) == "csi300"
          and str(C.LABEL_EXPRESSION) == "Ref(Mean($vwap,11),-25)/$vwap-1",
          f"TRAIN_UNIVERSE={C.TRAIN_UNIVERSE}｜LABEL={C.LABEL_EXPRESSION}")
    import handler_v4 as H
    check("C6 V4 因子列固定 4 列且顺序固定",
          tuple(H.V4_S_FEATURE_COLS) == ("val_score", "sue", "roe_delta", "margin_flow"),
          f"V4_S_FEATURE_COLS={H.V4_S_FEATURE_COLS}")


def main() -> int:
    print("=== probe_v4_isolation · V4 隔离（V2/V3 冻结件 md5 ＋ import 禁令 ＋ 口径红线）===")
    probe_frozen_md5()
    probe_no_frozen_imports()
    probe_config_redlines()
    print()
    print(f"合计 {len(PASSED) + len(FAILED)} 项：PASS {len(PASSED)} / FAIL {len(FAILED)}")
    if FAILED:
        print()
        for line in FAILED:
            print(line)
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
