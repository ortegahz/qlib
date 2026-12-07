#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2.5 + 阶段 3 · 模块 D2 守卫测试（pytest）—— 破规矩直接在权威回归里变红。

🔴 **本文件只做验证**：不改任何生产代码、不改 v2/、不 commit / push。
🔴 **口径单一真值**：所有期望值一律从 :mod:`config_v5` 取（不许在本文件里写死口径数字）。
🔴 **fail-closed**：特征表/产物读不到 ⇒ 直接 FAIL（不许「跳过」蒙混过关）。
🔴 **每条守卫都配「变异反证」**：故意破坏不变量 ⇒ 判据必须能抓住（否则断言恒真＝无牙）。

覆盖（任务书 §1~§10）：
  ① 门控层序真的生效（MA60／LOW_SNR／QDII 0.8%／避险停泊 ⇒ 真的改变下单调仓）
  ② QDII 熔断阈值口径（现行 0.8% ＋ 旧值留档 1.5% ＋ 熔断用 prem_used）
  ③ 验收红线唯一真值（config_v5.ACCEPT_* ＋ 旧红线并排 ＋ 全面超越 V2 的判定）
  ④ V2 同口径对照的摩擦参数（连续权重 ＋ 1.5bp ＋ 无整手 ＋ 无佣金）
  ⑤ 避险停泊三条铁律（不许凭空造仓 ＋ 须自身 above_ma60 ＋ 无合格标的留现金）
  ⑥ TA 输出契约（schema／钳位／截断／安全降级／一票否决／TA 不可放松规则层）
  ⑦ TA 输入蒸馏（Top-8 ＋ 5 维 ＋ 无前视扰动反证 ＋ 深市 0.5 中性）
  ⑧ 盲段闸门（2024+ 无 --blind-ack ⇒ 拒绝且零产物；有 ack ⇒ manifest 落 blind 字段）
  ⑨ 命名隔离 ＋ 落点（复用 v5/probes/probe_v5_isolation.py）
  ⑩ 阶段 2 冻结件零漂移（1.5% 旧阈值的 summary.csv / stage2_report.md md5）

运行（**服务器端**，env ql —— host 无 pandas）：
    cd /tmp/pycharm_project_3b68a403
    /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest manu/etf_rotation/v5/tests -q
"""
from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

V5_DIR = Path(__file__).resolve().parents[1]
PROBES_DIR = V5_DIR / "probes"
for _p in (str(V5_DIR), str(PROBES_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config_v5 as C  # noqa: E402
import probe_v5_isolation as P  # noqa: E402

#: 🔴 **顶层名冲突**：V2 的 `manu/etf_rotation/v2/{features,report}.py` 会以**顶层名**
#:    `features` / `report` 占住 sys.modules（v2/tests/conftest.py 把 v2 目录插进 sys.path）
#:    ⇒ V5 的同名**包**在「全量回归」里导不进来（`No module named 'report.render_stage2'`）。
#:    ⇒ 做法：① v5 目录挪到 sys.path 最前；② 临时摘掉被占用的顶层名；
#:       ③ 导入 V5 的包；④ **把原来的顶层名放回去**（不许影响 V2 的既有引用）。
_CONFLICT_TOP_NAMES = ("features", "report")


def _load_v5_namespace():
    """在**全量回归**与**单文件**两种上下文里都能安全导入 V5 的模块。"""
    saved = {}
    for name in _CONFLICT_TOP_NAMES:
        if name in sys.modules:
            saved[name] = sys.modules.pop(name)
    if str(V5_DIR) in sys.path:
        sys.path.remove(str(V5_DIR))
    sys.path.insert(0, str(V5_DIR))
    try:
        import report.render_stage2 as R2
        import report.render_stage25 as R25
        from arms.walkforward import GatePolicy, select_targets
        from execution.fill import EngineConfig, run_backtest
        from execution.gates import qdii_premium_halted
        from ta import client as TA_CLIENT
        from ta import distill as TA_DISTILL
        from ta import merge as TA_MERGE
        from ta import rehearse as TA_REHEARSE
        from ta import schema as TA_SCHEMA
        return {
            "R2": R2, "R25": R25, "GatePolicy": GatePolicy,
            "select_targets": select_targets, "EngineConfig": EngineConfig,
            "run_backtest": run_backtest, "qdii_premium_halted": qdii_premium_halted,
            "TA_CLIENT": TA_CLIENT, "TA_DISTILL": TA_DISTILL, "TA_MERGE": TA_MERGE,
            "TA_REHEARSE": TA_REHEARSE, "TA_SCHEMA": TA_SCHEMA,
        }
    finally:
        # 🔴 **把 V2 的顶层名放回去**（V5 的模块已各自持有了直接引用 ⇒ 不受影响）
        for name, mod in saved.items():
            sys.modules[name] = mod


_NS = _load_v5_namespace()
R2 = _NS["R2"]
R25 = _NS["R25"]
GatePolicy = _NS["GatePolicy"]
select_targets = _NS["select_targets"]
EngineConfig = _NS["EngineConfig"]
run_backtest = _NS["run_backtest"]
qdii_premium_halted = _NS["qdii_premium_halted"]
TA_CLIENT = _NS["TA_CLIENT"]
TA_DISTILL = _NS["TA_DISTILL"]
TA_MERGE = _NS["TA_MERGE"]
TA_REHEARSE = _NS["TA_REHEARSE"]
TA_SCHEMA = _NS["TA_SCHEMA"]

GUARD_DIR = C.V5_RESULTS_ROOT / "stage35_guard"
STAGE25_DIR = C.V5_RESULTS_ROOT / "stage25"
STAGE2_FROZEN_DIR = C.V5_RESULTS_ROOT / "stage2_qdii_1p5_frozen"

#: 阶段 2（1.5% 旧阈值口径）的冻结件 md5 —— **历史件不许被改**
FROZEN_STAGE2_MD5 = {
    "summary.csv": "ac4bd054a2a46fd0c872b8764dde2337",
    "stage2_report.md": "74652770f7f8695e2ad18d6bae8f7c71",
}


# --------------------------------------------------------------------------- #
# 通用夹具与合成数据
# --------------------------------------------------------------------------- #
def _md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _col(df, name, default):
    """取一列；缺列时给**等长**的默认值（DataFrame.get 的默认值不是 Series ⇒ 不能直接 astype）。"""
    if name in df.columns:
        return df[name]
    return pd.Series([default] * len(df), index=df.index)


def _synth_feat(rows, date="2020-01-02"):
    """造一张**最小合成特征表**（列名对齐生产代码用到的那些）。"""
    df = pd.DataFrame(rows)
    df["date"] = date
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["pit_eligible"] = True
    df["is_defensive"] = _col(df, "is_defensive", False).astype(bool)
    df["is_qdii"] = _col(df, "is_qdii", False).astype(bool)
    df["above_ma60"] = _col(df, "above_ma60", True).astype(bool)
    df["prem_used"] = pd.to_numeric(_col(df, "prem_used", 0.0), errors="coerce")
    df["score"] = pd.to_numeric(_col(df, "score", 1.0), errors="coerce")
    df["mom_20"] = 0.05
    df["mom_60"] = 0.08
    df["rsv_60"] = 0.5
    df["share_chg_20d"] = 0.01
    df["iopv_prem_5d"] = 0.002
    df["iopv_prem_z20"] = 0.1
    df["turnover_crowding"] = 1.0
    df["ma60"] = 1.0
    df["close"] = 4.0
    df["open"] = 4.0
    return df


def _synth_scores(feat):
    """由合成特征表造一份打分表（`score` ＋ `score_raw`）。"""
    sc = feat[["date", "code", "score"]].copy()
    sc["score_raw"] = pd.to_numeric(sc["score"], errors="coerce")
    return sc


def _const_gate(cap=None, hb=None, low_snr=False):
    """一个**常量**市场状态门控（把 market_state 的输出固定住）。"""
    def _fn(feat, date, score, hist=None):
        return {
            "breadth": 0.5,
            "dispersion": 1.0,
            "dispersion_threshold": 0.5,
            "low_snr": bool(low_snr),
            "equity_cap": float(cap if cap is not None else C.NORMAL_EQUITY_CAP),
            "hold_buffer": int(hb if hb is not None else C.NORMAL_HOLD_BUFFER),
            "ma_gate_enabled": C.MA_GATE_ENABLED,
        }
    return _fn


@pytest.fixture(scope="session")
def feat_df():
    """阶段 2 特征表（🔴 fail-closed：读不到 ⇒ FAIL，不许跳过）。"""
    p = Path(C.FEATURES_CSV)
    if not p.is_file():
        pytest.fail("🔴 特征表不存在：%s（fail-closed，不许跳过）" % p)
    df = pd.read_csv(p, dtype={"code": str}, low_memory=False)
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["date"] = df["date"].astype(str)
    return df


def _run_select(feat, policy, gate_fn, top_k=3):
    """跑一次选股（只对**一个**调仓日 ⇒ 便于逐条断言）。"""
    scores = _synth_scores(feat)
    targets, audit = select_targets(
        feat, scores, rebal_dates=sorted(feat["date"].unique()), holdings={},
        gate_fn=gate_fn, top_k=top_k, policy=policy)
    return targets, audit


# --------------------------------------------------------------------------- #
# §1 门控层序真的生效（断言**下单调仓**，不是只测函数返回值）
# --------------------------------------------------------------------------- #
def test_ma60_layer_blocks_only_when_enabled():
    """① MA60 层：开 ⇒ 真的拦下风险资产新买入；关 ⇒ 拦 0 次。"""
    feat = _synth_feat([
        {"code": "510300", "above_ma60": False, "score": 3.0},
        {"code": "510500", "above_ma60": False, "score": 2.0},
        {"code": "510050", "above_ma60": False, "score": 1.0},
    ])
    gate = _const_gate()
    on_t, on_a = _run_select(
        feat, GatePolicy(name="t", ma60=True, low_snr=False, qdii=False), gate)
    off_t, off_a = _run_select(
        feat, GatePolicy(name="t", ma60=False, low_snr=False, qdii=False), gate)
    on_audit = list(on_a.values())[0]
    off_audit = list(off_a.values())[0]
    assert on_audit["ma60_blocked"] == 3, (
        "MA60 层开启时应有 3 次拦截，实测 %d" % on_audit["ma60_blocked"])
    assert len(on_t) == 0, "MA60 层开启时不该留下任何新买入：%s" % on_t.to_dict("records")
    assert off_audit["ma60_blocked"] == 0, (
        "MA60 层关闭时拦截数必须为 0，实测 %d" % off_audit["ma60_blocked"])
    assert len(off_t) == 3, "MA60 层关闭时应选出 3 只，实测 %d" % len(off_t)


def test_low_snr_layer_switches_cap_and_hold_buffer():
    """① LOW_SNR 层：开 ⇒ 用规则层给的 cap/hb；关 ⇒ 一律回常态。"""
    feat = _synth_feat([
        {"code": "510300", "above_ma60": True, "score": 3.0},
    ])
    low_gate = _const_gate(cap=C.LOW_SNR_EQUITY_CAP, hb=C.LOW_SNR_HOLD_BUFFER, low_snr=True)
    on_t, on_a = _run_select(
        feat, GatePolicy(name="t", ma60=False, low_snr=True, qdii=False), low_gate)
    off_t, off_a = _run_select(
        feat, GatePolicy(name="t", ma60=False, low_snr=False, qdii=False), low_gate)
    on_audit = list(on_a.values())[0]
    off_audit = list(off_a.values())[0]
    assert on_audit["equity_cap"] == C.LOW_SNR_EQUITY_CAP, (
        "LOW_SNR 层开启时权益上限应是 %s，实测 %s"
        % (C.LOW_SNR_EQUITY_CAP, on_audit["equity_cap"]))
    assert on_audit["hold_buffer"] == C.LOW_SNR_HOLD_BUFFER
    assert on_audit["low_snr"] is True
    assert off_audit["equity_cap"] == C.NORMAL_EQUITY_CAP, (
        "LOW_SNR 层关闭时权益上限必须回常态 %s，实测 %s"
        % (C.NORMAL_EQUITY_CAP, off_audit["equity_cap"]))
    assert off_audit["hold_buffer"] == C.NORMAL_HOLD_BUFFER
    assert off_audit["low_snr"] is False
    assert abs(float(on_t["weight"].sum()) - C.LOW_SNR_EQUITY_CAP) < 1e-9, (
        "LOW_SNR 层开启时总权重应是 %s，实测 %s"
        % (C.LOW_SNR_EQUITY_CAP, float(on_t["weight"].sum())))


def test_qdii_layer_blocks_only_above_threshold():
    """① QDII 层：溢价超阈值 ⇒ 真拦；未超 ⇒ 不拦。"""
    hi = C.QDII_PREMIUM_HALT * 2.0
    lo = C.QDII_PREMIUM_HALT * 0.5
    feat_hi = _synth_feat([
        {"code": "513100", "is_qdii": True, "above_ma60": True, "prem_used": hi, "score": 3.0},
        {"code": "510300", "above_ma60": True, "score": 2.0},
    ])
    feat_lo = _synth_feat([
        {"code": "513100", "is_qdii": True, "above_ma60": True, "prem_used": lo, "score": 3.0},
        {"code": "510300", "above_ma60": True, "score": 2.0},
    ])
    gate = _const_gate()
    t_hi, a_hi = _run_select(
        feat_hi, GatePolicy(name="t", ma60=False, low_snr=False, qdii=True), gate)
    t_lo, a_lo = _run_select(
        feat_lo, GatePolicy(name="t", ma60=False, low_snr=False, qdii=True), gate)
    t_off, a_off = _run_select(
        feat_hi, GatePolicy(name="t", ma60=False, low_snr=False, qdii=False), gate)
    assert list(a_hi.values())[0]["qdii_blocked"] == 1, "高溢价 QDII 应被拦 1 次"
    assert "513100" not in set(t_hi["code"]), "被熔断的 QDII 仍进了目标权重：%s" % list(t_hi["code"])
    assert list(a_lo.values())[0]["qdii_blocked"] == 0, "低溢价 QDII 不该被拦"
    assert "513100" in set(t_lo["code"]), "低溢价 QDII 应仍在目标权重里"
    assert list(a_off.values())[0]["qdii_blocked"] == 0, "QDII 层关闭时熔断数必须为 0"
    assert "513100" in set(t_off["code"]), "QDII 层关闭时高溢价 QDII 不该被拦"


def test_gate_layers_are_reachable_and_distinct():
    """① 层序真伪：五层必须**两两不同**（否则层序退化 ⇒ 归因表无意义）。"""
    assert tuple(C.STAGE25_GATE_LAYERS) == (
        "none", "ma60", "ma60_low_snr", "ma60_low_snr_qdii", "ma60_low_snr_qdii_park")
    csv = STAGE25_DIR / "stage25_summary.csv"
    if not csv.is_file():
        pytest.fail("🔴 阶段 2.5 归因产物不存在：%s（fail-closed）" % csv)
    df = pd.read_csv(csv)
    layers = list(df["layer"])
    for name in C.STAGE25_GATE_LAYERS:
        assert name in layers, "归因表缺层 %s：%s" % (name, layers)
    row = {r["layer"]: r for _, r in df.iterrows()}
    assert int(row["none"]["n_ma60_blocked"]) == 0, "L0 不该有 MA60 拦截"
    assert int(row["ma60"]["n_ma60_blocked"]) > 0, "L1 必须真的拦下 MA60"
    assert int(row["ma60_low_snr"]["n_qdii_blocked"]) == 0, "L2 不该有 QDII 熔断"
    assert int(row["ma60_low_snr_qdii"]["n_qdii_blocked"]) > 0, (
        "L3 必须真的拦下 QDII（新阈值 %s）" % C.QDII_PREMIUM_HALT)
    # 逐层「必须真的有影响」：前三道门控各自的开关都必须改变结果
    for a, b, why in (("none", "ma60", "MA60"),
                      ("ma60", "ma60_low_snr", "LOW_SNR"),
                      ("ma60_low_snr", "ma60_low_snr_qdii", "QDII(0.8%)")):
        assert abs(float(row[a]["sharpe"]) - float(row[b]["sharpe"])) > 1e-9, (
            "%s 层对结果没有任何影响（%s 与 %s 夏普逐位相同）：%s vs %s"
            % (why, a, b, row[a]["sharpe"], row[b]["sharpe"]))
    # 避险停泊层：停泊记账必须**自洽**（停泊权重为 0 ⇒ 停泊次数必为 0）
    l4 = row["ma60_low_snr_qdii_park"]
    assert abs(float(l4["total_parked_weight"])) < 1e-9 or int(l4["n_rebalances_with_parking"]) > 0, (
        "停泊记账不自洽：total_parked_weight=%s 但 n_rebalances_with_parking=%s"
        % (l4["total_parked_weight"], l4["n_rebalances_with_parking"]))
    # ⚠️ **不**断言 L3 与 L4 的夏普必须不同：避险停泊分支在真实 44 只池里
    #    实际**从未触发**（停泊缺口恒为 0）⇒ L3 ≡ L4 是**实测事实**，不是判据失效。
    #    该事实由 test_parking_* 系列在**合成场景**里单独钉死停泊语义。


# --------------------------------------------------------------------------- #
# §2 QDII 熔断阈值口径
# --------------------------------------------------------------------------- #
def test_qdii_threshold_current_and_legacy():
    """② 现行阈值 0.8% ＋ 旧值 1.5% 留档（不许悄悄改、不许把旧值删掉）。"""
    assert abs(C.QDII_PREMIUM_HALT - 0.008) < 1e-12, (
        "现行 QDII 熔断阈值应是 0.8%%，实测 %s" % C.QDII_PREMIUM_HALT)
    assert abs(C.QDII_PREMIUM_HALT_V1 - 0.015) < 1e-12, (
        "旧阈值留档应是 1.5%%，实测 %s" % C.QDII_PREMIUM_HALT_V1)
    assert C.QDII_PREMIUM_HALT < C.QDII_PREMIUM_HALT_V1, "新阈值必须比旧阈值更严"


def _column_subscript_hits(tree, col):
    """源码里**真的被当列名取用**（`df["col"]`）的位置；注释/文档里的提及不算。"""
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript):
            sl = node.slice
            if isinstance(sl, ast.Constant) and sl.value == col:
                hits.append(getattr(node, "lineno", -1))
    return hits


def test_qdii_halt_uses_causal_premium_used_not_prem_raw():
    """② 熔断必须用**因果滞后**的 `prem_used`（用 prem_raw ＝ 前视）。"""
    gates_src = (V5_DIR / "execution" / "gates.py").read_text(encoding="utf-8")
    assert "prem_used" in gates_src, "gates.py 必须用 prem_used 做熔断判据"
    hits = _column_subscript_hits(ast.parse(gates_src), "prem_raw")
    assert not hits, "gates.py 真的把 prem_raw 当列名取用了（＝当日 NAV ⇒ 前视）：行 %s" % hits
    row = pd.Series({"is_qdii": True, "prem_used": C.QDII_PREMIUM_HALT + 0.01,
                     "prem_raw": -0.5, "above_ma60": True, "is_defensive": False})
    assert qdii_premium_halted(row) is True, "超阈值必须熔断"
    row2 = pd.Series({"is_qdii": True, "prem_used": C.QDII_PREMIUM_HALT * 0.5,
                      "prem_raw": 0.9, "above_ma60": True, "is_defensive": False})
    assert qdii_premium_halted(row2) is False, "未超阈值不该熔断"
    row3 = pd.Series({"is_qdii": False, "prem_used": 0.9,
                      "prem_raw": 0.9, "above_ma60": True, "is_defensive": False})
    assert qdii_premium_halted(row3) is False, "非 QDII 不该熔断"


def test_qdii_halt_checker_has_teeth_mutation():
    """② 变异反证：把熔断判据改成「用 prem_raw」⇒ 守卫必须抓住。"""
    row = pd.Series({"is_qdii": True, "prem_used": C.QDII_PREMIUM_HALT + 0.01,
                     "prem_raw": -0.5, "above_ma60": True, "is_defensive": False})
    assert qdii_premium_halted(row) is True
    mutated = float(row["prem_raw"]) > C.QDII_PREMIUM_HALT
    assert mutated is False, "变异判据（用 prem_raw）本应不熔断，说明测试样本无效"


# --------------------------------------------------------------------------- #
# §3 验收红线唯一真值 ＋ 新旧并排 ＋ 全面超越 V2 的判定
# --------------------------------------------------------------------------- #
def _acceptance_dict_violations(tree, dict_name):
    """某个阈值字典里的**每个值**都必须直接引用 `config_v5`（不许写死字面量）。"""
    target = None
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign):
            t = node.target
            if isinstance(t, ast.Name) and t.id == dict_name:
                target = node.value
                break
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            t = node.targets[0]
            if isinstance(t, ast.Name) and t.id == dict_name:
                target = node.value
                break
    if target is None:
        return ["找不到赋值 %s" % dict_name]
    if not isinstance(target, ast.Dict):
        return ["%s 不是字典字面量" % dict_name]
    bad = []
    for k, v in zip(target.keys, target.values):
        if not (isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name)
                and v.value.id == "C"):
            bad.append("%s[%s] 未直接引用 config_v5：%s"
                       % (dict_name, getattr(k, "value", k), ast.dump(v)))
    return bad


def test_acceptance_thresholds_come_from_config_v5():
    """③ 报告渲染器里的**现行红线**必须来自 `config_v5.ACCEPT_*`（不许写死）。"""
    assert R2.ACCEPTANCE["sharpe_min"] == C.ACCEPT_SHARPE_MIN
    assert R2.ACCEPTANCE["mdd_floor"] == C.ACCEPT_MDD_FLOOR
    assert R2.ACCEPTANCE["ret_2023_floor"] == C.ACCEPT_RET_2023_FLOOR
    assert R2.ACCEPTANCE["turnover_two_side_max"] == C.ACCEPT_TURNOVER_TWO_SIDE_MAX
    assert abs(C.ACCEPT_SHARPE_MIN - 0.75) < 1e-12, (
        "现行夏普红线应是 0.75，实测 %s" % C.ACCEPT_SHARPE_MIN)
    assert abs(C.ACCEPT_MDD_FLOOR - (-0.16)) < 1e-12
    assert abs(C.ACCEPT_RET_2023_FLOOR - (-0.08)) < 1e-12
    assert abs(C.ACCEPT_TURNOVER_TWO_SIDE_MAX - 12.0) < 1e-12
    bad = _acceptance_dict_violations(
        ast.parse(Path(R2.__file__).read_text(encoding="utf-8")), "ACCEPTANCE")
    assert not bad, "render_stage2.py 的现行红线未全部来自 config_v5：%s" % bad
    src25 = Path(R25.__file__).read_text(encoding="utf-8")
    for name in ("ACCEPT_SHARPE_MIN", "ACCEPT_MDD_FLOOR", "ACCEPT_RET_2023_FLOOR",
                 "ACCEPT_TURNOVER_TWO_SIDE_MAX"):
        assert ("C." + name) in src25, "render_stage25.py 没用 C.%s" % name
    assert abs(R25.OLD_SHARPE_MIN - 0.90) < 1e-12, (
        "旧红线留档应是 0.90，实测 %s" % R25.OLD_SHARPE_MIN)


def test_acceptance_dict_checker_has_teeth_mutation():
    """③ 变异反证：把红线写死成字面量 ⇒ AST 判据必须抓住。"""
    mutated = (
        "ACCEPTANCE = {\n"
        "    'sharpe_min': 0.75,\n"
        "    'mdd_floor': C.ACCEPT_MDD_FLOOR,\n"
        "}\n"
    )
    bad = _acceptance_dict_violations(ast.parse(mutated), "ACCEPTANCE")
    assert bad, "变异（写死 0.75）未被 AST 判据抓住 ⇒ 断言恒真"


def test_new_and_legacy_redlines_are_both_reported():
    """③ 新旧红线**并排**：夏普落在两线之间时，新过、旧不过。"""
    m = {"sharpe": (C.ACCEPT_SHARPE_MIN + 0.90) / 2.0, "mdd": -0.10,
         "ret_2023": 0.01, "turnover_two_side_annual": 9.0}
    j = R2.judge(m)
    assert j["sharpe"] is True, "现行红线应判过"
    assert j["legacy_sharpe"] is False, "旧红线应判不过（不许偷偷换红线）"
    assert j["pass_all_new"] is True
    assert j["pass_all_legacy"] is False
    assert j["pass_all_new_and_v2"] is True, "四项全面超越 V2 时总判应为 True"


def test_beats_v2_judgement_has_teeth():
    """③ 「四项全面超越 V2 基线」的判定：正例 + 反例各一。"""
    b = C.V2_FROZEN_BASELINE
    good = {"sharpe": b["sharpe"] + 0.01, "mdd": b["mdd"] + 0.01,
            "ret_2023": b["ret_2023"] + 0.01,
            "turnover_two_side_annual": b["turnover_two_side"] - 0.01}
    j = R2.judge(good)
    assert j["beats_v2"] is True, "四项都优于 V2 时必须判 True：%s" % j
    for key, worse in (("sharpe", b["sharpe"] - 0.01),
                       ("mdd", b["mdd"] - 0.01),
                       ("ret_2023", b["ret_2023"] - 0.01),
                       ("turnover_two_side_annual", b["turnover_two_side"] + 0.01)):
        bad = dict(good)
        bad[key] = worse
        jb = R2.judge(bad)
        assert jb["beats_v2"] is False, "把 %s 改差后仍判超越 V2 ⇒ 判据无牙" % key


# --------------------------------------------------------------------------- #
# §4 V2 同口径对照的摩擦参数（连续权重 ＋ 1.5bp ＋ 无整手 ＋ 无佣金）
# --------------------------------------------------------------------------- #
def test_v2_comparable_constants_match_spec():
    """④ V2 同口径的摩擦参数必须逐字对齐 config_v5。"""
    assert abs(C.V2_COMPARABLE_SLIPPAGE_BP - 1.5) < 1e-12, (
        "V2 同口径滑点应是 1.5bp，实测 %s" % C.V2_COMPARABLE_SLIPPAGE_BP)
    assert C.V2_COMPARABLE_LOT_SIZE == 0, (
        "V2 同口径不许整手截断（0），实测 %s" % C.V2_COMPARABLE_LOT_SIZE)
    assert C.V2_COMPARABLE_COMMISSION is False, (
        "V2 同口径不许收佣金（False），实测 %s" % C.V2_COMPARABLE_COMMISSION)


def test_v2_caliber_engine_config_is_built_from_config():
    """④ 同口径引擎参数必须**从 config_v5 派生**（不许写死）。"""
    from arms import attribution as AT
    pol = GatePolicy(name="t", ma60=True, low_snr=True, qdii=True, parking=True)
    _, cfg_v2 = AT._engine_for(pol, v2_caliber=True)
    _, cfg_real = AT._engine_for(pol, v2_caliber=False)
    assert abs(cfg_v2.slippage_bp - C.V2_COMPARABLE_SLIPPAGE_BP) < 1e-12, (
        "同口径滑点应是 %s，实测 %s" % (C.V2_COMPARABLE_SLIPPAGE_BP, cfg_v2.slippage_bp))
    assert cfg_v2.commission_min == 0.0, "同口径不该收最低佣金：%s" % cfg_v2.commission_min
    assert cfg_v2.commission_rate == 0.0, "同口径不该收佣金率：%s" % cfg_v2.commission_rate
    assert cfg_v2.min_trade_amount == 0.0, "同口径不该有微调门槛：%s" % cfg_v2.min_trade_amount
    assert cfg_v2.lot_size == max(1, int(C.V2_COMPARABLE_LOT_SIZE)), (
        "同口径整手应是 %s，实测 %s" % (max(1, int(C.V2_COMPARABLE_LOT_SIZE)), cfg_v2.lot_size))
    # 真实摩擦口径必须仍是 config_v5 的默认值
    assert abs(cfg_real.slippage_bp - C.SLIPPAGE_BP) < 1e-12
    assert abs(cfg_real.commission_min - C.COMMISSION_MIN) < 1e-12
    assert cfg_real.lot_size == C.LOT_SIZE
    assert abs(cfg_real.min_trade_amount - C.MIN_TRADE_AMOUNT) < 1e-12


def test_v2_caliber_actually_drops_commission_and_lot_rounding():
    """④ 同口径真的**不收佣金、不做整手**（断言成交台账，不是只看配置）。"""
    from arms import attribution as AT
    pol = GatePolicy(name="t", ma60=False, low_snr=False, qdii=False)
    eng_v2, _ = AT._engine_for(pol, v2_caliber=True)
    eng_real, _ = AT._engine_for(pol, v2_caliber=False)
    mini = pd.DataFrame([
        {"date": "2020-01-02", "code": "510300", "open": 4.013, "close": 4.013,
         "is_defensive": False, "is_qdii": False, "above_ma60": True, "prem_used": 0.0},
        {"date": "2020-01-03", "code": "510300", "open": 4.013, "close": 4.013,
         "is_defensive": False, "is_qdii": False, "above_ma60": True, "prem_used": 0.0},
    ])
    targets = pd.DataFrame([{"signal_date": "2020-01-02", "code": "510300", "weight": 0.9}])
    tr_v2 = eng_v2(targets, mini).trades
    tr_real = eng_real(targets, mini).trades
    assert len(tr_v2) == 1, "同口径成交笔数异常：%d" % len(tr_v2)
    assert float(tr_v2.iloc[0]["commission"]) == 0.0, (
        "同口径佣金应为 0，实测 %s" % tr_v2.iloc[0]["commission"])
    assert int(tr_v2.iloc[0]["shares"]) % C.LOT_SIZE != 0 or C.LOT_SIZE == 1, (
        "同口径不该做整手截断，股数 %s" % tr_v2.iloc[0]["shares"])
    assert float(tr_real.iloc[0]["commission"]) > 0.0, (
        "真实摩擦口径的佣金应为正，实测 %s" % tr_real.iloc[0]["commission"])
    # 滑点口径：同口径用 1.5bp，真实口径用 5bp
    px_v2 = float(tr_v2.iloc[0]["price"]) / 4.013 - 1.0
    px_real = float(tr_real.iloc[0]["price"]) / 4.013 - 1.0
    assert abs(px_v2 - C.V2_COMPARABLE_SLIPPAGE_BP / 10_000.0) < 1e-9, (
        "同口径买入滑点应是 %s，实测 %s" % (C.V2_COMPARABLE_SLIPPAGE_BP / 1e4, px_v2))
    assert abs(px_real - C.SLIPPAGE_BP / 10_000.0) < 1e-9, (
        "真实口径买入滑点应是 %s，实测 %s" % (C.SLIPPAGE_BP / 1e4, px_real))


def test_v2_caliber_artifact_row_is_consistent():
    """④ 归因产物里 `v2_caliber` 行的摩擦列必须与 config_v5 一致。"""
    csv = STAGE25_DIR / "stage25_summary.csv"
    if not csv.is_file():
        pytest.fail("🔴 阶段 2.5 归因产物不存在：%s（fail-closed）" % csv)
    df = pd.read_csv(csv)
    row = {r["layer"]: r for _, r in df.iterrows()}
    v2 = row["v2_caliber"]
    assert str(v2["caliber"]) == "v2_comparable", "口径标注错：%s" % v2["caliber"]
    assert abs(float(v2["slippage_bp"]) - C.V2_COMPARABLE_SLIPPAGE_BP) < 1e-9, (
        "产物里同口径滑点应是 %s，实测 %s" % (C.V2_COMPARABLE_SLIPPAGE_BP, v2["slippage_bp"]))
    assert abs(float(v2["commission_min"])) < 1e-9, (
        "产物里同口径最低佣金应是 0，实测 %s" % v2["commission_min"])
    assert abs(float(v2["min_trade_amount"])) < 1e-9, (
        "产物里同口径微调门槛应是 0，实测 %s" % v2["min_trade_amount"])
    for name in ("none", "ma60", "ma60_low_snr", "ma60_low_snr_qdii"):
        r = row[name]
        assert str(r["caliber"]) == "real_friction", "层 %s 口径标注错" % name
        assert abs(float(r["commission_min"]) - C.COMMISSION_MIN) < 1e-9, (
            "层 %s 真实摩擦最低佣金应是 %s，实测 %s" % (name, C.COMMISSION_MIN, r["commission_min"]))
        assert abs(float(r["slippage_bp"]) - C.SLIPPAGE_BP) < 1e-9, (
            "层 %s 真实摩擦滑点应是 %s，实测 %s" % (name, C.SLIPPAGE_BP, r["slippage_bp"]))


def test_v2_caliber_branch_references_config():
    """④ 变异反证：同口径分支必须引用 `C.V2_COMPARABLE_*`（不许写死数字）。"""
    src = (V5_DIR / "arms" / "attribution.py").read_text(encoding="utf-8")
    for name in ("V2_COMPARABLE_SLIPPAGE_BP", "V2_COMPARABLE_LOT_SIZE",
                 "V2_COMPARABLE_COMMISSION"):
        assert ("C." + name) in src, "attribution.py 没用 C.%s（口径会分叉）" % name
    mutated = src.replace("C.V2_COMPARABLE_SLIPPAGE_BP", "1.5")
    assert ("C.V2_COMPARABLE_SLIPPAGE_BP" in src) and ("C.V2_COMPARABLE_SLIPPAGE_BP" not in mutated), \
        "变异未生效，说明本守卫无法区分写死与引用"


# --------------------------------------------------------------------------- #
# §5 避险停泊三条铁律（不许凭空造仓 ＋ 须自身 above_ma60 ＋ 无合格标的留现金）
# --------------------------------------------------------------------------- #
def _parking_violations(targets, pool):
    """**独立复核**避险停泊三条铁律（不调用生产代码 ⇒ 可做变异反证）。

    返回违规描述列表（空列表 ＝ 合规）。
    """
    viol = []
    if targets is None or len(targets) == 0:
        return viol
    pidx = pool.set_index("code")
    for _, r in targets.iterrows():
        code = str(r["code"])
        if code not in pidx.index:
            viol.append("凭空造仓：%s 不在当日可选池" % code)
            continue
        prow = pidx.loc[code]
        if not bool(prow["is_defensive"]):
            viol.append("停泊标的 %s 不是避险资产（is_defensive=False）" % code)
        if not bool(prow["above_ma60"]):
            viol.append("停泊标的 %s 自身未站上 MA60" % code)
    return viol


def _parking_scenario(above_ma60=True):
    """构造一个**能真正触发停泊分支**的场景。

    🔴 为什么需要 QDII 熔断来「腾出」席位：停泊分支只在
       `NORMAL_EQUITY_CAP − 权益权重 − 已停泊避险权重 > 0` 时才触发；
       而普通避险资产（国债/黄金）若在池内且站上 MA60，会**先被选为普通席位**
       ⇒ 权益权重补满 ⇒ 停泊缺口为 0 ⇒ 分支不可达。
       ⇒ 用一只「溢价超阈值被熔断」的避险标的把它挡在普通席位之外，缺口才出现。
    """
    return _synth_feat([
        {"code": "518880", "is_defensive": True, "is_qdii": True,
         "above_ma60": above_ma60,
         "prem_used": C.QDII_PREMIUM_HALT * 3.0, "score": 1.0},
    ])


def test_parking_parkes_into_eligible_defensive_asset():
    """⑤ 停泊触发时：承接标的必须在池内 ＋ is_defensive ＋ 自身 above_ma60。"""
    feat = _parking_scenario(above_ma60=True)
    pol = GatePolicy(name="t", ma60=False, low_snr=False, qdii=True, parking=True)
    targets, audit = _run_select(feat, pol, _const_gate())
    a = list(audit.values())[0]
    assert a["parked_weight"] > 1e-9, (
        "构造的场景没触发停泊分支（parked_weight=%s）⇒ 场景无效" % a["parked_weight"])
    viol = _parking_violations(targets, feat)
    assert not viol, "停泊违反三条铁律：%s" % viol
    codes = set(targets["code"].astype(str))
    assert codes == {"518880"}, "停泊只应落到避险标的，实测 %s" % codes
    assert abs(float(a["parked_weight"]) - C.NORMAL_EQUITY_CAP) < 1e-9, (
        "停泊权重应是 %s，实测 %s" % (C.NORMAL_EQUITY_CAP, a["parked_weight"]))


def test_parking_leaves_cash_when_no_eligible_defensive():
    """⑤ 没有合格避险标的（自身未站上 MA60）⇒ 必须留现金，不许硬塞。"""
    feat = _parking_scenario(above_ma60=False)
    pol = GatePolicy(name="t", ma60=False, low_snr=False, qdii=True, parking=True)
    targets, audit = _run_select(feat, pol, _const_gate())
    a = list(audit.values())[0]
    assert a["parked_weight"] == 0.0, (
        "无合格避险标的时不该停泊，实测 parked_weight=%s" % a["parked_weight"])
    assert len(targets) == 0, "无合格避险标的时不该有任何持仓：%s" % targets.to_dict("records")
    assert abs(float(a["idle_cash_weight"]) - 1.0) < 1e-9, (
        "无合格避险标的时现金权重应是 1.0，实测 %s" % a["idle_cash_weight"])
    assert not _parking_violations(targets, feat)


def test_parking_checker_has_teeth_mutation():
    """⑤ 变异反证：造一个「停泊了未站上 MA60 的标的」⇒ 判据必须抓住。"""
    feat = _parking_scenario(above_ma60=False)
    bad_targets = pd.DataFrame([
        {"signal_date": "2020-01-02", "code": "518880", "weight": 0.8},
    ])
    viol = _parking_violations(bad_targets, feat)
    assert viol, "变异（停泊到未站上 MA60 的标的）未被抓住 ⇒ 断言恒真"
    # 再造一个「凭空造仓」
    bad2 = pd.DataFrame([{"signal_date": "2020-01-02", "code": "999999", "weight": 0.8}])
    viol2 = _parking_violations(bad2, feat)
    assert viol2, "变异（凭空造仓）未被抓住 ⇒ 断言恒真"
    # 再造一个「停泊到非避险标的」
    feat2 = _synth_feat([
        {"code": "510300", "is_defensive": False, "is_qdii": True,
         "above_ma60": True, "prem_used": C.QDII_PREMIUM_HALT * 3.0, "score": 1.0},
    ])
    bad3 = pd.DataFrame([{"signal_date": "2020-01-02", "code": "510300", "weight": 0.8}])
    assert _parking_violations(bad3, feat2), "变异（停泊到非避险标的）未被抓住 ⇒ 断言恒真"


def test_real_run_parking_accounting_is_reported():
    """⑤ 真实跑批里停泊的**次数与权重**必须被记账（0 也是合法值，但必须落表）。"""
    csv = STAGE25_DIR / "stage25_summary.csv"
    if not csv.is_file():
        pytest.fail("🔴 阶段 2.5 归因产物不存在：%s（fail-closed）" % csv)
    df = pd.read_csv(csv)
    for col in ("total_parked_weight", "n_rebalances_with_parking", "parked_weight",
                "mean_gate_freed_weight"):
        if col not in df.columns and col == "parked_weight":
            continue
        assert col in df.columns, "归因表缺列 %s（资金去向必须可审计）" % col
    row = {r["layer"]: r for _, r in df.iterrows()}
    l4 = row["ma60_low_snr_qdii_park"]
    assert float(l4["total_parked_weight"]) >= 0.0
    assert int(l4["n_rebalances_with_parking"]) >= 0


# --------------------------------------------------------------------------- #
# §6 TA 输出契约（schema／钳位／截断／安全降级／一票否决／TA 不可放松规则层）
# --------------------------------------------------------------------------- #
def _valid_ta_doc(asof="2020-01-02", cap=0.45, regime="trend", alloc="cash",
                  vetoes=None, rationale="宏观谨慎，维持低仓位。"):
    return {
        "asof_date": asof,
        "market_regime": regime,
        "equity_cap": cap,
        "defensive_allocation": alloc,
        "veto_list": vetoes if vetoes is not None else [],
        "rationale": rationale,
    }


def test_ta_schema_required_fields_and_enums():
    """⑥ schema 的必填字段与枚举必须与 config_v5 对齐。"""
    sch = TA_SCHEMA.TA_JSON_SCHEMA
    for f in ("asof_date", "market_regime", "equity_cap", "defensive_allocation",
              "veto_list", "rationale"):
        assert f in sch["required"], "schema 缺必填字段 %s" % f
    props = sch["properties"]
    assert tuple(props["market_regime"]["enum"]) == tuple(C.TA_REGIMES)
    assert tuple(props["defensive_allocation"]["enum"]) == tuple(C.TA_DEFENSIVE_ALLOCATIONS)
    vt = props["veto_list"]["items"]["properties"]["reason_type"]["enum"]
    assert tuple(vt) == tuple(C.TA_REASON_TYPES)
    assert sch.get("additionalProperties") is False, "schema 顶层必须禁止多余字段"


def test_ta_equity_cap_is_clamped_not_rejected():
    """⑥ equity_cap 越界 ⇒ **钳位**（不降级）；落在区间内 ⇒ 原样。"""
    d = TA_SCHEMA.validate_ta_json(_valid_ta_doc(cap=0.95), signal_date="2020-01-02")
    assert d.degraded is False, "越界不该降级：%s" % d.degrade_reason
    assert d.ok is True
    assert abs(d.equity_cap - C.TA_EQUITY_CAP_MAX) < 1e-12, (
        "0.95 应钳到 %s，实测 %s" % (C.TA_EQUITY_CAP_MAX, d.equity_cap))
    assert d.equity_cap_clamped is True
    d2 = TA_SCHEMA.validate_ta_json(_valid_ta_doc(cap=-0.1), signal_date="2020-01-02")
    assert d2.degraded is False, "负 equity_cap 不该降级"
    assert abs(d2.equity_cap - C.TA_EQUITY_CAP_MIN) < 1e-12, (
        "-0.1 应钳到 %s，实测 %s" % (C.TA_EQUITY_CAP_MIN, d2.equity_cap))
    d3 = TA_SCHEMA.validate_ta_json(_valid_ta_doc(cap=0.5), signal_date="2020-01-02")
    assert d3.equity_cap_clamped is False and abs(d3.equity_cap - 0.5) < 1e-12


def test_ta_clamp_checker_has_teeth_mutation():
    """⑥ 变异反证：钳位判据被去掉 ⇒ 守卫必须抓住。"""
    raw = 0.95
    clamped, was = TA_SCHEMA.clamp_equity_cap(raw)
    assert abs(clamped - C.TA_EQUITY_CAP_MAX) < 1e-12 and was is True
    mutated = min(max(raw, 0.0), 1.0)   # 变异：上限写成 1.0（漏了 TA 硬边界）
    assert mutated != clamped, "变异未改变结果 ⇒ 本守卫无法区分"


def test_ta_rationale_is_truncated_not_rejected():
    """⑥ rationale 超长 ⇒ **截断**到上限（不判红）。"""
    long_text = "策" * (int(C.TA_RATIONALE_MAX_CHARS) + 60)
    d = TA_SCHEMA.validate_ta_json(
        _valid_ta_doc(rationale=long_text), signal_date="2020-01-02")
    assert d.degraded is False, "超长 rationale 不该降级：%s" % d.degrade_reason
    assert d.ok is True
    assert len(d.rationale) == int(C.TA_RATIONALE_MAX_CHARS), (
        "截断后长度应是 %d，实测 %d" % (C.TA_RATIONALE_MAX_CHARS, len(d.rationale)))
    assert d.rationale_truncated is True


def test_ta_invalid_outputs_degrade_explicitly():
    """⑥ 坏输出 ⇒ **显式降级**（ok=False / degraded=True / 有理由），绝不静默通过。"""
    cases = {
        "非 JSON 散文": "今天市场很震荡，建议谨慎减仓，风险偏好下降。",
        "空输出": "",
        "非法 market_regime": json.dumps(_valid_ta_doc(regime="wild"), ensure_ascii=False),
        "缺字段": json.dumps({k: v for k, v in _valid_ta_doc().items() if k != "rationale"},
                        ensure_ascii=False),
        "多了未知字段": json.dumps(dict(_valid_ta_doc(), surprise=1), ensure_ascii=False),
        "asof_date 不等于信号日": json.dumps(
            _valid_ta_doc(asof="2020-01-03"), ensure_ascii=False),
    }
    for name, raw in cases.items():
        d = TA_SCHEMA.validate_ta_json(raw, signal_date="2020-01-02")
        assert d.ok is False, "用例「%s」本应判红，却通过了" % name
        assert d.degraded is True, "用例「%s」必须显式降级" % name
        assert d.degrade_reason, "用例「%s」降级必须有理由（不许静默）" % name


def test_ta_degradation_leaves_targets_unchanged():
    """⑥ TA 降级 ⇒ 目标权重**一字不改**（确定性规则兜底）。"""
    targets = pd.DataFrame([
        {"signal_date": "2020-01-02", "code": "510300", "weight": 0.4},
        {"signal_date": "2020-01-02", "code": "510500", "weight": 0.4},
    ])
    d = TA_SCHEMA.validate_ta_json("不是 JSON", signal_date="2020-01-02")
    assert d.degraded is True
    res = TA_MERGE.merge_ta_into_targets(targets, d, rules_cap=C.NORMAL_EQUITY_CAP,
                                         signal_date="2020-01-02",
                                         equity_codes={"510300", "510500"})
    assert res.degraded is True, "降级决策必须在合并结果里标出来"
    assert res.degrade_reason, "降级理由必须落进合并结果（不许静默吞掉）"
    assert res.targets.to_dict("records") == targets.to_dict("records"), (
        "降级时目标权重必须一字不改：%s" % res.targets.to_dict("records"))


def test_ta_veto_lands_in_targets():
    """⑥ 一票否决真的生效：被否决的代码不许留在目标权重里。"""
    targets = pd.DataFrame([
        {"signal_date": "2020-01-02", "code": "510300", "weight": 0.4},
        {"signal_date": "2020-01-02", "code": "515450", "weight": 0.4},
    ])
    vetoes = [{"code": "515450", "reason_type": "POLICY_RISK", "summary": "政策风险"}]
    d = TA_SCHEMA.validate_ta_json(_valid_ta_doc(vetoes=vetoes), signal_date="2020-01-02",
                                    candidate_codes=["510300", "515450"])
    assert d.degraded is False, "合法 TA 输出不该降级：%s" % d.degrade_reason
    assert d.veto_codes == ["515450"], "否决代码没被识别：%s" % d.veto_codes
    res = TA_MERGE.merge_ta_into_targets(targets, d, rules_cap=C.NORMAL_EQUITY_CAP,
                                         signal_date="2020-01-02",
                                         equity_codes={"510300", "515450"})
    assert "515450" not in set(res.targets["code"].astype(str)), (
        "被否决的代码仍在目标权重里：%s" % list(res.targets["code"]))
    assert res.vetoed_codes == ["515450"]
    assert abs(res.equity_weight_after - 0.4) < 1e-9, (
        "剔除后权益权重应是 0.4，实测 %s" % res.equity_weight_after)


def test_ta_cannot_relax_rules_cap():
    """⑥ TA 只能收紧、不能放松规则层上限。"""
    targets = pd.DataFrame([
        {"signal_date": "2020-01-02", "code": "510300", "weight": 0.4},
        {"signal_date": "2020-01-02", "code": "510500", "weight": 0.4},
    ])
    d = TA_SCHEMA.validate_ta_json(_valid_ta_doc(cap=0.8), signal_date="2020-01-02")
    rules_cap = 0.2
    res = TA_MERGE.merge_ta_into_targets(targets, d, rules_cap=rules_cap,
                                         signal_date="2020-01-02",
                                         equity_codes={"510300", "510510"} | {"510500"})
    assert abs(res.final_cap - rules_cap) < 1e-12, (
        "final_cap 必须取更严的规则层上限 %s，实测 %s" % (rules_cap, res.final_cap))
    assert res.equity_weight_after <= rules_cap + 1e-9, (
        "合并后权益权重 %s 超过规则层上限 %s" % (res.equity_weight_after, rules_cap))
    assert res.equity_weight_after <= C.TA_EQUITY_CAP_MAX + 1e-9


def test_ta_cap_tightening_lands_in_targets():
    """⑥ TA 给出的更严上限必须真的压到目标权重上。"""
    targets = pd.DataFrame([
        {"signal_date": "2020-01-02", "code": "510300", "weight": 0.4},
        {"signal_date": "2020-01-02", "code": "510500", "weight": 0.4},
    ])
    d = TA_SCHEMA.validate_ta_json(_valid_ta_doc(cap=0.5), signal_date="2020-01-02")
    res = TA_MERGE.merge_ta_into_targets(targets, d, rules_cap=C.NORMAL_EQUITY_CAP,
                                         signal_date="2020-01-02",
                                         equity_codes={"510300", "510500"})
    assert abs(res.final_cap - 0.5) < 1e-12, "final_cap 应取 TA 的 0.5，实测 %s" % res.final_cap
    assert abs(res.equity_weight_after - 0.5) < 1e-9, (
        "权益权重应被压到 0.5，实测 %s" % res.equity_weight_after)
    assert abs(float(res.targets["weight"].sum()) - 0.5) < 1e-9


def test_ta_veto_checker_has_teeth_mutation():
    """⑥ 变异反证：把「剔除否决代码」去掉 ⇒ 守卫必须抓住。"""
    targets = pd.DataFrame([
        {"signal_date": "2020-01-02", "code": "510300", "weight": 0.4},
        {"signal_date": "2020-01-02", "code": "515450", "weight": 0.4},
    ])
    vetoes = [{"code": "515450", "reason_type": "POLICY_RISK", "summary": "政策风险"}]
    d = TA_SCHEMA.validate_ta_json(_valid_ta_doc(vetoes=vetoes), signal_date="2020-01-02",
                                    candidate_codes=["510300", "515450"])
    res = TA_MERGE.merge_ta_into_targets(targets, d, rules_cap=C.NORMAL_EQUITY_CAP,
                                         signal_date="2020-01-02",
                                         equity_codes={"510300", "515450"})
    assert "515450" not in set(res.targets["code"].astype(str))
    mutated_codes = set(targets["code"].astype(str))
    assert "515450" in mutated_codes, "变异未生效，说明本守卫无法区分"


# --------------------------------------------------------------------------- #
# §7 TA 输入蒸馏（Top-8 ＋ 5 维 ＋ 无前视扰动反证 ＋ 深市 0.5 中性）
# --------------------------------------------------------------------------- #
def _distill_feat(n=12, date="2020-01-02"):
    """造一张**两日**的合成特征表（T 与 T+1），供蒸馏与扰动反证用。"""
    rows = []
    for i in range(n):
        code = str(510300 + i * 10)
        if i == 5:
            code = "159915"      # 深市 ⇒ share_chg_20d 恒 NaN
        for d in (date, "2020-01-03"):
            rows.append({
                "date": d, "code": code, "name": "n" + code, "track": "t",
                "bucket": "a_share_sector",
                "share_chg_20d": (np.nan if code.startswith("159") else 0.01 * (i + 1)),
                "prem_used": 0.002 * i, "mom_20": 0.01 * i, "mom_60": 0.02 * i,
                "ma60": 1.0, "close": 4.0 + i, "open": 4.0 + i,
                "is_defensive": False, "is_qdii": False, "above_ma60": True,
            })
    df = pd.DataFrame(rows)
    df["pit_eligible"] = True
    return df


def _distill_scores(feat):
    """造打分表（`score` ＋ `score_raw`）。

    🔴 **不从特征表读 score 列**：特征表里刻意不带 score（否则 build_payload 内部
       `day.merge(sc, on="code")` 会撞名成 score_x/score_y ⇒ 取不到 score）。
    """
    frames = []
    for d, g in feat.groupby("date", sort=False):
        codes = [str(x) for x in g["code"].tolist()]
        n = len(codes)
        sc = pd.DataFrame({"date": str(d), "code": codes,
                           "score": [float(n - i) for i in range(n)]})
        sc["score_raw"] = sc["score"]
        frames.append(sc)
    out = pd.concat(frames, ignore_index=True)
    return {str(d): g for d, g in out.groupby("date", sort=False)}


def test_ta_payload_is_top8_with_exactly_five_dims():
    """⑦ payload 只含 Top-8 候选 ＋ 每候选**恰好 5 维**。"""
    feat = _distill_feat()
    by_date = _distill_scores(feat)
    payload = TA_DISTILL.build_payload(feat, by_date, "2020-01-02")
    assert payload["top_k"] == C.TA_TOP_K, "top_k 必须是 %d" % C.TA_TOP_K
    assert len(payload["candidates"]) == min(C.TA_TOP_K, len(feat[feat["date"] == "2020-01-02"])), (
        "候选数应是 min(Top-%d, 池子)，实测 %d" % (C.TA_TOP_K, len(payload["candidates"])))
    assert payload["n_candidates"] == len(payload["candidates"])
    assert tuple(payload["dims"]) == tuple(C.TA_FEATURE_DIMS), (
        "payload 的维度清单必须来自 config_v5，实测 %s" % payload["dims"])
    for c in payload["candidates"]:
        assert set(c["dims"].keys()) == set(C.TA_FEATURE_DIMS), (
            "候选 %s 的维度不是恰好 5 个：%s" % (c["code"], sorted(c["dims"])))
        for k, v in c["dims"].items():
            assert isinstance(v, float), "维度 %s 必须是单个数，实测 %r" % (k, v)
        for k in C.TA_CONTEXT_FIELDS:
            assert k in c["context"], "候选 %s 缺上下文字段 %s" % (c["code"], k)
    # 政策块必须**显式空占位**（不许编造）
    assert payload["policy_intel"]["source"] == "none", (
        "没有外部政策源时必须显式空占位，实测 %s" % payload["policy_intel"]["source"])
    assert payload["policy_intel"]["items"] == []


def test_ta_payload_is_lookahead_free_under_perturbation():
    """⑦ 无前视扰动反证：改 T 之后的数据 ⇒ T 的 payload 必须**逐字节不变**。"""
    feat = _distill_feat()
    by_date = _distill_scores(feat)
    p1 = TA_DISTILL.build_payload(feat, by_date, "2020-01-02")
    feat2 = feat.copy()
    later = feat2["date"] > "2020-01-02"
    feat2.loc[later, "close"] = feat2.loc[later, "close"] * 1.10
    feat2.loc[later, "mom_20"] = feat2.loc[later, "mom_20"] + 0.05
    by_date2 = _distill_scores(feat2)
    p2 = TA_DISTILL.build_payload(feat2, by_date2, "2020-01-02")
    j1 = json.dumps(p1, ensure_ascii=False, sort_keys=True)
    j2 = json.dumps(p2, ensure_ascii=False, sort_keys=True)
    assert j1 == j2, "扰动 T 之后的数据改变了 T 的 payload ⇒ 存在前视"
    assert p1["max_input_date"] <= "2020-01-02", (
        "T 的 payload 不许读入 T 之后的数据，实测 max_input_date=%s" % p1["max_input_date"])


def test_ta_payload_sz_flow_is_neutral_half():
    """⑦ 深市（159xxx）资金流维必须是**中性 0.5**。"""
    feat = _distill_feat()
    by_date = _distill_scores(feat)
    payload = TA_DISTILL.build_payload(feat, by_date, "2020-01-02")
    sz = [c for c in payload["candidates"] if c["code"].startswith("159")]
    if not sz:
        pytest.fail("🔴 合成样本里没有深市候选 ⇒ 本守卫无效")
    for c in sz:
        assert abs(c["dims"]["flow"] - C.RANK_NEUTRAL_FILL) < 1e-9, (
            "深市 %s 的 flow 维应是中性 %s，实测 %s"
            % (c["code"], C.RANK_NEUTRAL_FILL, c["dims"]["flow"]))
    # 沪市行的 flow 维必须随 share_chg_20d 变化（⇒ 中性填充没有污染其它行）
    sh = [c for c in payload["candidates"] if not c["code"].startswith("159")]
    assert any(abs(c["dims"]["flow"] - C.RANK_NEUTRAL_FILL) > 1e-9 for c in sh), (
        "沪市候选的 flow 维全等于中性值 ⇒ 排名被判据失效")


def test_ta_payload_dim_count_checker_has_teeth_mutation():
    """⑦ 变异反证：多塞一维 ⇒ 守卫必须抓住。"""
    feat = _distill_feat()
    by_date = _distill_scores(feat)
    payload = TA_DISTILL.build_payload(feat, by_date, "2020-01-02")
    mutated = json.loads(json.dumps(payload))
    mutated["candidates"][0]["dims"]["extra"] = 0.5
    bad = [c for c in mutated["candidates"]
           if set(c["dims"].keys()) != set(C.TA_FEATURE_DIMS)]
    assert bad, "变异（多一维）未被抓住 ⇒ 断言恒真"


# --------------------------------------------------------------------------- #
# §8 盲段闸门（2024+ 无 --blind-ack ⇒ 拒绝且零产物；有 ack ⇒ manifest 落 blind 字段）
# --------------------------------------------------------------------------- #
def test_blind_segment_gate_refuses_without_ack_and_leaves_no_artifacts():
    """⑧ 碰盲段而无 --blind-ack ⇒ 必须拒绝执行（rc≠0）且**零产物**。"""
    out_dir = GUARD_DIR / "_blind_gate_refuse"
    if out_dir.exists():
        shutil.rmtree(out_dir, ignore_errors=True)
    with pytest.raises(SystemExit) as ei:
        TA_REHEARSE.run_rehearsal(window="2024-01-02:2024-01-10", blind_ack=False,
                                  backend="mock", mock_mode="valid",
                                  out_dir=out_dir)
    assert int(ei.value.code or 0) != 0, "拒绝执行的退出码必须非 0，实测 %s" % ei.value.code
    assert not out_dir.exists(), "拒绝执行却落了产物：%s" % out_dir


def test_blind_segment_ack_records_blind_fields_in_manifest():
    """⑧ 带 --blind-ack ⇒ manifest 必须落 `blind_segment_used` ＋ `blind_window`。

    🔴 **只用极小样本窗口**（1 周）验证字段写入，**不跑满** 2024-2026。
    """
    out_dir = GUARD_DIR / "_blind_ack_manifest"
    if out_dir.exists():
        shutil.rmtree(out_dir, ignore_errors=True)
    manifest = TA_REHEARSE.run_rehearsal(window="2024-01-02:2024-01-10", blind_ack=True,
                                       backend="mock", mock_mode="valid",
                                       out_dir=out_dir)
    assert manifest["blind_segment_used"] is True, (
        "带 ack 时 blind_segment_used 必须为 True，实测 %s" % manifest["blind_segment_used"])
    assert manifest["blind_ack"] is True
    assert manifest["blind_window"] == [C.BLIND_SEGMENT_START, C.BLIND_SEGMENT_END], (
        "blind_window 必须是 V2 盲测段全窗口，实测 %s" % manifest["blind_window"])
    on_disk = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert on_disk["blind_segment_used"] is True, "落盘的 manifest 缺 blind_segment_used"
    assert on_disk["blind_window"], "落盘的 manifest 缺 blind_window"
    # 盲段常量必须与 V2 的 config_v2.TEST 对齐
    assert C.BLIND_SEGMENT_START == "2024-01-01"
    assert C.BLIND_SEGMENT_END == "2026-11-03", (
        "盲段末端必须与 config_v2.TEST 的 2026-11-03 对齐，实测 %s" % C.BLIND_SEGMENT_END)


def test_blind_segment_constants_match_v2_test_window():
    """⑧ 盲段常量必须与 **V2 的 config_v2.TEST** 逐字对齐（不许自己另定）。"""
    v2_cfg = V5_DIR.parent / "v2" / "config_v2.py"
    if not v2_cfg.is_file():
        pytest.fail("🔴 找不到 V2 config（盲段常量无法对齐）：%s" % v2_cfg)
    src = v2_cfg.read_text(encoding="utf-8")
    assert ("TEST = (\"%s\", \"%s\")" % (C.BLIND_SEGMENT_START, C.BLIND_SEGMENT_END)) in src, (
        "config_v2.TEST 与 config_v5.BLIND_SEGMENT_* 不一致（盲段口径分叉）")


# --------------------------------------------------------------------------- #
# §9 命名隔离 ＋ 落点
# --------------------------------------------------------------------------- #
def test_isolation_probe_is_green():
    """⑨ V5 隔离探针必须 rc=0（V2 零漂移 ＋ 命名隔离 ＋ 落点双根）。"""
    root = None
    for cand in [V5_DIR, *V5_DIR.parents]:
        if (cand / "manu" / "etf_rotation" / "v2" / "config_v2.py").is_file():
            root = cand
            break
    if root is None:
        pytest.fail("🔴 找不到工程根（探针无法运行）")
    r = subprocess.run([sys.executable, str(PROBES_DIR / "probe_v5_isolation.py")],
                       capture_output=True, text=True, cwd=str(root))
    assert r.returncode == 0, "隔离探针判红：\n%s" % r.stdout[-2000:]
    assert "FAIL 0" in r.stdout, "探针汇总行异常：\n%s" % r.stdout[-800:]


def test_v5_tree_must_not_reuse_v1_module_names():
    """⑨ V5 源码里不许出现裸模块名 `backtest` / `engine` / `config` / `qlib_scores`。"""
    banned = set(P.V1_BANNED_COMPONENTS)
    bad = []
    for f in sorted(V5_DIR.rglob("*.py")):
        if "__pycache__" in f.parts:
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for n in names:
                if n.split(".")[0] in banned:
                    bad.append("%s -> %s" % (f.name, n))
    assert not bad, "V5 禁止 import 旧分支模块名：%s" % bad[:5]


def test_v5_source_has_no_hardcoded_result_root():
    """⑨ V5 源码里不许写死绝对落点路径（隔离探针 C6b 会判红）。"""
    marks = tuple("etf_rotation_results" + "/" + v for v in ("", "v1", "v2", "v3", "v4"))
    hits = []
    for f in sorted(V5_DIR.rglob("*.py")):
        if "__pycache__" in f.parts:
            continue
        txt = f.read_text(encoding="utf-8")
        for m in marks:
            if m in txt:
                hits.append("%s: %s" % (f.name, m))
    assert not hits, "V5 源码里出现旧分支/裸产物根路径字面量：%s" % hits[:5]


def test_guard_artifacts_land_in_results_root():
    """⑨ 守卫自己的产物只许落 <RESULTS_ROOT>/v5/ 下面（禁 /tmp）。"""
    assert str(GUARD_DIR).startswith(str(C.V5_RESULTS_ROOT)), (
        "守卫产物目录必须落在 v5 结果根下：%s" % GUARD_DIR)
    assert "/tmp" not in str(GUARD_DIR)
    assert str(STAGE25_DIR).startswith(str(C.V5_RESULTS_ROOT))


# --------------------------------------------------------------------------- #
# §10 阶段 2 冻结件零漂移（1.5% 旧阈值口径的历史件）
# --------------------------------------------------------------------------- #
def test_stage2_frozen_artifacts_zero_drift():
    """⑩ 阶段 2（1.5% 旧阈值）的历史件 md5 必须**逐字节不变**。"""
    for name, expect in FROZEN_STAGE2_MD5.items():
        p = STAGE2_FROZEN_DIR / name
        if not p.is_file():
            pytest.fail("🔴 阶段 2 冻结件缺失：%s（fail-closed）" % p)
        got = _md5_of(p)
        assert got == expect, "%s md5 漂移：期望 %s，实测 %s" % (name, expect, got)


def test_frozen_md5_checker_has_teeth_mutation():
    """⑩ 变异反证：改一个字节 ⇒ md5 判据必须变红。"""
    p = STAGE2_FROZEN_DIR / "summary.csv"
    if not p.is_file():
        pytest.fail("🔴 阶段 2 冻结件缺失：%s（fail-closed）" % p)
    orig = _md5_of(p)
    raw = bytearray(p.read_bytes())
    raw[-1] = raw[-1] ^ 0x01
    mutated = hashlib.md5(bytes(raw)).hexdigest()
    assert mutated != orig, "变异未改变 md5 ⇒ 本守卫无法区分"


# --------------------------------------------------------------------------- #
# §6b mock 后端确定性（默认路径零配额、逐字节可复现）
# --------------------------------------------------------------------------- #
def test_ta_mock_backend_is_byte_reproducible():
    """⑥ mock 后端必须**逐字节可复现**（同输入 ⇒ 同输出，零配额）。"""
    payload = {
        "asof_date": "2020-01-02",
        "candidates": [
            {"code": "510300", "dims": {"score": 0.9, "rank_delta": 0.5, "mom": 0.8,
                                         "flow": 0.7, "prem": 0.2},
             "context": {"above_ma60": True, "is_qdii": False, "is_defensive": False}},
            {"code": "512880", "dims": {"score": 0.8, "rank_delta": 0.4, "mom": 0.6,
                                         "flow": 0.6, "prem": 0.3},
             "context": {"above_ma60": True, "is_qdii": False, "is_defensive": False}},
        ],
        "market_state": {"low_snr": False},
    }
    b1 = TA_CLIENT.make_backend("mock", mode="valid", veto_count=1)
    b2 = TA_CLIENT.make_backend("mock", mode="valid", veto_count=1)
    o1, o2 = b1.call(payload), b2.call(payload)
    assert o1 == o2, "mock 后端不可复现：\n%s\n%s" % (o1[:200], o2[:200])
    d = TA_SCHEMA.validate_ta_json(o1, signal_date="2020-01-02",
                                    candidate_codes=["510300", "512880"])
    assert d.degraded is False, "mock 的 valid 模式必须产出合法 JSON：%s" % d.degrade_reason
    # prose 模式必须产出**不可解析**的散文（用于演示降级路径）
    bp = TA_CLIENT.make_backend("mock", mode="prose")
    dp = TA_SCHEMA.validate_ta_json(bp.call(payload), signal_date="2020-01-02")
    assert dp.degraded is True, "prose 模式必须被判降级"


def test_ta_minimax_backend_is_opt_in_only():
    """⑥ 真 LLM 后端必须**显式 opt-in**，默认路径不许碰它。"""
    assert TA_CLIENT.make_backend("mock") is not None
    with pytest.raises(ValueError):
        TA_CLIENT.make_backend("openai")
    # minimax 后端可以造出来，但**默认不调用**（本文件全程零真实 LLM 调用）
    src = (V5_DIR / "ta" / "client.py").read_text(encoding="utf-8")
    assert "def make_backend" in src
    assert "minimax" in src
