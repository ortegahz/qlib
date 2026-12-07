#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 隔离探针 —— V5 绝不许改 V1/V2/V3/V4 ／ 绝不许 import 旧分支可执行模块 ／ 口径红线。

【每类断言钉死了什么】
A 类 · V2 ＋ V3 ＋ V4 冻结件 md5 逐文件比对（**fail-closed**）
  A1 清单可读且非空（读不到 ⇒ FAIL，不许「跳过」）
  A2 清单里每个文件的 md5 与**当前磁盘**一致
     （V2 ＝ 现役执行版，一年盲测中 ⇒ 零改动；V3 已终止；V4 研究分支 ⇒ 都只读）

B 类 · V5 源码 AST 扫描（不许 import 旧分支的可执行模块）
  B1 不许 import V1 冻结件模块名（config / backtest / qlib_scores / engine.*）
  B2 不许 import V2/V3/V4 的可执行模块名
  B3 不许出现指向 v1/v2/v3/v4 目录的路径字面量
     🔴 适用范围 = manu/etf_rotation/v5/**（V5 包本体）

C 类 · V5 口径红线（任何一条被改 ⇒ V5 结论失去意义）
  C1 评价窗口必须封在 2019-01-01~2023-12-31（**绝不触碰 2024+ 单盲段**）
  C2 embargo 必须 = 25 交易日
  C3 PIT 入池掩码常量必须 = 120 交易日 / 5000 万元
  C4 候选池总数必须落在 [40, 60]，三桶计数必须符合规范（6-8 / 25-35 / 6-10），每赛道 <= 2，代码不重复
  C5 原生特征必须控制在 6–8 个
  C6 落点必须双根化（数据 <DATASET_ROOT>/v5、产物 <RESULTS_ROOT>/v5），且代码里不得出现 v2/v3/v4 产物根
  C7 小资金口径常量不得被改（整手 100 / 佣金 max(5, 0.0232%) / 滑点 5bp / 本金 3 万 / top_k<=3 / 最小调仓 2500）

用法：
    python manu/etf_rotation/v5/probes/probe_v5_isolation.py            # 只判定
    python manu/etf_rotation/v5/probes/probe_v5_isolation.py --write    # 重生成冻结清单（需显式授权）
退出码：0 = 全过；1 = 有 FAIL。
"""
from __future__ import annotations

import ast
import hashlib
import json
import sys
from pathlib import Path

_V5_DIR = Path(__file__).resolve().parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

PASSED: list[str] = []
FAILED: list[str] = []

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

#: 旧分支目录路径字面量（🔴 动态拼接 ⇒ 探针自身不会误命中）
OLD_BRANCH_MARKS = tuple("etf_rotation" + "/" + v for v in ("v1", "v2", "v3", "v4"))

#: V5 自己的产物/数据根必须只指向 v5
V5_DATASET_MARK = "etf_rotation" + "/" + "datasets"
FORBIDDEN_RESULT_MARKS = tuple(
    "etf_rotation_results" + "/" + v for v in ("", "v1", "v2", "v3", "v4"))


def check(name: str, ok: bool, detail: str = "") -> None:
    line = "[PASS] %s" % name + ("|%s" % detail if detail else "")
    if ok:
        PASSED.append(line)
    else:
        line = "[FAIL] %s" % name + ("|%s" % detail if detail else "")
        FAILED.append(line)
    print(line, flush=True)


#: 🔴 **动态拼接**：探针自身若含旧分支路径字面量 ⇒ B2 会自匹配（2026-12-04 实测踩到）
_V2_CFG_REL = "manu/" + "etf_rotation/" + "v2/" + "config_v2.py"


def project_root() -> Path:
    for cand in [_V5_DIR, *_V5_DIR.parents]:
        if (cand / _V2_CFG_REL).is_file():
            return cand
    raise FileNotFoundError("🔴 找不到项目根（应含 %s）" % _V2_CFG_REL)


def manifest_path() -> Path:
    return _V5_DIR / "probes" / "v5_frozen_md5.json"


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def frozen_targets(root: Path) -> list[Path]:
    """要钉住的旧分支文件：V2 全部 .py ＋ V3 全部 .py ＋ V4 全部 .py。"""
    out: list[Path] = []
    for br in ("v2", "v3", "v4"):
        d = root / "manu" / "etf_rotation" / br
        if d.is_dir():
            out.extend(sorted(p for p in d.rglob("*.py") if "__pycache__" not in p.parts))
    return out


def write_manifest(root: Path) -> int:
    files = {}
    for p in frozen_targets(root):
        files[str(p.relative_to(root))] = md5_of(p)
    doc = {
        "_comment": ("V5 隔离探针的冻结基线 md5 清单（V2 现役 + V3 已终止 + V4 研究分支 全部 .py）。"
                     "V5 绝不许改写其中任何一个。"),
        "generated_at": "",
        "owner": "manu/etf_rotation/v5",
        "files": files,
    }
    import datetime as _dt
    doc["generated_at"] = _dt.datetime.now().isoformat(timespec="seconds")
    manifest_path().write_text(json.dumps(doc, ensure_ascii=False, indent=2))
    print("已写入冻结清单：%s（%d 个文件）" % (manifest_path(), len(files)))
    return 0


def run_checks(root: Path) -> int:
    # ---------- A 类 ----------
    mp = manifest_path()
    ok_manifest = mp.is_file() and mp.stat().st_size > 0
    check("A1 冻结清单可读且非空", ok_manifest, str(mp))
    if not ok_manifest:
        return 1
    doc = json.loads(mp.read_text())
    files = doc.get("files") or {}
    check("A1b 冻结清单非空（files 至少 1 条）", len(files) > 0, "n=%d" % len(files))
    drift = []
    missing = []
    for rel, md5 in sorted(files.items()):
        p = root / rel
        if not p.is_file():
            missing.append(rel)
            continue
        if md5_of(p) != md5:
            drift.append(rel)
    check("A2 冻结件文件全部存在", not missing, ("missing=%s" % missing[:5]) if missing else "")
    check("A3 冻结件 md5 零漂移（V1/V2/V3/V4 未被 V5 碰过）", not drift,
          ("drift=%s" % drift[:5]) if drift else "n=%d" % len(files))

    # ---------- B 类 ----------
    v5_files = [p for p in _V5_DIR.rglob("*.py") if "__pycache__" not in p.parts]
    bad_imports = []
    path_literals = []
    for p in v5_files:
        tree = ast.parse(p.read_text(), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    root_name = a.name.split(".")[0]
                    if (root_name in V1_BANNED_COMPONENTS
                            or a.name in V2_BANNED_MODULES or a.name in V3_BANNED_MODULES
                            or a.name in V4_BANNED_MODULES):
                        bad_imports.append("%s: import %s" % (p.name, a.name))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                root_name = mod.split(".")[0]
                if (root_name in V1_BANNED_COMPONENTS
                        or mod in V2_BANNED_MODULES or mod in V3_BANNED_MODULES
                        or mod in V4_BANNED_MODULES):
                    bad_imports.append("%s: from %s import ..." % (p.name, mod))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                for mark in OLD_BRANCH_MARKS:
                    if mark in node.value:
                        path_literals.append("%s: %r" % (p.name, node.value[:60]))
    check("B1 V5 不 import 旧分支可执行模块", not bad_imports,
          ("hits=%s" % bad_imports[:5]) if bad_imports else "files=%d" % len(v5_files))
    check("B2 V5 不含指向 v1/v2/v3/v4 的路径字面量", not path_literals,
          ("hits=%s" % path_literals[:5]) if path_literals else "")

    # ---------- C 类 ----------
    import config_v5 as C
    check("C1 评价窗口封在 2019-2023（2024+ 单盲段零触碰）",
          C.EVAL_START == "2019-01-01" and C.EVAL_END == "2023-12-31"
          and C.FORBIDDEN_FROM == "2024-01-01",
          "%s~%s" % (C.EVAL_START, C.EVAL_END))
    check("C2 embargo = 25 交易日", C.EMBARGO_TRADING_DAYS == 25)
    check("C3 PIT 掩码 = 120 日 / 5000 万元",
          C.MIN_LISTED_TRADING_DAYS == 120 and C.MIN_AVG_AMOUNT_20D_YUAN == 50_000_000)
    uni = C.load_universe()
    buckets: dict[str, int] = {}
    tracks: dict[str, int] = {}
    for u in uni:
        buckets[u["bucket"]] = buckets.get(u["bucket"], 0) + 1
        tracks[u["track"]] = tracks.get(u["track"], 0) + 1
    codes = [u["code"] for u in uni]
    check("C4a 候选池总数在 [40,60]", 40 <= len(uni) <= 60, "n=%d" % len(uni))
    check("C4b 代码不重复", len(codes) == len(set(codes)))
    check("C4c 每赛道 <= 2 只", all(v <= 2 for v in tracks.values()),
          ("bad=%s" % {k: v for k, v in tracks.items() if v > 2}) if any(v > 2 for v in tracks.values()) else "")
    ok_buckets = (6 <= buckets.get("a_share_broad", 0) <= 8
                  and 25 <= buckets.get("a_share_sector", 0) <= 35
                  and 6 <= buckets.get("cross_asset_defensive", 0) <= 10)
    check("C4d 三桶计数符合规范（6-8 / 25-35 / 6-10）", ok_buckets, str(buckets))
    check("C5 原生特征 6-8 个", 6 <= len(C.NATIVE_FEATURES) <= 8,
          "n=%d" % len(C.NATIVE_FEATURES))
    check("C6a 数据根/结果根只落 v5",
          C.V5_DATASET_ROOT.name == "v5" and C.V5_RESULTS_ROOT.name == "v5")
    bad_roots = []
    for p in v5_files:
        txt = p.read_text()
        for mark in FORBIDDEN_RESULT_MARKS:
            if mark in txt:
                bad_roots.append("%s: %s" % (p.name, mark))
    check("C6b 代码不含 v1/v2/v3/v4 产物根路径", not bad_roots,
          ("hits=%s" % bad_roots[:5]) if bad_roots else "")
    check("C7 小资金撮合口径常量未被改",
          C.LOT_SIZE == 100 and C.COMMISSION_MIN_YUAN == 5.0
          and abs(C.COMMISSION_RATE - 0.000232) < 1e-12 and C.SLIPPAGE_BPS == 5.0
          and C.ACCOUNT_CAPITAL_YUAN == 30000.0 and C.MIN_TRADE_AMOUNT_YUAN == 2500.0
          and C.TOP_K <= 3)

    print("")
    print("总计：PASS %d / FAIL %d" % (len(PASSED), len(FAILED)))
    if FAILED:
        print("失败项：")
        for f in FAILED:
            print("  " + f)
    return 1 if FAILED else 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    root = project_root()
    if "--write" in argv:
        return write_manifest(root)
    return run_checks(root)


if __name__ == "__main__":
    sys.exit(main())
