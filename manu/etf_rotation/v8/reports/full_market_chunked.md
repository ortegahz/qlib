# v8 全市场分片管线（`features/chunked.py`）· 设计与等价性取证

> 日期：2026-12-10 ｜ 执行机：**服务器** `192.168.99.40:32222`（env `ql`）
> 代码：`manu/etf_rotation/v8/features/chunked.py`、`features/factors.py`（`market_ret` 注入）
> 取证：`tests/test_chunked.py`（9 条 mock 单测）＋ `probes/smoke_chunked.py`（真实 cn_data，双进程各报峰值）
> 产物：`<RESULTS_ROOT>/v8/{chunked,unchunked}_smoke.json`（800 只）、`{chunked,unchunked}_small.json`（200 只）
> 🔴 隔离纪律：本轮**未 import / 未读 / 未写** `manu/etf_rotation/v5|v6`；仓库内零数据件。
> 🔴 **全量 universe 仍未跑、未授权**——本报告只交付「能跑全量的管线 + 等价性证据」，不交付全量结果。

---

## 0. 为什么需要它

Phase 1 探针已披露：全市场一次构建 ≈ **6,178 × 6,521 ≈ 4,029 万行**（GB 级内存），
当时的结论是「**全市场构建必须按日期分片（本轮未做）**」。本轮把它做掉，并把「分片」这件事做对。

## 1. 分片轴：因子/标签按 **symbol**，逐日截面变换按 **date**

| 环节 | 分片轴 | 理由 |
|:--|:--|:--|
| 因子（29 个） | **symbol** | 滚动窗口是 `groupby(level="symbol")` + `rolling(min_periods=window)`；**pandas 的 rolling 用增量累加器** ⇒ 结果会随「序列从哪里开始」产生**末位浮点差异**。按 symbol 分片时每只标的的整条历史完整 ⇒ 累加器状态与整段完全相同 |
| `ivol_60` 的市场收益 | **整段算一次** | 唯一的跨 symbol 因子（`cross_sectional=True`，市场收益 = 同日截面收益均值）⇒ `compute_market_return(panel)` 用**与 `prepare_panel` 同算子同顺序**先算好，再经 `compute_factors(..., market_ret=...)` 注入 |
| 标签 | **symbol** | `y(T)=open(T+1+h)/open(T+1)-1` 逐 symbol ⇒ 天然等价 |
| `winsorize_mad` / `zscore` / `neutralize` | **date**（`map_date_blocks`） | 本来就是按 date 分组、且不涉及滚动累加器 ⇒ 分片与整段逐位一致 |

### 1.1 🔴 一个必须记住的反例：按**日期**分片拿不到逐位一致

第一版实现按日期块分片（块内保留全部 symbol，向前取 `lookback`、向后取 `lookahead`）。
在 mock 面板（40 只 × 420 日）上实测：**21 个含 rolling 的因子出现 11,510 个单元格末位不一致**
（`DataFrame.equals` = False；`mom_*` / `rev_1` 等纯 shift 因子不受影响）。
根因 = pandas rolling 的增量累加器 ⇒ **同一个窗口的结果依赖序列起点**。
⇒ **日期分片方案已废弃**（代码里只保留 `map_date_blocks` 给逐日截面变换用，且单测断言 `attrs["chunked"]["axis"] == "symbol"`）。

## 2. 等价性取证（不许口头声称）

### 2.1 单测（mock，11 条）

```
tests/test_chunked.py::test_max_factor_window_is_60                              PASSED
tests/test_chunked.py::test_iter_blocks_covers_everything_exactly_once          PASSED
tests/test_chunked.py::test_market_return_matches_internal_computation_bitwise  PASSED
tests/test_chunked.py::test_factors_chunked_equals_unchunked_bitwise            PASSED
tests/test_chunked.py::test_factors_chunked_with_explicit_market_ret            PASSED
tests/test_chunked.py::test_labels_chunked_equals_unchunked_for_h3_h4_h5        PASSED
tests/test_chunked.py::test_chunked_handles_unsorted_panel                      PASSED
tests/test_chunked.py::test_map_date_blocks_equals_direct_for_per_date_transform PASSED
tests/test_chunked.py::test_chunked_rejects_bad_input                           PASSED
tests/test_chunked.py::test_write_read_features_roundtrip_bitwise              PASSED
tests/test_chunked.py::test_read_features_date_filter_matches_slice            PASSED
```

（全仓 **184 passed**；`DataFrame.equals` / `Series.equals` 口径 = **值 + 索引 + NaN 位置逐位一致**。）

### 2.2 真实数据（cn_data，两个进程各跑一条路径，比对 sha256 摘要）

| 子集 | 行数 | 因子摘要 | 标签摘要 | 中性化摘要 | 判定 |
|:--|--:|:--|:--|:--|:--|
| 200 只 × 2024-01-02~2026-12-01 | 141,000 | 一致 | 一致 | 一致 | ✅ **逐位一致** |
| **800 只 × 2019-01-02~2026-12-01**（与 Phase 2/3 同子集） | **1,535,200** | 一致 | 一致 | 一致 | ✅ **逐位一致**（`rc=0`） |

```
[compare] 摘要一致性： {'digest_factors': True, 'digest_labels': True, 'digest_neutralized': True}
[compare] 逐位一致 = True
```

## 3. 耗时与内存（真实数据，服务器同期有 4 个其它租户的 9 GB 训练进程，load ≈ 46/80 核）

| 路径 | fetch | 计算 | 峰值常驻（跑前 → 跑后） | 计算期增量 |
|:--|--:|--:|--:|--:|
| **chunked**（4 片 × 200 只；中性化 8 个日期块） | 70.0 s | **542.3 s** | 450 → **1,763 MB** | +1,313 MB |
| **unchunked**（整段） | — | **442.5 s**（因子 209.0 / 标签 0.6 / 中性化 232.9） | 450 → **1,797 MB** | +1,347 MB |

> 🔴 **口径警示**：本轮服务器被其它租户的重活挤占（同期 Phase 2 同一段计算在服务器空闲时只要 ≈95 s）。
> 两条路径**在同一时刻、同一负载下**对比 ⇒ 相对关系可信，绝对耗时**不可**当作性能基准。
> 在 1.5 M 行这个量级上，分片**并不省内存**（1,763 vs 1,797 MB）——因为峰值主要来自**最终装配帧**与面板本身，
> 分片省的是**计算期的中间量**。

## 4. 全量（6,178 × 6,521 ≈ 4,029 万行）外推与仍需做的事

| 项 | 估算 | 说明 |
|:--|--:|:--|
| 面板（10 列 float64） | ≈ 3.0 GB | `fetch_reindexed` 一次读入 |
| **最终装配因子帧**（4,029 万 × 29 × 8 B） | **≈ 9.4 GB** | **分片也省不掉**（训练要用整段矩阵） |
| `concat + sort_index` 临时量 | ≈ +9.4 GB | 当前实现的装配方式 |
| 分片计算期工作集 | ≈ 1~2 GB | 由 `symbol_chunk` 决定，**不随总行数增长** |
| **整段一次性**的计算期增量（线性外推 ×26.2） | **≈ +35 GB** | 本轮实测 +1,347 MB × 26.2 ⇒ 保守下界 |

⇒ 结论：**分片把「计算期中间量」从随总行数增长改成由片大小决定**；但全量仍需 ≈ 20~25 GB 常驻
（面板 + 装配帧 + concat 临时量），在**当前**服务器（available ≈ 29 GB，且有 4 个 9 GB 的其它租户进程）下**偏紧**。

**落盘版已实现并取证**（本轮补上）：`write_features_chunked(panel, out_dir, ...)` 逐片写
`factors_*.parquet` / `labels_*.parquet` + `manifest.json`；`read_features(out_dir, start=, end=)` 按**日期窗口**读回
⇒ 训练时只装 504 日训练窗（≈ 0.7 GB）而不是全历史（≈ 9.4 GB）⇒ 免掉「装配帧 + concat 临时量」的 ≈ 19 GB。
单测：整段读回与整段计算**逐位一致**；窗口读回与整段切片**逐位一致**。
🔴 **仍未做**：真正的全量跑（需授权 + 服务器空闲窗口）；跑之前还差「训练侧改成按窗口读盘」的接线（当前 `run_phase2/3` 仍是内存整段）。

## 5. 复现命令

```bash
cd /tmp/pycharm_project_3b68a403
P=/home/huangzhe/anaconda3/envs/ql/bin/python
R=/mnt/data/siping/runs/etf_rotation_results/v8
# 800 只（与 Phase 2/3 同子集）两条路径 + 比对
$P manu/etf_rotation/v8/probes/smoke_chunked.py --mode chunked   --out $R/chunked_smoke.json
$P manu/etf_rotation/v8/probes/smoke_chunked.py --mode unchunked --out $R/unchunked_smoke.json
$P manu/etf_rotation/v8/probes/smoke_chunked.py --compare $R/chunked_smoke.json $R/unchunked_smoke.json
# 单测
$P -m pytest manu/etf_rotation/v8/tests/test_chunked.py -q
```
