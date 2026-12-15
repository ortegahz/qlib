# manu/docs/VERSIONS.md —— **版本总表**（新增版本前必须先更新本表）

> 🔴 **铁律**（`manu/memory/rules.md §十四.182` 铁律一）：**每次新增版本，先列出现有版本及说明**，
> 把新版本追加进本表（状态四态见下），**再**开始写该版本的代码。
> 本表是「版本身份」的**唯一事实源**；`rules.md` 只写纪律，本表写事实。

## 0. 状态四态（每个版本必须归一）

| 态 | 含义 | 允许的改动 |
|:--|:--|:--|
| **现役执行版** | 每日链 / 实盘**正在跑**的版本 | 🔴 **零改动**（连注释都不许改 ⇒ 改了就破 md5 冻结） |
| **已弃用** | 用户已明确定调不再使用 | 代码冻结，只当**基线**跑闸门 |
| **研究分支** | 研发/实验分支，**不进实盘** | 可自由改，但**不许改别的分支的文件** |
| **已终止** | 已被证伪或已被取代 | 只读留档 |

## 1. 现有版本（2026-12-03 实测）

| 版本 | 状态 | 代码位置 | 产物根 | 冻结判据 | 说明 |
|:--|:--|:--|:--|:--|:--|
| **V1** | **已弃用** | `manu/etf_rotation/{config.py, backtest.py, qlib_scores.py}` + `manu/etf_rotation/engine/` | `runs/etf_rotation_results/`（根） | md5 清单 `manu/etf_rotation/v2/probes/v1_frozen_md5.json`（7 项） | 最早一代（1 日标签、Top-K 单因子）。用户 **2026-11-26** 定调「v1 已弃用」⇒ **不再关心**；但它的 md5 基线**仍必须照跑**（V2 闸门 B1 组主判据）。`manu/etf_rotation/qlib_scores.py --mode prod` 的**生产 S 层权重**仍属这一脉（`prod_s_layer_20261119`，标签 `Ref($vwap,-2)/Ref($vwap,-1)-1`，fit 到 2026-10-14） |
| **V2** | 🔴 **现役执行版** | `manu/etf_rotation/v2/`（`config_v2 / labels / features / splits / etf_layer / train_s / backtest_v2 / metrics / run_v2 / attribution / hyperopt / smoothing / liquidity / report / constituents / holdings_archive`） | `runs/etf_rotation_results/v2/`；数据集根 `/mnt/data/siping/datasets/manu/etf_rotation/datasets/` | ① 代码 md5：`manu/etf_rotation/v3/probes/v2_frozen_md5.json`（9 文件）<br>② E 层选参冻结：`runs/…/v2/frozen_params_wf.json`（`chmod 0444`，`winner_arm=pure_E_native`）<br>③ 单盲封存：`v2/_single_blind_registry.json`（tag `test_2024_2026`，`config_v2.py:161` `TEST=("2024-01-01","2026-11-03")`） | **每日链现在跑的就是 V2**（`daily/daily_config.py:316` `ETF_ROTATION_MODEL_VERSION` 默认 `"V2"`；E 层冻结件由 `daily/v2_frozen_params.py` 校验 md5）。S 层研究链 = `ablate_roc5`（md5 `910853ed…`，157 特征，标签 `Ref(Mean($vwap,11),-25)/$vwap-1`）；E 层 = `pure_E_native`（`alpha_weight`/`momentum_weight` 互补，top_k / hold_buffer / cadence 见冻结件）。🔴 **正在做一年盲测 ⇒ 本分支绝对不许因研发改动**（连注释改动都要走「显式重生成冻结清单 + 登记原因」的全链） |
| **V3** | **已终止** | `manu/etf_rotation/v3/`（`config_v3 / labels_v3 / model`(lambdarank) / neutralize / splits / rolling / train_s / evaluate_s / universe`） | `runs/etf_rotation_results/v3/` | 隔离探针 `manu/etf_rotation/v3/probes/probe_v3_isolation.py`（A1/A2 冻结 md5 ＋ B1/B2 跨分支 import 禁令 ＋ C1/C2/C3 口径红线）；`v3/probes/v2_frozen_md5.json` ＝ **V2 的 md5 闸门载体** | 研发分支（lambdarank + 数值化超额 + 行业中性化）。**2026-12-03 成对检验证伪**：所有消融臂（换损失、去中性化、调权重/滚动窗口）对 V2 都**不显著**（62 个分段，段级 t 临界值 ≈2.4）⇒ 瓶颈在**现有特征的信息上限**，不在模型结构 ⇒ **已叫停**。⚠️ 它的 `probes/` 目录**装着 V2 的冻结清单** ⇒ **不许改动 `v3/**`** |
| **V4** | **研究分支 · 未通过验收**（2026-12-03 收口） | `manu/etf_rotation/v4/` | `runs/etf_rotation_results/v4/` | 自建：`v4/probes/v4_frozen_md5.json`（冻结 V2＋V3 的 md5 基线，35 文件）＋ `v4/probes/probe_v4_isolation.py`（B4：V4 源码**不 import** V2/V3 可执行模块）＋ `v4/tests/`（守卫测试 **34 条**：冻结 md5 / AST import 禁令＋变异反证 / 三条 PIT 工程差异 / λ=0 与 V2 逐位对拍） | 「**抗平滑**」宏观/基本面因子注入：**路线 A**（E 层外挂合成 `E_new = (1-λ)·Z(W×S) + λ·Z(F_etf)`，零侵入 S 层）＋ **路线 B**（S 层并入 PIT 基本面/资金流特征重训）。🔴 **不进实盘**；评价窗口只用 `2019-01-01 ~ 2023-12-31`（与 V2 同 5 折），**绝不触碰 2024 年起的单盲段**。**2026-12-03 终判（段三补齐 5 折 OOS ＋ 配对显著性 ＋ E 层口径后，结论不变）：未通过验收** —— 路线 A **验收①（RankIC ≥ 0.06 且 t > 1.80）12/12 臂未通过**（最好 RankIC 0.046843 < 基线 0.048828、t ≤ 0.801878）、**验收②（2023 ≤ −10% 且换手降）12/12 臂未通过**（基线 −19.87%/19.7305× → 最好 −16.79%/18.9046×）、**验收③（λ ∈ [0.2,0.5] 平滑稳定）通过**；路线 B **S 层配对检验不显著**（【A】val 段 n=46：ΔIC +0.002161｜t 0.6611｜p 0.5119｜CI [−0.004423,+0.008745]；**【B】5 折 OOS n=121：ΔIC −0.000978｜t −1.4623｜p 0.1463｜CI [−0.002303,+0.000346] ⇒ 样本外符号为负**）＋ **E 层口径（验收① 的真口径，5 折 OOS 分数 → E=W×S，λ=0）**：`exp` RankIC **0.052887**/t **0.853810**/n 54（基线 0.048828/0.795079，**方向为正但 < 0.06、t 差 2.1 倍 ⇒ ① 仍未通过**）、**2023 = −20.75%（比基线 −19.87% 更差 0.87pp）⇒ ② 也不通过** ⇒ **瓶颈在现有特征的信息上限，不在模型结构**（与 V3 12-03 结论一致）。证伪依据：`manu/report/v4_report_20261203.md`（12 臂表 ＋ 路线 B 5 折 ＋ E 层口径 ＋ **§3.5 同一张对照表** ＋ 偏离披露）＋ `manu/memory/etf_rotation_v4_20261203.md`｜**三道自证**：λ=0 与 V2 冻结基准 `max|Δ|=0.000e+00`、路线 B control 臂分数 **md5 == V2 冻结件（6/6 个文件：val ＋ wf1~wf5）**、换 S 层分数来源后 E 层 control 臂 λ=0 仍 `max|Δ|=0.000e+00` |
| **V5** | **研究分支 · 阶段 2 完成但未通过验收**（2026-12-04 开工；阶段 2 四臂五折盲测 ⇒ **四臂全 FAIL**，仅夏普一项未达 0.90 ⇒ 暂停待裁决） | `manu/etf_rotation/v5/`（`config/etf_universe_v5.yaml` / `data/` / `features/` / `backtest/` / `arms/` / `report/` / `docs/STAGE2_CONTRACT.md` / `probes/` / `tests/`） | 产物根 `runs/etf_rotation_results/v5/`；数据根 `<DATASET_ROOT>/v5/` | ① V2 冻结基线 = `manu/etf_rotation/v3/probes/v2_frozen_md5.json`（**只读**，9 文件）② 自建 `v5/probes/v5_frozen_md5.json` ③ 隔离探针 `v5/probes/probe_v5_isolation.py`（AST 级禁 import v1/v2/v3/v4 可执行模块）④ 守卫测试 `v5/tests/` | **「跨资产原生 ETF」路线**：抛弃 `E=W×S` 成分穿透矩阵，改 **ETF 原生微观结构特征（场内份额申赎 `share_chg_*` / 折溢价 `iopv_prem_*` / 拥挤度 `turnover_crowding`）+ 市场状态避险门控（`LOW_SNR_CHOP` 宽度&分化度）+ TA 结构化 JSON 契约**；候选池 ≈ 40–60 只去重跨资产龙头 ETF（**禁按历史涨幅挑池**）｜🔴 **V2 盲测期间 `v2/**` 零改动、禁碰单盲段、禁写 v2/v3/daily 产物根**｜🔴 **阶段 1（候选池 + akshare 份额/IOPV 数据完整度审计）完成后必须暂停待用户确认**｜🔴 **阶段 2（原生特征 + 3 万本金真实撮合 + 四臂五折盲测）完成后必须暂停待用户裁决**（用户 2026-12-04 指令：不 commit/push）｜阶段 2 报告 = `manu/report/v5_stage2_20261204.md`（权威件 `<RESULTS_ROOT>/v5/stage2/stage2_report.md`，逐字节一致）｜规范 = `manu/docs/V5_DESIGN_SPEC.md`（用户目标文件落盘） |

## 2. 名字撞车提醒（🔴 历史遗留，不是版本分支）

* `runs/etf_rotation_results/etf_rotation_backtest_v4_prefer{0,1}.json`、`etf_rotation_nav_v4_prefer{0,1}.csv`
  ＝ **2026-11-05 V1 时代的「第 4 套回测变体」**（`prefer0/prefer1` 偏好开关），**不是** V4 版本分支。
* ⇒ 新版本的产物**必须另起命名空间**（`runs/etf_rotation_results/<版本号>/`），不得与历史产物同名同目录。

## 3. 版本新增/退役的登记义务（📏 `rules.md §十四.182`）

1. 先更新本表（状态四态 + 代码位置 + 产物根 + 冻结判据 + 说明）；
2. 再回写 memory 四层（`memory.md` / `memory_compact.md` / `.slim_memory.md` / `rules.md`）；
3. 新分支必须自带**冻结基线清单 + 隔离探针 + 守卫测试**（照 `v3/probes/probe_v3_isolation.py` 模式）；
4. 任何版本**退役**时，必须留档「证伪依据」（哪条对照、哪个统计量、什么结论）。

### V5 补充登记（2026-12-04）

- 🔴 **V5 不得写** `runs/etf_rotation_results/{v1,v2,v3,v4}/**`、`daily/**`、`<DATASET_ROOT>/{v2,v4}/**`；
  只能落 `runs/etf_rotation_results/v5/**` 与 `<DATASET_ROOT>/v5/**`（双根化铁律 §十六）。
- 🔴 **V5 不得 import** `v1/v2/v3/v4` 的可执行模块（工具层可只读读它们的**产物 csv**）；
  对照基线一律读 **V2 冻结产物**（`runs/…/v2/_walkforward_ext2018/oos_grid.csv` 冠军臂 `pure_E_native,2,off`）。
- 🔴 **V5 不得触碰** 2024-01-01 起的单盲段（`config_v2.TEST` 已消耗）⇒ 评价窗只用 2019-01-01~2023-12-31。

### V6 登记（2026-12-09）

| 版本 | 状态 | 代码位置 | 产物根 | 冻结判据 | 说明 |
|:--|:--|:--|:--|:--|:--|
| **V6** | **研究分支 · 5 折 OOS 已完成 ＋ 盲测 One-Shot 已跑**（2026-12-09；是否上线由用户拍板） | `manu/etf_rotation/v6/`（`config_v6.py` / `v6_similarity.py` / `v6_select.py` / `v6_walkforward.py` / `v6_unseal.py` / `probes/` / `tests/`） | `runs/etf_rotation_results/v6/`（`fold/` ＋ `blind/`） | ① `v6/probes/v6_frozen_md5.json`（**含 v5 全部 .py**，144 文件）② `v6/probes/probe_v6_isolation.py`（14 项全过）③ `v6/tests/test_v6_similarity_gate.py`（10 条，含变异反证） | **V5（online，零改动）＋ 持仓相似度闸门**：穿透成分重叠度 ＋ corr60 双腿；贪心**降序** ＋ refill；**只约束新买入**；**留存席冲突 ⇒ 卖出排名较低者**（刻意偏离 V2 的「不被动清仓」，因用户要求「不允许持仓相似度高于阈值」）；**不可核验 ⇒ fail-closed**。规范 `manu/docs/V6_DESIGN_SPEC.md` |

- 🔴 **V5 现状订正（2026-12-09）**：V5 已于 2026-12-07 阶段 5 盲测验收通过并接管 2026-12-28 锚点日（V2 退役）⇒ 上表 V5 行的「阶段 2 未通过验收」是 2026-12-04 的旧状态，**以 `manu/memory/.slim_memory.md` 的 2026-12-07 / 12-08 条目为准**。
- 🔴 **V6 不得写** `runs/etf_rotation_results/{v1,v2,v3,v4,v5}/**` 与 `<DATASET_ROOT>/{v2,v4,v5}/**`；只能落 `.../v6/**`（双根化铁律 §十六）。
- 🔴 **V6 允许 import V5**（设计基座，**只读引用** `config_v5` / `arms.*` / `execution.*` / `features.*` 与 V5 的 `features_daily.csv`）；**禁止 import v1/v2/v3/v4 可执行模块**（隔离探针 B1/B2/B3）。
- 🔴 **V6 阈值单一事实源** = `v6/config_v6.py`（overlap 0.20 / corr60 0.75 / window 60 / fail-closed / force_sell=True）；**开盲前**已落 `<RESULTS_ROOT>/v6/blind/_pre_unseal_frozen.json`（含源码与数据 md5）⇒ One-Shot，盲窗跑完不许回头改配置。

### v8 登记（2026-12-14 · **补登记**：v8 于 2026-12-10 开工时未登记本表，本轮补上）

| 版本 | 状态 | 代码位置 | 产物根 | 冻结判据 | 说明 |
|:--|:--|:--|:--|:--|:--|
| **v8** | **研究分支 · 开发完成**（不进实盘；是否上线由用户拍板）：六项完成判据 ＋ 结果入档 ＋ 单测 / 同源对照 / 独立重算 **全部通过**；**现役口径产物 ＝ v8.2（自洽）**：drop_previous_test / all_60d / warmup 60 / 剔北交所 / 严格 embargo 7 天 / ST 过滤真生效 | `manu/etf_rotation/v8/`（`data/ features/ models/ backtest/ evaluation/ probes/ reports/ tests/`） | 结果根 `<RESULTS_ROOT>/v8/`（**v8.1 ＝ 12-14 修复前披露值的历史产物**；**v8.2 ＝ 现役自洽产物**）；数据根 `<DATASET_ROOT>/v8/`（外部数据 `<DATASET_ROOT>/v8/external/`，**项目外**） | ① 与 `v5/` `v6/` **零 import / 零读 / 零写**（v5 全部 `.py/.sh` 聚合 md5 `9e5ab57ca0347eb64bf1000f5af692a3` 不变）② 单测 `pytest manu/etf_rotation/v8/tests -q`（**340 passed @2026-12-15**，服务器 `ql` env）③ 产物 `deliverables.complete=true` / `missing=[]` ＋ `verify_metrics.py` **69 项 0 失败**（全量 ＋ 800 只各一遍）＋ `pit_coverage` 自洽复核 **100/100 与 101/101** | **严格口径 A 股中短频宽截面选股**（bagged LightGBM，H=5，Top-K 25 / 缓冲 45）＋ PIT 行业 / 对数市值 strict 中性化 ＋ ST 过滤 ＋ 事件驱动回测（真 Exp-3 行业上限）。**用户 2026-12-10 指定为例外**（`rules.md §十四.196` 第 4 条）。**报告**：`manu/etf_rotation/v8/reports/v8_summary.md`（现役口径 **§9.9** / 披露修复 **§9.10** / v8.2 自洽重跑 **§9.11**）＋ `phase3_strict.md §12 / §13 / §14` |

- 🔴 **v8 不得写** `<RESULTS_ROOT>/{v1,v2,v3,v4,v5,v6}/**` 与 `<DATASET_ROOT>/{v2,v4,v5}/**`；只能落 `<RESULTS_ROOT>/v8/**` 与 `<DATASET_ROOT>/v8/**`（双根化铁律 §十六）。
- 🔴 **状态四态归一 = 研究分支**（不进实盘）；完成判据见 `rules.md §十四.199` 第 1 条（六项 ＋ 结果入档 ＋ 单测 / 同源对照 / 独立重算 ＋ 改口径后全量重跑）。
- 🔴 **口径拍板**：五项见 `rules.md §十四.199` 第 2 条；剩余三项（折几何 = drop_previous_test / 特征 NaN 门禁 = all_60d / `ivol_60` 保留）见 `rules.md §十四.201`（2026-12-14 已拍板）；现役口径定版见 `rules.md §十四.202`。
