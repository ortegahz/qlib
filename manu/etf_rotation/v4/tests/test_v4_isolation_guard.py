"""🔴 V4 **守卫测试**（新分支三件套的最后一环）：隔离 + 三条 PIT 工程差异 + λ=0 逐位对拍。

**本文件钉死的判定**

| 组 | 判定 | 牙齿在哪 |
| --- | --- | --- |
| ① | **V2/V3 冻结件 md5 与磁盘一致**（清单 = ``v4/probes/v4_frozen_md5.json``） | 🔴 这就是「V4 没碰 V2/V3」的牙齿：谁改了 V2/V3 ⇒ 立刻转红 |
| ② | **V4 源码不 import V2/V3 的可执行模块**（AST 扫描） | 🔴 附**变异反证**（造一个坏 import 必须被抓住） |
| ③ | 🔴 **用户点名的三条 PIT 工程差异** | 见下 |
| ④ | **λ=0 ⇒ 与 V2 逐位一致**（合成数据，不读 /mnt/data、不训练） | 🔴 附**变异反证**（λ≠0 必须与 V2 不同 ⇒ 证明 ④ 有牙） |

**③ 三条 PIT 工程差异（用户点名，本轮最该有牙齿的地方）**

1. **时间戳对齐**：财报按 **公告日 ``NOTICE_DATE``** 向后 ffill，**禁用会计截止日
   ``REPORTDATE``** ⇒ ``pd.merge_asof(direction="backward")``
   ⇒ 测「**公告日在 t 之后 ⇒ t 时点看不见该值**」；
2. **截面归一化**：`PE`/`PB` **禁全市场 Z-Score**（会学成「永远买银行」）
   ⇒ 用**个股自身 3 年（750 交易日）历史分位数**
   ⇒ 测「**时间序列口径 ⇒ 不受其它股票影响**」（无横截面污染），
   并断言 ``factors/stock_factors.py`` **没有**把 ``cross_section_zscore`` 用在 PE/PB 上；
3. **缺失值与更新频率**：**保留 NaN** 交 LGBM 原生分桶、**禁全局均值填充**
   ⇒ 测 NaN 不被填掉。

🔴 本文件**只读**、**不联网**、**不读 /mnt/data**、**不训练**、**不碰** 2024 年起的单盲段。
🔴 **V2 一个字节都不许动**：与 V2 的对拍一律用 ``importlib.util.spec_from_file_location``
**按路径**加载 V2 模块（照抄 ``v3/tests/conftest.py::load_v2_module``）。
"""

from __future__ import annotations

import ast
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_V4_DIR = Path(__file__).resolve().parents[1]
if str(_V4_DIR) not in sys.path:
    sys.path.insert(0, str(_V4_DIR))

import config_v4 as C  # noqa: E402
import etf_layer_v4  # noqa: E402
from factors.pit import (  # noqa: E402
    cross_section_zscore,
    own_history_percentile,
    pit_align,
)

from conftest import _build_synthetic_market, load_v2_module, project_root  # noqa: E402

#: 🔴 **V1 冻结件**的模块名片段（V1 已被 ``v2/probes/v1_frozen_md5.json`` 锁死）
V1_BANNED = ("config", "backtest", "qlib_scores", "engine")
#: 🔴 **V2 的可执行模块**名（V2 ＝ 现役口径，**一年盲测中** ⇒ 只许只读，不许 import）
V2_BANNED = (
    "config_v2", "etf_layer", "backtest_v2", "metrics", "run_v2", "hyperopt",
    "evaluate", "report", "smoothing", "constituents", "liquidity", "attribution",
    "holdings_archive", "fetch_holdings_archive", "train_s", "labels", "features",
    "splits",
)
#: 🔴 **V3 的可执行模块**名（V3 ＝ 已终止 ⇒ 同样不许 import）
V3_BANNED = (
    "config_v3", "labels_v3", "model_v3", "neutralize_v3", "splits_v3",
    "rolling_v3", "train_s_v3", "evaluate_v3", "universe_v3",
)
#: 🔴 指向 V2/V3 目录的**路径字面量**（按路径 import 同样是违规）。
#:    【为什么动态拼接】与隔离探针 ``probe_v4_isolation.py`` **同款**写法 ——
#:    探针自身含这个字面量 ⇒ 必须动态拼，否则探针会把它自己判红。
_V2_PATH_MARK = "etf_rotation" + "/" + "v2"
_V3_PATH_MARK = "etf_rotation" + "/" + "v3"


# ----------------------------------------------------------------- 工具
def _md5(path: Path) -> str:
    return hashlib.md5(Path(path).read_bytes()).hexdigest()


def _manifest_path() -> Path:
    """V4 自己的冻结清单（V2 ＋ V3 ＋ V1 冻结清单）。"""
    return _V4_DIR / "probes" / "v4_frozen_md5.json"


def _v4_sources() -> list[Path]:
    """V4 包下的全部 ``.py``（**含 tests/** ⇒ 守卫自己也受守卫约束）。"""
    return sorted(_V4_DIR.rglob("*.py"))


def _imported_names(source: str) -> list[str]:
    """抽出源码里所有 import 到的名字（模块路径 + 被 import 的别名）。"""
    tree = ast.parse(source)
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.append(node.module)
            names.extend(alias.name for alias in node.names)
    return names


def _banned_imports(source: str) -> list[str]:
    """扫出一份源码里所有 import 到的 **V1/V2/V3 冻结件**名字。"""
    hits: list[str] = []
    for name in _imported_names(source):
        parts = name.split(".")
        if any(part in V1_BANNED for part in parts):
            hits.append(name)
        if "v2" in parts or name in V2_BANNED:
            hits.append(name)
        if "v3" in parts or name in V3_BANNED:
            hits.append(name)
    return hits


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
    """**代码里**的字符串字面量（排除 docstring —— 文档里提到旧分支路径不算违规）。"""
    docs = _docstring_nodes(tree)
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
    ]


def _function_source(path: Path, func_name: str) -> str:
    """抽出某个函数的源码片段（AST 定位 ⇒ 不受缩进/注释干扰）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            return ast.get_source_segment(path.read_text(encoding="utf-8"), node) or ""
    raise AssertionError(f"🔴 {path.name} 里找不到函数 {func_name}")


def _merge_asof_calls(tree: ast.AST) -> list[ast.Call]:
    """源码里所有 ``merge_asof`` 调用。"""
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = getattr(func, "attr", None) or getattr(func, "id", None)
        if name == "merge_asof":
            out.append(node)
    return out


def _kw(call: ast.Call, key: str):
    for kw in call.keywords:
        if kw.arg == key:
            return kw.value
    return None


# ================================================================ ① V2/V3 冻结件
class TestFrozenMd5:
    def test_清单可读且非空(self) -> None:
        manifest = json.loads(_manifest_path().read_text(encoding="utf-8"))
        assert manifest.get("files"), "🔴 V4 冻结件清单为空 ⇒ 判据失效"

    def test_每个冻结件的md5与磁盘一致(self) -> None:
        """🔴 **牙齿**：V2（现役，一年盲测）与 V3（已终止）都是**只读**的。

        谁改了它们 ⇒ 这条测试立刻转红（这正是「V4 没碰 V2/V3」的可执行证据）。
        """
        manifest = json.loads(_manifest_path().read_text(encoding="utf-8"))
        root = project_root()
        drift: list[str] = []
        for rel, expected in manifest["files"].items():
            target = root / rel
            if not target.is_file():
                drift.append(f"{rel}: 文件缺失")
                continue
            actual = _md5(target)
            if actual != expected:
                drift.append(f"{rel}: 期望 {expected}，实测 {actual}")
        assert not drift, (
            "🔴 V2/V3 冻结件被改动（V2 是**现役**口径，V4 绝不许就地改写）：\n  "
            + "\n  ".join(drift)
        )

    def test_冻结集覆盖V2与V3关键文件(self) -> None:
        manifest = json.loads(_manifest_path().read_text(encoding="utf-8"))
        names = {Path(rel).name for rel in manifest["files"]}
        for expected in ("config_v2.py", "labels.py", "features.py", "splits.py",
                         "etf_layer.py", "train_s.py", "backtest_v2.py", "metrics.py",
                         "run_v2.py"):
            assert expected in names, f"🔴 冻结清单缺 V2 的 {expected}"
        for expected in ("config_v3.py", "model.py", "neutralize.py", "splits.py",
                         "train_s.py", "universe.py"):
            assert expected in names, f"🔴 冻结清单缺 V3 的 {expected}"

    def test_冻结清单自身不被V4包改动(self) -> None:
        """🔴 清单文件本身也在冻结集里 ⇒ 「改清单来绕过体检」这条路也被堵死。"""
        manifest = json.loads(_manifest_path().read_text(encoding="utf-8"))
        rel = "manu/" + _V2_PATH_MARK + "/probes/v1_frozen_md5.json"
        assert rel in manifest["files"], "🔴 V1 冻结清单没被纳入 V4 的冻结集"
        assert _md5(project_root() / rel) == manifest["files"][rel]


# ================================================================ ② import 禁令
class TestNoCrossBranchImports:
    def test_V4源码不import_V2V3可执行模块(self) -> None:
        hits: list[str] = []
        for path in _v4_sources():
            found = _banned_imports(path.read_text(encoding="utf-8"))
            if found:
                hits.append(f"{path.relative_to(_V4_DIR)}: {found}")
        assert not hits, "🔴 V4 源码 import 了 V2/V3 的可执行模块：\n  " + "\n  ".join(hits)

    def test_变异反证_坏import必须被抓住(self) -> None:
        """🔴 造坏源码 ⇒ 扫描器**必须**报出来 ⇒ 证明上面那条判定有牙。"""
        bad = "import config_v2\nfrom manu.etf_rotation.v2 import etf_layer\n"
        hits = _banned_imports(bad)
        assert "config_v2" in hits
        assert "manu.etf_rotation.v2" in hits or "etf_layer" in hits

    def test_变异反证_相对import的根config也要被抓住(self) -> None:
        bad = "from . import config\n"
        assert _banned_imports(bad), "🔴 相对 import 的根 config 没被抓住 ⇒ 扫描器有洞"

    def test_变异反证_V3的模块也要被抓住(self) -> None:
        bad = "import config_v3\nfrom v3 import model\n"
        hits = _banned_imports(bad)
        assert "config_v3" in hits
        assert "v3" in hits

    def test_正常源码不得误报(self) -> None:
        ok = ("import config_v4 as C\nimport etf_layer_v4\n"
              "from factors.pit import own_history_percentile\n"
              "import numpy as np\nfrom pathlib import Path\n")
        assert not _banned_imports(ok)

    def test_V4源码不含指向V2V3目录的路径字面量(self) -> None:
        marks: list[str] = []
        probe = (_V4_DIR / "probes" / "probe_v4_isolation.py").resolve()
        for path in _v4_sources():
            # 🔴 与隔离探针**同款**豁免：探针自身的报错文案里带这个路径
            if path.resolve() == probe:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for literal in _code_string_literals(tree):
                if _V2_PATH_MARK in literal or _V3_PATH_MARK in literal:
                    marks.append(f"{path.relative_to(_V4_DIR)}: {literal[:60]}")
        assert not marks, (
            "🔴 V4 源码含指向 V2/V3 目录的路径字面量（按路径 import 同样是违规）：\n  "
            + "\n  ".join(marks))

    def test_变异反证_路径字面量必须被抓住(self) -> None:
        bad = f'P = "manu/{_V2_PATH_MARK}/etf_layer.py"\n'
        tree = ast.parse(bad)
        literals = _code_string_literals(tree)
        assert any(_V2_PATH_MARK in lit for lit in literals), "🔴 路径字面量扫描器有洞"


# ================================================================ ③ 三条 PIT 工程差异
class TestPITAlignment:
    """🔴 ① **时间戳对齐**：按 ``NOTICE_DATE`` 向后 ffill，**禁用** ``REPORTDATE``。"""

    def test_公告日在t之后则t时点看不见该值(self) -> None:
        """🔴 **牙齿**：公告日之前，该财报值必须是 NaN（看不见）⇒ 无前视偏差。"""
        cal = pd.bdate_range("2021-01-04", periods=8)
        events = pd.DataFrame({
            "code": ["SH600000"],
            "notice_date": [pd.Timestamp("2021-01-08")],
            "value": [42.0],
        })
        out = pit_align(events, cal)
        assert len(out) == len(cal)
        col = out.iloc[:, 0]
        before = cal < pd.Timestamp("2021-01-08")
        assert col[before].isna().all(), (
            f"🔴 公告日（2021-01-08）之前就看见了财报值 ⇒ 前视偏差：{col[before].to_dict()}")
        assert col[cal >= pd.Timestamp("2021-01-08")].notna().all(), "🔴 公告日之后反而看不见"

    def test_禁用会计截止日_按REPORTDATE对齐会提前可见(self) -> None:
        """🔴 **反事实对照**：若按会计截止日对齐，业绩会**提前 1~2 个月**可见。

        这正是「禁用 ``REPORTDATE``」的理由 ⇒ 测试把这个差别显式钉住。
        """
        cal = pd.bdate_range("2021-01-04", periods=8)
        report_date = pd.Timestamp("2020-12-31")   # 会计截止日
        notice_date = pd.Timestamp("2021-01-08")   # 公告日（市场可见日）
        events = pd.DataFrame({
            "code": ["SH600000"],
            "notice_date": [notice_date],
            "value": [42.0],
        })
        # ① 公告日口径（V4 采用）⇒ 01-04 ~ 01-07 看不见
        v4_view = pit_align(events, cal).iloc[:, 0]
        assert v4_view[cal < notice_date].isna().all()
        # ② 会计截止日口径（🔴 被禁）⇒ 01-04 就已经看得见 ⇒ 存在前视偏差
        by_report = pit_align(
            events.assign(notice_date=report_date), cal).iloc[:, 0]
        assert by_report[cal < notice_date].notna().all(), (
            "🔴 反事实对照失效：按 REPORTDATE 对齐竟然也没有提前可见")

    def test_stock_factors用merge_asof且方向为backward(self) -> None:
        """🔴 V4 的面板装配**必须**用 ``merge_asof(direction="backward")``。"""
        path = _V4_DIR / "factors" / "stock_factors.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        calls = _merge_asof_calls(tree)
        assert calls, "🔴 factors/stock_factors.py 里没有 merge_asof ⇒ PIT 对齐没了"
        for call in calls:
            direction = _kw(call, "direction")
            assert isinstance(direction, ast.Constant) and direction.value == "backward", (
                "🔴 merge_asof 的 direction 必须是 'backward'（向后 ffill）")

    def test_V4包内没有任何forward方向的merge_asof(self) -> None:
        for path in _v4_sources():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for call in _merge_asof_calls(tree):
                direction = _kw(call, "direction")
                assert not (isinstance(direction, ast.Constant)
                            and direction.value == "forward"), (
                    f"🔴 {path.name} 里有 forward 方向的 merge_asof ⇒ 前视偏差")

    def test_对齐锚是公告日而不是会计截止日(self) -> None:
        """🔴 ``_asof`` 的对齐键必须是 ``notice_date``（**不得**是 ``report_date``）。"""
        path = _V4_DIR / "factors" / "stock_factors.py"
        src = _function_source(path, "_asof")
        assert "notice_date" in src, "🔴 _asof 没有用 notice_date 对齐"
        assert "report_date" not in src, (
            "🔴 _asof 里出现了 report_date ⇒ 对齐锚不是公告日 ⇒ 前视偏差")


class TestCrossSectionNormalization:
    """🔴 ② **截面归一化**：PE/PB **禁全市场 Z-Score** ⇒ 用自身 3 年（750 日）历史分位数。"""

    def test_自身历史分位是时间序列口径_不受其它股票影响(self) -> None:
        """🔴 **牙齿**：股票 A 的分位**不因**股票 B（完全不同的估值水平）而改变。

        ⇒ 时间序列口径 ⇒ **无横截面污染** ⇒ 不会学成「永远买银行」。
        """
        idx = pd.bdate_range("2018-01-02", periods=400)
        a = pd.Series(np.linspace(10.0, 12.0, len(idx)), index=idx)   # 银行级 PE
        b = pd.Series(np.linspace(80.0, 82.0, len(idx)), index=idx)   # 半导体级 PE
        alone = own_history_percentile(a, window=750, min_periods=250)
        panel = pd.concat([a, b], axis=1)
        in_panel = own_history_percentile(panel.iloc[:, 0], window=750, min_periods=250)
        pd.testing.assert_series_equal(alone, in_panel, check_exact=True,
                                       check_names=False)

    def test_反事实_全市场ZScore确实会把个股拉到截面极端(self) -> None:
        """🔴 **反事实对照**：全市场 Z-Score 会让「便宜」的银行股变成截面 z=-1 ⇒ 有污染。"""
        idx = pd.bdate_range("2018-01-02", periods=400)
        a = pd.Series(np.linspace(10.0, 12.0, len(idx)), index=idx)
        b = pd.Series(np.linspace(80.0, 82.0, len(idx)), index=idx)
        panel = pd.concat([a, b], axis=1)
        z = cross_section_zscore(panel.iloc[-1])
        assert z.iloc[0] < 0.0 < z.iloc[1], (
            "🔴 反事实对照失效：全市场 Z 没把低 PE 股拉到截面负端")

    def test_个股自身分位与横截面分位在数值上不同(self) -> None:
        """🔴 **牙齿**：同一天、同一只股票，两种口径给出的**排名方向相反** ⇒ 口径选择有实质影响。"""
        idx = pd.bdate_range("2018-01-02", periods=400)
        a = pd.Series(np.linspace(10.0, 12.0, len(idx)), index=idx)
        b = pd.Series(np.linspace(80.0, 82.0, len(idx)), index=idx)
        panel = pd.concat([a, b], axis=1)
        last = panel.iloc[-1]
        ts_rank = own_history_percentile(a, window=750, min_periods=250).iloc[-1]
        cs_z = cross_section_zscore(last).iloc[0]
        assert 0.0 <= ts_rank <= 1.0
        assert cs_z < 0.0, "🔴 全市场 Z 在这个反例里没把低 PE 打到负端"
        assert ts_rank > 0.5, "🔴 自身历史分位口径下，低 PE（便宜）应落在高分位"

    def test_stock_factors没有把cross_section_zscore用在PE或PB上(self) -> None:
        """🔴 **用户点名**：``factors/stock_factors.py`` **不许**出现 ``cross_section_zscore``。"""
        path = _V4_DIR / "factors" / "stock_factors.py"
        src = path.read_text(encoding="utf-8")
        assert "cross_section_zscore" not in src, (
            "🔴 factors/stock_factors.py 用了 cross_section_zscore ⇒ PE/PB 可能被全市场 Z-Score 污染")
        tree = ast.parse(src)
        names = _imported_names(src)
        assert not any("cross_section_zscore" in n for n in names), (
            "🔴 factors/stock_factors.py import 了 cross_section_zscore")

    def test_stock_factors确实走自身历史分位(self) -> None:
        path = _V4_DIR / "factors" / "stock_factors.py"
        src = path.read_text(encoding="utf-8")
        assert "own_history_percentile" in src, (
            "🔴 factors/stock_factors.py 没有用 own_history_percentile ⇒ 估值口径不是自身历史分位")
        assert "val_score" in src

    def test_变异反证_把cross_section_zscore接到PE上必须被抓住(self) -> None:
        """🔴 造一个「PE 走全市场 Z-Score」的坏源码 ⇒ 扫描器**必须**报出来。"""
        bad = "from .pit import cross_section_zscore\npe_z = cross_section_zscore(pe)\n"
        assert "cross_section_zscore" in bad
        hits = [n for n in _imported_names(bad) if "cross_section_zscore" in n]
        assert hits, "🔴 坏 import 没被抓住 ⇒ 扫描器有洞"

    def test_变异反证_正常源码不得误报(self) -> None:
        ok = "from .pit import own_history_percentile\npct = own_history_percentile(pe)\n"
        assert not [n for n in _imported_names(ok) if "cross_section_zscore" in n]


class TestMissingValuePolicy:
    """🔴 ③ **缺失值与更新频率**：**保留 NaN** 交 LGBM 原生分桶、**禁全局均值填充**。"""

    def test_历史不足时返回NaN而不是被填掉(self) -> None:
        idx = pd.bdate_range("2021-01-04", periods=100)
        s = pd.Series(np.linspace(10.0, 20.0, len(idx)), index=idx)
        pct = own_history_percentile(s, window=750, min_periods=250)
        assert pct.isna().all(), "🔴 历史不足却给出了分位 ⇒ 等于偷偷做了全局填充"

    def test_面板装配保留NaN_不填全局均值(self) -> None:
        """🔴 没有公告的股票 ⇒ 估值/SUE/ROE 全是 NaN ⇒ **不许**被均值填掉。"""
        from factors.stock_factors import build_stock_factor_panel

        dates = pd.bdate_range("2021-01-04", periods=300)
        px = pd.DataFrame({
            "instrument": ["SH600000"] * len(dates) + ["SH600001"] * len(dates),
            "date": list(dates) * 2,
            "raw_close": list(np.linspace(10.0, 13.0, len(dates))) * 2,
            "amount": [1.0e6] * (2 * len(dates)),
        })
        # 🔴 只有 SH600000 有公告；SH600001 **一条公告都没有**
        fundamentals = pd.DataFrame({
            "code": ["SH600000"] * 4,
            "notice_date": list(dates[100:104]),
            "report_date": [pd.Timestamp("2020-09-30")] * 4,
            "eps": [0.5, 0.6, 0.7, 0.8],
            "net_profit": [1.0e8, 1.1e8, 1.2e8, 1.3e8],
            "sjltz": [10.0, 12.0, 14.0, 16.0],
            "roe": [8.0, 8.5, 9.0, 9.5],
        })
        panel = build_stock_factor_panel(fundamentals, px)
        no_news = panel[panel["instrument"] == "SH600001"]
        assert len(no_news) == len(dates)
        assert no_news["val_score"].isna().all(), (
            "🔴 没有任何公告的股票，val_score 却不是 NaN ⇒ 被全局均值填掉了")
        assert no_news["sue"].isna().all(), "🔴 没有任何公告的股票，sue 却不是 NaN"
        assert no_news["roe_delta"].isna().all(), "🔴 没有任何公告的股票，roe_delta 却不是 NaN"

    def test_FillnaKeepNaN保留V4因子列的NaN(self) -> None:
        """🔴 **牙齿**：推理期填充器**只填 Alpha158 列**，V4 因子列一格都不许填。"""
        from handler_v4 import fillna_keep_nan_class

        FillnaKeepNaN = fillna_keep_nan_class()
        insts = ["SH600000", "SH600001"]
        data = {
            ("SH600000", "feature"): [1.0, np.nan],
            ("SH600000", "label"): [0.1, 0.2],
            ("SH600001", "feature"): [np.nan, np.nan],
            ("SH600001", "label"): [0.3, 0.4],
        }
        df = pd.DataFrame(data)
        out = FillnaKeepNaN(keep_nan_cols=("val_score", "sue", "roe_delta", "margin_flow"))(df)
        # 没有 V4 因子列 ⇒ 其余列按 0.0 填（与 qlib Fillna 同写法）
        assert out[("SH600000", "feature")].tolist() == [1.0, 0.0]
        assert out[("SH600001", "feature")].tolist() == [0.0, 0.0]

        # 🔴 造一个**真的带** V4 因子列的表 ⇒ 那些列的 NaN 必须**原样保留**
        df2 = pd.DataFrame({
            ("SH600000", "feature"): [1.0, np.nan],
            ("SH600000", "val_score"): [np.nan, np.nan],
            ("SH600000", "margin_flow"): [0.3, np.nan],
            ("SH600001", "feature"): [np.nan, np.nan],
            ("SH600001", "val_score"): [np.nan, 0.5],
            ("SH600001", "margin_flow"): [np.nan, np.nan],
        })
        out2 = FillnaKeepNaN(keep_nan_cols=("val_score", "sue", "roe_delta", "margin_flow"))(df2)
        assert out2[("SH600000", "val_score")].isna().all(), "🔴 val_score 的 NaN 被填掉了"
        assert out2[("SH600000", "margin_flow")].isna().any(), "🔴 margin_flow 的 NaN 被填掉了"
        assert out2[("SH600001", "val_score")].isna().any(), "🔴 val_score 的 NaN 被填掉了"
        assert out2[("SH600001", "feature")].tolist() == [0.0, 0.0], (
            "🔴 非保留列（Alpha158）反而没被填 ⇒ 填充器行为反了")

    def test_V4因子列清单固定且含margin_flow(self) -> None:
        from handler_v4 import V4_S_FEATURE_COLS

        assert tuple(V4_S_FEATURE_COLS) == ("val_score", "sue", "roe_delta", "margin_flow")
        assert "margin_flow" in V4_S_FEATURE_COLS

    def test_组合分权重里margin_flow为0(self) -> None:
        """🔴 披露口径：``margin_flow`` 权重 ＝ 0（覆盖率风险，只作披露列）。"""
        assert float(C.FACTOR_WEIGHTS.get("margin_flow", 0.0)) == 0.0


# ================================================================ ④ λ=0 ⇒ 与 V2 逐位一致
def _build_kwargs() -> dict:
    """V2/V4 两次调用**完全相同**的入参（⇒ 差异只可能来自实现）。"""
    return {
        "alpha_weight": 0.5,
        "momentum_weight": 0.5,
        "top_k": 3,
        "hold_buffer": 1,
        "entry_ma_window": 20,
        "exit_ma_window": 20,
        "min_coverage": 0.5,
        "min_amount_20d": 0.0,
        "min_history_days": 20,
        "allow_theme_cap": True,
        "rebalance_signal_stride": 1,
    }


@pytest.fixture(scope="module")
def market() -> dict:
    """合成市场（模块级 ⇒ 只造一次）。"""
    return _build_synthetic_market()


@pytest.fixture(scope="module")
def v2_layer():
    """🔴 **按路径**加载 V2 的 ``etf_layer``（只读对拍，绝不许改 V2 源码）。"""
    return load_v2_module("v2_etf_layer_parity", "etf_layer.py")


class TestLambdaZeroParity:
    def _run(self, layer, market, **overrides):
        kwargs = _build_kwargs()
        kwargs.update(overrides)
        return layer.build_targets(
            market["signal_days"],
            market["scores"],
            market["weights"],
            market["close"],
            market["features"],
            names=market["names"],
            tradable=market["tradable"],
            **kwargs,
        )

    def test_合成输入非空_避免空跑假绿(self) -> None:
        """🔴 变异反证的前提：先证明这份合成输入**真的能选出东西**。"""
        market = _build_synthetic_market()
        v2_layer = load_v2_module("v2_etf_layer_parity_probe", "etf_layer.py")
        targets, diag = self._run(v2_layer, market)
        assert targets, "🔴 合成输入没选出任何调仓日 ⇒ 对拍测试是空跑"
        assert any(v for v in targets.values()), "🔴 合成输入选出的全是空仓"
        assert len(diag) > 0

    def test_lambda0与V2目标权重逐位相同(self, market, v2_layer) -> None:
        """🔴 **牙齿**：λ=0（``factor_panel=None``）⇒ 目标权重与 V2 **逐位一致**。"""
        t_v2, d_v2 = self._run(v2_layer, market)
        t_v4, d_v4 = self._run(etf_layer_v4, market, factor_panel=None, factor_weight=0.0)
        assert set(t_v2) == set(t_v4), "🔴 调仓日集合不一致"
        for day in t_v2:
            assert t_v2[day] == t_v4[day], (
                f"🔴 {day} 的目标权重与 V2 不一致：\n  V2={t_v2[day]}\n  V4={t_v4[day]}")

    def test_lambda0与V2明细表逐位相同(self, market, v2_layer) -> None:
        """明细表**共有列**必须逐位一致（V4 多出 ``z_factor`` / ``factor_raw`` 两列）。"""
        _, d_v2 = self._run(v2_layer, market)
        _, d_v4 = self._run(etf_layer_v4, market, factor_panel=None, factor_weight=0.0)
        shared = [c for c in d_v2.columns if c in d_v4.columns]
        assert "final_score" in shared and "z_alpha" in shared
        pd.testing.assert_frame_equal(
            d_v2[shared].reset_index(drop=True),
            d_v4[shared].reset_index(drop=True),
            check_exact=True,
        )

    def test_lambda0在冠军臂口径下也逐位相同(self, market, v2_layer) -> None:
        """🔴 路线 A 的冠军臂口径（``alpha_weight=1.0`` / ``momentum_weight=0``）也要一致。"""
        t_v2, _ = self._run(v2_layer, market, alpha_weight=1.0, momentum_weight=0.0,
                            top_k=5, hold_buffer=2)
        t_v4, _ = self._run(etf_layer_v4, market, alpha_weight=1.0, momentum_weight=0.0,
                             top_k=5, hold_buffer=2, factor_panel=None, factor_weight=0.0)
        for day in t_v2:
            assert t_v2[day] == t_v4[day], f"🔴 {day} 冠军臂口径与 V2 不一致"

    def test_lambda0在负分空仓保护开启时也逐位相同(self, market, v2_layer) -> None:
        t_v2, _ = self._run(v2_layer, market, neg_score_gate=True)
        t_v4, _ = self._run(etf_layer_v4, market, neg_score_gate=True,
                            factor_panel=None, factor_weight=0.0)
        for day in t_v2:
            assert t_v2[day] == t_v4[day], f"🔴 {day} 负分闸门口径与 V2 不一致"

    def test_变异反证_lambda非0必须与V2不同(self, market, v2_layer) -> None:
        """🔴 **变异反证**：λ=0.5 且给了因子面板 ⇒ 结果**必须**与 V2 不同
        ⇒ 证明上面几条「逐位一致」不是恒真。"""
        panel = pd.DataFrame(
            np.random.default_rng(7).normal(0.0, 1.0, size=(len(market["signal_days"]),
                                                            len(market["close"].columns))),
            index=pd.DatetimeIndex(market["signal_days"]),
            columns=list(market["close"].columns),
        )
        t_v2, _ = self._run(v2_layer, market)
        t_v4, _ = self._run(etf_layer_v4, market, factor_panel=panel, factor_weight=0.5)
        assert t_v2 != t_v4, (
            "🔴 λ=0.5 与 V2 完全相同 ⇒ 说明 λ 根本没生效 ⇒ λ=0 对拍是假绿")
