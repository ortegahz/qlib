# v8 中性化（degraded）性能改造报告

> 日期：2026-12-10 ｜ 范围：`manu/etf_rotation/v8/features/neutralize.py`（仅实现，公开 API / 异常类 / 披露语义未变）
> 🔴 隔离纪律：本轮**不 import / 不读 / 不写** `manu/etf_rotation/v5|v6`（git 证据见 §7）。

---

## 1. 结论

| 项 | 改前 | 改后 |
|:--|:--|:--|
| neutralize（degraded，300 只 × 947 日 × 29 因子） | **245.109 s** | **1.232 s**（约 **199×**） |
| 冒烟四阶段总耗时 | 256.03 s | 18.087 s |
| 目标（父线要求 ≤ 15 s） | — | ✅ 达成（1.2 s，余量 12×） |
| 逐值等价（mock 面板 vs 改动前实现） | — | ✅ **逐位相同**（max rel err = **0.0**，NaN mask md5 相同） |
| 逐值等价（真实 300×947×29 面板，numpy 整块 vs pandas 整块） | — | max rel err = **1.38e-15**，NaN mask 全等 |
| 公开 API / 异常类 / 三处降级披露 | — | ✅ 一字未变 |

---

## 2. 瓶颈与改法

**旧实现（瓶颈）**：`neutralize()` 内部是「逐日 × 逐列」的 Python 循环，每列一次 `sub[col].dropna()` +
一次 `.loc` **标签对齐赋值**。300 只 × 947 日 × 29 因子 ⇒ **947 × 29 = 27,463 次标签对齐赋值**，
占 Phase 1 冒烟总耗时的 **97%**（父线实测 307.0 s，其中 neutralize 307.0 s / 307.0 s）。

**新实现（按日期分块的 numpy 整块运算）**：

1. `_average_ranks()` —— 逐行平均秩：`argsort` + 「组首前向最大累积 / 组尾 = 下一个组起点 − 1」
   ⇒ 并列取平均秩（与 pandas `rank(method="average")` 同义）；**NaN 不参与排名且自身不成组**
   （否则 NaN 位置会被并进前一个并列组，把平均秩算错 —— 实现期真实踩过这个坑，见 §6）。
2. `_rank_zscore_rows()` —— 逐行（每行 = 一个 date）一次算完「去均值 → 平均秩 → 秩标准化」：
   均值用 `nansum/count`（NaN 不参与）；秩的均值/标准差用 `ddof=0`；
   **秩的标准差为 0 或非有限 ⇒ 该 (date, 列) 整列 NaN**（与旧口径一致：截面只有 1 个有效值 / 全部并列）。
3. `_degraded_frame()` —— 把面板摊成「日期块 × 标的」的稠密块（每块 ≤ 2,000,000 格 ⇒ 峰值内存 ≈ 16 MB），
   整块算完再按原行序散回。**全程零 `.loc` 标签赋值**。

---

## 3. 严格口径（strict）为什么保持原样

- strict 的设计矩阵**随「每列各自的 NaN 掩码」变化**：哑变量列由该列保留下来的行决定
  （`pd.get_dummies(inds.loc[y.index], drop_first=True)`）⇒ 把多列合并成一次多目标 `lstsq`
  会与逐列 `lstsq` 产生末位差异，破坏「逐值等价」承诺 ⇒ **不改**。
- 且当前 **没有行业映射、没有股本**（`config_v8.INDUSTRY_MAP_AVAILABLE = False`、
  `SHARES_OUTSTANDING_AVAILABLE = False`）⇒ strict 当前**不可达**，不构成性能瓶颈。
- 结论：strict 路径的**语义与代码原样保留**（fail-closed、缺标的即报错、截面过薄即报错，逐条未动）。

---

## 4. 等价性证据

### 4.1 黄金基准（改动前实现产出）

- 文件：`manu/etf_rotation/v8/tests/golden/neutralize_degraded_mock.json`
  （**63,329 B** < 100 KB；md5 `a95a1e29344a29d5f39537ddfc956414`）
- 面板：`MockSource(n_symbols=20, n_days=120, seed=20261210)` → `compute_factors` → `neutralize(mode="degraded")`
  （2400 行 × 29 列）
- fixture 内记录：**改动前实现源码 md5 = `6bbd6b95559b46e10cf499dffbff7be9`**（可追溯）
- 记录内容：整块 NaN mask 的 md5（⇒ NaN 位置逐位可对账）、5 个采样日期 × 29 列的**全精度数值**、
  逐列统计量（n_nan / mean / std(ddof=0) / min / max）
- **复验结果（服务器 ql env 实测）**：
  - NaN mask md5 **相同** ✔
  - 采样值最大相对误差 **0.0**（逐位相同）✔
  - 逐列统计量全部在 1e-9 内 ✔

### 4.2 与「逐日逐列参考实现」全量对拍

参考实现 = 旧口径的逐日逐列循环（单测里用模块内单列参考函数 `_rank_zscore` 复刻）：
**NaN 掩码全等 + 最大相对误差 0.0（2400 × 29 = 69,600 格逐位相同）** ✔

### 4.3 真实面板端到端

- numpy 整块实现 vs pandas 整块实现（同一 300 × 947 × 29 面板）：**NaN mask 全等，max rel err 1.38e-15**
- 两次冒烟产物（`smoke_phase1_neutralize_perf_before.json` / `_after.json`）
  **去掉计时字段后 JSON 全等** ✔（覆盖率、报告字段、逐阶段统计逐项相同）

---

## 5. 改前 / 改后耗时（服务器实测）

- 执行机：`ssh -p 32222 huangzhe@192.168.99.40`，工程根 `/tmp/pycharm_project_3b68a403`，conda env `ql`
- 场景：cn_data，窗口 2023-01-02 ~ 2026-12-01，**947 交易日**，分层抽样 **300 只**，**29 因子**，284,100 行
- 命令（两条完全相同，只改代码版本）：

```bash
cd /tmp/pycharm_project_3b68a403
timeout 900 /home/huangzhe/anaconda3/envs/ql/bin/python \
  manu/etf_rotation/v8/probes/smoke_phase1.py \
  --out /mnt/data/siping/runs/etf_rotation_results/v8/smoke_phase1_neutralize_perf_{before,after}.json
```

| 阶段 | 改前 | 改后 |
|:--|--:|--:|
| 阶段 1 universe | 1.0 s | 1.0 s |
| 阶段 2 factors（fetch + compute） | 0.8 s + 5.1 s | 0.8 s + 4.2 s |
| **阶段 3 neutralize（degraded）** | **245.109 s** | **1.232 s** |
| 阶段 4 labels | 0.0 s | 0.0 s |
| 冒烟总耗时 | 256.03 s | 18.087 s |

⚠️ 计时口径说明（必须一起读）：

- 父线给的「改动前 307.0 s」是**空载**口径；本轮两次计时都在**有其它任务并发**的服务器上
  （同期跑着 gimbal harness / optuna mix-ratio worker / rknn build，load 17~42），故改前数 245.1 s
  比空载口径小，改后数 1.2 s 比同机同负载下的 pandas 整块中间方案（26.8 ~ 63.2 s）小一个量级。
- 结论不依赖空载假设：**同一台机、同一负载、同一命令**，245.1 s → 1.2 s。

---

## 6. 资源自检（跑前 / 跑后）

| 时点 | 机器 | available | load (1/5/15) | 核数 |
|:--|:--|--:|:--|--:|
| 改前计时 前 | 服务器 | 97,989 MB | 41.63 / 34.75 / 35.57 | 80 |
| 改后计时 前 | 服务器 | 91,309 MB | 17.72 / 18.29 / 25.09 | 80 |
| 改后计时 后 | 服务器 | 64,944 MB | 18.07 / 18.13 / 24.50 | 80 |
| 全量 pytest 前 | 服务器 | 64,982 MB | 19.32 / 18.58 / 25.44 | 80 |
| host（只做代码编辑/文档） | 本机 | 7,581 MB | 2.63 / 2.35 / 2.52 | 12 |

- 服务器 swap 已用 8,301~9,096 MB（常驻其它任务），本轮**未新增常驻进程**，全部跑完即退。
- host 全程**只做代码编辑 / 产物读写 / md5 对账**，未跑训练、回测、评测、数据下载。

---

## 7. 验证清单（全部真实执行）

| 验证 | 命令 | 结果 |
|:--|:--|:--|
| 新增单测 | `pytest manu/etf_rotation/v8/tests/test_neutralize.py -q` | **11 passed** |
| 全量回归 | `pytest manu/etf_rotation/v8/tests -q` | **137 passed**（改前 126 + 新增 11） |
| 静态检查 | `ruff check --line-length 120 --select E,W,F,I,B,C4,SIM manu/etf_rotation/v8/` | **All checks passed**（ruff 0.17.6，host） |
| 双侧一致 | `bash manu/tools/sync_to_server.sh manu/etf_rotation/v8` | **34 个文件两侧 md5 完全一致** |
| v5/v6 零改动 | `git status --porcelain -uall -- manu/etf_rotation/v5 manu/etf_rotation/v6` | **空** |
| v5 聚合 md5 | `find manu/etf_rotation/v5 -type f | sort | xargs md5sum | md5sum` | `e9d742eecffb57043108fb9ee5d67b80`（父给的 `9e5ab57c…` 用同口径**复现不出来**，口径未知；git 空状态是更强证据） |

改后 `manu/etf_rotation/v8/features/neutralize.py`：**303 行**，md5 `4e520bece423253411974ad74ac53a0e`
（改前 197 行，md5 `6bbd6b95559b46e10cf499dffbff7be9`）。

---

## 8. 口径未变声明

- `neutralize(factor_df, industry_map=None, log_mktcap=None, mode="strict")` 签名、默认值、返回类型
  （DataFrame / Series）**未变**；单测 `test_public_api_unchanged` 用 `inspect.signature` 锁死。
- `MissingNeutralizationData`（RuntimeError 子类）、`NeutralizeDegradedWarning`（UserWarning 子类）**未变**。
- 降级**三处披露**（返回值 `attrs["neutralize_report"]` + `warnings.warn` + `logger.warning`）**未变**
  （单测 `test_degraded_disclosed_in_three_places` 逐项断言）。
- strict 的 fail-closed 语义（缺行业 / 缺市值 / 缺单个标的 / 截面过薄）**未变**。

---

## 9. 遗留与说明

- 实现期踩坑记录（供后人）：平均秩的「组」必须把 NaN 排除在组外 —— 早期版本让 NaN 并进了前一个并列组，
  导致秩错位、整列变 NaN；修正为「值变化 **或** 本值是 NaN ⇒ 新组起点」后与 pandas 逐位一致。
- 中间方案留档：先用 pandas `groupby(level="date").rank/transform` 做整块实现，实测 26.8 ~ 63.2 s
  （同机同负载）**未达 ≤ 15 s 目标** ⇒ 换成 numpy 分块实现（1.2 s）；pandas 方案未留在仓库里。
- 本轮**未跑**训练 / 回测 / 全量数据 / 全量宇宙（未经授权）；全量外推只沿用冒烟脚本自带的线性外推，
  且该外推已因 neutralize 变快而**显著下调**（593.9 min → 15.3 min，仅供参考，仍是外推不是实测）。
