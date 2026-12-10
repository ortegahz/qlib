#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V6 隔离探针 —— V6 绝不许改 V1/V2/V3/V4/**V5**；绝不许 import 旧分支可执行模块；口径红线。

【每类断言钉死了什么】
A 类 · 冻结件 md5 逐文件比对（fail-closed）
  A1 清单可读且非空（读不到 ⇒ FAIL）
  A2 清单里每个文件（v2 / v3 / v4 / **v5** 全部 .py）的 md5 与当前磁盘一致
     🔴 V5 是 online 现役版 ⇒ V6 探针把 V5 也冻进去：V5 改一个字节 ⇒ 本探针转红。

B 类 · V6 源码 AST 扫描
  B1 不许 import V1 冻结件模块名（config / backtest / qlib_scores / engine.*）
  B2 不许 import V2/V3/V4 的可执行模块名
  B3 不许出现指向 v1/v2/v3/v4 目录的路径字面量
  B4 **允许** import V5（V6 的设计基座）—— 但只许只读引用，不许写 V5 根（见 C2）

C 类 · V6 口径红线
  C1 阈值单一事实源：SimilarityPolicy 默认值 == config_v6 常量；v6 树里不许写死 0.20 / 0.75 / 60
  C2 落点双根化：只许 <DATASET_ROOT>/v6 与 <RESULTS_ROOT>/v6；不许引用 V5 的产物/数据根变量
  C3 不可核验 ⇒ fail-closed 默认 True；留存冲突 ⇒ force_sell 默认 True
  C4 不碰 online：v6 树里不许出现 live_trade / 发信 / 执行卡渲染入口

用法：
    python manu/etf_rotation/v6/probes/probe_v6_isolation.py            # 只判定
    python manu/etf_rotation/v6/probes/probe_v6_isolation.py --write    # 重生成冻结清单（需显式授权）
退出码：0 = 全过；1 = 有 FAIL。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
from pathlib import Path

_V6_DIR = Path(__file__).resolve().parents[1]
_MANU = _V6_DIR.parents[1]
_FROZEN_JSON = _V6_DIR / "probes" / "v6_frozen_md5.json"

PASSED: list = []
FAILED: list = []

V1_BANNED_COMPONENTS = ("config", "backtest", "qlib_scores", "engine")
V2_BANNED_MODULES = (
    "config_v2", "etf_layer", "backtest_v2", "metrics", "run_v2", "hyperopt",
    "evaluate", "report", "smoothing", "constituents", "liquidity", "attribution",
    "holdings_archive", "fetch_holdings_archive", "train_s", "labels", "features",
    "splits",
)
V3_BANNED_MODULES = (
    "config_v3", "labels_v3", "model_v3", "neutralize_v3", "splits_v3",
    "rolling_v3", "train_s_v3", "evaluate_s_v3", "universe_v3",
)
V4_BANNED_MODULES = ("config_v4", "etf_layer_v4", "smoothing_v4", "splits_v4",
                     "handler_v4", "train_s_v4", "instrument_map")
OLD_BRANCH_MARKS = tuple("etf_rotation" + "/" + v for v in ("v1", "v2", "v3", "v4"))
#: 🔴 V6 不许引用的 V5 根变量（只读引用 V5 的**文件**可以，但不许拿 V5 的根去写）
V5_ROOT_VARS = ("V5_RESULTS_ROOT", "V5_DATASET_ROOT", "STAGE2_RESULTS_DIR",
                "STAGE5_RESULTS_DIR", "V5_STAGE2_RESULTS_DIR")
#: V6 不许出现的 online 副作用入口
ONLINE_MARKS = ("live_trade", "send_test_mail", "notify_email", "run_v5_live_daily",
                "run_v5_live_card")


def check(name: str, ok: bool, detail: str = "") -> None:
    line = ("[PASS] " if ok else "[FAIL] ") + name + ("|%s" % detail if detail else "")
    (PASSED if ok else FAILED).append(line)
    print(line, flush=True)


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _frozen_targets() -> list:
    out = []
    for br in ("v2", "v3", "v4", "v5"):
        d = _MANU / "etf_rotation" / br
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            out.append(p)
    return out


def write_frozen() -> dict:
    files = {}
    for p in _frozen_targets():
        rel = str(p.relative_to(_MANU.parents[0]))
        files[rel] = md5_of(p)
    doc = {
        "_comment": "V6 隔离探针的冻结基线 md5 清单（v2 现役 + v3 已终止 + v4 研究分支 + "
                    "**v5 online 现役** 全部 .py）。V6 绝不许改写其中任何一个。",
        "generated_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "owner": "manu/etf_rotation/v6",
        "files": files,
    }
    _FROZEN_JSON.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return doc


def _v6_py_files() -> list:
    return [p for p in sorted(_V6_DIR.rglob("*.py"))
            if "__pycache__" not in p.parts and p.name != "probe_v6_isolation.py"]


def _imported_names(tree: ast.AST) -> set:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names.add(a.name.split(".")[0])
                names.add(a.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module.split(".")[0])
                names.add(node.module)
            for a in node.names:
                names.add(a.name)
    return names


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="重生成冻结清单（需显式授权）")
    args = ap.parse_args(argv)

    if args.write:
        doc = write_frozen()
        print("[v6iso] 已重生成冻结清单：%s（%d 文件）" % (_FROZEN_JSON, len(doc["files"])))
        return 0

    # ---------------- A 类 ----------------
    if not _FROZEN_JSON.is_file():
        check("A1 冻结清单可读", False, "缺 %s（先跑 --write）" % _FROZEN_JSON)
        print("\n[v6iso] FAIL %d 项" % len(FAILED))
        return 1
    doc = json.loads(_FROZEN_JSON.read_text())
    files = doc.get("files") or {}
    check("A1 冻结清单可读且非空", bool(files), "%d 文件" % len(files))
    root = _MANU.parents[0]
    bad = []
    for rel, want in files.items():
        p = root / rel
        if not p.is_file():
            bad.append("%s=MISSING" % rel)
        elif md5_of(p) != want:
            bad.append("%s=DRIFT" % rel)
    check("A2 冻结件 md5 零漂移（v2/v3/v4/v5）", not bad,
          ("%d 项漂移：%s" % (len(bad), bad[:5])) if bad else "%d 文件全部一致" % len(files))
    v5_n = sum(1 for k in files if "/v5/" in k)
    check("A3 清单覆盖 V5（online 现役）", v5_n > 0, "v5 文件 %d 个" % v5_n)

    # ---------------- B 类 ----------------
    b1 = b2 = b3 = []
    b1, b2, b3 = [], [], []
    for p in _v6_py_files():
        try:
            src = p.read_text(encoding="utf-8")
            tree = ast.parse(src)
        except (SyntaxError, UnicodeDecodeError) as exc:
            check("B0 源码可解析 %s" % p.name, False, repr(exc))
            continue
        names = _imported_names(tree)
        for n in sorted(names):
            head = n.split(".")[0]
            if head in V1_BANNED_COMPONENTS:
                b1.append("%s:%s" % (p.name, n))
            if head in V2_BANNED_MODULES or head in V3_BANNED_MODULES or head in V4_BANNED_MODULES:
                b2.append("%s:%s" % (p.name, n))
        for mark in OLD_BRANCH_MARKS:
            if mark in src:
                b3.append("%s:%s" % (p.name, mark))
    check("B1 不 import V1 冻结件模块", not b1, ";".join(b1[:5]))
    check("B2 不 import V2/V3/V4 可执行模块", not b2, ";".join(b2[:5]))
    check("B3 无 v1/v2/v3/v4 目录路径字面量", not b3, ";".join(b3[:5]))

    # ---------------- C 类 ----------------
    sys.path.insert(0, str(_V6_DIR))
    sys.path.insert(0, str(_V6_DIR.parent / "v5"))
    try:
        import config_v6 as C6
        from v6_select import SimilarityPolicy
        sp = SimilarityPolicy()
        c1 = (abs(sp.overlap_threshold - C6.SIMILARITY_OVERLAP_THRESHOLD) < 1e-12
              and abs(sp.corr_threshold - C6.SIMILARITY_CORR_THRESHOLD) < 1e-12)
        check("C1a SimilarityPolicy 默认值 == config_v6", c1,
              "overlap=%.4f corr=%.4f" % (sp.overlap_threshold, sp.corr_threshold))
    except Exception as exc:  # noqa: BLE001
        check("C1a SimilarityPolicy 默认值 == config_v6", False, repr(exc))
        C6 = None
    hard = []
    for p in _v6_py_files():
        if p.name in ("config_v6.py",) or "tests" in p.parts:
            continue
        src = p.read_text(encoding="utf-8")
        for pat in (r"0\.20\b", r"0\.75\b", r"corr_window\s*=\s*60\b"):
            if re.search(pat, src):
                hard.append("%s:%s" % (p.name, pat))
    check("C1b v6 树里不写死阈值（0.20 / 0.75 / 60）", not hard, ";".join(hard[:5]))

    root_refs = []
    online_refs = []
    for p in _v6_py_files():
        src = p.read_text(encoding="utf-8")
        for v in V5_ROOT_VARS:
            if v in src:
                root_refs.append("%s:%s" % (p.name, v))
        for m in ONLINE_MARKS:
            if m in src:
                online_refs.append("%s:%s" % (p.name, m))
    check("C2 不引用 V5 的产物/数据根变量（只读文件可以）", not root_refs, ";".join(root_refs[:5]))
    check("C4 不碰 online（无 live_trade / 发信 / V5 live 入口）", not online_refs,
          ";".join(online_refs[:5]))

    if C6 is not None:
        check("C3a 不可核验 ⇒ fail-closed 默认 True", bool(C6.SIMILARITY_FAIL_CLOSED_NEW))
        check("C3b 留存冲突 ⇒ force_sell 默认 True", bool(C6.SIMILARITY_FORCE_SELL_HELD_CONFLICT))
        check("C3c corr 窗口 == 60 且阈值落在 (0,1)",
              int(C6.SIMILARITY_CORR_WINDOW) == 60
              and 0.0 < float(C6.SIMILARITY_OVERLAP_THRESHOLD) < 1.0
              and 0.0 < float(C6.SIMILARITY_CORR_THRESHOLD) < 1.0,
              "window=%s overlap=%.2f corr=%.2f" % (C6.SIMILARITY_CORR_WINDOW,
                                                    C6.SIMILARITY_OVERLAP_THRESHOLD,
                                                    C6.SIMILARITY_CORR_THRESHOLD))
        check("C2b V6 落点双根化（v6 子根）",
              str(C6.V6_DATASET_ROOT).endswith("/v6") and str(C6.V6_RESULTS_ROOT).endswith("/v6"),
              "%s | %s" % (C6.V6_DATASET_ROOT, C6.V6_RESULTS_ROOT))

    print("\n[v6iso] PASS %d / FAIL %d" % (len(PASSED), len(FAILED)))
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
