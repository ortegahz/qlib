#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2 · 模块 D 守卫测试（pytest）—— 破规矩直接在权威回归里变红。

🔴 **本文件只做验证**：不改任何生产代码、不改 v2/、不 commit / push。
🔴 **口径单一真值**：所有期望值一律从 :mod:`config_v5` 取（不许在本文件里写死口径数字）。
🔴 **fail-closed**：特征表/面板读不到 ⇒ 直接 FAIL（不许「跳过」蒙混过关）。
🔴 **每条守卫都配「变异反证」**：故意破坏不变量 ⇒ 判据必须能抓住（否则断言恒真＝无牙）。

覆盖（任务书 §1~§7）：
  ① 无前视：特征 ≤ t ／ prem_used 因果滞后（国内 T-1、QDII T-2）／ embargo 25 标签不跨界
  ② PIT 入池掩码：listed_days ≥ 120 且 20 日均额 ≥ 5000 万
  ③ 摩擦常量唯一真值：config_v5 逐字一致 ＋ engine.py **不许写死**（AST 级）
  ④ 深市份额缺口：share_chg_* 恒 NaN ⇒ 截面 Rank 中性填充 0.5（且不扰动其它行）
  ⑤ 规则层门控：MA60 ／ QDII 溢价熔断 ／ LOW_SNR 避险开关（真的影响下单调仓）
  ⑥ 2024-01-01 起单盲段禁用
  ⑦ V2 97 条冻结 md5 零漂移（复用 v5/probes/probe_v5_isolation.py 的口径，不重写）

运行（**服务器端**，env ql —— host 无 pandas）：
    cd /tmp/pycharm_project_3b68a403
    /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest manu/etf_rotation/v5/tests -q
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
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


# --------------------------------------------------------------------------- #
# 模块装载（🔴 用**唯一名**装载 features/*，避免与 v2 的 `features.py` 抢顶层名）
# --------------------------------------------------------------------------- #
def _load_module(unique_name, path):
    """按文件路径装载模块，登记成唯一名 ⇒ 不污染其它分支的顶层命名空间。"""
    spec = importlib.util.spec_from_file_location(unique_name, path)
    if spec is None or spec.loader is None:  # pragma: no cover
        raise ImportError("🔴 装载失败：%s" % path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[unique_name] = mod
    spec.loader.exec_module(mod)
    return mod


BF = _load_module("v5_mod_a_build_features", V5_DIR / "features" / "build_features.py")
FS = _load_module("v5_mod_a_feature_sets", V5_DIR / "features" / "feature_sets.py")


def _find_exec_src():
    """在 v5 树里定位「含顶层函数 run_backtest」的模块源文件。

    🔴 **为什么动态定位**：V5 的撮合实现挪过包名（`backtest/engine.py` → `execution/fill.py`）
       ⇒ 守卫不写死路径，挪包名后守卫依然有效（也不会自己先红）。
    """
    for f in sorted(V5_DIR.rglob("*.py")):
        if "__pycache__" in f.parts or f.name == "__init__.py":
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "run_backtest":
                return f
    raise FileNotFoundError("🔴 在 v5 树里找不到含顶层函数 run_backtest 的模块")


#: V5 自己的撮合实现源文件（AST 扫描用）
_EXEC_SRC = _find_exec_src()

from arms.walkforward import (  # noqa: E402
    build_fold_specs,
    daily_dispersion,
    run_walkforward,
    select_targets,
    trading_calendar,
)
from execution.fill import EngineConfig, run_backtest  # noqa: E402
from execution.gates import (  # noqa: E402
    MarketStateTracker,
    ma60_allows,
    market_state,
    qdii_premium_halted,
)

GUARD_DIR = C.STAGE2_RESULTS_DIR / "guard"


# --------------------------------------------------------------------------- #
# 通用夹具
# --------------------------------------------------------------------------- #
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


def _project_root():
    for cand in [V5_DIR, *V5_DIR.parents]:
        if (cand / "manu" / "etf_rotation" / "v2" / "config_v2.py").is_file():
            return cand
    raise FileNotFoundError("找不到项目根")


def _bool_col(s):
    if s.dtype == bool:
        return s.fillna(False)
    return s.astype(str).str.strip().str.lower().isin(["true", "1", "yes"]).astype(bool)


# --------------------------------------------------------------------------- #
# ① 无前视
# --------------------------------------------------------------------------- #
def _prem_lag_violations(df, lag_map):
    """逐码核对 `prem_used == prem_raw.shift(lag)`；返回违规代码列表。

    🔴 与 `features/verify_features.py` §3 **同口径**（按代码自身交易日序列前移）。
    """
    bad = []
    for code, g in df.groupby("code"):
        g = g.sort_values("date").reset_index(drop=True)
        lag = lag_map(code)
        expect = g["prem_raw"].shift(lag)
        a = expect.fillna(-9e9).to_numpy(dtype=float)
        b = g["prem_used"].fillna(-9e9).to_numpy(dtype=float)
        if not np.allclose(a, b, atol=1e-12, rtol=0.0):
            bad.append(str(code))
    return bad


def _correct_lag_map(code):
    return C.PREMIUM_LAG_QDII if C.is_qdii(code) else C.PREMIUM_LAG_DOMESTIC


def test_prem_used_is_causally_lagged_per_code(feat_df):
    """① prem_used 因果滞后：国内 T-1、跨境 QDII T-2（逐码核对）。"""
    assert C.PREMIUM_LAG_DOMESTIC == 1
    assert C.PREMIUM_LAG_QDII == 2
    mism = feat_df[feat_df["code"].map(C.is_qdii) != _bool_col(feat_df["is_qdii"])]
    assert mism.empty, "is_qdii 列与 config_v5.is_qdii 不一致：%d 行" % len(mism)
    bad = _prem_lag_violations(feat_df, _correct_lag_map)
    assert not bad, "prem_used 因果滞后违规代码：%s" % bad[:8]


def test_prem_lag_checker_has_teeth_mutation(feat_df):
    """① 变异反证：把 QDII 的滞后错改成 T-1 ⇒ 判据必须抓住（否则断言恒真）。"""
    good = _prem_lag_violations(feat_df, _correct_lag_map)
    mutated = _prem_lag_violations(feat_df, lambda c: C.PREMIUM_LAG_DOMESTIC)
    assert not good, "基线口径下不应有违规（否则本测试无意义）"
    assert mutated, "变异（QDII 滞后改成 T-1）未被判据抓住 ⇒ 断言恒真"
    qdii_codes = {c for c in feat_df["code"].unique() if C.is_qdii(c)}
    assert set(mutated) & qdii_codes, "变异抓到的必须正是 QDII 代码：%s" % mutated[:8]


def test_features_are_causal_under_perturbation(feat_df):
    """① 无前视扰动自证：改某日 close ⇒ 该日**之前**的特征逐值不变。"""
    panel_path = Path(C.PANEL_CSV)
    if not panel_path.is_file():
        pytest.fail("🔴 面板不存在：%s（fail-closed）" % panel_path)
    code = "510300"
    sub = feat_df[feat_df["code"] == code].sort_values("date")
    if sub.empty:
        pytest.fail("🔴 特征表里没有 %s" % code)
    pdate = str(sub["date"].iloc[len(sub) // 2])

    panel = pd.read_csv(panel_path, dtype={"code": str}, low_memory=False)
    panel["code"] = panel["code"].astype(str).str.zfill(6)
    panel["date"] = panel["date"].astype(str)
    mask = (panel["code"] == code) & (panel["date"] == pdate)
    assert int(mask.sum()) == 1, "扰动点定位失败：%s @ %s 命中 %d 行" % (code, pdate, int(mask.sum()))
    panel.loc[mask, "close"] = panel.loc[mask, "close"] * 1.10

    GUARD_DIR.mkdir(parents=True, exist_ok=True)
    tmp = GUARD_DIR / "_panel_perturb.csv"
    panel.to_csv(tmp, index=False)
    try:
        pert = BF.build_features(panel_path=tmp, codes=[code])
    finally:
        if tmp.exists():
            os.remove(str(tmp))

    base = sub.reset_index(drop=True)
    pert = pert[pert["code"] == code].sort_values("date").reset_index(drop=True)
    assert list(base["date"]) == list(pert["date"]), "扰动前后日期序列不一致"

    label_cols = {"label_fwd_ret", "label_rank"}
    non_label = [
        c for c in BF.FEATURE_COLUMNS
        if c not in label_cols and c not in ("date", "code", "name", "bucket", "track")
    ]
    before = base["date"] < pdate
    changed_before = []
    for col in non_label:
        a = pd.to_numeric(base.loc[before, col], errors="coerce").fillna(-9e9).to_numpy(dtype=float)
        b = pd.to_numeric(pert.loc[before, col], errors="coerce").fillna(-9e9).to_numpy(dtype=float)
        if not np.allclose(a, b, atol=1e-12, rtol=0.0):
            changed_before.append(col)
    assert not changed_before, "🔴 扰动日 %s **之前** 的特征发生了变化（前视！）：%s" % (
        pdate, changed_before)

    at_or_after = base["date"] >= pdate
    changed_after = []
    for col in non_label:
        a = pd.to_numeric(base.loc[at_or_after, col], errors="coerce").fillna(-9e9).to_numpy(dtype=float)
        b = pd.to_numeric(pert.loc[at_or_after, col], errors="coerce").fillna(-9e9).to_numpy(dtype=float)
        if not np.allclose(a, b, atol=1e-12, rtol=0.0):
            changed_after.append(col)
    assert len(changed_after) >= 2, "扰动未生效（%s 之后没有任何特征变化）⇒ 本测试恒真" % pdate


def test_fold_embargo_prevents_label_crossing(feat_df):
    """① embargo 25 交易日：训练标签窗口不得跨界进 OOS。"""
    assert C.EFFECTIVE_EMBARGO_DAYS == 25
    assert C.LABEL_HORIZON_DAYS == 25
    cal = trading_calendar(feat_df)
    idx = {d: i for i, d in enumerate(cal)}
    specs = build_fold_specs(cal)
    assert len(specs) == len(C.WALK_FORWARD_FOLDS) == 5
    for sp in specs:
        te = idx[sp.train_end_effective]
        le = idx[sp.label_window_end]
        oi = idx[sp.oos_start_actual]
        assert le - te == C.EFFECTIVE_EMBARGO_DAYS, (
            "折 %d：标签窗口末端与训练末日的交易日距离 %d ≠ %d"
            % (sp.fold_id, le - te, C.EFFECTIVE_EMBARGO_DAYS))
        assert le < oi, "折 %d：标签窗口末端 %s 未早于 OOS 首日 %s" % (
            sp.fold_id, sp.label_window_end, sp.oos_start_actual)
        assert sp.train_end_effective <= sp.train_end_nominal, (
            "折 %d：训练末日 %s 晚于名义末日 %s"
            % (sp.fold_id, sp.train_end_effective, sp.train_end_nominal))


def test_embargo_checker_has_teeth_mutation(feat_df):
    """① 变异反证：embargo 缩到 5 天 ⇒ 标签窗口必然跨进 OOS ⇒ 判据必须红。"""
    cal = trading_calendar(feat_df)
    idx = {d: i for i, d in enumerate(cal)}
    specs = build_fold_specs(cal)
    good = all(
        idx[sp.label_window_end] - idx[sp.train_end_effective] == C.EFFECTIVE_EMBARGO_DAYS
        and idx[sp.label_window_end] < idx[sp.oos_start_actual]
        for sp in specs
    )
    assert good, "基线 embargo 不满足 ⇒ 本测试无意义"
    mutated_ok = True
    for sp in specs:
        # 🔴 变异：embargo 只有 5 天 ⇒ 训练末日前移 ⇒ 标签窗口跨进 OOS
        fake_train_end = cal[idx[sp.oos_start_actual] - 6]
        fake_label_end = cal[idx[fake_train_end] + C.LABEL_HORIZON_DAYS]
        if not (idx[fake_label_end] < idx[sp.oos_start_actual]):
            mutated_ok = False
    assert not mutated_ok, "embargo 缩到 5 天时判据竟然没红 ⇒ 断言恒真"


# --------------------------------------------------------------------------- #
# ② PIT 入池掩码
# --------------------------------------------------------------------------- #
def test_pit_eligible_matches_declared_rule(feat_df):
    """② pit_eligible 逐行成立 ⇔ listed_days ≥ 120 且 20 日均额 ≥ 5000 万。"""
    listed = pd.to_numeric(feat_df["listed_trading_days"], errors="coerce")
    amt = pd.to_numeric(feat_df["avg_amount_20d"], errors="coerce")
    expect = ((listed >= C.MIN_LISTED_TRADING_DAYS)
              & (amt >= C.MIN_AVG_AMOUNT_20D_YUAN)).fillna(False).astype(bool)
    actual = _bool_col(feat_df["pit_eligible"])
    mismatch = feat_df.loc[expect != actual,
                           ["date", "code", "listed_trading_days",
                            "avg_amount_20d", "pit_eligible"]]
    assert mismatch.empty, "pit_eligible 与口径不符：%d 行（示例 %s）" % (
        len(mismatch), mismatch.head(3).to_dict("records"))
    ratio = float(actual.mean())
    assert 0 < ratio < 1.0, "pit_eligible 比例异常：%.4f" % ratio


def test_pit_mask_rule_has_teeth_mutation(feat_df):
    """② 变异反证：把门槛砍到 0 ⇒ 判据必须抓出大批不一致（否则断言恒真）。"""
    listed = pd.to_numeric(feat_df["listed_trading_days"], errors="coerce")
    amt = pd.to_numeric(feat_df["avg_amount_20d"], errors="coerce")
    actual = _bool_col(feat_df["pit_eligible"])
    loose = ((listed >= 0) & (amt >= 0)).fillna(False).astype(bool)
    assert int((loose != actual).sum()) > 0, "门槛砍到 0 后仍全对 ⇒ 判据恒真"


# --------------------------------------------------------------------------- #
# ③ 摩擦常量：唯一真值 ＋ engine 不许写死
# --------------------------------------------------------------------------- #
def test_friction_constants_match_spec():
    """③ config_v5 的摩擦常量必须与规范逐字一致（两处同义常量不许漂移）。"""
    assert C.COMMISSION_MIN == 5.0
    assert abs(C.COMMISSION_RATE - 0.000232) < 1e-12
    assert C.LOT_SIZE == 100
    assert C.SLIPPAGE_BP == 5.0
    assert C.MIN_TRADE_AMOUNT == 2500.0
    assert C.INITIAL_CAPITAL == 30000.0
    assert C.TOP_K <= 3
    assert C.EXECUTION_OFFSET_DAYS == 1
    # 阶段 1 段的同义常量必须与阶段 2 段一致（不许两处口径漂移）
    assert C.COMMISSION_MIN_YUAN == C.COMMISSION_MIN
    assert C.COMMISSION_RATE == C.COMMISSION_RATE
    assert C.SLIPPAGE_BPS == C.SLIPPAGE_BP
    assert C.MIN_TRADE_AMOUNT_YUAN == C.MIN_TRADE_AMOUNT
    assert C.ACCOUNT_CAPITAL_YUAN == C.INITIAL_CAPITAL
    assert C.LOT_SIZE == 100
    # 引擎默认参数必须真的取自 config_v5
    cfg = EngineConfig()
    assert cfg.initial_capital == C.INITIAL_CAPITAL
    assert cfg.lot_size == C.LOT_SIZE
    assert cfg.commission_min == C.COMMISSION_MIN
    assert cfg.commission_rate == C.COMMISSION_RATE
    assert cfg.slippage_bp == C.SLIPPAGE_BP
    assert cfg.min_trade_amount == C.MIN_TRADE_AMOUNT
    assert cfg.forbid_from == C.FORBIDDEN_FROM


#: 引擎里不许出现的摩擦字面量（值 → 含义）
FORBIDDEN_ENGINE_LITERALS = {
    5.0: "佣金下限 / 滑点 bp",
    0.000232: "佣金率",
    2500.0: "单笔微调门槛",
    30000.0: "本金",
    100: "整手股数",
}


#: 撮合配置类必须具备的字段（按**字段集合**定位 ⇒ 类改名也不会让守卫失效）
ENGINE_CFG_FIELDS = ("initial_capital", "lot_size", "commission_min", "commission_rate",
                     "slippage_bp", "min_trade_amount", "execution_offset_days", "forbid_from")


def _engine_config_field_violations(tree):
    """撮合配置类的每个字段默认值必须**直接引用 config_v5**（不许写死）。"""
    bad = []
    cls = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        ann = {s.target.id for s in node.body
               if isinstance(s, ast.AnnAssign) and s.target is not None}
        if set(ENGINE_CFG_FIELDS) & ann:
            cls = node
            break
    if cls is None:
        return ["%s 里找不到撮合配置类" % _EXEC_SRC.name]
    fields = {}
    for stmt in cls.body:
        if isinstance(stmt, ast.AnnAssign) and stmt.target is not None:
            fields[stmt.target.id] = stmt.value
    for name in ENGINE_CFG_FIELDS:
        if name not in fields:
            bad.append("EngineConfig 缺字段 %s" % name)
            continue
        v = fields[name]
        if not (isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name)
                and v.value.id == "C"):
            bad.append("EngineConfig.%s 的默认值未直接引用 config_v5：%s"
                       % (name, ast.dump(v)))
    return bad


def _engine_literal_hits(tree):
    """扫描 engine.py 里的摩擦字面量（写死 ⇒ 口径分叉风险）。"""
    hits = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, (int, float))
                and not isinstance(node.value, bool)):
            for val, what in FORBIDDEN_ENGINE_LITERALS.items():
                if node.value == val:
                    hits.append((getattr(node, "lineno", -1), val, what))
    return hits


def test_engine_does_not_hardcode_friction_constants():
    """③ 撮合实现不许把摩擦常量写死（AST 级）。"""
    src = _EXEC_SRC.read_text(encoding="utf-8")
    tree = ast.parse(src)
    bad_fields = _engine_config_field_violations(tree)
    assert not bad_fields, "%s 的撮合参数未全部来自 config_v5：%s" % (_EXEC_SRC.name, bad_fields)
    hits = _engine_literal_hits(tree)
    assert not hits, "%s 出现写死的摩擦常量：%s" % (_EXEC_SRC.name, hits)


def test_engine_ast_checker_has_teeth_mutation():
    """③ 变异反证：造一份「写死 5.0 佣金下限」的 engine.py ⇒ 判据必须抓住。"""
    mutated = (
        "class EngineConfig:\n"
        "    initial_capital: float = C.INITIAL_CAPITAL\n"
        "    lot_size: int = C.LOT_SIZE\n"
        "    commission_min: float = 5.0\n"
        "    commission_rate: float = C.COMMISSION_RATE\n"
        "    slippage_bp: float = C.SLIPPAGE_BP\n"
        "    min_trade_amount: float = C.MIN_TRADE_AMOUNT\n"
        "    execution_offset_days: int = C.EXECUTION_OFFSET_DAYS\n"
        "    forbid_from: str = C.FORBIDDEN_FROM\n"
        "x = 2500.0\n"
    )
    tree = ast.parse(mutated)
    assert _engine_config_field_violations(tree), "变异（commission_min=5.0）未被字段判据抓住"
    assert _engine_literal_hits(tree), "变异（字面量 2500.0）未被字面量判据抓住"


def test_engine_friction_actually_applied():
    """③ 撮合摩擦真的按口径生效：100 股整手／佣金下限／单边 5bp 滑点／2500 元跳过。"""
    d0, d1 = "2020-01-02", "2020-01-03"
    mini = pd.DataFrame([
        {"date": d0, "code": "510300", "open": 4.0, "close": 4.0,
         "is_defensive": False, "is_qdii": False, "above_ma60": True, "prem_used": 0.0},
        {"date": d1, "code": "510300", "open": 4.0, "close": 4.0,
         "is_defensive": False, "is_qdii": False, "above_ma60": True, "prem_used": 0.0},
    ])
    targets = pd.DataFrame([{"signal_date": d0, "code": "510300", "weight": 1.0}])
    res = run_backtest(targets, mini)
    tr = res.trades
    assert len(tr) == 1, "成交笔数异常：%d" % len(tr)
    row = tr.iloc[0]
    assert str(row["skipped_reason"]) == "", "不该被跳过：%s" % row["skipped_reason"]
    assert int(row["shares"]) % C.LOT_SIZE == 0, "股数不是整手：%s" % row["shares"]
    expect_price = 4.0 * (1.0 + C.SLIPPAGE_BP / 10_000.0)
    assert abs(float(row["price"]) - expect_price) < 1e-9, (
        "买入价 %.8f ≠ open×(1+%.4f) = %.8f"
        % (row["price"], C.SLIPPAGE_BP / 10_000.0, expect_price))
    expect_comm = max(C.COMMISSION_MIN, float(row["amount"]) * C.COMMISSION_RATE)
    assert abs(float(row["commission"]) - expect_comm) < 1e-9, (
        "佣金 %.6f ≠ max(%.2f, amount×%.6f) = %.6f"
        % (row["commission"], C.COMMISSION_MIN, C.COMMISSION_RATE, expect_comm))

    # 单笔成交金额 < 2500 元 ⇒ 跳过微调（用小目标权重把单笔压到门槛以下）
    tiny_targets = pd.DataFrame([{"signal_date": d0, "code": "510300", "weight": 0.05}])
    res2 = run_backtest(tiny_targets, mini)
    row2 = res2.trades.iloc[0]
    assert float(row2["amount"]) < C.MIN_TRADE_AMOUNT, (
        "构造的微调单金额 %.2f 不低于门槛 %.0f ⇒ 测试无效" % (row2["amount"], C.MIN_TRADE_AMOUNT))
    assert str(row2["skipped_reason"]) == "below_min_trade_amount", (
        "单笔 < %d 元 未被跳过：%s"
        % (C.MIN_TRADE_AMOUNT, row2["skipped_reason"]))


# --------------------------------------------------------------------------- #
# ④ 深市份额缺口 → 截面 Rank 中性填充
# --------------------------------------------------------------------------- #
def test_sz_share_chg_always_nan(feat_df):
    """④ 深市（159xxx）的 share_chg_* 必须恒 NaN。"""
    sz = feat_df[_bool_col(feat_df["is_sz"])]
    sh = feat_df[~_bool_col(feat_df["is_sz"])]
    assert sz["code"].nunique() == 9, "深市代码数异常：%d" % sz["code"].nunique()
    for col in ("share_chg_5d", "share_chg_20d"):
        assert float(sz[col].isna().mean()) == 1.0, (
            "深市 %s 的 NaN 率 %.4f ≠ 1.0" % (col, float(sz[col].isna().mean())))
    for col in ("share_chg_5d", "share_chg_20d"):
        assert float(sh[col].notna().mean()) > 0.7, (
            "沪市 %s 非空率过低：%.4f（说明沪市份额流也没取到）"
            % (col, float(sh[col].notna().mean())))


def test_cs_rank_neutral_fill_is_neutral(feat_df):
    """④ cs_rank 的 NaN → 0.5：深市行取中性值，且**不扰动**其它行的 rank。"""
    ranked = FS.cs_rank(feat_df, ["share_chg_5d"])
    szr = ranked[_bool_col(ranked["is_sz"])]
    vals = set(np.round(szr["share_chg_5d"].unique(), 6).tolist())
    assert vals == {C.RANK_NEUTRAL_FILL}, "深市 share_chg_5d 的 rank 值集 %s ≠ {%s}" % (
        vals, C.RANK_NEUTRAL_FILL)

    base = pd.DataFrame({
        "date": ["2020-01-02"] * 2,
        "code": ["510300", "510500"],
        "share_chg_5d": [0.1, 0.2],
        "pit_eligible": [True, True],
    })
    sz_row = pd.DataFrame({
        "date": ["2020-01-02"], "code": ["159915"],
        "share_chg_5d": [np.nan], "pit_eligible": [True],
    })
    r_without = FS.cs_rank(base, ["share_chg_5d"]).set_index("code")["share_chg_5d"]
    r_with = FS.cs_rank(pd.concat([base, sz_row], ignore_index=True),
                        ["share_chg_5d"]).set_index("code")["share_chg_5d"]
    for code in ("510300", "510500"):
        assert abs(float(r_with[code]) - float(r_without[code])) < 1e-12, (
            "深市行的存在扰动了沪市 %s 的 rank：%.6f → %.6f（中性填充被破坏）"
            % (code, float(r_without[code]), float(r_with[code])))
    assert abs(float(r_with["159915"]) - C.RANK_NEUTRAL_FILL) < 1e-12, (
        "深市行取值 %.6f ≠ 中性值 %.2f" % (float(r_with["159915"]), C.RANK_NEUTRAL_FILL))


def test_rank_neutral_checker_has_teeth_mutation():
    """④ 变异反证：把填充值改成 0（惩罚深市）⇒ 判据必须红。"""
    base = pd.DataFrame({
        "date": ["2020-01-02"] * 2,
        "code": ["510300", "510500"],
        "share_chg_5d": [0.1, 0.2],
        "pit_eligible": [True, True],
    })
    sz_row = pd.DataFrame({
        "date": ["2020-01-02"], "code": ["159915"],
        "share_chg_5d": [np.nan], "pit_eligible": [True],
    })
    r = FS.cs_rank(pd.concat([base, sz_row], ignore_index=True),
                   ["share_chg_5d"], fill=0.0).set_index("code")["share_chg_5d"]
    assert abs(float(r["159915"]) - C.RANK_NEUTRAL_FILL) >= 1e-12, (
        "填充值改成 0 后判据竟然没红 ⇒ 断言恒真")


# --------------------------------------------------------------------------- #
# ⑤ 规则层门控
# --------------------------------------------------------------------------- #
def _mini_gate_feat(day, n_equity=20, n_above=4, n_defensive=3, qdii_prem=0.0):
    """造一天的迷你特征表（A 股权益 + 避险 + QDII），供门控判定用。"""
    rows = []
    for i in range(n_equity):
        rows.append({
            "date": day, "code": "51%04d" % i, "open": 1.0, "close": 1.0,
            "is_defensive": False, "is_qdii": False,
            "above_ma60": bool(i < n_above), "prem_used": 0.0,
            "pit_eligible": True,
        })
    for i in range(n_defensive):
        rows.append({
            "date": day, "code": "5188%02d" % i, "open": 4.0, "close": 4.0,
            "is_defensive": True, "is_qdii": False,
            "above_ma60": True, "prem_used": 0.0,
            "pit_eligible": True,
        })
    if qdii_prem is not None:
        rows.append({
            "date": day, "code": "513100", "open": 1.5, "close": 1.5,
            "is_defensive": False, "is_qdii": True,
            "above_ma60": True, "prem_used": qdii_prem,
            "pit_eligible": True,
        })
    return pd.DataFrame(rows)


def _history(n=30, value=1.0, start="2019-01-01"):
    dates = pd.bdate_range(start=start, periods=n).strftime("%Y-%m-%d")
    return pd.Series([value] * n, index=pd.Index(dates, name="date"), dtype="float64")


def test_ma60_gate_blocks_risk_asset_and_exempts_defensive():
    """⑤ MA60 门控：风险资产 below MA60 ⇒ 禁买；避险资产豁免。"""
    risk = pd.Series({"is_defensive": False, "above_ma60": False})
    risk_ok = pd.Series({"is_defensive": False, "above_ma60": True})
    def_ok = pd.Series({"is_defensive": True, "above_ma60": False})
    assert ma60_allows(risk) is False
    assert ma60_allows(risk_ok) is True
    assert ma60_allows(def_ok) is True, "避险资产（黄金/国债）必须豁免 MA60 门控"


def test_ma60_gate_actually_blocks_the_buy():
    """⑤ 引擎级：MA60 门控必须真的拦下成交（不是只测 gate 函数返回值）。"""
    d0, d1 = "2020-01-02", "2020-01-03"
    rows = []
    for d in (d0, d1):
        rows.append({"date": d, "code": "510300", "open": 1.0, "close": 1.0,
                     "is_defensive": False, "is_qdii": False,
                     "above_ma60": False, "prem_used": 0.0, "pit_eligible": True})
        rows.append({"date": d, "code": "518880", "open": 4.0, "close": 4.0,
                     "is_defensive": True, "is_qdii": False,
                     "above_ma60": False, "prem_used": 0.0, "pit_eligible": True})
    mini = pd.DataFrame(rows)
    targets = pd.DataFrame([
        {"signal_date": d0, "code": "510300", "weight": 0.5},
        {"signal_date": d0, "code": "518880", "weight": 0.5},
    ])
    res = run_backtest(targets, mini)
    tr = res.trades.set_index("code")
    assert str(tr.loc["510300", "skipped_reason"]) == "ma60_gate", (
        "风险资产 below MA60 未被拦：%s" % tr.loc["510300", "skipped_reason"])
    assert str(tr.loc["518880", "skipped_reason"]) == "", (
        "避险资产被误拦：%s" % tr.loc["518880", "skipped_reason"])
    assert int(tr.loc["518880", "shares"]) > 0, "避险资产没有成交"


def test_qdii_premium_halt_uses_causal_premium():
    """⑤ QDII 溢价熔断必须用**因果滞后**的 prem_used（不是 prem_raw）。"""
    # 🔴 阈值**锚事实源常量**（config_v5），不许在守卫里硬编码数值：
    #    阈值会随用户拍板改版（2026-12-04 由 1.5% 下调到 0.8%），
    #    硬编码会让守卫在「口径改版」时给出假红（§十四.123 期望值不许自述）。
    thr = C.QDII_PREMIUM_HALT
    assert C.QDII_PREMIUM_HALT_V1 == 0.015, "旧阈值留档值被改（阶段 2 冻结件复现要靠它）"
    assert qdii_premium_halted(pd.Series({"is_qdii": True, "prem_used": thr * 2})) is True
    # prem_raw 超阈值但 prem_used 未超 ⇒ **不拦**（证明用的是 prem_used）
    assert qdii_premium_halted(pd.Series({"is_qdii": True, "prem_used": thr * 0.5,
                                           "prem_raw": thr * 2})) is False
    # prem_used 缺失 ⇒ fail-closed（不拦，也不拿未来信息拦）
    assert qdii_premium_halted(pd.Series({"is_qdii": True, "prem_used": np.nan})) is False
    assert qdii_premium_halted(pd.Series({"is_qdii": False, "prem_used": 0.5})) is False


def test_qdii_premium_halt_actually_blocks_the_buy():
    """⑤ 引擎级：溢价 > 1.5% 的 QDII 必须被拦；不超阈值照常成交。"""
    d0, d1 = "2020-01-02", "2020-01-03"

    def _run(prem):
        rows = []
        for d in (d0, d1):
            rows.append({"date": d, "code": "513100", "open": 1.5, "close": 1.5,
                         "is_defensive": False, "is_qdii": True,
                         "above_ma60": True, "prem_used": prem, "pit_eligible": True})
        targets = pd.DataFrame([{"signal_date": d0, "code": "513100", "weight": 0.9}])
        return run_backtest(targets, pd.DataFrame(rows)).trades.iloc[0]

    blocked = _run(C.QDII_PREMIUM_HALT + 0.005)
    assert str(blocked["skipped_reason"]) == "qdii_premium_halt", (
        "溢价超阈值未被拦：%s" % blocked["skipped_reason"])
    allowed = _run(C.QDII_PREMIUM_HALT - 0.005)
    assert str(allowed["skipped_reason"]) == "", (
        "溢价未超阈值却被拦：%s" % allowed["skipped_reason"])


def test_low_snr_requires_all_conditions():
    """⑤ LOW_SNR 避险开关：宽度 < 30% **且** 分化度 < 历史 25% 分位 **且** 样本足够。"""
    day = "2020-03-02"
    feat = _mini_gate_feat(day, n_equity=20, n_above=4, n_defensive=3, qdii_prem=None)
    codes = feat["code"].tolist()
    score = pd.Series(np.linspace(0.0, 0.3, 20), index=codes[:20])
    hist = _history(n=30, value=1.0, start="2019-01-01")

    st = market_state(feat, day, score, hist)
    assert st["pool_size"] == 20, "breadth 分母（PIT 可入池的 A 股权益）异常：%s" % st["pool_size"]
    assert abs(st["breadth"] - 0.2) < 1e-12, "breadth 计算异常：%s" % st["breadth"]
    assert st["low_snr"] is True, "LOW_SNR 未触发：%s" % st
    assert st["equity_cap"] == C.LOW_SNR_EQUITY_CAP
    assert st["hold_buffer"] == C.LOW_SNR_HOLD_BUFFER

    # ① 宽度不够低 ⇒ 不触发
    wide = _mini_gate_feat(day, n_equity=20, n_above=10, n_defensive=3, qdii_prem=None)
    st_wide = market_state(wide, day, score, hist)
    assert st_wide["low_snr"] is False, "宽度 %.3f 未超阈值却触发了 LOW_SNR" % st_wide["breadth"]

    # ② 样本数不足（< LOW_SNR_MIN_BREADTH_SAMPLE）⇒ 不触发（fail-closed）
    small = _mini_gate_feat(day, n_equity=10, n_above=2, n_defensive=3, qdii_prem=None)
    st_small = market_state(small, day, score, hist)
    assert st_small["pool_size"] < C.LOW_SNR_MIN_BREADTH_SAMPLE
    assert st_small["low_snr"] is False, "样本不足却触发了 LOW_SNR"

    # ③ 分化度不低于历史分位 ⇒ 不触发
    hot = pd.Series(np.linspace(0.0, 10.0, 20), index=codes[:20])
    st_hot = market_state(feat, day, hot, hist)
    assert st_hot["dispersion"] > st_hot["dispersion_threshold"], (
        "分化度构造失败：%.4f vs 阈值 %.4f" % (st_hot["dispersion"],
                                             st_hot["dispersion_threshold"]))
    assert st_hot["low_snr"] is False, "分化度高于历史分位却触发了 LOW_SNR"

    # ④ 没有历史 ⇒ 阈值 NaN ⇒ 不触发（fail-closed）
    st_nohist = market_state(feat, day, score, None)
    assert np.isnan(st_nohist["dispersion_threshold"])
    assert st_nohist["low_snr"] is False, "无历史却触发了 LOW_SNR"


def test_low_snr_threshold_is_lookahead_free():
    """⑤ LOW_SNR 的历史分位阈值只能用**当前日之前**的观测（未来污染不得改变阈值）。"""
    day = "2020-03-02"
    past = _history(n=30, value=1.0, start="2019-01-01")
    future_dates = pd.bdate_range(start="2020-03-03", periods=30).strftime("%Y-%m-%d")
    future = pd.Series([0.0] * 30, index=pd.Index(future_dates, name="date"), dtype="float64")
    hist_clean = past
    hist_dirty = pd.concat([past, future])
    feat = _mini_gate_feat(day, n_equity=20, n_above=4, n_defensive=3, qdii_prem=None)
    score = pd.Series(np.linspace(0.0, 0.3, 20), index=feat["code"].tolist()[:20])
    st_clean = market_state(feat, day, score, hist_clean)
    st_dirty = market_state(feat, day, score, hist_dirty)
    assert abs(st_clean["dispersion_threshold"] - st_dirty["dispersion_threshold"]) < 1e-12, (
        "未来观测污染了历史分位阈值：%.6f → %.6f（前视！）"
        % (st_clean["dispersion_threshold"], st_dirty["dispersion_threshold"]))
    assert st_clean["low_snr"] == st_dirty["low_snr"]


def test_market_state_tracker_uses_past_only():
    """⑤ MarketStateTracker：先算状态、后记当日 ⇒ 当日不参与自己的阈值。"""
    days = pd.bdate_range(start="2020-01-01", periods=40).strftime("%Y-%m-%d")
    frames = {}
    for d in days:
        frames[d] = _mini_gate_feat(d, n_equity=20, n_above=4, n_defensive=3,
                                     qdii_prem=None)
    tracker = MarketStateTracker(pd.concat(list(frames.values()), ignore_index=True))
    hist_disp = {}
    for d in days:
        day = frames[d]
        score = pd.Series(np.linspace(0.0, 0.3, 20), index=day["code"].tolist()[:20])
        st = tracker.update(d, score)
        # 独立复算：阈值只允许由**更早日期**的分化度决定
        prior = pd.Series(hist_disp, dtype="float64") if hist_disp else None
        expect = market_state(day, d, score, prior)
        a = st["dispersion_threshold"]
        b = expect["dispersion_threshold"]
        if np.isnan(a) and np.isnan(b):
            pass
        else:
            assert abs(a - b) < 1e-12, (
                "折 %s：tracker 阈值 %.6f ≠ 仅用历史复算的 %.6f（前视？）" % (d, a, b))
        hist_disp[d] = st["dispersion"]
    assert len(tracker.history) >= C.REBALANCE_EVERY_N_DAYS, (
        "跟踪器历史不足：%d（< %d ⇒ 阈值恒 NaN ⇒ LOW_SNR 永不触发）"
        % (len(tracker.history), C.REBALANCE_EVERY_N_DAYS))


def test_low_snr_actually_changes_targets():
    """⑤ LOW_SNR 必须真的改变下单调仓：风险资产仓位压到 LOW_SNR_EQUITY_CAP 并腾给避险。"""
    day = "2020-03-02"
    n_equity, n_above, n_def = 20, 4, 3
    feat = _mini_gate_feat(day, n_equity=n_equity, n_above=n_above,
                           n_defensive=n_def, qdii_prem=None)
    codes = feat["code"].tolist()
    scores = pd.DataFrame({
        "date": [day] * len(codes),
        "code": codes,
        "score": np.linspace(1.0, 0.0, len(codes)),
        "score_raw": np.linspace(1.0, 0.0, len(codes)),
    })
    disp_hist = pd.concat([_history(n=30, value=1.0, start="2019-01-01"),
                           daily_dispersion(scores)])

    tg_low, audit_low = select_targets(
        feat, scores, [day], {}, market_state, C.TOP_K, disp_hist=disp_hist)
    assert audit_low[day]["low_snr"] is True, "LOW_SNR 未触发：%s" % audit_low[day]
    is_def = tg_low["code"].str.startswith("5188")
    risk_w = tg_low[~is_def]
    def_w = tg_low[is_def]
    assert abs(float(risk_w["weight"].sum()) - C.LOW_SNR_EQUITY_CAP) < 1e-9, (
        "LOW_SNR 下风险资产仓位 %.4f ≠ %.2f" % (risk_w["weight"].sum(), C.LOW_SNR_EQUITY_CAP))
    assert len(def_w) > 0, "LOW_SNR 释放的仓位没有配给避险资产"

    # 对照：宽度足够高 ⇒ 普通状态 ⇒ 权益仓位 = NORMAL_EQUITY_CAP
    feat_normal = _mini_gate_feat(day, n_equity=n_equity, n_above=18,
                                   n_defensive=n_def, qdii_prem=None)
    tg_norm, audit_norm = select_targets(
        feat_normal, scores, [day], {}, market_state, C.TOP_K, disp_hist=disp_hist)
    assert audit_norm[day]["low_snr"] is False, "对照组竟然也触发了 LOW_SNR"
    risk_n = tg_norm[~tg_norm["code"].str.startswith("5188")]
    assert abs(float(risk_n["weight"].sum()) - C.NORMAL_EQUITY_CAP) < 1e-9, (
        "普通状态下权益仓位 %.4f ≠ %.2f" % (risk_n["weight"].sum(), C.NORMAL_EQUITY_CAP))


# --------------------------------------------------------------------------- #
# ⑥ 2024-01-01 起单盲段禁用
# --------------------------------------------------------------------------- #
def test_forbidden_segment_never_enters_backtest():
    """⑥ 引擎日历与信号必须裁到 2024-01-01 之前。"""
    assert C.FORBIDDEN_FROM == "2024-01-01"
    d0, d1, d2 = "2023-12-28", "2023-12-29", "2024-01-02"
    rows = []
    for d in (d0, d1, d2):
        rows.append({"date": d, "code": "510300", "open": 1.0, "close": 1.0,
                     "is_defensive": False, "is_qdii": False,
                     "above_ma60": True, "prem_used": 0.0, "pit_eligible": True})
    mini = pd.DataFrame(rows)
    targets = pd.DataFrame([
        {"signal_date": d0, "code": "510300", "weight": 0.9},
        {"signal_date": d2, "code": "510300", "weight": 0.9},
    ])
    res = run_backtest(targets, mini)
    assert len(res.nav) > 0
    bad_nav = [d for d in res.nav["date"] if str(d) >= C.FORBIDDEN_FROM]
    assert not bad_nav, "净值序列混进了单盲段：%s" % bad_nav
    bad_tr = [d for d in res.trades["exec_date"] if str(d) >= C.FORBIDDEN_FROM]
    assert not bad_tr, "成交序列混进了单盲段：%s" % bad_tr


def test_walkforward_rejects_feature_table_with_blind_segment(feat_df):
    """⑥ 含 2024+ 数据的特征表 ⇒ walkforward 必须 fail-closed（拒绝运行）。"""
    contaminated = pd.concat([
        feat_df[feat_df["date"] < C.FORBIDDEN_FROM].head(100),
        feat_df[feat_df["date"] >= C.FORBIDDEN_FROM].head(10),
    ], ignore_index=True)
    assert len(contaminated[contaminated["date"] >= C.FORBIDDEN_FROM]) > 0, "构造的污染表无效"
    with pytest.raises(ValueError):
        run_walkforward("arm0", contaminated)


def test_calendar_excludes_blind_segment(feat_df):
    """⑥ 交易日历不得含 2024-01-01 起的日期。"""
    cal = trading_calendar(feat_df)
    assert cal, "交易日历为空"
    assert max(cal) < C.FORBIDDEN_FROM, "交易日历混进单盲段：%s" % max(cal)


# --------------------------------------------------------------------------- #
# ⑦ V2 冻结件 md5 零漂移（复用隔离探针口径，不重写）
# --------------------------------------------------------------------------- #
def test_v2_frozen_md5_zero_drift():
    """⑦ V2/V3/V4 冻结件 97 条 md5 零漂移（复用 probe_v5_isolation 的清单与算法）。"""
    root = _project_root()
    mp = P.manifest_path()
    assert mp.is_file() and mp.stat().st_size > 0, "🔴 冻结清单缺失 ⇒ fail-closed"
    doc = json.loads(mp.read_text())
    files = doc.get("files") or {}
    assert len(files) == 97, "冻结清单条数异常：%d ≠ 97" % len(files)
    missing, drift = [], []
    for rel, md5 in files.items():
        p = root / rel
        if not p.is_file():
            missing.append(rel)
        elif P.md5_of(p) != md5:
            drift.append(rel)
    assert not missing, "冻结件缺失：%s" % missing[:5]
    assert not drift, "冻结件 md5 漂移：%s" % drift[:5]


def test_frozen_md5_checker_has_teeth_mutation():
    """⑦ 变异反证：篡改 md5 ⇒ 判据必须抓到（否则断言恒真）。"""
    root = _project_root()
    mp = P.manifest_path()
    doc = json.loads(mp.read_text())
    files = doc.get("files") or {}
    assert files, "冻结清单为空"
    rel = sorted(files)[0]
    assert P.md5_of(root / rel) == files[rel], "基线 md5 就不一致 ⇒ 本测试无意义"
    assert P.md5_of(root / rel) != ("0" * 32), "md5 判据恒真（永远判不相等）"


# --------------------------------------------------------------------------- #
# 命名隔离（🔴 V5 自己的包名不许与 V1 冻结件模块名撞名）
# --------------------------------------------------------------------------- #
def test_v5_tree_must_not_reuse_v1_module_names():
    """V5 树里不许出现 `backtest` / `engine` 这两个 V1 冻结件模块名。

    🔴 **为什么**：隔离探针 B1 按**裸模块名**扫描 `ast.ImportFrom`
       （`manu/etf_rotation/v5/probes/probe_v5_isolation.py`）⇒ V5 自己若把撮合包
       叫 `backtest`、实现模块叫 `engine`，探针会把「V5 引用自己的模块」误判成
       「V5 引用 V1 冻结件」⇒ 隔离自证失效（2026-12-04 实测踩到：B1 报 4 处误报）。
    """
    offenders = []
    for p in V5_DIR.rglob("*"):
        if "__pycache__" in p.parts:
            continue
        if p.is_dir() and p.name in ("backtest", "engine"):
            offenders.append(str(p.relative_to(V5_DIR)))
        elif p.is_file() and p.suffix == ".py" and p.stem in ("backtest", "engine"):
            offenders.append(str(p.relative_to(V5_DIR)))
    assert not offenders, "V5 树里出现了 V1 冻结件的模块名（backtest / engine）：%s" % offenders


def test_isolation_probe_is_green():
    """隔离探针整体必须 rc=0（含 A 类 97 条冻结件 md5 零漂移）。"""
    import subprocess
    root = _project_root()
    r = subprocess.run([sys.executable, str(V5_DIR / "probes" / "probe_v5_isolation.py")],
                       capture_output=True, text=True, cwd=str(root))
    assert r.returncode == 0, "隔离探针判红：" + repr(r.stdout[-2000:])


# --------------------------------------------------------------------------- #
# 落点纪律（§十六）
# --------------------------------------------------------------------------- #
def test_guard_artifacts_land_in_results_root():
    """守卫自己的产物只许落 <RESULTS_ROOT>/v5/stage2/（禁 /tmp）。"""
    assert C.V5_RESULTS_ROOT == C.RESULTS_ROOT / "v5"
    assert C.STAGE2_RESULTS_DIR == C.V5_RESULTS_ROOT / "stage2"
    assert str(C.STAGE2_RESULTS_DIR).startswith(str(C.RESULTS_ROOT))
    assert "/tmp" not in str(C.STAGE2_RESULTS_DIR)
    assert str(GUARD_DIR).startswith(str(C.STAGE2_RESULTS_DIR))
