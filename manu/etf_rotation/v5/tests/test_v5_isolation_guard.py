#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 守卫测试（pytest）—— 与权威回归一起跑；V5 破规矩直接在回归里变红。

覆盖：
  ① V2/V3/V4 冻结件 md5 零漂移
  ② AST 级「V5 不 import 旧分支可执行模块」＋**变异反证**（注入违规 import ⇒ 探针必须判红）
  ③ V5 口径红线常量（评价窗 / embargo / PIT 掩码 / 小资金撮合 / 落点双根化）
  ④ 候选池不变量（40–60 只 / 三桶计数 / 每赛道 <=2 / 代码不重复 / PIT 掩码常量一致）
"""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

V5_DIR = Path(__file__).resolve().parents[1]
if str(V5_DIR) not in sys.path:
    sys.path.insert(0, str(V5_DIR))

_PROBES_DIR = V5_DIR / "probes"
if str(_PROBES_DIR) not in sys.path:
    sys.path.insert(0, str(_PROBES_DIR))

import config_v5 as C  # noqa: E402
import probe_v5_isolation as P  # noqa: E402


def _project_root() -> Path:
    for cand in [V5_DIR, *V5_DIR.parents]:
        if (cand / "manu" / "etf_rotation" / "v2" / "config_v2.py").is_file():
            return cand
    raise FileNotFoundError("找不到项目根")


def test_frozen_manifest_zero_drift():
    """① 旧分支冻结件 md5 零漂移。"""
    root = _project_root()
    mp = P.manifest_path()
    assert mp.is_file() and mp.stat().st_size > 0, "冻结清单缺失 ⇒ fail-closed"
    doc = json.loads(mp.read_text())
    files = doc.get("files") or {}
    assert files, "冻结清单为空"
    drift = []
    missing = []
    for rel, md5 in files.items():
        p = root / rel
        if not p.is_file():
            missing.append(rel)
        elif P.md5_of(p) != md5:
            drift.append(rel)
    assert not missing, "冻结件文件缺失：%s" % missing[:5]
    assert not drift, "冻结件 md5 漂移：%s" % drift[:5]


def _v5_py_files() -> list[Path]:
    return [p for p in V5_DIR.rglob("*.py") if "__pycache__" not in p.parts]


def test_no_import_old_branch_modules():
    """② AST 级禁令。"""
    bad = []
    for p in _v5_py_files():
        tree = ast.parse(p.read_text(), filename=str(p))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for n in names:
                root_name = n.split(".")[0]
                if (root_name in P.V1_BANNED_COMPONENTS
                        or n in P.V2_BANNED_MODULES
                        or n in P.V3_BANNED_MODULES
                        or n in P.V4_BANNED_MODULES):
                    bad.append("%s -> %s" % (p.name, n))
    assert not bad, "V5 禁止 import 旧分支模块：%s" % bad[:5]


def test_ast_ban_has_teeth_mutation():
    """② 变异反证：造一个违规 import，探针的判据必须能抓住（否则断言恒真）。"""
    src = "import config_v2\n"
    tree = ast.parse(src)
    caught = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if (a.name.split(".")[0] in P.V1_BANNED_COMPONENTS
                        or a.name in P.V2_BANNED_MODULES
                        or a.name in P.V3_BANNED_MODULES
                        or a.name in P.V4_BANNED_MODULES):
                    caught.append(a.name)
    assert caught == ["config_v2"], "变异用例未被判据抓住 ⇒ 断言恒真（探针无牙）"


def test_v5_probe_exit_zero():
    """隔离探针整体跑通（rc=0）。"""
    root = _project_root()
    r = subprocess.run([sys.executable, str(P.manifest_path().parent / "probe_v5_isolation.py")],
                       capture_output=True, text=True, cwd=str(root))
    assert r.returncode == 0, "探针判红：\n%s" % r.stdout[-2000:]


def test_red_lines():
    """③ 口径红线。"""
    assert C.EVAL_START == "2019-01-01"
    assert C.EVAL_END == "2023-12-31"
    assert C.FORBIDDEN_FROM == "2024-01-01"
    assert C.EMBARGO_TRADING_DAYS == 25
    assert C.MIN_LISTED_TRADING_DAYS == 120
    assert C.MIN_AVG_AMOUNT_20D_YUAN == 50_000_000
    assert C.LOT_SIZE == 100
    assert C.COMMISSION_MIN_YUAN == 5.0
    assert abs(C.COMMISSION_RATE - 0.000232) < 1e-12
    assert C.SLIPPAGE_BPS == 5.0
    assert C.ACCOUNT_CAPITAL_YUAN == 30000.0
    assert C.MIN_TRADE_AMOUNT_YUAN == 2500.0
    assert C.TOP_K <= 3
    assert 6 <= len(C.NATIVE_FEATURES) <= 8
    assert C.V5_DATASET_ROOT.name == "v5"
    assert C.V5_RESULTS_ROOT.name == "v5"


def test_universe_invariants():
    """④ 候选池不变量。"""
    uni = C.load_universe()
    assert 40 <= len(uni) <= 60, "候选池总数越界：%d" % len(uni)
    codes = [u["code"] for u in uni]
    assert len(codes) == len(set(codes)), "候选池有重复代码"
    tracks: dict[str, int] = {}
    buckets: dict[str, int] = {}
    for u in uni:
        tracks[u["track"]] = tracks.get(u["track"], 0) + 1
        buckets[u["bucket"]] = buckets.get(u["bucket"], 0) + 1
    assert all(v <= 2 for v in tracks.values()), "单赛道超过 2 只：%s" % tracks
    assert 6 <= buckets.get("a_share_broad", 0) <= 8
    assert 25 <= buckets.get("a_share_sector", 0) <= 35
    assert 6 <= buckets.get("cross_asset_defensive", 0) <= 10


def test_universe_pit_masks_match_config():
    """④ YAML 里的 PIT 掩码必须与 config_v5 一致（不许两处口径漂移）。"""
    import yaml
    doc = yaml.safe_load(C.UNIVERSE_YAML.read_text())
    pm = doc.get("pit_masks") or {}
    assert pm.get("min_listed_trading_days") == C.MIN_LISTED_TRADING_DAYS
    assert pm.get("min_avg_amount_20d_yuan") == C.MIN_AVG_AMOUNT_20D_YUAN
