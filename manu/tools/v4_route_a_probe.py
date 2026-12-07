#!/usr/bin/env python3
"""🔴 **V4 · 路线 A（E 层外挂抗平滑因子）· 五折滚动前推 OOS 评估探针**。

【问的问题】
  把「抗平滑因子」以**凸组合**的方式挂在 **E 层**（不动 S 层、不动 V2），
  能不能同时做到：
    ① ETF 层 **20 日 RankIC** ≥ 0.06 且 **t > 1.80**（基线 0.0488 / t=0.795）；
    ② **2023 痛点年**亏损从 −19.87% 收窄到 **−10% 以内**，且**换手下降**；
    ③ λ ∈ [0.2, 0.5] 区间表现**平滑稳定**（无悬崖式塌陷）。
  （三条 = 用户 2026-12-03 目标文档的验收线）

【路线 A 的口径（唯一实现 = ``v4/etf_layer_v4.py::build_targets``）】
  ``final = (1-λ)·z_base + λ·z_factor``
    * ``z_base``  = V2 原有的 ``alpha_weight·z_alpha + momentum_weight·z_mom``
      （冠军臂 ``pure_E_native`` ⇒ ``momentum_weight = 0`` ⇒ ``z_base = z_alpha``）；
    * ``z_factor`` = 抗平滑因子在**同一天候选池内**的截面 z-score
      （与 ``z_alpha`` **同口径**：池 = coverage/liquidity/tradable/强平 过滤**后**、
      入场 MA 过滤**前**）；
    * ``additive``（``final = z_base + λ·z_factor``）= 用户文档原式 ⇒ **稳健性对照**；
    * 🔴 **λ = 0 ⇒ 与 V2 逐位一致** —— 本探针用下面的「硬自证」逐项验它。

【铁律（本探针自证）】
  ① **V2 一个字节都不动**（``manu/etf_rotation/v2/**`` 是现役执行版，2026-12-03 起
     正在做**一年盲测**）⇒ 本文件只**只读 import** V2 的 ``run_v2``（回测 / 基准 /
     栅格裁剪 / 可交易标记）/ ``metrics`` / ``attribution`` / ``splits`` /
     ``constituents`` / ``config_v2``
     （与模板 ``manu/etf_rotation/probes/probe_diversity_oos_ab.py`` **同款许可**）。
     🔴 **targets 一律由 V4 的 ``etf_layer_v4.build_targets`` 建**（V2 的 ``etf_layer``
        只被 ``run_v2`` 间接载入，**本探针不用它建 targets**）
     ⇒ 「V4 版 E 层在 λ=0 时与 V2 等价」这件事，由下面的**逐位自证**来担保；
  ② **λ = 0 硬自证（fail-closed）**：λ=0 臂的 OOS 指标必须与 V2 冻结件冠军臂
     （``v2/_walkforward_ext2018/oos_grid.csv`` 的 ``pure_E_native,hold_buffer=2,gate=off``）
     **逐项对上**（判据 ``max|Δ| ≤ 1e-9``；2026-12-02 实测 **max|Δ| = 0.0**）
     ⇒ **对不上 ⇒ 立刻 raise 退出，不许继续跑实验**；
  ③ **同源可比**：行情面板 / 成分权重 / 成本 / 折定义 / 信号栅格 / 冠军臂参数
     **全部照抄模板** ⇒ λ 曲线上的差异**只来自因子注入**；
  ④ **不碰测试段**：OOS 只到 2023-12-31（2024+ 单盲已消耗 ⇒ V4 绝不许读）；
  ⑤ **产物只落** ``<RESULTS_ROOT>/v4/route_a/``（不许写仓库、不许写 ``/tmp``）。

【用法（服务器）】
    cd /tmp/pycharm_project_3b68a403
    ~/anaconda3/envs/ql/bin/python manu/tools/v4_route_a_probe.py
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

import pandas as pd

#: ---- 路径：V2（🔴 只读）/ V4（研究分支）/ etf_rotation（V1 config）----
_HERE = Path(__file__).resolve().parent          # manu/tools
_ETFB = _HERE.parent / "etf_rotation"            # manu/etf_rotation（🔴 少这一段会指到 manu/ ⇒ import 全崩）
_V2 = _ETFB / "v2"                   # manu/etf_rotation/v2（🔴 只读，不改）
_V4 = _ETFB / "v4"                   # manu/etf_rotation/v4（研究分支）
# 🔴 **顺序要紧**：``sys.path.insert(0, ...)`` 逐个前插 ⇒ **元组里越靠前越晚生效**
#    ⇒ 下面这个元组的**有效优先级 = [_V2, _V4, _ETFB]**（V2 的 ``config_v2``/``splits``/…
#    优先于 ``manu/etf_rotation`` 下的同名文件被解析）。
for _p in (str(_ETFB), str(_V4), str(_V2)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import attribution as AT       # noqa: E402  （ETF 层前瞻收益 / RankIC，只读）
import config_v2 as C2          # noqa: E402  （V2 口径常量：成本 / cadence / topk …）
import constituents as CON      # noqa: E402  （成分权重 W，只读）
import metrics as ME            # noqa: E402  （指标口径：summarize / rank_ic，只读）
import run_v2 as R              # noqa: E402  （回测 / 栅格裁剪 / 基准，只读）
import splits as SP             # noqa: E402  （折定义 + 交易日历，只读）

import config_v4 as C4          # noqa: E402  （V4 唯一配置源：λ 网格 / 融合模式 / 落点）
import etf_layer_v4 as EL4      # noqa: E402  （V4 E 层：build_targets 的副本 + 因子注入）

#: 🔴 **V2 冻结件目录**（只读）：模型 / 分数 / 对照基准
FROZEN_DIR = Path("/mnt/data/siping/runs/etf_rotation_results/v2/_walkforward_ext2018")

#: 🔴 **冠军臂参数**（= 冻结件 `oos_grid.csv` 里 `pure_E_native,2,off` 那一行；照抄模板）
CHAMPION = {
    "arm": "pure_E_native",
    "alpha_weight": 1.0,
    "momentum_weight": 0.0,
    "entry_ma_window": 0,
    "exit_ma_window": 0,
    "smoothing_arm": "B_native_slow",
    "allow_theme_cap": False,
    "top_k": int(C2.WALK_FORWARD_TOPK_LOCKED),
    "hold_buffer": 2,
    "rebalance_every_n_days": int(C2.WALK_FORWARD_CADENCE),
    "neg_score_gate": False,
    "neg_score_gate_stat": str(C2.NEG_SCORE_GATE_STAT),
    "neg_score_gate_scale": 0.05,
    "neg_score_gate_min_exposure": 0.0,
}

WARMUP_DAYS = 240          # 冻结件口径：打分窗口向前延伸 240 个交易日做预热
FOLD_IDS = (1, 2, 3, 4, 5)

#: 🔴 **基准对照数字**（V2 冻结件 `oos_grid.csv` 冠军臂；逐项必须对上 ⇒ 见「硬自证」）
BASELINE = {
    "annualized_return": 0.135115265855817,
    "max_drawdown": -0.32288492472811336,
    "sharpe": 0.6412388874624496,
    "annualized_turnover": 14.100247974306782,
    # 🔴 单边换手**并列披露**（双边 → 单边的唯一实现 = `config_v2.one_way_turnover`）
    "annualized_turnover_one_way": C2.one_way_turnover(14.100247974306782),
    "total_turnover": 68.13239821185037,
    "excess_vs_benchmark": 0.07386111447920429,
    "etf_rank_ic": 0.04882771659192434,
}

#: 🔴 **基准逐折对照**（= 2026-12-02 探针产物 ``manu/report/diversity_oos_ab_20261202/
#:    ab_per_fold.csv`` 的 ``gate_off`` 臂；同一份代码路径 ⇒ 必须逐项对上）
BASELINE_PER_FOLD = {
    1: {"annualized_return": 0.39017574146939715, "max_drawdown": -0.1483813021469339,
        "annualized_turnover": 6.096503586231479,
        "annualized_turnover_one_way": 3.0482517931157393,
        "total_turnover": 5.925801485816997},
    2: {"annualized_return": 0.653083673252042, "max_drawdown": -0.16902790273854906,
        "annualized_turnover": 13.668955023690028,
        "annualized_turnover_one_way": 6.834477511845014,
        "total_turnover": 13.231548462931947},
    3: {"annualized_return": -0.0813905626805208, "max_drawdown": -0.2854577431294907,
        "annualized_turnover": 12.808752454951422,
        "annualized_turnover_one_way": 6.404376227475711,
        "total_turnover": 12.398872376392976},
    4: {"annualized_return": 0.11091341406917743, "max_drawdown": -0.18636667478205482,
        "annualized_turnover": 18.211575897506886,
        "annualized_turnover_one_way": 9.105787948753443,
        "total_turnover": 17.555959165196636},
    5: {"annualized_return": -0.19874785253669391, "max_drawdown": -0.2285618511959906,
        "annualized_turnover": 19.73051527127781,
        "annualized_turnover_one_way": 9.865257635638905,
        "total_turnover": 19.020216721511808},
}

#: 🔴 **痛点年 = 折 5 = 2023**（基线 −19.87% / 双边 19.73×；验收②的对照数）
PAIN_YEAR_FOLD = 5
PAIN_YEAR_BASELINE = {
    "annualized_return": BASELINE_PER_FOLD[5]["annualized_return"],
    "annualized_turnover": BASELINE_PER_FOLD[5]["annualized_turnover"],
    "annualized_turnover_one_way": BASELINE_PER_FOLD[5]["annualized_turnover_one_way"],
}

#: 🔴 **λ=0 自证的判据容差**（模板用的是 1e-9；2026-12-02 实测 max|Δ| = 0.0 ⇒ 逐位一致）
BASELINE_TOL = 1e-9

#: 🔴 **验收线**（数值源 = `config_v4.TARGET_*`；用户 2026-12-03 目标文档）
TARGET_RANK_IC = float(C4.TARGET_RANK_IC)            # 0.06
TARGET_T_STAT = float(C4.TARGET_T_STAT)              # 1.80
TARGET_2023_RETURN = float(C4.TARGET_2023_RETURN)    # -0.10

#: 🔴 **验收③「无悬崖式塌陷」的可判定口径**（用户文档没给数 ⇒ 本探针**自定义并显式披露**）：
#:    (a) λ ∈ [0.2, 0.5] 区间内**所有** λ 的年化收益 > 0（不许整段塌成负）；
#:    (b) 区间内**相邻 λ** 的年化收益跳变 |Δ| ≤ 5pp（曲线不许有断崖）。
STABILITY_LAMBDA_LO = 0.2
STABILITY_LAMBDA_HI = 0.5
STABILITY_MIN_ANNUALIZED = 0.0
STABILITY_MAX_STEP = 0.05

#: 🔴 **因子面板的基因子**（= `v4/factors/build_panel.py::aggregate_factor_panel`
#:    的 ``factor_cols``；综合分 = 各自截面 Z 后等权平均）
FACTOR_BASE_COLS = ("val_score", "sue", "roe_delta", "margin_flow")


# ----------------------------------------------------------------- 小工具
def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        if not math.isfinite(value):
            return "—"
        return f"{value:.6f}"
    return str(value)


def _write_csv(path: Path, rows: list[dict]) -> Path:
    import csv as _csv

    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return path
    keys: list[str] = []
    for row in rows:
        for k in row:
            if k not in keys:
                keys.append(k)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = _csv.DictWriter(fh, fieldnames=keys)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k) for k in keys})
    return path


def _json_safe(obj: Any) -> Any:
    """把 NaN / inf / numpy 标量洗成**合法 JSON**（NaN 不许进产物）。"""
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if hasattr(obj, "item") and not isinstance(obj, (str, bytes, bool, int)):
        try:
            return _json_safe(obj.item())
        except Exception:  # pragma: no cover - 兜底
            return str(obj)
    if isinstance(obj, (str, int, bool)) or obj is None:
        return obj
    return str(obj)


def _pct(value: Any) -> str:
    if value is None:
        return "—"
    try:
        fval = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(fval):
        return "—"
    return f"{fval:.2%}"


def _assert_out_dir(out_dir: Path) -> Path:
    """🔴 **落点守卫**：产物只许落在 ``<RESULTS_ROOT>/v4/`` 之下（守卫测试会判红）。"""
    root = Path(C4.RESULTS_ROOT).resolve()
    target = Path(out_dir).resolve()
    if target == root:
        raise RuntimeError(
            f"🔴 产物目录必须挂在 {root} **之下**（不许直接写 v4 根）：{target}")
    if root not in target.parents:
        raise RuntimeError(
            f"🔴 产物目录越界：{target} 不在 {root} 之下 ⇒ 只许落 "
            f"`runs/etf_rotation_results/v4/<子目录>/`")
    for banned in ("/v2/", "/v3/"):
        if banned in str(target) + "/":
            raise RuntimeError(f"🔴 产物目录不许落进 {banned}（V2/V3 目录不许被 V4 写）：{target}")
    return out_dir


# ----------------------------------------------------------------- 折 / 栅格
def fold_signal_days(spec, k: int, start: str | None, global_grid: list[pd.Timestamp],
                     grid_pos: dict[pd.Timestamp, int], px_first: pd.Timestamp):
    """🔴 **逐字复刻**冻结件 `v2_walkforward_probe.py::fold_signal_days` 的口径
    （信号日栅格 + 锚点 ⇒ 与全局 cadence 逐日对齐）。

    ⚠️ 冻结件脚本在备份目录里（只读）⇒ 这里按其**现行口径**复现，不改它。
    """
    vs = pd.Timestamp(spec.valid_start)
    ve = pd.Timestamp(spec.valid_end)
    lo = pd.Timestamp(start) if start else vs
    if lo < px_first:
        lo = px_first
    in_range = [pd.Timestamp(d) for d in global_grid if lo <= pd.Timestamp(d) <= ve]
    if not in_range:
        raise RuntimeError(f"🔴 折 {spec.fold_id}：{lo}~{ve} 内无信号日")
    first_idx = grid_pos[in_range[0]]
    anchor = None
    if first_idx % int(k) != 0:
        anchor = pd.Timestamp(global_grid[first_idx - 1])
    signal = ([anchor] if anchor is not None else []) + in_range
    picked = signal[::int(k)]
    expect = [pd.Timestamp(d) for d in global_grid[::int(k)] if vs <= pd.Timestamp(d) <= ve]
    got = [d for d in picked if vs <= d <= ve]
    if [str(x.date()) for x in got] != [str(x.date()) for x in expect]:
        raise RuntimeError(
            f"🔴 折 {spec.fold_id} 调仓栅格与全局 cadence 不一致（stride={k}）")
    signal = [d for d in signal if d >= px_first]
    if not signal:
        raise RuntimeError(f"🔴 折 {spec.fold_id}：剔除面板起点前的信号日后为空")
    return signal, expect


# ----------------------------------------------------------------- 因子面板
def _resolve_z_col(df: pd.DataFrame) -> str:
    """🔴 因子面板的**截面 Z 列**。

    🔴 ``v4/factors/build_panel.py`` 落盘时把综合分 merge 回长表 ⇒ 若它已占用了
       ``factor_z`` 这个列名，pandas 会把两列改名成 ``factor_z_x``（**逐因子 Z**）
       与 ``factor_z_y``（**综合分**）⇒ 这里两种布局都要认。
    """
    for cand in ("factor_z", "factor_z_x"):
        if cand in df.columns:
            return cand
    raise RuntimeError(
        f"🔴 因子面板里没有截面 Z 列（现有列：{list(df.columns)}）")


def load_factor_panel(
    path: str | Path,
    factor_name: str = "panel",
    *,
    min_coverage: float = 0.0,
    apply_crowding: bool = False,
) -> tuple[pd.DataFrame | None, dict]:
    """读 **ETF 层面**的抗平滑因子面板 ⇒ 宽表（index=交易日 / columns=ETF 代码）。

    🔴 **口径纪律**：个股 PIT 基本面 / 资金流已由面板侧（``v4/factors/build_panel.py``）
       用**与 ``E = W × S`` 同一份成分权重 W** 加权聚合到 ETF 层面
       ⇒ 本探针**只取 ETF 层面的截面 Z**，**不再二次加权**（避免重复加权）。

    参数
    ----
    factor_name : ``"panel"``（默认；**读面板权威综合分** ``composite_z``，
                  **已含拥挤度惩罚**）/ ``"composite"``（探针自己按逐因子截面 Z 等权
                  平均**重算**，**不含**拥挤度惩罚 ⇒ 对照用）/ 单个因子名（如 ``val_score``）。
    min_coverage : 因子面板的**权重覆盖率**下限（低于它 ⇒ 该 (日, ETF) 因子记 NaN）。
    apply_crowding : 是否把 ``crowd_penalty``（成交额 250 日分位惩罚）扣进综合分。

    返回 ``(宽表 | None, meta)``。
    """
    meta: dict[str, Any] = {
        "path": str(path), "factor_name": factor_name,
        "min_coverage": float(min_coverage), "apply_crowding": bool(apply_crowding),
    }
    if not path or not Path(path).exists():
        raise FileNotFoundError(
            f"🔴 因子面板不存在：{path}（先跑 `manu/etf_rotation/v4/factors/build_panel.py`）")
    df = pd.read_csv(path, dtype={"code": str, "factor": str})
    if "date" not in df.columns or "code" not in df.columns:
        raise RuntimeError(f"🔴 因子面板缺 date / code 列：{list(df.columns)}")
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.normalize()
    df["code"] = df["code"].astype(str).str.zfill(6)
    df = df.dropna(subset=["date"])
    if df.empty:
        raise RuntimeError(f"🔴 因子面板没有有效行：{path}")
    z_col = _resolve_z_col(df)
    #: 🔴 **权威综合分列**：面板侧（``build_panel.py``）按 ``config_v4.FACTOR_WEIGHTS``
    #:    产出并**已扣掉拥挤度惩罚** ⇒ 探针**只读不重算**（避免口径漂移）。
    #:    ``composite_z`` = 新版；``factor_z_y`` = 旧版（pandas 重名兜底）。
    comp_col = None
    for _c in ("composite_z", "factor_z_y"):
        if _c in df.columns:
            comp_col = _c
            break
    meta.update({"z_col": z_col, "csv_composite_col": comp_col, "n_rows": int(len(df)),
                 "n_dates": int(df["date"].nunique()), "n_codes": int(df["code"].nunique())})

    name = str(factor_name or "panel").strip()
    if name in ("panel", "csv_composite"):
        if comp_col is None:
            raise RuntimeError(
                "🔴 因子面板没有综合分列（composite_z / factor_z_y）"
                "⇒ 不能用 --factor-name panel（请重跑 v4/factors/build_panel.py）")
        series = df.groupby(["date", "code"], sort=True)[comp_col].first()
        meta["base_factors_used"] = [f"<panel:{comp_col}>"]
    elif name == "composite":
        if "factor" not in df.columns:
            raise RuntimeError("🔴 因子面板没有 factor 列 ⇒ 算不了综合分")
        z_piv = df.pivot_table(index=["date", "code"], columns="factor",
                                values=z_col, aggfunc="first")
        used = [c for c in FACTOR_BASE_COLS if c in z_piv.columns]
        if not used:
            raise RuntimeError(
                f"🔴 因子面板里没有基因子 {FACTOR_BASE_COLS}（现有：{list(z_piv.columns)}）")
        series = pd.concat([z_piv[c] for c in used], axis=1).mean(axis=1, skipna=True)
        meta["base_factors_used"] = used
    else:
        if "factor" not in df.columns:
            raise RuntimeError("🔴 因子面板没有 factor 列 ⇒ 不能按单因子取")
        sub = df[df["factor"] == name]
        if sub.empty:
            raise RuntimeError(f"🔴 因子面板里没有因子 {name!r}")
        series = sub.groupby(["date", "code"], sort=True)[z_col].first()
        meta["base_factors_used"] = [name]

    series = pd.to_numeric(series, errors="coerce")

    #: 🔴 拥挤度惩罚（**默认关**）：``crowd_pct`` 是**每只 ETF 自身**的 250 日分位
    #:    （**时间序列**口径，量纲 0~1）⇒ 与截面 Z 不同量纲。
    #:    🔴 面板侧 ``build_panel.py`` 在 ``composite_z`` 里**已经扣过一次**
    #:    ⇒ 探针**默认不再重复扣**（否则惩罚被算两遍）；只在 ``--factor-name composite``
    #:    （探针自己重算、**不含**惩罚）时开 ``--crowding-penalty on`` 才对齐。
    if apply_crowding:
        if "crowd_penalty" not in df.columns:
            raise RuntimeError("🔴 因子面板没有 crowd_penalty 列 ⇒ 不能开拥挤度惩罚")
        pen = df.groupby(["date", "code"], sort=True)["crowd_penalty"].first()
        series = series - float(C4.CROWDING_PENALTY_STRENGTH) * pen.reindex(series.index)

    #: 🔴 权重覆盖率下限（默认 0 ⇒ 不屏蔽）
    if float(min_coverage) > 0.0 and "coverage" in df.columns:
        cov = df.groupby(["date", "code"], sort=True)["coverage"].first()
        series = series.where(cov.reindex(series.index) >= float(min_coverage))

    wide = series.unstack("code").sort_index()
    wide.index = pd.DatetimeIndex(wide.index)
    meta["n_panel_cells"] = int(wide.notna().sum().sum())
    meta["panel_start"] = str(wide.index.min().date()) if len(wide) else None
    meta["panel_end"] = str(wide.index.max().date()) if len(wide) else None
    return wide, meta


# ----------------------------------------------------------------- 建 targets
def build_targets_v4(
    *,
    scores: pd.DataFrame,
    weights: dict[str, dict[str, float]],
    feats: dict[str, pd.DataFrame],
    close: pd.DataFrame,
    names: dict[str, str],
    dates: list[pd.Timestamp],
    params: dict,
    factor_panel: pd.DataFrame | None,
    factor_weight: float,
    fusion_mode: str,
    tradable: dict[str, dict[str, bool]],
) -> tuple[dict[str, dict[str, float]], pd.DataFrame]:
    """🔴 **V4 E 层建 targets**（照抄 ``run_v2._build_targets_for`` 的口径，
    唯一差别 = 末尾三个 V4 kwargs：``factor_panel`` / ``factor_weight`` / ``fusion_mode``）。

    🔴 ``λ = 0`` ⇒ ``etf_layer_v4.build_targets`` 的 ``final_score`` 就是 V2 原式
       ⇒ 与 V2 **逐位一致**（由「λ=0 硬自证」在 OOS 指标层面逐项验）。
    """
    targets, diag = EL4.build_targets(
        dates, scores, weights, close, feats, names=names,
        alpha_weight=float(params.get("alpha_weight", 0.5)),
        momentum_weight=float(params.get("momentum_weight", 0.5)),
        top_k=int(params.get("top_k", C2.TARGET_N_HOLDINGS)),
        hold_buffer=int(params.get("hold_buffer", C2.HOLD_BUFFER)),
        entry_ma_window=int(params.get("entry_ma_window", 60)),
        exit_ma_window=int(params.get("exit_ma_window", 60)),
        min_coverage=float(C2.MIN_COVERAGE),
        min_amount_20d=float(C2.MIN_ETF_AVG_AMOUNT_20D),
        min_history_days=int(C2.MIN_ETF_HISTORY_DAYS),
        # 🔴 真实流动性约束（停牌/涨跌停 ⇒ 买不进）：候选池过滤（与 V2 同口径）
        tradable=tradable,
        allow_theme_cap=bool(params.get("allow_theme_cap", True)),
        neg_score_gate=bool(params.get("neg_score_gate", False)),
        neg_score_gate_stat=str(params.get("neg_score_gate_stat", "median")),
        neg_score_gate_scale=float(params.get("neg_score_gate_scale", 0.05)),
        neg_score_gate_min_exposure=float(params.get("neg_score_gate_min_exposure", 0.0)),
        # 🔴 决策③：平滑臂（``B_native_slow`` = 不做下游 EWMA ⇒ 原生慢变量直通）
        smoothing_arm=params.get("smoothing_arm"),
        rebalance_signal_stride=int(
            C2.rebalance_signal_stride_for(
                int(params.get("rebalance_every_n_days", C2.REBALANCE_EVERY_N_DAYS)))),
        # ================= V4 · 路线 A 的因子注入 =================
        factor_panel=factor_panel,
        factor_weight=float(factor_weight),
        fusion_mode=str(fusion_mode),
    )
    return targets, diag


# ----------------------------------------------------------------- 跑一臂
def run_arm(
    arm_name: str,
    targets_by_fold: dict[int, dict],
    close: pd.DataFrame,
    bench_full: pd.Series | None,
    fwd20: pd.DataFrame,
    fold_specs: dict[int, Any],
    diag_by_fold: dict[int, pd.DataFrame],
    fold_ids: tuple[int, ...],
    *,
    mode: str,
    lam: float,
) -> dict:
    """跑完一臂（各折）⇒ OOS 指标（**与冻结件同一套聚合口径**）。"""
    nav_list: list[pd.Series] = []
    bench_list: list[pd.Series] = []
    turn_map: dict[str, float] = {}
    rank_panels: list[pd.DataFrame] = []
    per_fold: list[dict] = []
    fold_ic: list[dict] = []

    for fid in fold_ids:
        spec = fold_specs[fid]
        vs = pd.Timestamp(spec.valid_start)
        ve = pd.Timestamp(spec.valid_end)
        targets = targets_by_fold[fid]
        close_fold = close.loc[(close.index >= vs) & (close.index <= ve)]
        bt = R._backtest(close_fold, targets, CHAMPION)
        nav = bt["nav"]
        nav_list.append(nav)
        for k, v in (bt.get("turnover_by_date") or {}).items():
            turn_map[str(k)] = float(v)
        bench_fold = None
        if bench_full is not None:
            b = bench_full.loc[(bench_full.index >= vs) & (bench_full.index <= ve)]
            bench_fold = b / b.iloc[0] if len(b) else b
            bench_list.append(bench_fold)
        #: ETF 层排序分面板（诊断用；末尾 25 个交易日裁掉，标签窗口不许越年）
        diag = diag_by_fold[fid]
        rank_panel = pd.DataFrame(
            {pd.Timestamp(d): g.set_index("code")["final_score"] for d, g in diag.groupby("date")},
        ).T
        rank_panel.index = pd.DatetimeIndex(rank_panel.index)
        rank_panel = rank_panel.loc[(rank_panel.index >= vs) & (rank_panel.index <= ve)]
        keep = [d for d in rank_panel.index
                if pd.Timestamp(d) in set(R.val_score_dates_without_label_leak(
                    list(rank_panel.index), valid_end=str(spec.valid_end)))]
        rank_panel = rank_panel.loc[keep]
        rank_panels.append(rank_panel)
        mfold = ME.summarize(nav, bench_fold, bt.get("turnover_by_date"),
                             commission=float(C2.COMMISSION), slippage=float(C2.SLIPPAGE),
                             periods_per_year=250)
        ic_fold = AT.etf_rank_ic(rank_panel, fwd20) if len(rank_panel) else {"ic": None}
        n_hold = [len(v) for d, v in targets.items() if vs <= pd.Timestamp(d) <= ve]
        cum = (float(nav.iloc[-1]) / float(nav.iloc[0]) - 1.0) if len(nav) > 1 else None
        row = {
            "mode": mode, "lambda": lam, "fold_id": fid, "year": str(spec.valid_start)[:4],
            "annualized_return": mfold["annualized_return"],
            "cum_return": cum,
            "max_drawdown": mfold["max_drawdown"],
            "sharpe": mfold["sharpe"],
            "annualized_turnover": mfold["annualized_turnover"],
            "annualized_turnover_one_way": C2.one_way_turnover(mfold["annualized_turnover"]),
            "total_turnover": mfold["total_turnover"],
            "total_cost_drag": mfold["total_cost_drag"],
            "excess_vs_benchmark": mfold.get("excess_vs_benchmark"),
            "etf_rank_ic": ic_fold.get("ic"),
            "etf_rank_icir": ic_fold.get("icir"),
            "etf_rank_ic_t": ic_fold.get("t_stat"),
            "etf_rank_ic_n": ic_fold.get("n_cross_sections"),
            "n_rebalances": int(len(targets)),
            "n_oos_days": int(len(nav)),
            "mean_holdings": (float(sum(n_hold)) / len(n_hold)) if n_hold else None,
            "min_holdings": int(min(n_hold)) if n_hold else None,
            "max_holdings": int(max(n_hold)) if n_hold else None,
        }
        per_fold.append(row)
        fold_ic.append({
            "mode": mode, "lambda": lam, "scope": f"fold{fid}", "fold_id": fid,
            "year": str(spec.valid_start)[:4],
            "ic": ic_fold.get("ic"), "icir": ic_fold.get("icir"),
            "t_stat": ic_fold.get("t_stat"),
            "n_cross_sections": ic_fold.get("n_cross_sections"),
            "mean_names": ic_fold.get("mean_names"),
        })

    rets = pd.concat([n.pct_change().dropna() for n in nav_list])
    nav_oos = (1.0 + rets).cumprod()
    nav_oos.index = pd.DatetimeIndex(nav_oos.index)
    bench_oos = None
    if bench_list and len(bench_list) == len(nav_list):
        brets = pd.concat([b.pct_change().dropna() for b in bench_list])
        bench_oos = (1.0 + brets).cumprod()
        bench_oos.index = pd.DatetimeIndex(bench_oos.index)
    to_series = pd.Series(turn_map, dtype="float64").sort_index()
    m = ME.summarize(nav_oos, bench_oos, to_series,
                     commission=float(C2.COMMISSION), slippage=float(C2.SLIPPAGE),
                     periods_per_year=250)
    panel = pd.concat(rank_panels) if rank_panels else pd.DataFrame()
    ic = AT.etf_rank_ic(panel, fwd20) if len(panel) else {"ic": None}
    fold_ic.append({
        "mode": mode, "lambda": lam, "scope": "OOS", "fold_id": None, "year": "2019-2023",
        "ic": ic.get("ic"), "icir": ic.get("icir"), "t_stat": ic.get("t_stat"),
        "n_cross_sections": ic.get("n_cross_sections"),
        "mean_names": ic.get("mean_names"),
    })
    hold_counts: list[int] = []
    for fid in fold_ids:
        spec = fold_specs[fid]
        vs = pd.Timestamp(spec.valid_start)
        ve = pd.Timestamp(spec.valid_end)
        hold_counts += [len(v) for d, v in targets_by_fold[fid].items()
                        if vs <= pd.Timestamp(d) <= ve]
    return {
        "arm": arm_name, "mode": mode, "lambda": lam,
        "annualized_return": m.get("annualized_return"),
        "max_drawdown": m.get("max_drawdown"),
        "sharpe": m.get("sharpe"),
        "calmar": m.get("calmar"),
        "annualized_turnover": m.get("annualized_turnover"),
        "annualized_turnover_one_way": C2.one_way_turnover(m.get("annualized_turnover")),
        "total_turnover": m.get("total_turnover"),
        "total_cost_drag": m.get("total_cost_drag"),
        "excess_vs_benchmark": m.get("excess_vs_benchmark"),
        "etf_rank_ic": ic.get("ic"),
        "etf_rank_icir": ic.get("icir"),
        "etf_rank_ic_t": ic.get("t_stat"),
        "etf_rank_ic_n": ic.get("n_cross_sections"),
        "n_oos_days": int(len(nav_oos)),
        "mean_holdings": (float(sum(hold_counts)) / len(hold_counts)) if hold_counts else None,
        "min_holdings": int(min(hold_counts)) if hold_counts else None,
        "max_holdings": int(max(hold_counts)) if hold_counts else None,
        "per_fold": per_fold,
        "fold_ic": fold_ic,
        "_nav": nav_oos,
        "_bench": bench_oos,
    }


# ----------------------------------------------------------------- λ=0 硬自证
def regression_check(res: dict, per_fold_rows: list[dict]) -> dict:
    """🔴 **λ=0 硬自证**：逐项比对 V2 冻结件基准 ⇒ 返回差值明细（由调用方决定是否 raise）。"""
    diffs: dict[str, float | None] = {}
    for key, want in BASELINE.items():
        got = res.get(key)
        diffs[key] = (None if got is None else float(got) - float(want))
    max_abs = max((abs(v) for v in diffs.values() if v is not None), default=0.0)
    fold_diffs: dict[str, float | None] = {}
    for row in per_fold_rows:
        fid = int(row["fold_id"])
        want = BASELINE_PER_FOLD.get(fid, {})
        for key, wv in want.items():
            got = row.get(key)
            delta = (None if got is None else float(got) - float(wv))
            fold_diffs[f"fold{fid}.{key}"] = delta
    fold_max = max((abs(v) for v in fold_diffs.values() if v is not None), default=0.0)
    return {
        "oos_diffs": diffs,
        "oos_max_abs_diff": float(max_abs),
        "per_fold_diffs": fold_diffs,
        "per_fold_max_abs_diff": float(fold_max),
        "tolerance": float(BASELINE_TOL),
        "passed": bool(max_abs <= BASELINE_TOL and fold_max <= BASELINE_TOL),
        "bitwise_identical": bool(max_abs == 0.0 and fold_max == 0.0),
    }


# ----------------------------------------------------------------- 验收线
def evaluate_acceptance(arms: list[dict], per_fold_rows: list[dict]) -> dict:
    """🔴 逐条判定三条验收线（① RankIC / ② 2023 痛点年 / ③ λ 区间平滑稳定）。"""
    pain: dict[tuple[str, float], dict] = {}
    for row in per_fold_rows:
        if int(row["fold_id"]) == PAIN_YEAR_FOLD:
            pain[(str(row["mode"]), float(row["lambda"]))] = row

    per_arm: list[dict] = []
    #: 🔴 排序：先按 λ 再按模式（= 一条 λ 曲线；λ=0 在最前）
    for arm in sorted(arms, key=lambda a: (float(a["lambda"]), str(a["mode"]))):
        p = pain.get((str(arm["mode"]), float(arm["lambda"])), {})
        ic = arm.get("etf_rank_ic")
        tstat = arm.get("etf_rank_ic_t")
        ret23 = p.get("annualized_return")
        turn23 = p.get("annualized_turnover")
        c1 = bool(ic is not None and tstat is not None
                  and float(ic) >= TARGET_RANK_IC and float(tstat) > TARGET_T_STAT)
        c2 = bool(ret23 is not None and turn23 is not None
                  and float(ret23) >= TARGET_2023_RETURN
                  and float(turn23) < float(PAIN_YEAR_BASELINE["annualized_turnover"]))
        per_arm.append({
            "mode": arm["mode"], "lambda": arm["lambda"],
            "etf_rank_ic": ic, "etf_rank_ic_t": tstat,
            "etf_rank_ic_n": arm.get("etf_rank_ic_n"),
            "rank_ic_pass": c1,
            "ret_2023": ret23, "turnover_2023": turn23,
            "turnover_2023_one_way": p.get("annualized_turnover_one_way"),
            "pain_year_pass": c2,
            "annualized_return": arm.get("annualized_return"),
            "max_drawdown": arm.get("max_drawdown"),
            "sharpe": arm.get("sharpe"),
            "excess_vs_benchmark": arm.get("excess_vs_benchmark"),
            "annualized_turnover": arm.get("annualized_turnover"),
            "annualized_turnover_one_way": arm.get("annualized_turnover_one_way"),
        })

    stability: dict[str, dict] = {}
    for mode in sorted({str(a["mode"]) for a in arms}):
        rows = sorted([a for a in per_arm if a["mode"] == mode],
                      key=lambda r: float(r["lambda"]))
        lo, hi = STABILITY_LAMBDA_LO - 1e-9, STABILITY_LAMBDA_HI + 1e-9
        in_range = [r for r in rows if lo <= float(r["lambda"]) <= hi]
        steps: list[float] = []
        for prev, cur in zip(in_range, in_range[1:]):
            a, b = prev.get("annualized_return"), cur.get("annualized_return")
            if a is None or b is None:
                continue
            steps.append(abs(float(b) - float(a)))
        anns = [r.get("annualized_return") for r in in_range]
        anns_ok = [a for a in anns if a is not None]
        min_ann = min(anns_ok) if anns_ok else None
        max_step = max(steps) if steps else None
        passed = bool(
            in_range
            and len(anns_ok) == len(in_range)
            and min_ann is not None and float(min_ann) > STABILITY_MIN_ANNUALIZED
            and (max_step is None or float(max_step) <= STABILITY_MAX_STEP)
        )
        stability[mode] = {
            "lambdas": [r["lambda"] for r in in_range],
            "annualized_returns": anns,
            "min_annualized": min_ann,
            "max_step": max_step,
            "n_points": len(in_range),
            "passed": passed,
            "rule": (f"λ∈[{STABILITY_LAMBDA_LO},{STABILITY_LAMBDA_HI}]：年化 > "
                     f"{STABILITY_MIN_ANNUALIZED} 且 相邻λ年化跳变 ≤ {STABILITY_MAX_STEP}"),
        }
    return {"per_arm": per_arm, "stability": stability,
            "pain_year_available": bool(pain),
            "targets": {"rank_ic": TARGET_RANK_IC, "t_stat": TARGET_T_STAT,
                        "pain_year_return": TARGET_2023_RETURN}}


# ----------------------------------------------------------------- 报告
def write_report(
    path: Path,
    *,
    meta: dict,
    self_check: dict,
    arms: list[dict],
    per_fold_rows: list[dict],
    ic_rows: list[dict],
    acceptance: dict,
) -> Path:
    """🔴 写 ``route_a_report.md``（含三条验收线的**逐条判定**）。"""
    lines: list[str] = []
    add = lines.append
    add("# V4 路线 A（E 层外挂抗平滑因子）· 五折滚动前推 OOS 评估报告")
    add("")
    add(f"- 生成时间：{meta['generated_at']}")
    add(f"- 产物目录：`{meta['out_dir']}`")
    add(f"- 行情面板：`{meta['panel_csv']}`")
    add(f"- 因子面板：`{meta['factor_csv']}`（因子 = `{meta['factor_name']}`）")
    add(f"- 折：{meta['folds']}｜模式：{meta['modes']}｜λ 网格：{meta['lambda_grid']}")
    add(f"- 成本：佣金 {C2.COMMISSION} + 滑点 {C2.SLIPPAGE}（单边）｜`periods_per_year=250`")
    add("")

    add("## 0. λ=0 硬自证（fail-closed）")
    add("")
    if not self_check.get("comparable", True):
        add(f"🔴 **折不全（{self_check.get('folds')}）⇒ 与 5 折 OOS 冻结基准不可比** ⇒ "
            f"本次**未做**逐位自证（自证只对 5 折整跑有效）。")
    elif self_check.get("skipped"):
        add("🔴 **本次运行带 `--skip-regression` ⇒ 自证未作为停止条件**（差值仍记录在 "
            "`summary.json` ⇒ 不许把本报告当结论用）。")
    elif self_check.get("passed"):
        add(f"✅ **λ=0 臂与 V2 冻结件冠军臂逐项对上**：OOS `max|Δ| = "
            f"{self_check['oos_max_abs_diff']:.3e}`、逐折 `max|Δ| = "
            f"{self_check['per_fold_max_abs_diff']:.3e}`（判据 ≤ {BASELINE_TOL}；"
            f"逐位一致 = {self_check.get('bitwise_identical')}）。")
    else:
        add(f"🔴 **对不上**：OOS `max|Δ| = {self_check.get('oos_max_abs_diff')}` ⇒ 口径漂移。")
    add("")
    add("| 指标 | 冻结件基准 | 本次 λ=0 | Δ |")
    add("| --- | --- | --- | --- |")
    lam0 = next((a for a in arms if a["mode"] == "convex" and float(a["lambda"]) == 0.0), None)
    if lam0 is None:
        lam0 = next((a for a in arms if float(a["lambda"]) == 0.0), None)
    for key, want in BASELINE.items():
        got = lam0.get(key) if lam0 else None
        delta = (self_check.get("oos_diffs") or {}).get(key)
        add(f"| {key} | {_fmt(want)} | {_fmt(got)} | {_fmt(delta)} |")
    add("")

    add("## 1. OOS 网格总表（2019–2023 拼接）")
    add("")
    add("| 模式 | λ | 年化 | 回撤 | Sharpe | 超额 | RankIC | IC t | IC n "
        "| 换手(双边) | 换手(单边) |")
    add("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for arm in sorted(arms, key=lambda a: (float(a["lambda"]), str(a["mode"]))):
        add(f"| {arm['mode']} | {arm['lambda']} | {_pct(arm.get('annualized_return'))} | "
            f"{_pct(arm.get('max_drawdown'))} | {_fmt(arm.get('sharpe'))} | "
            f"{_pct(arm.get('excess_vs_benchmark'))} | {_fmt(arm.get('etf_rank_ic'))} | "
            f"{_fmt(arm.get('etf_rank_ic_t'))} | {arm.get('etf_rank_ic_n')} | "
            f"{_fmt(arm.get('annualized_turnover'))} | "
            f"{_fmt(arm.get('annualized_turnover_one_way'))} |")
    add("")

    add("## 2. 验收线逐条判定")
    add("")
    add("### ① E 层 20 日 RankIC ≥ 0.06 且 t > 1.80（基线 0.0488 / t=0.795）")
    add("")
    add("| 模式 | λ | RankIC | t 值 | 截面数 | 判定 |")
    add("| --- | --- | --- | --- | --- | --- |")
    for row in acceptance["per_arm"]:
        add(f"| {row['mode']} | {row['lambda']} | {_fmt(row['etf_rank_ic'])} | "
            f"{_fmt(row['etf_rank_ic_t'])} | {row.get('etf_rank_ic_n')} | "
            f"{'✅ 通过' if row['rank_ic_pass'] else '❌ 未通过'} |")
    add("")
    add("### ② 2023 痛点年亏损收窄到 −10% 以内且换手下降"
        f"（基线 {_pct(PAIN_YEAR_BASELINE['annualized_return'])} / 双边 "
        f"{_fmt(PAIN_YEAR_BASELINE['annualized_turnover'])}×）")
    add("")
    if not acceptance.get("pain_year_available", True):
        add(f"🔴 **本次折集里没有痛点年（折 {PAIN_YEAR_FOLD} = 2023）⇒ 本条无法判定**。")
        add("")
    add("| 模式 | λ | 2023 年化 | 2023 换手(双边) | 2023 换手(单边) | 判定 |")
    add("| --- | --- | --- | --- | --- | --- |")
    for row in acceptance["per_arm"]:
        add(f"| {row['mode']} | {row['lambda']} | {_pct(row['ret_2023'])} | "
            f"{_fmt(row['turnover_2023'])} | {_fmt(row['turnover_2023_one_way'])} | "
            f"{'✅ 通过' if row['pain_year_pass'] else '❌ 未通过'} |")
    add("")
    add("### ③ λ ∈ [0.2, 0.5] 区间表现平滑稳定（无悬崖式塌陷）")
    add("")
    for mode, st in acceptance["stability"].items():
        add(f"- **{mode}**：λ = {st['lambdas']}｜年化 = "
            f"{[_pct(a) for a in st['annualized_returns']]}｜最小年化 = "
            f"{_pct(st['min_annualized'])}｜相邻 λ 最大跳变 = {_fmt(st['max_step'])}"
            f" ⇒ {'✅ 通过' if st['passed'] else '❌ 未通过'}")
        add(f"  - 判据（自定义并披露）：{st['rule']}")
    add("")

    add("## 3. 分折明细")
    add("")
    add("| 模式 | λ | 折 | 年 | 年化 | 回撤 | Sharpe | 超额 | 换手(双边) "
        "| 换手(单边) | RankIC | IC t |")
    add("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in sorted(per_fold_rows,
                      key=lambda r: (float(r["lambda"]), str(r["mode"]), int(r["fold_id"]))):
        add(f"| {row['mode']} | {row['lambda']} | {row['fold_id']} | {row['year']} | "
            f"{_pct(row.get('annualized_return'))} | {_pct(row.get('max_drawdown'))} | "
            f"{_fmt(row.get('sharpe'))} | {_pct(row.get('excess_vs_benchmark'))} | "
            f"{_fmt(row.get('annualized_turnover'))} | "
            f"{_fmt(row.get('annualized_turnover_one_way'))} | "
            f"{_fmt(row.get('etf_rank_ic'))} | {_fmt(row.get('etf_rank_ic_t'))} |")
    add("")

    add("## 4. 口径与披露")
    add("")
    for item in C4.DISCLOSURE:
        add(f"- {item}")
    add(f"- 🔴 **λ=0 自证容差** = {BASELINE_TOL}（判据 `max|Δ| ≤ 容差`；"
        f"逐位一致 = {self_check.get('bitwise_identical')}）。")
    add(f"- 🔴 **验收③的判据是本探针自定义的**（用户文档没给数）："
        f"{STABILITY_LAMBDA_LO} ≤ λ ≤ {STABILITY_LAMBDA_HI} 区间内年化 > "
        f"{STABILITY_MIN_ANNUALIZED} 且相邻 λ 年化跳变 ≤ {STABILITY_MAX_STEP}。")
    add("- 🔴 **因子面板口径**：个股 PIT 因子已由 `v4/factors/build_panel.py` 用"
        "**与 `E=W×S` 同一份 W** 加权聚合到 ETF 层面；本探针只取 ETF 层面的截面 Z，"
        "**不二次加权**。")
    cov_txt = meta.get("factor_day_coverage")
    add(f"- 🔴 **因子覆盖率体检**：调仓日被因子面板覆盖 = "
        f"{'—' if cov_txt is None else f'{float(cov_txt):.1%}'}"
        f"（< 50% ⇒ 探针直接中止，防止 λ 曲线被静默压平成 λ=0）。")
    add("- 🔴 **拥挤度惩罚默认不扣**（`crowd_pct` 是每只 ETF 自身的 250 日分位，"
        "与截面 Z 不同量纲；面板侧 `build_panel.py` 自己也只算不扣）。")
    add("")
    add("## 5. 复现命令")
    add("")
    add("```bash")
    add("cd /tmp/pycharm_project_3b68a403")
    add("~/anaconda3/envs/ql/bin/python manu/tools/v4_route_a_probe.py \\")
    add(f"    --out-dir {meta['out_dir']}")
    add("```")
    add("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ----------------------------------------------------------------- CLI
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="V4 路线 A（E 层外挂抗平滑因子）· 五折滚动前推 OOS 评估探针")
    ap.add_argument("--lambda-grid", default="",
                    help=f"λ 网格（逗号分隔；默认 = config_v4.LAMBDA_GRID = "
                         f"{list(C4.LAMBDA_GRID)}）")
    ap.add_argument("--modes", default="",
                    help=f"融合模式（逗号分隔；默认 = config_v4.FUSION_MODES = "
                         f"{list(C4.FUSION_MODES)}；主模式 convex，additive 作稳健性对照）")
    ap.add_argument("--folds", default="",
                    help=f"折号（逗号分隔；默认 = {list(FOLD_IDS)}）。"
                         f"🔴 折不全时 **λ=0 逐位自证不可比**（会跳过比对并显著标注）")
    ap.add_argument("--out-dir", default="",
                    help=f"产物目录（默认 = {C4.RESULTS_ROOT}/route_a）")
    ap.add_argument("--factor-csv", default="",
                    help=f"因子面板（默认 = config_v4.ETF_FACTOR_CSV = {C4.ETF_FACTOR_CSV}）")
    ap.add_argument("--factor-name", default="panel",
                    help="用哪个因子：panel（默认；读面板权威综合分 composite_z，"
                         "**已含拥挤度惩罚**）/ "
                         "composite（探针自己按等权平均重算，**不含**拥挤度惩罚 ⇒ 仅作对照）/ "
                         "单因子名（如 val_score）")
    ap.add_argument("--min-factor-coverage", type=float, default=0.0,
                    help="因子面板权重覆盖率下限（低于它 ⇒ 该 (日, ETF) 因子记 NaN；"
                         "默认 0 = 不屏蔽）")
    ap.add_argument("--crowding-penalty", choices=["off", "on"], default="off",
                    help="是否把 crowd_penalty 扣进综合分（默认 off；"
                         "量纲不同纲 ⇒ 谨慎开）")
    ap.add_argument("--panel-csv", default="",
                    help="行情面板（默认 = config_v4.ETF_PRICES_EXT_CSV = "
                         f"{C4.ETF_PRICES_EXT_CSV}）")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不跑不写")
    ap.add_argument("--skip-regression", action="store_true",
                    help="🔴 **调试用**：λ=0 逐位自证不再作为停止条件（仍会跑并记录差值）")
    ap.add_argument("--scores-template", default="",
                    help="🔴 **S 层分数来源模板**（可含 ``{fid}`` 占位；默认空 = 读 V2 冻结件 "
                         "``stock_scores_v2_wf{fid}_ablate_roc5.csv``）。"
                         "**用途**：路线 B 的 E 层口径 —— 把 ``λ=0`` 的一臂换成"
                         "「路线 B 某臂（S 层并入 V4 因子后重训）的逐折分数」⇒ "
                         "同一套 E=W×S 口径下算出该臂的 ETF 20 日 RankIC。"
                         "例：``--scores-template "
                         "/mnt/data/siping/runs/etf_rotation_results/v4/route_b/"
                         "stock_scores_v4_wf{fid}_exp.csv``")
    return ap.parse_args(argv)


# ----------------------------------------------------------------- 主流程
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    lambdas = ([float(x) for x in args.lambda_grid.split(",") if x.strip()]
               if args.lambda_grid else [float(x) for x in C4.LAMBDA_GRID])
    modes = ([m.strip() for m in args.modes.split(",") if m.strip()]
             if args.modes else [str(m) for m in C4.FUSION_MODES])
    for m in modes:
        if m not in C4.FUSION_MODES:
            raise SystemExit(f"🔴 未知融合模式 {m!r}（合法 = {list(C4.FUSION_MODES)}）")
    #: 🔴 **λ=0 一定要有一臂**（硬自证必需）⇒ 用户网格里没 0 就补一臂 0
    arm_lambdas = sorted({float(x) for x in lambdas} | {0.0})
    fold_ids = (tuple(int(f) for f in args.folds.split(",") if f.strip())
                if args.folds else FOLD_IDS)
    for fid in fold_ids:
        if fid not in FOLD_IDS:
            raise SystemExit(f"🔴 未知折号 {fid}（合法 = {list(FOLD_IDS)}）")

    out_dir = Path(args.out_dir or (Path(C4.RESULTS_ROOT) / "route_a"))
    _assert_out_dir(out_dir)
    panel_csv = args.panel_csv or str(C4.ETF_PRICES_EXT_CSV)
    factor_csv = args.factor_csv or str(C4.ETF_FACTOR_CSV)

    _log(f"产物目录：{out_dir}")
    _log(f"模式：{modes}｜λ 网格：{lambdas}｜折：{list(fold_ids)}")
    _log(f"行情面板：{panel_csv}")
    _log(f"因子面板：{factor_csv}（因子 = {args.factor_name}｜"
         f"拥挤度惩罚 = {args.crowding_penalty}｜覆盖率下限 = {args.min_factor_coverage}）")

    if args.dry_run:
        fold_desc = []
        for fid in fold_ids:
            spec = SP.assert_fold_only(fid)
            fold_desc.append(f"{fid}:{spec.valid_start}~{spec.valid_end}")
        _log("🔴 --dry-run ⇒ 只列计划，不跑不写：")
        _log(f"   折定义 = {fold_desc}")
        _log(f"   λ 网格 = {arm_lambdas}｜模式 = {modes}")
        _log(f"   臂数 = {len(modes) * len(arm_lambdas)}｜产物 = per_fold.csv / oos_grid_v4.csv / "
             f"rank_ic.csv / oos_nav_<mode>_lam<lam>.csv / summary.json / route_a_report.md")
        _log(f"   落点 = {out_dir}（守卫：只许在 {C4.RESULTS_ROOT} 之下）")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)

    #: ---- 折定义 + 信号栅格（交易日历只读，不联网）----
    fold_specs = {fid: SP.assert_fold_only(fid) for fid in fold_ids}
    cal = [pd.Timestamp(d) for d in SP.trading_calendar(start=C2.START_TIME, end=C2.TEST[1])]
    global_grid = list(cal[:: int(C2.SIGNAL_STRIDE_N_DAYS)])
    grid_pos = {pd.Timestamp(d): i for i, d in enumerate(global_grid)}
    stride = int(C2.rebalance_signal_stride_for(int(C2.WALK_FORWARD_CADENCE)))
    _log(f"折 = {list(fold_ids)}｜信号栅格 = {len(global_grid)} 个"
         f"（步长 {C2.SIGNAL_STRIDE_N_DAYS}）｜调仓步长 = {stride}")

    #: ---- 行情面板（**必须与模板同一份**：2018-01-02 起）----
    prices_long = EL4.load_etf_prices(panel_csv)
    close = prices_long.pivot_table(index="date", columns="code", values="close", aggfunc="last")
    amount = prices_long.pivot_table(index="date", columns="code", values="amount", aggfunc="last")
    close, amount = close.sort_index(), amount.sort_index()
    _log(f"行情面板：{close.shape}，{close.index[0].date()} ~ {close.index[-1].date()}")
    feats = EL4.compute_features(close, amount)
    bench_full = R._benchmark_nav(close)
    fwd20 = AT.etf_forward_return_panel(close, horizon=20)
    hold_frame = CON.read_holdings_frame()
    names: dict[str, str] = {}
    if "etf_name" in hold_frame.columns:
        for _c, _g in hold_frame.groupby("etf_code", sort=True):
            names[str(_c)] = str(_g["etf_name"].iloc[0])

    #: ---- 成分权重 W（🔴 与 E=W×S 同一份；单快照 ⇒ 前视偏差，必须披露）----
    snapshot = CON.load_holdings()
    holdings = CON.snapshot_frame(snapshot)
    weights = EL4.build_weight_map(holdings)
    tradable = R.build_etf_tradable_maps()[0]
    _log(f"成分权重：快照日 {snapshot.snapshot_date}｜ETF 数 = {len(weights)}")

    #: ---- 逐折：信号日 + 冻结分数（同一折只读一次，所有臂共用）----
    signals: dict[int, list[pd.Timestamp]] = {}
    scores_by_fold: dict[int, pd.DataFrame] = {}
    for fid in fold_ids:
        spec = fold_specs[fid]
        warmup_start = SP.trading_days_before(
            SP._d(spec.valid_start), WARMUP_DAYS).isoformat()
        signal, rebal = fold_signal_days(spec, stride, warmup_start, global_grid,
                                         grid_pos, pd.Timestamp(close.index[0]))
        if args.scores_template:
            scores_csv = Path(str(args.scores_template).format(fid=fid))
        else:
            scores_csv = FROZEN_DIR / f"stock_scores_v2_wf{fid}_ablate_roc5.csv"
        if not scores_csv.exists():
            raise FileNotFoundError(f"🔴 冻结件分数不存在：{scores_csv}")
        scores = pd.read_csv(scores_csv, dtype={"instrument": str})
        scores["date"] = pd.to_datetime(scores["date"])
        signals[fid] = signal
        scores_by_fold[fid] = scores
        _log(f"  折 {fid}（{spec.valid_start}~{spec.valid_end}）："
             f"信号日 {len(signal)} 个｜调仓日 {len(rebal)} 个｜分数 {len(scores)} 行")

    #: ---- 因子面板（λ>0 才需要；λ=0 时 V4 层完全不碰它）----
    need_factor = any(abs(lam) > 0.0 for lam in lambdas)
    factor_panel: pd.DataFrame | None = None
    factor_meta: dict[str, Any] = {"loaded": False}
    if need_factor:
        factor_panel, factor_meta = load_factor_panel(
            factor_csv, args.factor_name,
            min_coverage=float(args.min_factor_coverage),
            apply_crowding=(str(args.crowding_penalty).lower() == "on"),
        )
        factor_meta["loaded"] = True
        _log(f"因子面板：{factor_meta['path']}｜Z 列 = {factor_meta['z_col']}"
             f"｜基因子 = {factor_meta['base_factors_used']}"
             f"｜日期 {factor_meta['panel_start']} ~ {factor_meta['panel_end']}"
             f"｜非空格 = {factor_meta['n_panel_cells']}")
        #: 🔴 **因子覆盖体检**（防「λ 曲线被静默压平成 λ=0」）：
        #:    调仓日若不在因子面板里 ⇒ V4 层那天的 z_factor 全 0 ⇒ 该天等价于 λ=0
        #:    ⇒ 曲线看着「没效果」其实是「没喂进去」⇒ 必须先查清楚。
        rebal_days: set[pd.Timestamp] = set()
        for fid in fold_ids:
            days = sorted({pd.Timestamp(d).normalize() for d in signals[fid]})[::stride]
            rebal_days.update(days)
        hit = sum(1 for d in rebal_days if d in factor_panel.index)
        ratio = (hit / len(rebal_days)) if rebal_days else 0.0
        codes_hit = len(set(factor_panel.columns) & set(close.columns))
        factor_meta["n_rebalance_days"] = int(len(rebal_days))
        factor_meta["n_rebalance_days_with_factor"] = int(hit)
        factor_meta["rebalance_day_coverage"] = float(ratio)
        factor_meta["n_codes_in_panel"] = int(len(factor_panel.columns))
        factor_meta["n_codes_matched_with_price_panel"] = int(codes_hit)
        _log(f"因子覆盖：调仓日 {hit}/{len(rebal_days)}（{ratio:.1%}）"
             f"｜面板 ETF 代码命中行情面板 {codes_hit}/{len(factor_panel.columns)}")
        if ratio < 0.5:
            raise RuntimeError(
                f"🔴 因子面板只覆盖 {ratio:.1%} 的调仓日（< 50%）⇒ λ>0 的臂会被静默"
                f"压平成 λ=0 ⇒ 中止（先查因子面板的日期区间）")

    #: ---- 逐臂：建 targets → 回测 → 指标 ----
    if 0.0 not in {float(x) for x in lambdas}:
        _log("🔴 λ 网格里没有 0 ⇒ **补一臂 λ=0**（硬自证必需）")
    #: 🔴 **λ=0 的模式**：优先 convex（= 主模式）；只有 additive 时退到 additive
    zero_mode = "convex" if "convex" in modes else modes[0]
    arms: list[dict] = []
    per_fold_rows: list[dict] = []
    ic_rows: list[dict] = []
    nav_rows_by_arm: dict[str, list[dict]] = {}

    def _run_one_arm(mode: str, lam: float) -> dict:
        """建 targets → 回测 → 指标（**一臂**）。"""
        arm_name = f"{mode}_lam{lam}"
        t_by_fold: dict[int, dict] = {}
        diag_by_fold: dict[int, pd.DataFrame] = {}
        for fid in fold_ids:
            targets, diag = build_targets_v4(
                scores=scores_by_fold[fid], weights=weights, feats=feats, close=close,
                names=names, dates=signals[fid], params=CHAMPION,
                factor_panel=factor_panel, factor_weight=float(lam), fusion_mode=mode,
                tradable=tradable,
            )
            if not targets:
                raise RuntimeError(f"🔴 折 {fid}（{arm_name}）：无 targets ⇒ 口径漂移")
            t_by_fold[fid] = targets
            diag_by_fold[fid] = diag
        res = run_arm(arm_name, t_by_fold, close, bench_full, fwd20, fold_specs,
                      diag_by_fold, fold_ids, mode=mode, lam=float(lam))
        arms.append(res)
        per_fold_rows.extend(res["per_fold"])
        ic_rows.extend(res["fold_ic"])
        nav = res["_nav"]
        nav_rows = [{"date": str(d.date()), "nav": float(v)} for d, v in nav.items()]
        if res.get("_bench") is not None:
            bench = res["_bench"]
            for row in nav_rows:
                key = pd.Timestamp(row["date"])
                row["benchmark_nav"] = (float(bench.loc[key])
                                        if key in bench.index else None)
        nav_rows_by_arm[arm_name] = nav_rows
        _log(f"  {arm_name}：年化 {_pct(res['annualized_return'])}"
             f"｜回撤 {_pct(res['max_drawdown'])}｜Sharpe {_fmt(res['sharpe'])}"
             f"｜超额 {_pct(res['excess_vs_benchmark'])}"
             f"｜RankIC {_fmt(res['etf_rank_ic'])}（t={_fmt(res['etf_rank_ic_t'])}）"
             f"｜换手(双边) {_fmt(res['annualized_turnover'])}"
             f"｜持仓 {_fmt(res['mean_holdings'])}")
        return res

    #: ---- 第一步：λ=0 臂（**硬自证**）⇒ 对不上立刻停（省机时 + 不产出结论产物）----
    lam0 = _run_one_arm(zero_mode, 0.0)
    lam0_rows = [r for r in per_fold_rows
                 if r["mode"] == lam0["mode"] and float(r["lambda"]) == 0.0]
    self_check = regression_check(lam0, lam0_rows)
    self_check["skipped"] = bool(args.skip_regression)
    self_check["folds"] = list(fold_ids)
    self_check["comparable"] = bool(tuple(fold_ids) == tuple(FOLD_IDS))
    if not self_check["comparable"]:
        self_check["passed"] = False
        self_check["note"] = ("🔴 折不全 ⇒ 与 5 折 OOS 冻结基准不可比 ⇒ 跳过逐位自证")
        _log(f"🔴 折 = {list(fold_ids)}（≠ 5 折）⇒ 与冻结基准不可比 ⇒ 跳过逐位自证")
    elif self_check["passed"]:
        _log(f"✅ λ=0 逐位自证通过：OOS max|Δ| = {self_check['oos_max_abs_diff']:.3e}"
             f"｜逐折 max|Δ| = {self_check['per_fold_max_abs_diff']:.3e}"
             f"（逐位一致 = {self_check['bitwise_identical']}）")
    else:
        _log(f"🔴🔴 λ=0 与冻结基准**对不上**：OOS max|Δ| = {self_check['oos_max_abs_diff']:.3e}"
             f"｜逐折 max|Δ| = {self_check['per_fold_max_abs_diff']:.3e}")
        _log(f"    差值明细：{ {k: _fmt(v) for k, v in self_check['oos_diffs'].items()} }")
        if not args.skip_regression:
            _log("🔴🔴 **口径漂移 ⇒ 立刻停止，不许继续跑实验**（如需调试请显式加 "
                 "--skip-regression，但结论不许用）")
            raise RuntimeError(
                "🔴🔴 λ=0 臂与 V2 冻结件基准**对不上**（口径漂移）⇒ 中止："
                f"OOS max|Δ| = {self_check['oos_max_abs_diff']:.3e}、"
                f"逐折 max|Δ| = {self_check['per_fold_max_abs_diff']:.3e}")

    #: ---- 第二步：其余臂（λ>0 / 另一模式）----
    for mode in modes:
        for lam in arm_lambdas:
            if mode == zero_mode and float(lam) == 0.0:
                continue
            _run_one_arm(mode, float(lam))

    #: ---- 落 OOS NAV（**自证通过之后**才写 ⇒ 失败不留半成品结论）----
    for arm_name, nav_rows in nav_rows_by_arm.items():
        _write_csv(out_dir / f"oos_nav_{arm_name}.csv", nav_rows)

    #: ---- 验收线 ----
    acceptance = evaluate_acceptance(arms, per_fold_rows)

    #: ---- 落盘 ----
    arm_rows = []
    #: 🔴 排序：先按 λ 再按模式（读起来 = 一条 λ 曲线；λ=0 在最前）
    for arm in sorted(arms, key=lambda a: (float(a["lambda"]), str(a["mode"]))):
        arm_rows.append({
            "mode": arm["mode"], "lambda": arm["lambda"],
            "annualized_return": arm["annualized_return"],
            "max_drawdown": arm["max_drawdown"],
            "sharpe": arm["sharpe"],
            "calmar": arm["calmar"],
            "excess_vs_benchmark": arm["excess_vs_benchmark"],
            "annualized_turnover": arm["annualized_turnover"],
            "annualized_turnover_one_way": arm["annualized_turnover_one_way"],
            "total_turnover": arm["total_turnover"],
            "total_cost_drag": arm["total_cost_drag"],
            "etf_rank_ic": arm["etf_rank_ic"],
            "etf_rank_icir": arm["etf_rank_icir"],
            "etf_rank_ic_t": arm["etf_rank_ic_t"],
            "etf_rank_ic_n": arm["etf_rank_ic_n"],
            "n_oos_days": arm["n_oos_days"],
            "mean_holdings": arm["mean_holdings"],
            "min_holdings": arm["min_holdings"],
            "max_holdings": arm["max_holdings"],
        })
    _write_csv(out_dir / "oos_grid_v4.csv", arm_rows)
    _write_csv(out_dir / "per_fold.csv", per_fold_rows)
    _write_csv(out_dir / "rank_ic.csv", ic_rows)

    meta = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "out_dir": str(out_dir),
        "panel_csv": panel_csv,
        "factor_csv": factor_csv,
        "factor_name": str(args.factor_name),
        "factor_meta": factor_meta,
        "factor_day_coverage": factor_meta.get("rebalance_day_coverage"),
        "folds": list(fold_ids),
        "modes": modes,
        "lambda_grid": lambdas,
        "commission": float(C2.COMMISSION),
        "slippage": float(C2.SLIPPAGE),
        "periods_per_year": 250,
        "champion": CHAMPION,
        "frozen_dir": str(FROZEN_DIR),
        "skip_regression": bool(args.skip_regression),
    }
    (out_dir / "summary.json").write_text(
        json.dumps(_json_safe({
            "meta": meta,
            "baseline": BASELINE,
            "baseline_per_fold": BASELINE_PER_FOLD,
            "pain_year_baseline": PAIN_YEAR_BASELINE,
            "lambda0_self_check": self_check,
            "arms": arm_rows,
            "per_fold": per_fold_rows,
            "rank_ic": ic_rows,
            "acceptance": acceptance,
            "disclosure": list(C4.DISCLOSURE),
        }), ensure_ascii=False, indent=2), encoding="utf-8")
    write_report(out_dir / "route_a_report.md", meta=meta, self_check=self_check,
                 arms=arms, per_fold_rows=per_fold_rows, ic_rows=ic_rows,
                 acceptance=acceptance)
    _log(f"✅ 产物已落：{out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
