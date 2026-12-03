# 🔴 ETF 穿透评分 · **V2 对齐版**（2026-11-17）

> V1（`manu/etf_rotation/` 根目录）**冻结为 baseline**，V2 在本目录**独立分支**实现：
> 本包**不 import、不改写** V1 的 `config.py` / `backtest.py` / `qlib_scores.py` /
> `analyze.py` / `engine/*`；V1 的既有产物全部保留。

## 一句话口径

**把「训练目标 / 输入特征 / 数据口径 / 评估口径」与「月频实盘执行」对齐到同一个
20 交易日尺度上**，并且**不许**用测试集调参。

🔴 **2026-11-17 夜班口径变更**：**调仓节奏 cadence（`rebalance_every_n_days`）已进
val 段搜索空间**（候选 `{20, 40, 60, 90}`）—— 原因：用户红线「换手 16.57× → **≤4×**」
在 cadence = 20 的折叠常量下**不可达**（val 实测最低 **12.32×**，结构性来源 =
「持仓跌破 MA ⇒ 无条件卖出」）。⇒ **cadence ≠ 20 时，换手与 V1 的 16.57× 不是同一口径，
不可直接对比**；**cadence = 20 也只是「节奏」相同，换手权重基准仍不同源 ⇒ 只趋势性对比**。
🔴 **结构性张力（必须披露）**：val 段只有 ≈2 年（46 个信号日）⇒ cadence 20/40/60/90 ⇒
调仓次数 **23 / 12 / 8 / 6** ⇒ **「≤4×」与「val 段样本充足（`CADENCE_MIN_REBALANCES = 12`）」
在 2 年窗口下不可兼得** ⇒ 选参照旧（不改口径），但 `n_rebalances` / 样本充足性
必须写进选参闸门输出、冻结产物与成绩单，最终判据交给**盲测段（2024–2026）**。

## 三对齐

| # | 对齐项 | V1 | V2 |
| --- | --- | --- | --- |
| ① | **Label = 执行周期** | `Ref($vwap,-2)/Ref($vwap,-1)-1`（**1 日**） | `Ref(Mean($vwap,11),-25)/$vwap-1`（**t+15~t+25 窗口均价**） |
| ① | **消融 5 日内超短线反转特征** | 无 | `ROC5` 精确剔名（`features.py`）——**默认口径就是消融**（用户 2026-11-17 纠正：「把 5 日以内的超短线反转特征消融掉」⇒ 消融是**对齐动作本身**，不消融才是对照组）｜`baseline_full` = **对照臂** |
| ② | **历史真实成分股/权重** | 2026-11-04 单快照（未披露口径） | 同源快照，但**强制标注前视偏差 + 给出偏差上界**（`constituents.py`） |
| ② | **真实流动性约束** | 无 | 停牌 / 涨停不可买 / 跌停不可卖（`liquidity.py`） |
| ③ | **Cost-Aware 评估** | 佣金+滑点入账，**Rank Buffer 不进换手** | 佣金+滑点+**Rank Buffer 留存量**全部计入换手与净值（`backtest_v2.py`） |

## 一条时间线红线（**硬隔离**）

| 段 | 区间 | 用途 |
| --- | --- | --- |
| 训练（名义） | 2016-01-01 ~ 2021-12-31 | — |
| **训练（实际）** | 2016-01-01 ~ **2021-11-26** | embargo=**25** 交易日裁剪 |
| 验证 | 2022-01-01 ~ 2023-12-31 | **超参搜索只许在这里做** |
| 测试 | 2024-01-01 ~ 2026-11-03 | **单盲只跑一次**（token 封存） |

- **embargo 为什么是 25 而不是 20**：标签窗口末端 = t+25 ⇒ 只裁 20 天时，训练末样本的
  标签窗口会伸到 2022-01-10 ⇒ 与验证段**重叠 6 个交易日** ⇒ 结构性泄露。
  取 `max(20, 25) = 25`（仍满足「≤ 2021-12-31 前第 20 个交易日」这条上界）。
  ⇒ `splits.assert_no_label_overlap` 是**会真报红**的硬断言（字面 20 天口径 ⇒ 抛错）。

## 🔴 5 折滚动前推（expanding window，2026-11-18 起）

**为什么加**：val 段只有 2022–2023 两年（484 个交易日）⇒ 月频只有 **~24 个调仓点**
⇒ 拿 24 个样本点去搜 240 组超参 = **必然过拟合**；且这两年是单边熊市 ⇒「躺平装死」
天然占优 ⇒ 搜出来必然是「蜗牛参数」。

| 折 | 训练段（embargo 裁剪后） | 训练末样本标签窗口结束日 | 验证年 |
| --- | --- | --- | --- |
| 1 | 2016-01-01 ~ 2018-11-23 | 2018-12-28 | 2019 |
| 2 | 2016-01-01 ~ 2019-11-26 | 2019-12-31 | 2020 |
| 3 | 2016-01-01 ~ 2020-11-26 | 2020-12-31 | 2021 |
| 4 | 2016-01-01 ~ 2021-11-26 | 2021-12-31 | 2022 |
| 5 | 2016-01-01 ~ 2022-11-25 | 2022-12-30 | 2023 |

- 5 折 OOS 拼成 **2019–2023**（~1,200 个交易日、~60 个月频调仓点）⇒ 同时含牛/熊/震荡；
- embargo 从**验证段起点倒推**（`emb + 1` 个交易日）⇒ 标签窗口**绝不跨界**；
- 🔴 **偏差披露**：用户规格写「2015 起训」，本工程训练段起点 = **2016-01-01**
  （数据本身从 2016 起）⇒ 折 1 训练段少 1 年；
- 🔴 **测试段（2024–2026）单盲已消耗** ⇒ 滚动前推产出的候选参数**不得**回头用它验收；
- **压缩自由度**：cadence=20 焊死、top_k=5 锁死、hold_buffer ∈ {2,3,5}。

```bash
# 5 折滚动前推（产物落 <v2 产物根>/_walkforward/）
python manu/tools/v2_walkforward_probe.py --out-subdir _walkforward

# 🔴 折 1（2019）要可评 ⇒ ETF 行情面板必须**往前补到 2018**
#    （封存面板起点 = 2020-01-02 ⇒ 没有 2019 的价格 ⇒ 折 1 会「作废」）
#    面板构造：**封存段逐位不变 + 同口径(qfq)前置历史**，见下方「行情面板口径」
python manu/tools/v2_build_merged_panel.py \
    --canon <datasets/manu/etf_rotation/datasets/etf/etf_prices.csv> \
    --tail  <datasets/manu/etf_rotation/datasets/etf_ext_qfq/etf_prices.csv> \
    --out   <datasets/manu/etf_rotation/datasets/etf_ext/etf_prices_merged_2018.csv> \
    --seam-from 2020-01-02 --seam-to 2020-01-23
python manu/tools/v2_walkforward_probe.py --out-subdir _walkforward_ext2018 \
    --etf-prices-csv <datasets/manu/etf_rotation/datasets/etf_ext/etf_prices_merged_2018.csv>
```

### 行情面板口径（🔴 复权必须同口径）

封存面板是 **``adjust="qfq"``（前复权）**。早先有一版增量抓取写死 ``adjust=""``（不复权）
⇒ **不是同一个价格尺度**（实测 296 只里 **84 只**的中位比值 ≠ 1，有 0.309 / 3.0 / 6.0 这类
分红 / 份额折算因子）⇒ 混用会让 MA / 动量 / 阈值判断全错。
合并面板的对账结论（`manu/tools/v2_price_panel_check.py`）：

| 对账项 | 结果 |
| --- | --- |
| 封存面板 vs 同口径全量重抓（2020-01-02 ~ 2026-11-10，307,840 行 / 296 只） | **293 只逐位一致**；3 只中位相对偏差 ≤ 0.94%（期间分红 ⇒ qfq 整体缩放） |
| **拼接段**（2020-01-02 ~ 2020-01-23，73 只 / 1,151 行） | 最大中位相对偏差 **0.0** ⇒ qfq 基准与请求区间无关 ⇒ 可直接拼接 |
| 合并面板 | 333,630 行 / 297 只 / 2018-01-02 ~ 2026-11-10（封存段**逐位不变**） |

### 实测结果（2026-11-18 跑批；OOS = 2019–2023 五折拼接，**0 折作废**）

最优：**``pure_E_native`` + hold_buffer=2 + 负分闸门 off**（cadence=20 / top_k=5 焊死）

| 指标 | 5 折 OOS（2019–2023） | 旧 V2 基线（``v2_frozen_ma120_80`` b=2） |
| --- | --- | --- |
| 年化收益 | **13.51%** | 5.87% |
| 最大回撤 | **−32.29%** | −46.60% |
| 年化超额（几何，扣费后） | **+7.39%** | +0.16% |
| 年化换手（单边） | 14.10× | 12.73× |
| 成本拖累 | 4.43% | — |
| ETF 层 20 日 RankIC | 0.0488（t=0.795 / 54 截面） | 0.0293 |

分折（年化 / 回撤 / 年化换手）：2019 **+39.02%** / −14.84% / 6.10×；
2020 **+65.31%** / −16.90% / 13.67×；2021 −8.14% / −28.55% / 12.81×；
2022 +11.09% / −18.64% / 18.21×；2023 −19.87% / −22.86% / 19.73×。

🔴 三条**跨周期**结论（5 折 OOS 比 2 年熊市 val 段可信得多）：

1. **动量项确实在吃 Alpha**（用户归因文档的结论被独立验证）：
   ``E_mom_native``（alpha 0.5 + 动量 0.5）超额 **−0.84% ~ +1.79%**、回撤 −49%~−53%
   ⇒ 远差于纯 E（+7.39%）。
2. **负分空仓闸门在 5 折上**是**净负贡献**（同一方案/缓冲带：+3.21% vs +7.39%）
   ⇒ 它是为「单边熊市 val 段」设计的，跨周期反而砍掉了上涨年的收益。
3. **同族上限**略负（+5.23% vs +7.39%）⇒ 纯 E + top-5 等权更优。

🔴 换手 14.10× 仍**远高于 ≤4× 红线**（cadence=20 下的**结构性**结果，不是没搜到）；
ETF 层 RankIC 仅 0.0488（t=0.795）⇒ **ETF 层排序信号偏弱**，超额更多来自
「纯 E + 等权 + 月频」的组合结构，而非强个股信号的直接兑现 ⇒ 这一点必须写进结论。

## 🔴 分工：**S 层管月频进攻，TA + 规则层管日频防守**（2026-11-18 目标文档）

| 层 | 职责 | 频率 | 落地位置 |
| --- | --- | --- | --- |
| **S 层（V2）** | 穿透分预测（20 日前瞻标签）⇒ **月频进攻** | **月频（cadence=20）** | `manu/etf_rotation/v2/`（本目录） |
| **ETF 层（V2）** | `E = W×S` → 过滤 → 排序 → **Rank Buffer** → 目标权重 | 月频 | `v2/etf_layer.py` |
| **TA 陪审团 + 规则层（V1 链）** | **日频防守**：① 急跌刹车 ② 宏观降仓（权益上限压到 **25%~35%**）③ 均线破位止损 | 日频 | `manu/etf_rotation/final_rebalance_plan.py` / `daily/` |

- 🔴 **按月训练的模型天生是慢变量**，对单日突发急跌反应偏慢 ⇒
  **不要**让 V2 去兼职猜短线波动 ⇒ 日频防守全部交给已经跑通的 TA + 规则层。
- 🔴 **V2 与每日链之间目前**没有**任何接口**（`daily/` 里搜不到 `v2` / `frozen_params`），
  唯一 seam 是 S 层 CSV（`daily_config.STOCK_SCORES_CSV`）⇒
  **V2 现在仍是研究/回测侧产物**，尚未接入实盘每日链（缺口，如实披露）。
- 🔴 **急跌刹车此前在每日链里不可达**（研究链实现了，但每日链从不传
  `--nav` / `--nav-peak` ⇒ `nav_state` 恒为 `None`）⇒ 已补
  `daily/nav_state.py`（净值序列 + 峰值，跨日持久化）并接线。

## 模块地图

| 文件 | 职责 |
| --- | --- |
| `config_v2.py` | **唯一配置源**（切分 / 标签 / 成本 / 消融组 / V1 baseline 对照） |
| `splits.py` | 交易日历 + embargo 裁剪 + **硬断言** |
| `labels.py` | 标签口径（pandas 版 + qlib 表达式版 + 基准超额 + 排名不变性证明） |
| `features.py` | Alpha158 清单（只读 qlib 上游）+ **按名消融** |
| `constituents.py` | 成分股/权重快照 + 覆盖率 + **前视偏差上界** |
| `liquidity.py` | 停牌 / 涨停 / 跌停 / 可交易标记 |
| `metrics.py` | 年化 / MDD / Sharpe / RankIC / Cost-Aware 汇总 |
| `hyperopt.py` | **val-only 硬隔离**的网格搜索 + 参数冻结 |
| `evaluate.py` | **单盲只跑一次**（fail-closed token） |
| `backtest_v2.py` | Cost-Aware 回测（漂移权重换手 + Rank Buffer + 不可交易保持原仓） |
| `train_s.py` | S 层训练 + 打分（embargo 裁剪 + 冻结归一化 + 分块打分） |
| `etf_layer.py` | ETF 层：`E = W×S` → 过滤 → 排序 → **Rank Buffer** → 目标权重 |
| `run_v2.py` | 编排器（训练 → 消融 → 打分 → val 搜索 → 冻结 → 单盲 → 报告） |
| `report.py` | 成绩单渲染（缺失写「—」，**不编数字**） |
| `attribution.py` | ETF 层归因（**ETF 层面 20 日 RankIC** / 选中 vs 候选池拆解） |
| `probes/probe_v2_*.py` | 闸门探针（含**变异反证**） |
| `run_gates_v2.sh` | V2 全量闸门 |

## 跑法（服务器）

```bash
export OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 NUMEXPR_NUM_THREADS=4
export PYTHONHASHSEED=0
V2=/mnt/data/siping/runs/etf_rotation_v2_results

# 1) 训练 + 消融判定 + 打分 + val 搜索 + 冻结 + 单盲 + 报告（一条龙）
python manu/etf_rotation/v2/run_v2.py --stage all --out-dir $V2

# 2) V2 闸门（任何时候可跑；最终闸门**不许**带 --skip-artifacts）
bash manu/etf_rotation/v2/run_gates_v2.sh --log $V2/_gates_v2_final.log

# 3) V2 单测
python -m pytest manu/etf_rotation/v2/tests -q

# 4) 5 折滚动前推（选参权威 = OOS 2019–2023）⇒ 从 OOS 冠军冻结
python manu/tools/v2_walkforward_probe.py --out-subdir _walkforward \
    --etf-prices-csv <DATASET_ROOT>/datasets/etf_ext_qfq_merged/etf_prices.csv
python manu/tools/v2_freeze_from_walkforward.py \
    --walkforward-dir <RESULTS_ROOT>/v2/_walkforward \
    --out <RESULTS_ROOT>/v2/frozen_params_wf.json
#   🔴 产出 `frozen_params_wf.json`（0444 只读）；**封存的 `frozen_params.json` 不动**
#      （它是一次性单盲登记 / 归因探针的指纹）⇒ 工具层直接拒写该文件名。
```

| `../tools/v2_val_attribution_probe.py` | **val 段三步手术**归因探针（纯信号层 / 降换手 / 负分闸门） |
| `../tools/v2_walkforward_probe.py` | **5 折滚动前推**探针（训练 + 打分 + OOS 拼接 + 选参） |
| `../tools/v2_freeze_from_walkforward.py` | **从滚动前推 OOS 冠军冻结参数** ⇒ `frozen_params_wf.json`（0444 只读；**拒写**封存的 `frozen_params.json`） |
| `../tools/v2_make_candidate_params.py` | 滚动前推产物 ⇒ **候选参数 + 验收口径**清单（JSON） |
| `../tools/v2_render_walkforward_report.py` | 滚动前推产物 ⇒ **中文验收报告**（Markdown；只许出现 2019–2023 OOS 数字） |
| `../tools/fetch_etf_prices_ext.py` | **扩展行情面板**抓取（`--adjust qfq` 前复权；**必须**与封存面板同口径） |
| `../tools/merge_etf_price_panels.py` | 扩展段 + 封存面板 **拼接**（先逐只比价 ⇒ 中位比值必须 = 1.0，不符即拒写） |
| `../tools/v2_price_panel_check.py` | 两个行情面板的**尺度一致性**审计（逐 code 中位相对偏差） |
| `../tools/v2_val_cadence_probe.py` | **cadence 逐档**探针（历史留档：2026-11-17 那轮 240 trial 的换手/调仓次数） |
| `../tools/v2_val_ma_sweep.py` | **MA 窗口**二次扫（与 cadence 强耦合 ⇒ 固定第一轮结果后才可混冻） |

## 🔴 分散闸门 OOS A/B 探针（`--threshold-grid` 阈值成组对照）

**探针脚本**：`manu/etf_rotation/probes/probe_diversity_oos_ab.py`
（闸门开 vs 闸门关 · 5 折滚动前推 OOS A/B 对照；🔴 只 import 生产件、
**不重写回测 / 不重写指标**，生产件一律只读）。

### `--threshold-grid` 用法（argparse 真实参数）

| 参数 | 默认值 | 含义 |
| --- | --- | --- |
| `--threshold-grid` | `""`（空 ⇒ 只跑 `config.DIVERSITY_*` 默认阈值那一组） | **阈值成组对照**，格式 `ov/corr/win[,ov/corr/win...]` |
| `--out-dir` | `""`（空 ⇒ 自动落 `/mnt/data/siping/runs/etf_rotation_results/diversity_oos_ab_<YYYYmmddTHHMMSS>/`） | 产物目录 |
| `--panel-csv` | `""`（空 ⇒ 依次试脚本内置的两个面板候选） | 行情面板（逗号分隔候选，**按顺序试**） |
| `--gate-price-panels` | `prod_2020plus,ext_2018` | 闸门用的行情面板候选 |
| `--refill-depth` | `30` | 顺延补位时最多取多少个候选 |

- **格式**：`ov/corr/win` 三段（`/` 分隔），多组之间用 `,` 分隔；`ov` = 穿透成分重叠度阈值
  （浮点）、`corr` = 相关系数阈值（浮点）、`win` = 相关系数回看窗口（整数交易日）。
- **示例**（argparse help 原文）：`--threshold-grid "0.20/0.75/60,0.20/1.01/60"`。
- **格式错**（段数 ≠ 3）⇒ 脚本直接 `SystemExit`，原文
  `--threshold-grid 格式错：{spec!r}（应为 ov/corr/win）`。
- **落盘标签**：每组阈值在产物里标成 `ov<ov>g_c<corr>g_w<win>`（如 `ov0.2_c0.75_w60`）；
  不传 `--threshold-grid` 时那一组叫 `default`。
- 🔴 **只做敏感性分析**：生产阈值仍以 `config.DIVERSITY_*` 为**唯一事实源**，
  本参数仅供本探针**旁路覆盖**，结果**逐行落盘标明阈值**。
- ⚠ `legacy_asc`（缺陷态复现）臂**只在默认阈值**上跑 ⇒ 一旦传了 `--threshold-grid`，
  该臂**不再**跑（脚本刻意不占额外机时）。

### 产物落盘位置与各 csv 含义

**落盘位置**：`/mnt/data/siping/runs/etf_rotation_results/diversity_oos_ab_<YYYYmmddTHHMMSS>/`
（`--out-dir` 可改；🔴 **不许写 `/tmp`**）。

| 产物 | 含义 |
| --- | --- |
| `ab_summary.csv` | **每臂一行**：OOS 汇总（年化 / 回撤 / Sharpe / 换手 / 单边换手 / 超额 / RankIC / 持仓数）＋ `threshold_label` / `overlap_thresh` / `corr_thresh` / `corr_window` / `gate_price_panel` / `order_mode` / `refill` |
| `ab_per_fold.csv` | **每臂 × 每折一行**：折号 / 年份 / 年化 / 回撤 / 换手 / 单边换手 / 调仓次数 / 持仓数 |
| `gate_triggers.csv` | **闸门逐条触发记录**：日期 / 被拦标的 / 与谁冲突 / 冲突类型 / 权重重叠度 / 相关系数 / 原因（顺延补位另记 `kind=refill_in`） |
| `gate_holdings_stats.csv` | **逐日闸门持仓统计**：基准持仓数 / 闸门后保留数 / 被剔除数 / 保留与剔除清单 |
| `panel_attempts.csv` | **行情面板候选的尝试记录**：试了哪个面板、是否复现冻结件基准、逐项差 |
| `ab_summary.json` | 同 `ab_summary.csv` ＋ 冻结件基准、实际采用面板、生产阈值（`config.DIVERSITY_*`） |

🔴 **口径自证（脚本内建）**：闸门关臂的 OOS 指标必须与冻结件
`v2/_walkforward_ext2018/oos_grid.csv` 冠军臂（`pure_E_native,hold_buffer=2,gate=off`）
**逐项对上** ⇒ 对不上 = 口径漂移 ⇒ **直接停、不许往下做**
（此时只落 `panel_attempts.csv`，退出码 `2`，不产出结论）。

### 一条可复制的完整命令（🔴 执行机 = 服务器 `192.168.99.40`）

```bash
# 执行机 = 服务器 192.168.99.40（ssh 端口 32222；本机必须 -F /dev/null）
ssh -F /dev/null -p 32222 huangzhe@192.168.99.40
cd /tmp/pycharm_project_3b68a403
export OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 NUMEXPR_NUM_THREADS=4
export PYTHONHASHSEED=0
/home/huangzhe/anaconda3/envs/ql/bin/python manu/etf_rotation/probes/probe_diversity_oos_ab.py \
    --threshold-grid "0.20/0.75/60,0.20/1.01/60" \
    --out-dir /mnt/data/siping/runs/etf_rotation_results/diversity_oos_ab_$(date +%Y%m%dT%H%M%S)
```

> 📌 服务器上的重活**必须用 `setsid nohup` 脱离 SSH 会话**（否则 SSH 断开即死），
> 日志落在 `/mnt/data/`（`manu/memory/rules.md` §十）。

### 🔴 口径警告：**这是重活，只能在服务器跑**

本探针依赖 `/mnt/data` 上的**真实数据**（行情面板 / 成分权重 / 冻结件
`v2/_walkforward_ext2018`）与 **V2 冻结件** ⇒ 属**重活** ⇒
**必须**在服务器 `192.168.99.40` 上跑（依据 `manu/AGENTS.md` §铁律十「算力归属」：
重活一律上服务器，host 只做编辑 / 抽检 / 文档）。
**本地跑不出结果**：脚本里的数据与产物路径**硬编码在 `/mnt/data/...`**，
而本机 `/mnt/data` **不存在**（本机只有**只读** SSHFS 镜像 `/home/manu/mnt/data`）
⇒ 本地跑只会得到缺数据的假失败；且本地**不得**擅自启动回测等重活
（`manu/AGENTS.md` §铁律一）。

## 🔴 已知局限（如实披露，不掩盖）

1. **历史真实成分股/权重不可得**：akshare `fund_etf_holdings_tx` / `fund_etf_pcf`
   都不提供历史 PCF ⇒ 回测用 2026-11-04 快照倒推历史（V1 同款结构性问题）。
2. **ETF 逐日停牌数据本地缺失** ⇒ 停牌标记用「**零成交**」近似；
   🔴 **涨跌停用「日涨跌幅 ≥/≤ 9.5%」近似**（`config_v2.LIMIT_THRESHOLD`）⇒
   ① 对 ±20% 涨跌停品种（跨境 / 商品 ETF）判不出板（**偏保守**地把正常票当成不可买）；
   ② 真实判板应看「收盘价 == 涨跌停价」，本项目未取到涨跌停价字段。
   ✅ **ETF 层真实流动性约束已接入**（`run_v2.build_etf_tradable_maps`）：
   可买 = `not suspended and not limit_up`｜可卖 = `not suspended and not limit_down`。
3. **S 层超参未在 val 重搜**：照抄 V1 个股线 2026-11-04 在 val 段选定的值
   （lr=0.02 / rounds=500）；算力让给 ETF 层搜索。
4. **换手口径与 V1 不同源**：V2 用「调仓前**漂移**权重」，V1 用「上期**目标**权重」
   ⇒ V2 换手更严 ⇒ 对比偏向 V2 吃亏。
5. **Sharpe 口径与 V1 不同**：V2 用标准口径，V1 是「年化 / 年化波动」的粗口径。
6. 🔴 **调仓节奏 cadence 已于 2026-11-18 锁死 = 20（严格月频），不再进搜索空间**
   （历史留档：`config_v2.REBALANCE_CADENCE_GRID_LEGACY` = {20, 40, 60, 90} 是
   2026-11-17 那轮的搜索空间）⇒ 与 V1 的 16.57× 只能**趋势性**对比
   （换手权重基准仍不同源：V1 = 上期目标权重 / V2 = 调仓前漂移权重）。
7. 🔴 **val 段（2022–2023）样本量不足 + 风格偏科**：484 个交易日 ⇒ 月频仅 ~24 个
   调仓点；且两年是单边熊市 ⇒ 「少动」天然占优 ⇒ **val 段选出的参数普遍水土不服**
   ⇒ 已升级为 **5 折滚动前推**（见上）；但 2024–2026 单盲**已消耗**，
   新候选**不能**回头用它验收（需新盲测窗口或用户显式授权）。
8. 🔴 **换手 ≤4× 在任何配置下都不可达（结构性）**：5 折 OOS 实测冠军换手 **14.10×**
   （`hold_buffer` 2/3/5 ⇒ 14.10 / 13.20 / 11.92×；val 段折叠常量最低 **12.32×**；
   2026-11-17 那轮 240 trial 的最低 **5.305×** 出现在 cadence=90）
   ⇒ 降换手只能靠「**月频 + Rank Buffer（宽出严进）**」，
   **拉长调仓周期已被证伪**（cadence=90 超额仍负，且它正是单盲亏钱的直接原因）
   ⇒ 换手只作**并列披露**，不作选参硬门槛（目标函数里的惩罚项**已封顶** 0.02）。
9. 🔴 **选参权威已从 val 段迁到 OOS**：2 年 val 窗口下，能把换手压到 ≤4× 的
   cadence 档（60 / 90）在 val 段只有 **8 / 6** 次调仓 ⇒ 其年化 / 回撤**噪声主导**
   ⇒ **不可据此选参**；现在以 **2019–2023 五折滚动前推 OOS** 为权威
   ⇒ 但 **2024–2026 单盲已消耗**，新候选**不能**回头用它验收
   （需新的盲测窗口或用户显式授权）。
10. 🔴 **ETF 行情面板的起点决定哪几折可评**：封存面板起点 = **2020-01-02**
    ⇒ 若直接用它跑折 1（验证年 2019）⇒ **无行情 ⇒ 该折作废** ⇒ OOS 实际窗口退化成
    2020–2023（≈48 个月频样本，**不是**目标文档要的 ≈60）。
    ⇒ 已用 **同口径（qfq）扩展段**把面板起点前推到 **2018-01-02**
    （`manu/tools/fetch_etf_prices_ext.py --adjust qfq`
    ＋ `manu/tools/merge_etf_price_panels.py`（拼接前**逐只比价**：重叠区 73 只中位比值
    **恰为 1.0**、零离散 ⇒ 不过即拒写）
    ＋ 并行 session 的 `manu/tools/v2_build_merged_panel.py` / `v2_price_panel_check.py`）
    ⇒ 实跑结果：**5/5 折全部评分、0 折作废，实际 OOS 窗口 = 2019-01-01 ~ 2023-12-31**
    （1209 个 OOS 交易日、~60 个月频调仓点 ⇒ **达到**目标文档要的样本量）。
    🔴 早先有一版扩展面板用 ``adjust=""``（**不复权**）⇒ 296 只里 **84 只**与封存面板
    比值 ≠ 1（0.309 / 0.358 / 3.0 / 5.0 / 6.0 = 分红 / 份额折算因子）⇒ **不可混用**。
11. 🔴 **涨跌停 / 停牌标记仍只覆盖 2020+**（来自默认面板）⇒ 2018–2019 那两年
    **没有**流动性约束（覆盖期外）⇒ 早期折的回测偏乐观。
12. 🔴 **V2 尚未接入实盘每日链**：`daily/` 里读不到 `v2` / `frozen_params`
    ⇒ 唯一 seam 是 S 层 CSV ⇒ V2 仍是**研究/回测侧**产物。
