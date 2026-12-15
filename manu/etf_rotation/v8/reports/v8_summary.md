# v8 工程诊断报告（A 股中短频宽截面选股 + 事件驱动回测）

> 日期：2026-12-10 ｜ 执行机：**服务器** `192.168.99.40:32222`（`/tmp/pycharm_project_3b68a403`，env `ql`，Py3.12.16 / qlib 0.9.8）
> 代码根：`manu/etf_rotation/v8/`（**与 `v5/` `v6/` 平级、零 import / 零读 / 零写**）
> 产物根：`<RESULTS_ROOT>/v8/`（`/mnt/data/siping/runs/etf_rotation_results/v8/`）——**仓库内零数据件**
> 🔴 **2026-12-14 订正**：**全量严格口径跑批已跑完**——2026-12-11 **下午** pid=2014598（`start=2012-09-06` / **46 折** / `warmup_days=60` / 剔北交所）**46/46 折无报错、`deliverables.complete=true`**（详见 **§9.8**）。
> 🔴 **但 v8 仍未开发完成**：该结果属**无 PIT 退市 / ST 过滤的基线口径**（退市股 599 只 PIT 覆盖 0、ST 未知 3,088 只，压力测试 p=0.05 即由正转负）；同日上午 pid=1941683 的 95 折跑批（第 9 折 fail-closed）**已作废**（过程留档见 §9.1~§9.7）。
> 🔴 **2026-12-14 续（§11）**：**ST 历史重建（沪·北）深市 ground truth 校验已达标**（precision **0.9863** / recall **0.9866**，`pass=true`；v8 单测 **330 passed**），退市股 PIT 行业 / 股本兜底已落地，沪·北 3,075 只抓取进行中；严格 embargo / 折几何 / NaN 门禁能力已落地（**D1 / D2 仍待拍板**）⇒ **改口径后的全量重跑仍未做，v8 仍未开发完成**。
> §1~§8 的数字仍是 **800 只子集的 Phase 1~3 口径**，§10 是 Milestone 0 的 800 只对照；本文件其余章节里的 `full_run=false` / `full_run_authorized=false` 均为**起跑前**口径。
> 🔴 **2026-12-15 最终订正（以本行为准）**：**v8 已开发完成** —— 现役口径产物 ＝ **v8.2**（自洽重跑，见 **§9.11**；全量 17,185.4 s / 46 折 / OOS 2,898 日 / deliverables 齐全 / 单测 340 / 两份独立重算 69 项 0 失败 / pit_coverage 自洽 100/100 与 101/101）。上面各条「v8 仍未开发完成 / 未完成」**只对 12-11 / 12-14 当时状态成立**；**当前实验总结见 §0.1**。

---

## 0. 一页结论

| 问题 | 答案 |
|:--|:--|
| 信号成立吗？ | ✅ 费前：bagged LightGBM 样本外 **RankIC 0.0924 / ICIR 0.6088 / 胜率 74.03% / 十分组单调性 0.9879 / 顶底差 +1.024%（5 日）**，22 折**全为正** |
| 100 万能不能跑起来？ | ✅ 25 只 × 4% ≈ 4 万/票，100 股取整 + 最低 5 元佣金下**可执行**；现金不足部分成交 134~145 次，**闲置率均值 0.29%~0.31%** |
| 摩擦吃掉多少？ | 🔴 **Fee Drag 15.7%~21.1%**（费税滑点 / 费前盈利）；年化双边换手 **38~54 倍**（平均净值口径） |
| 哪组最好？ | ✅ **Exp-2 Hold Buffer(25/45)**：费后年化 **24.53%** / 夏普 **0.9779** / MDD **−27.37%** / 卡玛 **0.8963** / 换手 **38.25** / Fee Drag **15.74%** |
| 优化器有用吗？ | ❌ 本轮**没有**：行业上限无映射 ⇒ 未施加（degraded）；只剩换手惩罚，而**惩罚到能压换手时收益就塌**（λ=5 ⇒ 费前 13.03%）。见 `phase3_ablation.md` §3–§4 |
| H 越短越好吗？ | ❌ **不是**：H=3 费前年化 27.93%（H=5 为 27.35%）**更高**，但费后 23.67%（H=5 为 24.53%）**更低**——换手 60.08 vs 38.25、**Fee Drag 22.93% vs 15.74%** ⇒ 摩擦把短周期的费前优势吃光。见 `phase3_ablation.md` §8 |
| 结论对参数敏感吗？ | ✅ **不敏感**：K×缓冲带 网格（K=20/25/30 × 缓冲 35/45/60）的费后年化只在 **23.16%~24.95%**（≈1.8pp）区间内摆动，**Exp-2 > Exp-1 > Exp-3 的排序不变**。见 `phase3_ablation.md` §9 |
| 有没有偷看未来？ | ✅ **LEAK=0**：`test_leakage.py` 9 条（含「篡改 T+1 之后全部行情 ⇒ T 日特征与分数**逐字节一致**」＋「闸门非空转」），全仓 **184 passed** |
| 全量跑批（Phase 4）？ | ⚠️ **12-11 下午 46 折已跑完、交付件齐全**（IC 0.1021 / ICIR 0.9736 / Exp-2 费后年化 33.19%），但属**无 PIT 退市·ST 的基线口径** ⇒ **v8 未完成**（§9.8） |
| ST 历史重建（沪·北）？ | ⚠️ **深市 867 只校验已达标**（precision 0.9863 / recall 0.9866 / `pass=true`，§11.1）；**沪·北 3,075 只抓取进行中**，尚未 `consolidate` ⇒ ST 未知 3,088 只缺口**未闭环** |
| 退市股 PIT？ | ⚠️ 行业兜底覆盖 **344/594**（未覆盖 250 ＝ 北交所 430xxx ＋ 2 指数）、股本 **342 只**；全区间覆盖率报告未跑（§11.2） |

## 0.1 2026-12-15 **当前实验总结**（现役 v8.2 · 研究分支 · 开发完成）

| 维度 | 结论 |
|:--|:--|
| **定位** | 严格口径 A 股中短频宽截面选股（bagged LightGBM，H=5，Top-K 25 / 缓冲 45）＋ PIT 行业 / 对数市值 strict 中性化 ＋ ST 过滤 ＋ 事件驱动回测（真 Exp-3 行业上限）；**研究分支、不进实盘**（是否上线由用户拍板） |
| **现役口径**（用户 12-14 拍板） | 起点 2012-09-06（fetch_start 2012-06-13，warmup **60**）/ 折几何 **drop_previous_test**（46 折，训练窗 448~504 日）/ 特征 NaN 门禁 **all_60d** / embargo **严格 7 天** / 训练窗冻结参数标准化 / 剔北交所（市场收益代理口径不变）/ ST 过滤（深市真值 ＋ 沪·北公告重建）/ `ivol_60` 保留同日截面均值 |
| **数据底座** | 退市股 PIT 行业·股本兜底（**剔北交所 100%**）；沪·北历史 ST 重建（深市 ground truth precision 0.9863 / recall 0.9866，`pass=true`，覆盖 3,075 只）；全区间覆盖率（行业 98.61% / ex-BSE 99.93%，股本 98.67% / ex-BSE 99.98%，ST 已知率 99.79%）；逐日截面厚度 **fail-closed = 0** |
| **现役结果（全量 v8.2）** | 17,185.4 s / **46 折** / OOS **2,898 日** / deliverables 齐全；**IC 0.09994 / ICIR 0.93939 / 胜率 83.954%**；费后 **Exp-1 26.068% / Exp-2 27.505%（夏普 0.94217 / MDD −49.448% / NAV 16.35M）/ Exp-3 25.809%**；**ST 未知 13 只**；压力测试 `w_unk` 均值 0.0023~0.0025 ⇒ **不改变结论** |
| **800 只同源对照 v8.2** | 3,384.0 s / 46 折 / 2,898 日 / `same_source_sample=true`；IC 0.08875 / ICIR 0.80545 / 胜率 79.538%；Exp-2 费后 18.536%；ST 未知 2 |
| **验证链** | 单测 **340 passed**；`verify_metrics.py` 全量 ＋ 800 只各 **69 项 0 失败**；`verify_pit_coverage_fix.py` 自洽复核 **100/100 与 101/101（差异 0）**；与 v8.1 逐字段比对差异**仅** `pit_coverage` ＋ timing/资源/路径 ⇒ **核心数字零漂移** |
| **边界与残留（必须并列披露）** | ① `drop_previous_test` **只剔上一折**，更早折测试期仍在训练窗内；② **250 只北交所退市股无 PIT 源**（跑批剔北交所，不影响结果）；③ 与 **12-11 旧口径基线必须分列**（12-11 数字不得当现役引用）；④ **v8.1 ＝ 修复前披露值的历史产物**，披露字段一律引用 **v8.2** |
| **产物** | `<RESULTS_ROOT>/v8/phase3_strict_full_2012_v8.2.json`（＋`_series/`）、`phase3_same_source_800_2012_v8.2.json`（＋`_series/`）、`phase3_pit_coverage_check_{full,ss800}_v8.2.json`；数据根 `<DATASET_ROOT>/v8/`（特征分片 `features_full_2012_v8.2/`、`features_same_source_800_v8.2/`） |
| **复现**（服务器 `ql` env，线程 ≤4） | `python -m pytest manu/etf_rotation/v8/tests -q`；`python manu/etf_rotation/v8/probes/verify_metrics.py --product <产物>`；`python manu/etf_rotation/v8/probes/verify_pit_coverage_fix.py --artifact <产物> --out <json>`；重跑本身走 `probes/launch_full_when_idle.sh`（闸门 ＋ 60 s 看门狗） |
| **命名** | **v8.1 ＝ 12-14（历史）**、**v8.2 ＝ 现役**；**v1~v7 零改动**（今日实测 0 文件改动） |

## 1. 系统结构（`v8/`）

| 目录 | 内容 |
|:--|:--|
| `config_v8.py` | **硬约束单一事实源**：100 万 / `TOP_K=25` / `HOLD_BUFFER_RANK=45` / `LOT_SIZE=100` / 费率四分项 / `H_DAYS=5` / `TRAIN=504` `PREDICT=63` `EMBARGO=7` / 板块涨跌停（**含北交所 30%**）/ ST 5%（无源 ⇒ 披露）/ 三大数据缺口开关 |
| `data/` | `provider.py`（qlib cn_data 读取、**后复权口径**、禁用 `$change`/`$adjclose`）、`universe.py`（PIT 可交易池 + **6 类原因码**，含可选 `st_status` ⇒ `st`）、`poison.py`（泄漏测试用的未来数据投毒）、`mock_source.py`（无数据环境自检） |
| `features/` | `factors.py`（**29 个**纯量价/流动性/波动率因子）、`neutralize.py`（strict / **degraded** 双路 + 三处披露）、`label.py`（`y(T)=open(T+1+H)/open(T+1)−1`，逐日截面 winsorize-MAD + zscore/rankgauss）、`split.py`（walk-forward + `assert_no_overlap`）、**`chunked.py`（全市场分片管线：因子/标签按 symbol、逐日截面变换按 date；已证与整段逐位一致）** |
| `models/` | `CrossSectionalStandardizer`（训练窗冻结参数）、`ridge.py`、`gbdt.py`（huber）、`bagging.py`（多 seed） |
| `evaluation/` | RankIC / ICIR / 胜率 / 十分组单调性 / 顶底差（**纯统计，不计成本**） |
| `backtest/` | `engine.py`（事件驱动：T+1 开盘成交、T+1 锁仓、100 股取整、一字涨跌停拦截、停牌不可成交、逐笔费税、失败计数；可选 `st_status` ⇒ 信号日剔 ST 候选 + 成交日 5% 涨跌停）、`portfolio.py`（`topk` / `hold_buffer` / `optimized`）、`metrics.py`（费前/费后两套 + 换手 + Fee Drag） |
| `probes/` | `probe_cn_data.py` / `selfcheck_mock.py` / `smoke_phase1.py` / `run_phase2_signal.py` / `run_phase3_ablation.py` / `run_phase3_lambda_sweep.py` |
| `tests/` | 13 个测试文件 + `golden/neutralize_degraded_mock.json`；**184 passed**（含 `test_portfolio_optimizer.py` 优化器方向闸 10 条、`test_st_filter.py` ST 口径 8 条、`test_chunked.py` 分片等价性 + 落盘往返 11 条） |
| `reports/` | `phase1_data_probe.md` / `phase1_smoke.md` / `neutralize_perf.md` / `phase2_signal.md` / **`phase3_ablation.md`** / **`full_market_chunked.md`** / 本文件 |

## 2. LEAK = 0 单元测试通过日志（服务器实跑）

```
$ python -m pytest manu/etf_rotation/v8/tests/test_leakage.py \
          manu/etf_rotation/v8/tests/test_split.py \
          manu/etf_rotation/v8/tests/test_label.py -v
test_leakage.py::test_no_future_leakage_features[120]        PASSED
test_leakage.py::test_no_future_leakage_features[165]        PASSED
test_leakage.py::test_no_future_leakage_features[200]        PASSED
test_leakage.py::test_no_future_leakage_with_score_hook[120] PASSED
test_leakage.py::test_no_future_leakage_with_score_hook[165] PASSED
test_leakage.py::test_no_future_leakage_with_score_hook[200] PASSED
test_leakage.py::test_poison_only_touches_rows_after_cutoff  PASSED
test_leakage.py::test_all_factors_are_covered_by_the_gate     PASSED
test_leakage.py::test_leakage_gate_is_not_vacuous             PASSED
test_split.py::test_embargo_gap_is_respected                  PASSED
test_split.py::test_embargo_band_covers_training_label_horizon PASSED
test_split.py::test_assert_no_overlap_detects_insufficient_embargo PASSED
test_label.py::test_label_formula_matches_handcalc            PASSED
test_label.py::test_poison_changes_label_of_cutoff_day        PASSED
test_label.py::test_standardization_is_date_local[winsorize_mad] PASSED
test_label.py::test_standardization_is_date_local[zscore]     PASSED
test_label.py::test_standardization_is_date_local[rankgauss]  PASSED
test_label.py::test_zscore_differs_from_global_standardization PASSED
...（该三文件合计 **41 passed in 6.82s**，全部 PASSED）

$ python -m pytest manu/etf_rotation/v8/tests -q
184 passed, 10 warnings in 29.75s        # 10 条 warnings 全部是 test_portfolio_optimizer.py 里「无行业映射 ⇒ degraded」的披露（warnings.warn）
```

- **投毒法**：`data/poison.py` 把 `T+1` 及之后的**全部**行情改写（价格 × 极端因子 / 置 NaN / 打乱），
  断言 `T` 日的**特征矩阵与预测分数逐字节一致（bit-identical）**；且 `test_leakage_gate_is_not_vacuous`
  反向证明「如果真的偷看未来，这个闸会红」（防空转）。
- **embargo**：`EMBARGO_DAYS = 7 = H + 2`（需求书口径），`assert_no_overlap` 对「重叠」「隔离不足」都能判红。
- **标准化**：逐日截面内做（`test_standardization_is_date_local`），**禁止全样本均值方差**（`test_zscore_differs_from_global_standardization`）。

## 3. 费前 vs 费后绩效（Phase 3 主消融，2021-02-04~2026-10-29，1,386 日 / 277 次调仓）

| 指标 | Exp-1 `topk` 费前 | Exp-1 费后 | Exp-2 `hold_buffer` 费前 | **Exp-2 费后** | Exp-3 `optimized` 费前 | Exp-3 费后 |
|:--|--:|--:|--:|--:|--:|--:|
| 年化收益 | 27.907% | 24.122% | 27.345% | **24.527%** | 26.706% | 22.917% |
| 夏普（rf=0） | 1.1819 | 0.9566 | 1.1433 | **0.9779** | 1.1229 | 0.9076 |
| 最大回撤 | −24.15% | −28.12% | −24.73% | **−27.37%** | −24.06% | −27.97% |
| 卡玛 | 1.1554 | 0.8577 | 1.1057 | **0.8963** | 1.1100 | 0.8193 |
| 年化波动 | 23.121% | 26.228% | 23.618% | 25.904% | 23.592% | 26.711% |
| 期末净值（元） | 3,871,875.93 | 3,282,166.00 | 3,779,129.06 | **3,341,597.03** | 3,676,015.33 | 3,110,774.67 |

> **费前口径** = 假设不发生任何交易费用的 NAV（= 费后 NAV + 累计费用，恒等式精确成立）；
> **费后口径** = 实际扣佣金 / 过户费 / 印花税 / 滑点后的 NAV。闲置现金**不计息**（账户层收益不计入策略层）。

### 3.1 分年收益（费后；2021 自 02-04、2026 至 10-29 为不完整年）

| 年（交易日） | Exp-1 `topk` | **Exp-2 `hold_buffer`** | Exp-3 `optimized` | 读法 |
|:--|--:|--:|--:|:--|
| 2021（220） | +42.83% | **+42.33%** | +39.47% | 牛市：三组都吃满 |
| 2022（242） | −6.24% | **−0.39%** | −7.19% | 🔴 熊市：缓冲区少换手 ⇒ 几乎不亏 |
| 2023（242） | +16.06% | **+19.27%** | +15.81% | 震荡：缓冲区更稳 |
| 2024（242） | +35.87% | **+27.80%** | +42.97% | 🔴 牛市：缓冲区**让出**弹性 |
| 2025（243） | +62.41% | **+61.87%** | +54.89% | 三组都强 |
| 2026（197） | −4.29% | **−4.47%** | −6.29% | 🔴 弱市：**费前≈0、费后为负** ⇒ 摩擦吃掉全部 alpha |

> 费前对照（Exp-2）：2021 +48.01% / 2022 +3.47% / 2023 +21.33% / 2024 +28.15% / 2025 +60.76% / 2026 −1.28%。
> **结论**：Hold Buffer 是「用牛市弹性换熊市保护 + 低换手」，**不是**无条件更优；弱市里三组的 alpha 都会被摩擦吃光。

## 4. 年化双边换手率 ＋ Fee Drag

| 项 | Exp-1 | **Exp-2** | Exp-3 |
|:--|--:|--:|--:|
| 双边成交额（元） | 570,962,683.14 | **415,504,477.26** | 547,986,223.58 |
| 区间平均净值（元） | 1,922,191.62 | 1,974,958.71 | 1,870,318.47 |
| **年化双边换手（/平均净值）** | 54.01 | **38.25** | 53.27 |
| 年化单边换手（/平均净值） | 27.00 | **19.13** | 26.64 |
| 费税滑点合计（元） | 589,709.93 | **437,532.03** | 565,240.66 |
| 费前盈利（元） | 2,871,875.93 | 2,779,129.06 | 2,676,015.33 |
| **Fee Drag（侵蚀比例）** | 20.53% | **15.74%** | 21.12% |

- 费税分项（Exp-2）：佣金 121,889.24 / 过户费 4,155.04 / 印花税 103,735.51 / 滑点 207,752.24。
- **换手口径**：以**区间平均净值**为分母（`*_avg_nav` 键）。用**初始资金**做分母会把换手放大 ≈1.9 倍
  （Exp-1：103.81 vs 54.01），旧键保留仅备查，**报告一律以平均净值口径为准**。
- **需求书预警对照**：需求书说「双边日换手超过 30% ⇒ 一年吃掉 15%~20% 收益」。
  本轮**日均双边换手 ≈ 0.15~0.21**（年化 38~54 倍 ÷ 252）⇒ 实际 Fee Drag **15.7%~21.1%**，与预警区间吻合。
- 🔴 **H=3 对照（本轮新增）**：Exp-2 在 H=3 下日均双边换手 ≈**0.24**（年化 60.08）⇒ **Fee Drag 22.93%**
  （H=5 为 15.74%）；费前年化 +0.59pp、**费后年化 −0.86pp** ⇒ **短周期的费前优势被摩擦吃光**。
  ⚠️ H=3 用的是**另一套标签与 OOS 预测**（`y=open(T+4)/open(T+1)-1`），不是「同信号换调仓频率」；embargo 仍取 7 天。

## 5. 成交失败统计 ＋ 资金闲置率

| 失败原因（`BacktestResult.failures`） | Exp-1 | **Exp-2** | Exp-3 |
|:--|--:|--:|--:|
| **一字涨停买不进** `limit_up_buy` | 1 | 1 | 1 |
| **一字跌停卖不出** `limit_down_sell` | 2 | 2 | 2 |
| **停牌买不进 / 卖不出** `suspended_buy` / `suspended_sell` | 0 / 0 | 0 / 0 | 0 / 0 |
| 现金不足（部分成交）`cash_insufficient` | 134 | 145 | 94 |
| 现金耗尽（整笔放弃）`cash_exhausted` | 33 | 51 | 5 |
| 缺前收（无法判涨跌停）`limit_prev_close_missing` | 4 | 4 | 4 |
| 持仓停牌盯市 `stale_mark` | 9 | 7 | 8 |
| 信号日无次日 `signal_without_next_day` | 1 | 1 | 1 |
| **资金闲置率 均值 / 最大** | 0.2897% / 100% | 0.3053% / 100% | 0.3077% / 100% |
| 期末现金（元） | 318.39 | 12.63 | 203.45 |

- 闲置率最大值 100% 只出现在**建仓首日**（T 日出信号、T+1 才成交）⇒ 是 T+1 制度的一天错位，不是「钱躺着」。
- 涨停/跌停事件很少（1 / 2 次）：判定口径 = `open(T+1) ≥ close(T)×(1+limit)`（主板 10% / 创业板·科创板 20% / 北交所 30%），
  **同一后复权价格空间**，禁用 `$change`。**ST ±5% 无法施加**（无状态源）。

## 6. 全部口径警示（读结论前必须看）

1. **子集 ≠ 全市场**：800 只分层抽样（`seed=20261210`；main 320 / 创业板 120 / 科创板 120 / **北交所 240**）——
   北交所配额 30% 远高于其全市场占比 ⇒ **覆盖率与收益绝对值不可外推**到 6,178 只全市场。**全量已于 2026-12-11 下午跑完（46 折，见 §9.8），但全量剔了北交所 ⇒ 与本节 800 只子集不可直接比。**
2. **中性化是 degraded**：无「个股→行业」映射、无股本 ⇒ **未做行业与对数市值中性化**（只做截面去均值 + 排序标准化）。
3. **ST 未过滤（本轮数据缺口，但代码路径已就绪）**：无 ST / *ST / 退市整理期状态源 ⇒ 本轮可交易池可能含 ST 股、
   **ST 5% 涨跌停未施加**。🔴 代码侧已实现并单测（`tests/test_st_filter.py` 8 条）：
   `build_universe(..., st_status=...)` 按原因码 `st` 剔除、`BacktestEngine(st_status=...)` 在信号日剔候选（`st_filtered` 计数）
   并在成交日按 **5%** 判涨跌停；**缺表 ⇒ 不施加 + 显式披露**，**形状不对 ⇒ 抛错（fail-closed）**。
4. **Exp-3 行业上限未施加**（degraded）：`optimized` 只保留了换手惩罚项 ⇒ Exp-3 本轮**不等价于需求书的完整 Exp-3**。
5. **停牌口径**：实测 cn_data 的停牌 = **行存在但 OHLC 全 NaN**（1/213~1/566）；上市区间内**缺行 = 0**（缺行只出现在未上市/已退市）⇒
   `suspended_missing_row` 本轮命中 **0** 次，`nan_ohlc` 2,736 次。
6. **摩擦实算 0.202% ≠ 需求书「约 0.18%」**（买入 0.076% + 卖出 0.126%），以分项实算为准。
7. **闲置现金不计息**（账户层收益不计入策略层）。
8. **ICIR 年化会高估**：标签是 5 日重叠 ⇒ IC 序列自相关，`ICIR×√252` 只作参考，以未年化 ICIR 为准。
9. **顶底差是 5 日口径**（+0.848% / +1.024% 每个调仓周期），不是年化。
10. **λ/γ 与 K×缓冲带 两组敏感性都是在同一段 OOS 上扫的** ⇒ 只作机制/取舍验证，**不得**据此选参上线（换参必须重新开盲）。
11. **未做超参选择**：Ridge α=1000、GBDT 超参按需求书写死；**测试窗从未参与选参**。
12. **可复现性**：`seeds=(0,1,2,3,4)` + `num_threads=4` 固定；两次独立全量重跑 **Exp-1/Exp-2 逐位一致（max|diff| = 0.0）**；
    **三次独立全量重跑**（run1/run2/run3）**三组全部字段 max|diff| = 0.0**；`--reuse-scores` 缓存复用路径（20.2 s）亦逐位一致；
    换 `num_threads` 不保证逐字节一致。缓存只含 **787** 个有预测的标的（抽样 800 只中的 13 只在 OOS 窗内无可用标签/预测）⇒
    复用路径面板 1,090,782 行 vs 全量 1,108,800 行，**结果不变**（无分数的标的从不成交）。
13. **数据本身的口径**：`close/open/high/low/vwap` = **后复权**（上市首日归一 1.0）；未复权价 = `close/factor`；
    `$change`（未复权涨跌幅）与 `$adjclose`（close×每只常数）**禁用**；`volume` = 手；真实成交额 = `amount/factor`。
14. **本报告不是投资建议**：子集 / 降级口径 / 未施加 ST 与行业约束三重限制；**2026 费后为负（−4.3%~−6.3%）**，
    2022 熊市 Exp-1/Exp-3 亏 6%~7%（Exp-2 仅 −0.39%）⇒ 策略在弱市会回撤，且摩擦会吃光 alpha。

## 7. 待用户拍板（未做，等授权）

| # | 事项 | 需要什么 |
|:--|:--|:--|
| 1 | **全量 universe（6,178 × 6,521）** | 授权跑全量。🔴 **分片管线 + 落盘版已就绪并取证**（`full_market_chunked.md`：800 只 × 1,919 日真实数据上分片与整段**摘要逐位一致**；
落盘往返与窗口读回亦逐位一致）；仍需：① 授权；② 把训练侧接成「按窗口读盘」（当前 `run_phase2/3` 仍内存整段）；
③ 找一个服务器空闲窗口（当前 available ≈29 GB 且有 4 个其它租户 9 GB 进程） |
| 2 | **行业映射 / 股本 / ST 状态** | 给数据路径，或授权用 `ak` env 的 akshare 抓 ⇒ 决定：中性化能否 strict（`neutralize(mode="strict")` **已实现**）、
Exp-3 行业上限能否真施加（`build_target_weights(industry_map=...)` **已实现**）、ST 过滤与 ST 5% 能否施加（`st_status` **已实现**）——
**三条代码路径都已就绪并有单测，只差数据** |
| 3 | `ivol_60` 用「同日截面均值」当市场收益（唯一跨 symbol 依赖因子）是否保留 | 口径拍板 |
| 4 | embargo 取等号（隔离 6 天 = H+1）vs 严格 7 天（现取 7 = H+2，与需求书一致） | 口径拍板 |
| 5 | walk-forward 训练窗含上一折测试期（正常语义）是否保留 | 口径拍板 |
| 6 | 特征标准化「训练窗冻结参数」vs「每日截面各自标准化」（现取前者） | 口径拍板 |
| 7 | v8 是否 `commit` / `push`（当前**全未提交**）；是否把「v8 为用户指定例外」写进 `rules.md`（§十四.196 默认只跑 V5） | 拍板 |

> 🔴 **2026-12-11 更新**：第 1 项（全量 universe）**已授权并起跑**（闸门启动器 3/3 放行；训练侧「按窗口读盘」＋闸门启动器已在 `f0b76adb` 落地），但**未完成**——第 9 折异常退出，**无全量数字**，详见 **§9**；第 7 项已办结（v8 已 commit + push；`rules.md §十四.196` 第 4 条已登记例外）。**其余待拍板项不变。**

> 🔴 **2026-12-14 更新（用户定调 ⇒ 已升格 `rules.md §十四.199`）**：第 1 项**已办结**（12-11 下午 46 折全量跑完、交付件齐全，§9.8）；第 4 项**拍板＝严格 7 天**（＝H+2，与需求书一致，不取等号）；第 5 项**拍板＝训练窗不许含上一折测试期（严格隔离）**⇒ **代码待改、改后必须重跑**；第 6 项**拍板＝训练窗冻结参数（样本内标准化）**；早期薄截面**拍板＝起点后移 S=2012-09-06（T=100）⇒ 46 折**；warmup 污染**拍板＝`warmup_days=60` ＋ 特征 NaN 门禁写死进默认代码**。🔴 **仍未拍板：第 3 项 `ivol_60` 市场代理是否保留**（本轮按现状保留）；第 2 项的数据缺口（退市股 PIT / 沪·北历史 ST）**待补**。

## 8. 复现命令（服务器 `ql` env）

```bash
cd /tmp/pycharm_project_3b68a403
P=/home/huangzhe/anaconda3/envs/ql/bin/python

# Phase 1：数据探针 / mock 自检 / 全链路冒烟
$P manu/etf_rotation/v8/probes/probe_cn_data.py
$P manu/etf_rotation/v8/probes/selfcheck_mock.py
$P manu/etf_rotation/v8/probes/smoke_phase1.py
# Phase 2：纯信号评估（不计成本）
$P manu/etf_rotation/v8/probes/run_phase2_signal.py \
   --out /mnt/data/siping/runs/etf_rotation_results/v8/phase2_signal.json
# Phase 3：三组消融（落样本外分数缓存）+ λ/γ 敏感性（秒级）
$P manu/etf_rotation/v8/probes/run_phase3_ablation.py \
   --out /mnt/data/siping/runs/etf_rotation_results/v8/phase3_ablation.json
$P manu/etf_rotation/v8/probes/run_phase3_lambda_sweep.py \
   --out /mnt/data/siping/runs/etf_rotation_results/v8/phase3_lambda_sweep.json
# K × 缓冲带 敏感性（复用同一份分数缓存，秒级）
$P manu/etf_rotation/v8/probes/run_phase3_param_sweep.py \
   --out /mnt/data/siping/runs/etf_rotation_results/v8/phase3_param_sweep.json
# H=3 对照（需求书 H = 3~5）
$P manu/etf_rotation/v8/probes/run_phase2_signal.py  --h 3 \
   --out /mnt/data/siping/runs/etf_rotation_results/v8/phase2_signal_h3.json
$P manu/etf_rotation/v8/probes/run_phase3_ablation.py --h 3 \
   --out /mnt/data/siping/runs/etf_rotation_results/v8/phase3_ablation_h3.json
# 单测（含 LEAK=0 与优化器方向闸）
$P -m pytest manu/etf_rotation/v8/tests -q
# 本地 → 服务器同步（md5 双侧比对）
bash manu/tools/sync_to_server.sh manu/etf_rotation/v8
```

---

## 9. Phase 4（全量严格口径跑批）—— 上午 95 折**作废**（第 9 折异常退出）＋ 下午 46 折**已跑完**（🔴 基线口径，**v8 未完成**）

> 🔴 **2026-12-14 订正**：**§9.1~§9.7 记录的是 2026-12-11 上午 pid=1941683 的 95 折跑批**（2000-01-04 起，第 9 折 fail-closed）⇒ **该次结果作废**，过程与根因**留档不改**；
> **同日下午 pid=2014598 的 46 折跑批（`start=2012-09-06` / `warmup_days=60` / 剔北交所）已跑完且交付件齐全** ⇒ 全量数字、压力测试、PIT 缺口、口径拍板与剩余项**全部见 §9.8**。
> 下面这段引言与 §9.3 的「全部缺失」**只对上午那次成立**。

> 本节只写**实测事实**（跑批日志 / 产物 JSON / 诊断脚本输出）。全量绩效数字**一个都没有**，故 Phase 4 交付件**全部记为缺失**。

### 9.1 起跑（闸门启动器 3/3 放行）

| 项 | 实测值（来源） |
|:--|:--|
| 启动器 | `v8/probes/launch_full_when_idle.sh`（`threads=4` / `load<20` / `MemAvailable>=30%`，连续 3 次、间隔 60 s） |
| 闸门 | `09:37:07 #1/3`（load1=7.15 / MemAvailable=73%）→ `09:38:07 #2/3`（5.49 / 73%）→ `09:39:07 #3/3`（6.22 / 73%）⇒ **09:39:07 放行**、`09:39:12 已起活 pid=1941683` |
| 命令 | `run_phase3_strict_windowed.py --out <RESULTS_ROOT>/v8/phase3_strict_full.json --feat-dir <DATASET_ROOT>/v8/features_full --num-threads 4` |
| 口径 | `2000-01-04~2026-12-01`；标的 **6,172 只**（main 3496 / chinext 1453 / star 622 / bse 607）；面板 **40,247,612 行 × 8 列**；**95 折**（train=504 / embargo=7 / predict=63）；可交易率 **0.4193**；市场收益 6,521 日 |
| 阶段 | `[stage1]` 取数 16.8 s（universe 阶段共 **204.2 s**）→ `[stage3]` 分片落盘 **13 片 / 466.4 s**（`<DATASET_ROOT>/v8/features_full`，3.3 GB） |
| 折速 | `fold 000~007` = **200.3 / 209.8 / 211.0 / 212.2 / 215.4 / 217.7 / 207.6 / 207.3 s**（均值 **210.2 s**，每折窗口 3,536,556 行） |

> 🔴 **口径披露（未修）**：日志与产物 `meta` 写 `n_symbols=6172`，而 `board_counts` 四项之和 = **6,178**（差 6 只）⇒ 板块计数与标的总数**不自洽**；本轮**只登记、不改口径**。

### 9.2 结局：第 9 折（`fold 008`）fail-closed 异常退出 —— **非 OOM、非看门狗 kill**

```
[fold 007] win 2001-11-08~2004-04-01 | 窗口 3536556 行 → 训练 411461 / 测试 61910 | 207.3s
[1941683:MainThread](2026-12-11 10:21:44,598) ERROR - qlib.workflow - An exception has been raised
  [ValueError: strict 中性化在 2004-06-30 观测数 3 <= 参数数 4（截面太薄，无法回归）⇒ fail-closed。]
  File ".../v8/probes/run_phase3_strict_windowed.py", line 167, in _folds_windowed
    neut = neutralize(frame, industry_map=ind_w[has_ext], log_mktcap=mc_w[has_ext], mode="strict")
  File ".../v8/features/neutralize.py", line 330, in neutralize
```

- **看门狗只记录、未 kill**：闸门日志共 50 行，其中 **43 条** 60 s 采样全部 `pid=1941683 存活`（load1 **2.35~11.21**、MemAvailable **63%~80%**），最后一行 `10:22:13 作业已退出（pid=1941683）⇒ 看门狗收工`。
- **不是 OOM**：`dmesg` 无 OOM 记录；退出前最后一次采样 MemAvailable **80%**。
- **产物停在半路**：`phase3_strict_full.json`（2,795 B，10:18 写入）= `stages.walk_forward {n_folds: 95, folds_done: 8}`、`timing.elapsed_sec = 2369.812`、`ablation = {}`；**无 `signal` 键、无 `validation` 键**。

### 9.3 Phase 4 交付件核对（上午 95 折：**全部缺失**；下午 46 折：**全部齐全，见 §9.8.1**）

| 交付件 | 状态 | 依据 |
|:--|:--|:--|
| `signal.ic_statistics`（IC / std / ICIR / 胜率） | 🔴 **缺失** | 产物 JSON **无 `signal` 键** |
| `ablation.Exp-1_topk` / `Exp-2_hold_buffer` / `Exp-3_optimized_strict` 的 `performance`（费前 / 费后：total_return / annual_return / volatility / sharpe / max_drawdown / calmar / final_nav） | 🔴 **缺失** | `ablation = {}` |
| 同上的 `turnover.annualized_two_sided` / `fees` / `fee_drag` / `failures` / `summary` / `yearly` | 🔴 **缺失** | 同上 |
| 成交失败统计 ＋ 资金闲置率 | 🔴 **缺失** | 同上 |
| LEAK = 0 日志 | 🟡 **沿用 §2**（`test_leakage.py` 9 条；**本轮无新的全量 LEAK 日志**） | §2 的 `184 passed` 是 2026-12-10 当时口径；`f0b76adb` 之后 v8 全量单测 **214 passed**（服务器 `ql` env） |
| 全量 vs 800 只样本对照 | 🔴 **无法生成** | 全量无数字 |

### 9.4 根因（实测，非推测）

strict 中性化对**每一列因子**逐日做截面回归 `factor ~ 1 + 行业哑变量 + ln(市值)`，**观测数 ≤ 参数数即 fail-closed**（`features/neutralize.py:330`）。
单日切片实测（`read_features/read_meta(start=end=D)` ＋ 同一套 `build_industry_series` / `build_log_mktcap_series`）：

| 项 | 2004-06-30 | 2010-06-30 | 2016-06-30 | 2021-02-04 | 2026-11-02 |
|:--|--:|--:|--:|--:|--:|
| 61 日窗口内有过 close 的标的 | 1,316 | 1,839 | 2,773 | 4,165 | 5,581 |
| **61 个交易日 close 全齐** | **100（7.6%）** | **107（5.8%）** | 2,033（73.3%） | 3,975（95.4%） | 5,455（97.7%） |
| 当日 `vol_60` 非 NaN | 100 | 107 | 2,033 | 3,975 | 5,455 |
| 当日 `ivol_60` 非 NaN | **4** | **2** | 1,704 | 3,717 | 5,310 |

- 60 日窗口因子用 `min_periods=60`（`features/factors.py`：**窗口内任一观测缺失即 NaN，不做部分窗口外推**）⇒ 早期年份的**零星单日缺口**把绝大多数标的打成 NaN：2004-06-30 有 **946 只**标的在 61 日窗口里**恰好缺 1 天**（缺失日分散在窗口内，单日 5~47 只 ⇒ **不是单日空洞**；当日 `close` 非 NaN 的标的仍有 **1,256 只**）。
- 于是 2004-06-30 的 strict 截面（`has_ext` 后 1,071 行）里 `ivol_60` 只剩 **3 个观测 / 3 个行业 ⇒ 4 个参数** ⇒ `3 ≤ 4` ⇒ **fail-closed 抛错**；同列在 2002-06-28 还有 22 观测 / 8 行业（9 参数）能过 ⇒ **前 8 折只是「刚好没踩线」**，不代表早期年份安全。
- 🔴 **800 只严格口径的 OOS 从 2021-02-04 起**（61 日完整率 **95.4%**），200 只小样本校验同样只覆盖 2021+ 段 ⇒ **从来没碰到这种薄截面**。

### 9.5 未决（**等用户拍板，本轮不动**）

1. **早期薄截面怎么处理（四选一，属口径级决定）**：① 全量起点后移（如 2016+，完整率 ≥73%）；② 放宽 60 日因子 `min_periods`；③ strict 中性化对「观测数 ≤ 参数数」的**列 / 日**改为跳过并披露（**＝改 fail-closed 闸门**）；④ 补早期数据缺口。**本轮未选、未改、未重跑。**
2. 北交所 / 退市股的 PIT 行业与股本缺口（巨潮 `total=0`）—— **仍未决**。
3. 沪 / 北历史 ST 缺口 —— **仍未决**。
4. 服务器残留 `/tmp/_find_freeze_server.txt` 是否删除 —— **仍未决**。
5. V5 live 卡是否补 `records/execution_card_*.json` 载体 —— **仍未决**。

### 9.6 若重跑的前置（**建议，未执行**）

- 先做「**逐日截面厚度体检**」：按日统计每个因子列的 `非 NaN 观测数 − 回归参数数`，把**余量 ≤ 0 的日期 / 列**列成清单，再决定口径（避免第 N 折才 fail-closed）。
- 重跑仍用 `launch_full_when_idle.sh`（闸门 3/3 ＋ 60 s 看门狗）。按前 8 折实测 **210.2 s/折**估算，95 折 ≈ **19,969 s ≈ 5.55 h**（**估算值**，不含 stage1 204.2 s / stage3 466.4 s 与 stage5/6 回测）。

> ✅ **体检已做（2026-12-11）**：结论与建议见 **§9.7**（**只新增披露**，不改本节既有数字；未重跑）。

### 9.7 体检结论与建议（**未执行**）

> 探针 `v8/probes/thickness_preflight.py`（commit `919898d6`；服务器实跑 **584.6 s** / **13 片逐片流式** / `--workers 3 --stagger-sec 30`）；产物（**项目外，只读引用**）`/mnt/data/siping/runs/etf_rotation_results/v8/thickness_preflight.json`（3.17 MB，`per_date` 6,521 条 ＋ `summary`）。**本节只新增披露：不改 `neutralize.py` / `min_periods` / 起点 / fail-closed，未重跑跑批或体检，已发布数字一律不变。**

- **覆盖**：**6,521 日 × 6,172 行/日**（**40,247,612 行**，**45 个行业**）。
- `thin_dates`（`n_strict_usable <= 参数数`）= **519 天，2000-01-04 ~ 2011-08-23**（其中 **177 天 usable=0**，**全在 2000 年** ⇒ 代码 `continue` 不崩）；**真正会 fail-closed（逐列口径，与跑批同源）= 334 天，2004-06-30 ~ 2011-08-23**，每天**只有 1 列**触发且 `n_strict_usable == n_ivol_60_ok_ext ∈ [1,12]` ⇒ **触发列 = `ivol_60`**；**会崩的折 = fold 8…44（37 / 95）**；探针预测首个崩折 **fold 008 @ 2004-06-30**，与实测报错**逐字一致**（`ivol_60`: n_obs=3 / K=3 / params=4；同日 `vol_60` 非 NaN = **100 只**）。
- ⚠️ **口径差异**：`neutralize.py` 设计矩阵**含截距** ⇒ `params = K+1`（K = 掩码内行业数）；需求书「无截距」= K ⇒ thin 只有 **412 天**。**决策以代码口径为准。**
- **三档阈值 S_T**（train=504 / embargo=7 / predict=63，步长 63）：`T=30` ⇒ S=2011-09-09 / **50 折** / OOS 2013-10-29~2026-10-13 / **3,150 日** / S 起 min usable=**30**；**`T=100` ⇒ S=2012-09-06 / 46 折 / OOS 2014-10-22~2026-09-17 / 2,898 日 / min usable=100**；`T=300` ⇒ S=2012-10-09 / 46 折 / OOS 2014-11-17~2026-10-21 / 2,898 日 / min usable=315；仅「不崩」的最早起点 = **2011-08-24 ⇒ 50 折 / OOS 2013-10-11~2026-09-17**。
- **逐年 `n_strict_usable` min/median/max｜fail-closed 天数**：2004 `3/290/542｜32`、2005 `3/280/529｜33`、2006 `1/103/374｜66`、2007 `4/165/347｜44`、2008 `2/186/375｜29`、2009 `2/230/424｜50`、2010 `2/230/432｜41`、2011 `3/302/548｜39`、**2012 `53/466/1752｜0`**、2013 `1598/1679/1781｜0`、2015 `458/1057/1353｜0`、2016 `899/1594/1801｜0`、2018-2026 `min 1347~4784｜全 0`（2014 / 2017 未在结论中单列 ⇒ **不补、不口算**）。
- **「跳过并披露」方案代价**：全跨度 95 折 OOS = **5,985 测试日**（2002-03-04 ~ 2026-10-26），其中 **334 个无信号日（5.6%）**，按年 2004:32 / 2005:33 / 2006:66 / 2007:44 / 2008:29 / 2009:50 / 2010:41 / 2011:39。
- **PIT 覆盖是中期瓶颈**：`n_ext`（行业＋市值都可得）2016-06-30 = **2,384** / 2021-02-04 = **3,958** / 2026-11-02 = **5,570**（面板 6,172）。
- **起点后移是 crash-safe 的（推导）**：面板从 `D0` 截断后 `D0…D0+58` 的 60 日列 `n_obs=0` ⇒ `continue` **不崩**；`D ≥ D0+59` 窗口完全落在面板内 ⇒ 逐日计数与全历史**完全相同**；而 `failclosed_dates_code` 止于 **2011-08-23** ⇒ `S=2012-09-06` 之后**无任何会崩日期**。
- 🔴 **新发现的既有缺陷（此前未披露，本轮只披露、未修）：warmup 行会进首折训练**（逐行复核 `features/neutralize.py:286-345`）—— `n_obs == 0` ⇒ `continue`（不抛错），但 `out = pd.DataFrame(out_arr, index=frame.index, …)` **保留全部行**（被跳过日期该列**整列 NaN**）；而探针入选判据 `ok = tradable & y_raw.notna()` **不看特征 NaN** ⇒ 面板前 **59 天**（60 日窗口落在面板外）的行会带着 `vol_60` / `ivol_60` 两列**全 NaN** 进首折训练集（占首折训练窗 **59/504 ≈ 11.7%**）。LightGBM 原生吃 NaN **不会崩**，但这些行实质是 **warmup 垃圾**。🔴 **该缺陷同样存在于已报告的 800 只严格口径结果与 200 只校验的第 0 折**（各 22 折中的 1 折、只污染 2/29 列）⇒ 已发布数字不变，但第 0 折结论须按此打折。
- 🔴 **未决（等用户拍板，本轮不动）**：① 早期薄截面四选一（**建议 A：起点后移 S=2012-09-06 ⇒ 46 折 / OOS 2014-10-22~2026-09-17**）；② warmup 污染修法（加 `--warmup-days 60` 面板从 start−60 拉、折日历仍从 start 起；**或**显式剔除「任一 60 日列全 NaN」的行并披露）；③ `params` 口径（代码含截距 K+1 vs 需求书无截距 K）；④ 北交所·退市股 PIT 缺口；⑤ 沪/北历史 ST 缺口；⑥ `/tmp/_find_freeze_server.txt`；⑦ V5 live 卡 `records/` 载体；⑧ `n_symbols=6172` 与板块计数和 6,178 差 6 只。**本轮未选、未改、未重跑。**

### 9.8 **2026-12-14 复核：12-11 下午全量跑批（pid=2014598，46 折）已跑完、交付件齐全**（🔴 基线口径 ⇒ **v8 仍未开发完成**）

> 本小节由 2026-12-14 **只读复核**补写：数字**全部取自服务器产物 JSON**（`<RESULTS_ROOT>/v8/phase3_strict_full_2012.json`，逐字段只读提取，**未独立重算**）；收尾事实取自日志 `phase3_strict_full_2012.log` 与 `ps`。
> §9.1~§9.7 记录的是**同日上午 pid=1941683 的 95 折跑批**（第 9 折 fail-closed）⇒ **该次结果作废**，过程与根因留档不改。

#### 9.8.1 收尾证据（服务器只读）

| 项 | 实测 |
|:--|:--|
| 进程 | `ps -p 2014598` ⇒ **不存在**（已退出）；`pgrep -af 'phase3_strict\|launch_full_when_idle'` 无匹配 |
| 起止 | 闸门 `15:02:06 / 15:03:06 / 15:04:06` 三连过 ⇒ **15:04:06 起活**；日志 `[done] 19651.712s`（≈5 h 27 min）；日志 mtime **12-11 20:31:40**；看门狗末行 `20:32:15 作业已退出（pid=2014598）⇒ 看门狗收工` |
| 完整性 | **46 / 46 折**；`[done]` 1 行；`grep -ciE 'traceback\|error'` = **0**；`timing.elapsed_sec = 19651.712` |
| 产物 | `<RESULTS_ROOT>/v8/phase3_strict_full_2012.json` **55,815 B**（12-11 20:31:40）；`deliverables = {complete: true, missing: []}`；含 `signal.ic_statistics` ＋ 三组 `performance / turnover / fees / fee_drag / failures / summary / yearly` ＋ `pit_coverage` ＋ `stress` ＋ `resources` ＋ `stages` |
| 特征 | `<DATASET_ROOT>/datasets/v8/features_full_2012`：**13 片** `factors_*.parquet` ＋ `labels_*.parquet`，**3.3 GB** |
| 跑批后新产物 | `find <RESULTS_ROOT>/v8 -newermt '2026-12-11 20:33'` ⇒ **空** |
| 资源（产物 `resources` 段） | 起跑前 available **108,429 MB** / load 3.33·3.70·4.22；收工后 available **112,567 MB** / load 2.23·2.43·2.90（80 核） |
| 上午半成品 | `phase3_strict_full.json`（2,795 B，10:18:38，**无 `signal` 键**）**仍在盘上，未删** |

**参数（产物 `meta` 逐字）**：`start=2012-09-06` / `end=2026-12-01` / `fetch_start=2012-06-13` / `warmup_days=60`（`warmup_days_effective=60`）/ `exclude_bse=true` / `n_symbols=6172`（`board_counts` main 3496 ＋ chinext 1453 ＋ star 622 ＋ bse 607 ＝ **6,178**，**差 6 只仍未查**）/ `seed=20261210` / `h_days=5` / `top_k=25` / `hold_buffer_rank=45` / `initial_capital=1,000,000` / `train_days=504` / `predict_days=63` / `embargo_days=7` / `num_threads=4` / `st_filter=true` / `windowed=true` / `symbol_chunk=500` / OOS **2014-10-22~2026-09-17**（`n_oos_days_with_scores=2,898`）/ `n_pred_rows=10,695,817`；`meta.params_convention` = **含截距 K+1**（代码事实）；`meta.warmup_note` ＝「面板从 `fetch_start` 拉取；折日历仍从 `start` 起 ⇒ 首折训练窗不含 warmup 行」。

**universe 阶段（`stages.universe`）**：面板 **21,694,580 行** / **3,515 日** / **6,172 只** / 可交易 **12,706,392**（`tradable_ratio=0.5857`）；原因码计数 `not_listed_yet 7,352,856` / `delisted 599,150` / `listed_lt_60d 218,650` / `nan_ohlc 363,704` / `st 218,233` / `bse_excluded 235,595`（北交所总行 2,133,605）/ `suspended_missing_row 0`；🔴 **`st_status_available=false` 与 `st_filter_applied=true`（命中 218,233 行，披露原文称来源＝调用方传入的 `st_status` 表）并存** ⇒ 二者语义是否自洽**本轮未核**，列入 §9.8.6 待核项。

#### 9.8.2 全量数字（费后；OOS 2014-10-22~2026-09-17，2,898 日）

**信号**：IC **0.1021** / std **0.1049** / ICIR **0.9736**（`icir_annualized=15.46` 仅参考：标签 5 日重叠 ⇒ 序列自相关）/ 胜率 **84.68%** / n_days **2,898**。

| Exp | 费后年化（费前） | 夏普 | MDD | 卡玛 | 期末 NAV | `annualized_two_sided_avg_nav` | `annualized_two_sided`（初始资金分母） | `fee_drag_ratio` | `fees_total` | `gross_profit` | `net_profit` |
|:--|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|
| Exp-1_topk | **31.52%**（35.64%） | **1.0444** | **−50.22%** | 0.6277 | **23.35M** | **80.82** | 855.46 | **30.79%** | 9.95M | 32.30M | 22.35M |
| Exp-2_hold_buffer | **33.19%**（36.72%） | **1.0865** | **−50.06%** | 0.6630 | **27.01M** | **72.34** | 815.34 | **26.72%** | 9.48M | 35.49M | 26.01M |
| Exp-3_optimized_strict | **31.17%**（35.34%） | **1.0370** | **−50.11%** | 0.6219 | **22.64M** | **80.84** | 844.84 | **31.22%** | 9.83M | 31.47M | 21.64M |

🔴 **换手一律以 `*_avg_nav` 为准**（`§十四.198` 第 4 条），两套分母不可混用、不可互相顶替。
🔴 **夏普 / MDD / 卡玛 / 换手 / fee_drag 目前只是产物字段的只读提取，未做独立重算复核**（§9.8.6 待办）。

#### 9.8.3 全量 vs 800 只对照（同 OOS 2,898 日）—— 🔴 **不可当同源 A/B**

| 指标 | 全量 6,172 只 | 800 只对照（实跑 799） |
|:--|--:|--:|
| IC / std / ICIR / 胜率 | 0.1021 / 0.1049 / 0.9736 / 84.68% | 0.0870 / 0.1137 / 0.7653 / 77.26% |
| Exp-2 费后年化 / 夏普 / MDD | 33.19% / 1.0865 / −50.06% | 20.78% / 0.7911 / −51.07% |
| Exp-1 / Exp-3 费后年化 | 31.52% / 31.17% | 20.11% / 20.07% |
| 换手 `*_avg_nav`（Exp-1/2/3） | 80.82 / 72.34 / 80.84 | 61.73 / 46.52 / 61.53 |
| `fee_drag_ratio`（Exp-1/2/3） | 30.79% / 26.72% / 31.22% | 27.34% / 21.69% / 27.49% |
| 期末 NAV（Exp-1/2/3，费后） | 23.35M / 27.01M / 22.64M | 8.23M / 8.77M / 8.19M |

**不可比的原因（`§十四.198` 第 2 条）**：全量 `exclude_bse=true`（剔北交所 235,595 行），而 800 只样本的北交所配额 **30%**（240/800）；标的池规模差 **7.7 倍**（6,172 vs 799）；800 只口径另有分层抽样 `seed=20261210`。⇒ **只能并列披露，不得据此下「全量更好」的同源 A/B 结论**；**同源对照尚未跑**（§9.8.6 待办）。

#### 9.8.4 压力测试 ＋ PIT 缺口 ⇒ 🔴 **本轮数字是「无 PIT 退市 / ST 过滤的基线」**

- **尾部惩罚压力测试**（ST 状态未知 **3,088 只**；Exp-1 `w_unk` 均值 **0.4587** / 最大 **0.9657** / **2,892/2,898 日为正**；参数 `p=0.05, L=0.40, H=5`，`p_grid=[0.02, 0.05, 0.10]`）——费后年化：

| Exp | 基准 | p=0.02 | p=0.05 | p=0.10 |
|:--|--:|--:|--:|--:|
| Exp-1 | 31.52% | **9.31%** | **−17.21%** | **−47.93%** |
| Exp-2 | 33.19% | 10.73% | −16.09% | −47.19% |
| Exp-3 | 31.17% | 8.97% | −17.50% | −48.16% |

  （🔴 **基准 NAV / 指标未改**，压力只在披露层叠加。）
- **PIT 覆盖（全量口径，2012 → 2026）**：行业 **36.22% → 89.45%**、股本 **36.39% → 89.89%**、**ST 49.97% → 49.97%（十五年不变）**；退市股 **599 只** 行业 / 股本 PIT 覆盖 **0%**（`stages.universe.reason_counts.delisted = 599,150 行`）。
- 🔴 **定性**：**在补齐退市股 PIT 行业 / 股本与沪·北历史 ST 之前，31%~33% 的费后年化只能当「理想化跑通」的基线，不能当实盘可信**（压力测试 `p=0.05` 即由正转负）。

#### 9.8.5 口径拍板（2026-12-14 用户定调 ⇒ 已升格 `rules.md §十四.199`）

| 事项 | 决定 | 现状 |
|:--|:--|:--|
| 早期薄截面四选一（§9.5 第 1 项） | ✅ **起点后移 S=2012-09-06（T=100）⇒ 46 折 / OOS 2014-10-22~2026-09-17** | 本次全量即按此跑完；**代码默认值尚未写死** |
| embargo（§7 #4） | ✅ **严格 7 天**（＝H+2，与需求书一致，不取等号） | `meta.embargo_days=7` 已是 |
| walk-forward 训练窗含上一折测试期（§7 #5） | ✅ **不许含 ⇒ 严格隔离训练 / 测试窗** | 🔴 **代码当前是「含」⇒ 待改，改后必须重跑全量** |
| 特征标准化（§7 #6） | ✅ **训练窗冻结参数（样本内）**，不许每日截面各自标准化 | 代码当前取前者 ⇒ 待补单测锁定 |
| warmup 污染（§9.7） | ✅ **`warmup_days=60` ＋ 特征 NaN 门禁写死进默认代码** | 🔴 **默认仍 0、入选判据不看特征 NaN ⇒ 待改** |
| `params` 口径 | 代码含截距 **K+1** 为准（`§十四.197` 第 5 条），与需求书 K 的差异继续披露 | 已披露 |
| `ivol_60` 市场代理（§7 #3） | 🔴 **仍未拍板**（本轮按现状保留） | 待用户决定 |

#### 9.8.6 剩余项（**v8 距「开发完成」还差这些**）

① **结果落地**：本节即 memory / 报告回填（本次已做），`manu/docs/VERSIONS.md` 已登记 v8；🔴 服务器侧 memory / 报告仍停在 12-10 / 12-11 11:09（**待同步**）。
② **代码缺陷未修**：warmup 默认值与特征 NaN 门禁；训练窗严格隔离；`n_symbols=6172` vs 板块和 6,178 **差 6 只**；`st_status_available=false` 与 `st_filter_applied=true` 并存的口径未核。
③ **数据缺口未补**：退市股 **599 只** PIT 行业 / 股本覆盖 **0%**；沪 / 北历史 ST（未知 **3,088 只**）；5 个申万一级行业兜底缺口（见 12-10 条）。
④ **验证未做**：**同源对照**（与全量同口径的子集 A/B）；服务器 `pytest manu/etf_rotation/v8/tests` 复跑（最后已知 **222 passed @12-11**，本轮未跑）；夏普 / MDD / 换手 / fee_drag 的**独立重算**。
⑤ **待用户拍板**：`ivol_60` 市场代理是否保留；服务器 `/tmp` 顶层 16 件是否删。（`manu_dev_v0` 已确认 push 到 `ortegahz/manu_dev_v0`，`git ls-remote` 实测 `f2c561e9`。）
⑥ 🔴 **完成判据**：以上 ①~④ 全部落地并复验通过（**改口径后必须重跑全量**）之前，**v8 一律记为「部分完成」，不得声称开发完成**。

---

## 10. Milestone 0 进展（800 只对照 ＋ 全量已跑完，见 §9.8）

> **本节只新增披露**：§1~§9 既有已发布数字**一字未改**；**未改** `neutralize.py` / `min_periods` / fail-closed；**未重跑**任何跑批或校验；`v5` / `v6` 零改动；**未 commit / 未 push**。数字**全部取自服务器产物 JSON**（未口算、未改写）。完整表格与差异说明见 **`phase3_strict.md §9`**。
> ✅ **复核**：本节全部数字已与产物 JSON（`phase3_strict_800_2012.json` / `phase3_windowed_validation_2012.json`）**逐字段只读复核一致**（未改产物、未重跑）。

### 10.1 解封能力（Milestone 0 · 已 commit `c41a3725`）

- `--warmup-days N`（**默认 0**；面板从 `start − N` 交易日拉、折日历仍从 `start` 起，`meta` 固化 `fetch_start`）；
- `--exclude-bse`（**默认开**；universe 层置北交所不可交易 ＋ 原因码 `bse_excluded` ＋ 披露计数；🔴 **市场收益代理口径不变**）；
- 产物新增披露段 `payload.pit_coverage` / `payload.stress` / `payload.deliverables` / `meta.params_convention`（**含截距 K+1**）；
- 启动器 `START / END / WARMUP_DAYS / FEAT_DIR / EXTRA_ARGS` 可覆盖（**闸门与 60 s「只记录不 kill」看门狗逻辑未动**）；**未改** `neutralize.py` / `min_periods` / fail-closed。

### 10.2 单测 ＋ 小样本校验（val200）

- 服务器 `ql` env `pytest manu/etf_rotation/v8/tests -q` ⇒ **222 passed**（基线 214 ＋ 新增 8 条 `test_warmup_bse_stress.py`）。
- val200（新跨度 ＋ `warmup 60` ＋ 剔除北交所，**937.99 s**）：`validation.bitwise_identical=true`、`in_memory_rows = windowed_rows = 445,696`、`max_abs_diff=0.0`、`index_identical=true`、`nan_mask_identical=true`；IC **0.0834** / ICIR **0.7017** / 胜率 **75.09%** / n_days **2,898**；**46 折**、OOS **2014-10-22~2026-09-17**；`warmup_days=60`、`fetch_start=2012-06-13`、`bse_excluded=0`（val200 无北交所）。

### 10.3 800 只对照（实跑 **799 只**，**1703.99 s**）

`deliverables.complete=true` / `missing=[]`；`bse_excluded` **90,860 行**；信号 **IC 0.0870 / ICIR 0.7653 / 胜率 77.26% / n_days 2,898**。

| Exp | 费后年化（费前） | 夏普 | MDD | 卡玛 | 期末 NAV | `annualized_two_sided_avg_nav` | `annualized_two_sided`（初始资金分母） | `fee_drag_ratio` | `fees_total` | `gross_profit` | `net_profit` |
|:--|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|
| Exp-1_topk | **20.11%**（23.13%） | **0.769** | **−52.34%** | **0.384** | **8.23M** | **61.73** | 232.37 | **27.34%** | 2.72M | 9.95M | 7.23M |
| Exp-2_hold_buffer | **20.78%**（23.11%） | **0.791** | **−51.07%** | **0.407** | **8.77M** | **46.52** | 182.80 | **21.69%** | 2.15M | 9.92M | 7.77M |
| Exp-3_optimized_strict | **20.07%**（23.11%） | **0.767** | **−53.08%** | **0.378** | **8.19M** | **61.53** | 233.10 | **27.49%** | 2.73M | 9.92M | 7.19M |

🔴 **换手分母披露（`performance.turnover.turnover_denominator_disclosure`，逐字引用）**：「two_sided_ratio / annualized_two_sided / one_way_annualized 以**初始资金**为分母；*_avg_nav 三个键以**区间平均净值**为分母（净值增长时更贴近真实换手率，报告以 *_avg_nav 为准）」⇒ **报告一律以 `*_avg_nav` 为准**；两套分母**不可混用、不可互相顶替**。

### 10.4 尾部惩罚压力测试（Exp-1）＋ PIT 缺口

- **压力测试**：逐日 `w_unk_t = Σ「ST 状态未知（无 PIT ST 覆盖）」持仓市值 / NAV_t`，日频惩罚 `= w_unk_t × p × L / H`，`压力 NAV = 基准费后 NAV × Π(1 − 惩罚)`；参数 `p=0.05, L=0.40, H=5`，敏感性 `p_grid=[0.02, 0.05, 0.10]`。`w_unk` 均值 **0.4907** / 最大 **0.8423** / **2,897/2,898 日为正**；Exp-1 费后年化：基准 **20.11%** → `p=0.02` **−1.46%** / `p=0.05` **−26.79%** / `p=0.10` **−55.43%**（🔴 **基准 NAV / 指标未改**）。ST 未知标的 **537 只**（未出现在 `st_status_pit.csv`，沪市 / 北交所为主）。
- **PIT 缺口（800 只样本口径）**：退市股 **115 只（14.4%，行业 / 股本 PIT 覆盖率 0%）**；沪市历史 ST 缺口 **296 只（37.0%）**；北交所 **240 只（30.0%）**；ST 状态未知合计 **537 只（67.2%）**；覆盖率 2012 → 2026：行业 **25.1% → 83.3%**、股本 **25.1% → 85.2%**、ST **32.8% → 32.8%**（🔴 **ST 覆盖率十年不变**）。
- **与既有 2021+ 口径的差异**：IC **0.0909 → 0.0870**、Exp-2 费后 **18.81% → 20.78%**、Exp-2 MDD **−30.27% → −51.07%**；差异来源＝**新跨度含 2015 / 2018 熊市（MDD 显著更深）＋ warmup 修正 ＋ 剔除北交所 ＋ ST 未知暴露**（口径级差异，**不是同源 A/B**）。详见 `phase3_strict.md §9.6`。

### 10.5 全量跑批（12-11 下午）**已跑完**（结果见 **§9.8**）

- 闸门 **15:02:06 / 15:03:06 / 15:04:06 三连过**（load **2.39 / 2.47 / 3.45**，MemAvailable **84%**）⇒ **15:04:06 放行**，**pid=2014598**；**20:31:40 收工**（`[done] 19651.712s`），**46/46 折**、**0 报错**、`deliverables.complete=true` / `missing=[]`；
- 面板 **21,694,580 行** / **6,172 只** / `warmup_days=60`（`fetch_start=2012-06-13`）/ **北交所剔除 235,595 行** / **46 折**、OOS **2014-10-22~2026-09-17**；
- 日志 `phase3_strict_full_2012.log`、闸门 `phase3_strict_full_2012_gate.log`、产物 `phase3_strict_full_2012.json`、特征 `…/datasets/v8/features_full_2012`；**60 s 看门狗持续报存活**（只记录不 kill），末行 `20:32:15 作业已退出 ⇒ 看门狗收工`；
- 🔴 **数字、压力测试、PIT 缺口、口径拍板与剩余项全部见 §9.8**（本小节不重复，避免两处数字漂移）。

### 10.6 未决（等用户拍板，本轮不动）

- 🔴 **`/tmp` 清理未决**：服务器侧 `/tmp/_find_freeze_server.txt` **已不存在**（无需删）；但服务器侧 `python3 manu/tools/sync_slim_memory.py --check` **exit 1**，原因是 `/tmp` 顶层另有 **16 个本项目件**（`dbg2.py, dbg_numpy.py, diag2.err, diag_v8_probe.err, diag_v8_probe.py, diag_v8_probe2.py, eq_check.py, gen_golden.py, neutralize_golden.json, probe_err.txt, probe_out.json, proto_numpy.log, proto_numpy.py, smoke_after.log, smoke_after2.log, smoke_before.log`）⇒ **未擅自删**（超出授权范围），等用户拍板。
- ST 未知暴露的处置口径仍未决（800 只口径 **537 只 / 67.2%**；全量口径 **3,088 只**，见 §9.8.4）。
- `ivol_60` 市场代理是否保留仍未决（§7 #3）；**其余口径已于 2026-12-14 拍板（§9.8.5）**。

---

## 11. 2026-12-14 续：ST 历史重建缺陷闭环 ＋ 退市股 PIT 兜底 ＋ 严格 embargo / 折几何 / NaN 门禁能力（🔴 v8 仍未开发完成）

> 触发：用户问「v8 的开发工作是否完成」⇒ 只读复核判定 **仍为「部分完成」**（`rules.md §十四.199`）⇒ 本轮主攻 **ST 缺口**（未知 3,088 只）。
> 代码：`1de85095`（严格 embargo / PIT 兜底 / ST PDF 重建 / 独立重算）＋ `bdfc7087`（ST 四类缺陷闭环）；两者均已 push（`ortegahz/manu_dev_v0`）。

### 11.1 ST 历史重建（沪·北）—— 深市 ground truth 校验**已达标**

| 阶段 | 结果 |
|:--|:--|
| 深市 867 只 risk raw 重抓（`--force`，关键词 `风险警示`/`退市整理期`/`退市风险`/`撤销` ＋ 旧制度 `特别处理`） | **13,002 行**（旧 6,752），1,012 s，0 error；旧 raw 备份 `external/raw/st_ann_bak_20261214/` |
| `fetch-name --reparse-only`（PDF/HTML/JS 文本 → 证券简称变更事件） | **867/867 ok，events 2,157**（旧 2,233：垃圾 / 冲突名称事件被丢弃），pdf_fail 6，139 s |
| `validate`（阈值 precision ≥ 0.97 / recall ≥ 0.95） | **precision 0.9863 / recall 0.9866 / F1 0.9865，`pass=true`**（TP 239,900 / FP 3,325 / FN 3,259 / TN 2,182,532） |
| 修复前对照 | 仅标题状态机 0.8701 / 0.8255 → 加活跃上市区间 0.7422 / 0.9891 → 重解析后 0.9299 / 0.9871 → **本轮 0.9863 / 0.9866** |
| v8 全量单测（服务器 `ql` env） | **330 passed**（322 ＋ 新增 8 条 ST 缺陷回归），10 warnings，27.19 s |

**四类缺陷（逐只定位，均有单测）**：① 撤销措辞漏抓——000677 2016-03-24「关于公司撤销股票交易退市风险的公告」不含「风险警示」四字，旧关键词表整条漏抓（fp=2,453）⇒ 关键词补「退市风险」＋「撤销」兜底；② 「申请撤消…未获批准」被当成撤销（000025，fp=3,515＝全部交易日）；③ 被撤销对象里的动词被当成新实施（000981「撤销公司股票**实行**其他特别处理」）；④ 旧制度裸「特别处理」撤销只关 `delist`（000025 的 `other` 由 GST 名称事件开着）⇒ 撤销裸「特别处理」同时关 `delist` + `other`。

**名称事件三道校验**：① 证券简称合法性（长度 2~10、禁括号/标点/百分号、禁业务描述词；实测垃圾样本 `生产和销售精对苯二甲酸（PTA）…` / `10%` / `有色金属冶炼和压延加工业`）；② **撤销一致性**（标题撤销 X 而抓到的简称仍带 X 档 ⇒ 抓到的是**旧简称** ⇒ 丢弃，交回标题状态机；000737 / 000703）；③ **生效日下限**（早于公告日 45 天的 dated 候选 ＝ 历史背景；000005 / 000981）。口径已升格 `rules.md §十四.200`。

🔴 **沪·北 3,075 只（SH 2,468 ＋ BJ 607）抓取已起活**（pid 2415368，日志 `<RESULTS_ROOT>/v8/st_ann_fetch_non_sz_20261214.log`，`--workers 2 --sleep 0.3`）⇒ 之后仍需 `fetch-name` ＋ `consolidate` 产出 `st_status_pit_ann.csv` / `st_ann_manifest.json`；**在此之前 `load_st_pit` 遇 `st_ann_validation.json.pass != true` 一律 fail-closed**。

### 11.2 退市股 PIT 兜底（项目外，仓库零数据）

- **行业**：`industry_sw_classify_pit.csv`（swsresearch `StockClassifyUse_stock.xls`，input md5 `b886efeb894c56b0e57e0f9ea2af0151`）⇒ 主表 **594 只缺口覆盖 344**，**未覆盖 250**（北交所 430xxx ＋ 2 个指数）；策略＝只给主表完全没有的标的兜底，**不覆盖既有 PIT 记录**。
- **股本**：`shares_em_delisted.csv`（东财「股本变动」，**可见日 = 变动日 + announce_lag_days**；lag 分布 0/5/15/120 天 = 2,196 / 673 / 5,504 / 447）⇒ **342 只 / 8,820 行**。
- 🔴 **仍未闭环**：250 只北交所标的行业仍缺；全区间覆盖率报告（2012-09-06~2026-12-01）**未跑**（现只有 2026-11-02~12-01 smoke）。

### 11.3 口径能力已落地但**未替用户拍板**

| 能力 | 现状 | 默认 |
|:--|:--|
| 严格 embargo | `test_start = train_end + embargo + 1` ⇒ 隔离**完整 7 个交易日**（旧实现只隔离 6 天）；校验 `train_end + embargo < test_start` | **已生效** |
| 折几何 | `make_splits()` 支持 `walk_forward` / `fixed_blocks` / `drop_previous_test` | 🔴 **仍 `walk_forward`**（D1 待拍板） |
| 特征 NaN 门禁 | `feature_nan_gate()`：`none` / `all_60d` / `any` / `assert_only` | 🔴 **仍 `none`**（D2 待拍板） |
| 当前行业快照兜底 | 含前视成分 ⇒ 改为显式 `--allow-current-industry-snapshot` 才启用 | **默认关** |
| 独立重算 | `probes/verify_metrics.py`（不 import `v8.backtest.metrics`，独立实现）＋ 跑批 `--dump-series` 落 NAV / 逐笔 CSV | **未实跑**（12-11 基线无序列） |
| 同源抽样 | `--same-source-sample`（先剔指数 ＋ 剔北交所） | **未实跑** |
| 覆盖率报告 | `probes/external_coverage_report.py` | 仅 smoke |

🔴 **口径后果**：严格 embargo 已改变 OOS 日期口径 ⇒ **§9.8 的 12-11 数字（OOS `2014-10-22~2026-09-17`、46 折、费后年化 31.52% / 33.19% / 31.17%）是旧 embargo 口径，不得当现役口径**；现役数字必须等改口径后的全量重跑。

### 11.4 距「开发完成」仍差（复核结论）

1. 沪·北 ST：`fetch`（进行中）→ `fetch-name` → `consolidate` → 全区间覆盖率报告；
2. **D1 折几何 / D2 NaN 门禁 / `ivol_60` 市场代理**三项待用户拍板（§7 #3 仍未拍板）；
3. 改口径后**全量重跑**（≈5.5 h，必须带 `--dump-series`）→ `verify_metrics.py` 独立重算 → `--same-source-sample` 800 只同源对照 → 全量单测；
4. 服务器 `/tmp` 顶层 16 件未拍板（§10.6）。

**本轮未做**：未改折几何 / NaN 门禁默认值（等拍板）、未起全量跑批、未删 `/tmp`、未改服务器代码（仅 rsync 本地已提交文件，md5 双侧一致）。

### 11.5 沪·北历史 ST 落表（2026-12-14 13:17）—— **ST 缺口闭环**

| 阶段 | 结果 |
|:--|:--|
| fetch（沪 2,468 ＋ 北 607 ＝ **3,075 只**） | **3,075/3,075 ok，11,027 行，0 error**，3,523 s |
| fetch-name（PDF/HTML/JS → 简称变更事件） | **3,075/3,075 ok，events 2,008**，pdf_fail 3，2,252 s |
| consolidate | **st_status_pit_ann.csv 643 行 / 443 只**（md5 0d81feaaed52b19d07c7fe32d3e005b5）；n_missing_or_error_raw=0；n_with_name_events=755 |
| 期末快照交叉核对 | **2,675 只仅 1 例不符**（603778 ST国晟：ST 公告日 2026-12-08 **晚于面板末 2026-12-01** ⇒ 口径外，非缺陷） |
| 深市 validate 复验 | **precision 0.9863 / recall 0.9866 / pass=true**（口径未回退） |
| v8 全量单测 | **333 passed** |

**再补两类撤销措辞**（commit 0b8bcd51）：① **后缀式**「风险词 + 撤销」——600703 三安光电 2009-01-22「其他特别处理撤销」旧前缀式正则整条漏判 ⇒ 区间自 2006-05-08 永远开着；② **根本没提交撤销**——603843 2026-04-30「暂不提交撤销股票退市风险警示的提示性公告」被当成撤销 ⇒ 区间被错误关掉。

⇒ **load_st_pit() 已合并 ann 表（深市真值优先），fail-closed 门禁仍生效**；**原「ST 未知 3,088 只」缺口已补**（§10.4 压力测试 w_unk 的主要来源消除）。

**独立重算工具链预演**（不替代正式全量重跑）：40 只 × 46 折 --dump-series（404.8 s）落 9 个 CSV → probes/verify_metrics.py **69 项检查 0 失败、pass=true**。

### 11.6 D1 / D2 待拍板项的可跑性冒烟（2026-12-14，**不替用户拍板**）

| 选项 | 实测（40 只样本 × 全区间，--skip-backtest） | 可跑？ |
|:--|:--|:--|
| --split-mode fixed_blocks | **6 折 / 378 个 OOS 日** | ✅ |
| --split-mode drop_previous_test | **46 折 / 2,898 个 OOS 日**；训练窗收缩（fold 001 训练 16,675 行 vs walk_forward 19,003 行） | ✅ |
| --split-mode walk_forward（现行默认） | 46 折 / 2,898 日（dumpcheck40 已跑通，含回测 ＋ --dump-series ＋ verify_metrics pass） | ✅ |
| --feature-nan-gate all_60d | 46 折 / 2,898 日 | ✅ |
| --feature-nan-gate any | 46 折 / 2,898 日 | ✅ |
| --feature-nan-gate assert_only | 🔴 **fail-closed 抛错**：第 0 折入选行含 60 日因子全 NaN：534 行 | ❌ **实测不可作默认** |

⇒ **拍板后可直接起全量重跑**；**D1 / D2 / ivol_60 仍待用户拍板**（产物 smoke_split_*.json / smoke_nan_*.json，日志 option_smokes.log）。

### 11.7 全区间 PIT 覆盖率报告（2026-12-14，产物 external_coverage_2012.json）

| 口径 | 行业 cninfo PIT | 行业申万兜底 | 行业缺失 | 股本 PIT | **ST 已知率** | ST 标记 |
|:--|--:|--:|--:|--:|--:|--:|
| all_active（13,742,574 格） | 94.02% | 4.59% | 1.39% | 98.67% | **99.79%** | 435,809（3.17%） |
| ex_bse_active（13,469,219 格） | 95.24% | 4.69% | 0.07% | 99.98% | **99.78%** | 434,959 |

- 末日 2026-12-01：5,573 只活跃标的 ⇒ **ST 已知 5,560、未知仅 13 只**（ex-BSE 5,216 → 未知 13）。
- 🔴 **对照 12-11 基线**：ST 覆盖 **49.97%（十五年不变）**、退市股 PIT 覆盖 **0%** ⇒ **两个最大缺口已闭环**。
- **覆盖名单口径**（commit 8259770d）：st_ann_coverage.csv（3,075 只）＝ raw 抓取成功的全部沪 / 北标的；跑批 unknown_bare 排除覆盖名单内标的 ⇒ 40 只沪市样本重跑 **[stage1b] ST 状态未知标的 0 只**（旧口径 40 只全未知）。

### 11.8 重跑前置体检：逐日截面厚度**零 fail-closed**（2026-12-14）

- 探针 thickness_preflight.py（feat-dir = features_full_2012，workers 3 / 错峰 30 s，385 s，产物 thickness_preflight_2012.json）：
  - **3,515 日 × 6,172 行/日 = 21,694,580 行**，44 个行业；
  - **failclosed_dates_code = 0**（逐列口径 ＝ 跑批真实抛错集合）⇒ **任何 D1 折几何都不会再出现 12-11 上午「第 9 折 fail-closed」**（该判据逐日、与折几何无关）；
  - thin_dates = 119 天，**全部落在 2012-06-13~2012-12-04 且 n_strict_usable = 0**（warmup 前缀）；skip_plan **无信号测试日 = 0**。
- ⇒ **重跑前置已全部就绪**：外部数据闭环 ＋ 厚度零崩点 ＋ dump-series→verify_metrics 链预演通过；**只差 D1 / D2 / ivol_60 三项拍板**。

### 9.9 2026-12-15：**拍板口径全量重跑（现役口径）** ＋ 独立重算 ＋ 800 只同源对照（服务器无人值守跑完）

> 口径拍板见 rules.md §十四.201（D1 = drop_previous_test / D2 = all_60d / ivol_60 保留）；本节数字与 §9.8 的 12-11 基线**分列**（承 §十四.198 第 2 条）。

| 项 | 现役口径（12-14 跑） | 12-11 基线（**旧口径，已不作现役**） |
|:--|:--|:--|
| 折几何 / NaN 门禁 | **drop_previous_test / all_60d** | walk_forward / 无门禁 |
| embargo | **严格 7 天（train_end+embargo+1）** | 旧实现只隔离 6 天 |
| ST 未知标的 | **13 只** | **3,088 只** |
| 压力测试 w_unk 均值 | **0.0023~0.0025** | 0.4587 |
| 信号 IC / ICIR / 胜率 | **0.0999 / 0.9394 / 83.95%**（2,898 日） | 0.1021 / 0.9736 / 84.68% |
| Exp-2 费后年化 / 夏普 / MDD / 期末 NAV | **27.50% / 0.9422 / −49.45% / 16.35M** | 33.19% / 1.0865 / −50.06% / 27.01M |
| 压力测试 p=0.05 对 Exp-1 的影响 | **几乎无影响**（w_unk≈0.0025） | 31.52% → 9.31%（由正转负） |

- **跑批事实**：pid=2478529，**16,715.149 s（4.64 h）**，**46/46 折**、OOS **2,898 日**、deliverables.complete=true / missing=[]；产物 phase3_strict_full_2012_v8.1.json（56,351 B）＋ 序列 phase3_strict_full_2012_v8.1_series/（9 个 CSV）。
  - meta（逐字段复核）：start 2012-09-06 / end 2026-12-01 / fetch_start 2012-06-13 / warmup 60 / n_symbols 6,172 / **split_mode=drop_previous_test** / **feature_nan_gate=all_60d** / train 504 · predict 63 · embargo 7 / threads 4 / st_filter=true。
  - **费后绩效**：Exp-1 **26.07%** / 夏普 0.9073 / MDD −48.29% / 卡玛 0.5399 / NAV 14.35M / 换手 79.86 / fee_drag 32.95%；Exp-2 **27.50%** / 0.9422 / −49.45% / 0.5562 / 16.35M / 72.22 / 29.95%；Exp-3 **25.81%** / 0.9020 / −48.13% / 0.5362 / 14.02M / 79.29（换手一律 *_avg_nav 口径）。
- ✅ **独立重算**（本轮由主会话复跑确认）：verify_metrics.py --product 全量产物 ⇒ **69 项检查 0 失败、pass=true**（夏普 / MDD / 换手 / fee_drag 逐项一致；12-11 基线无序列，做不了）。
- ✅ **800 只同源对照**（--same-source-sample：剔指数 ＋ 剔北交所，与全量同口径）：46 折 / 2,898 OOS 日 / 2,248.3 s；**IC 0.0887 / IC std 0.1102 / ICIR 0.8055 / 胜率 79.54%**；费后 Exp-1 18.23% / Exp-2 **18.54%** / Exp-3 17.46%，夏普 0.7160 / 0.7257 / 0.6932，MDD −48.86% / −48.03% / −49.33%；ST 未知 **2 只**；**verify_metrics 同样 69 项 0 失败 pass=true**。
- ✅ **v8 全量单测 339 passed**（10 warnings，本轮复跑确认）。
- 🔴 **两处产物披露缺陷（已登记，未改代码 / 未重跑）**：① payload.pit_coverage.st_source_note 仍写「仅深市 PIT…沪市/北交所未施加」，与实际生效的 ann 表不符（unknown_st=13 证明已施加）；② pit_coverage.delisted.industry_pit_symbol_ratio 只统计主表、未计申万兜底（权威口径见 external_coverage_2012.json：行业 98.61% / ex-BSE 99.93%）。

### 9.10 2026-12-15：pit_coverage 披露缺陷修复（代码 ＋ 单测 ＋ **全量函数级重算**）

> 缺陷登记见 §9.9 末条与 `rules.md §十四.202` 第 2 条。本节**只修披露函数**，不改任何训练 / 预测 / 回测口径。

- **代码修复**（`probes/run_phase3_strict_windowed.py::pit_coverage_report`）：
  ① 退市股行业覆盖率**计入申万 PIT 兜底**（`load_industry_sw_fallback`，**只给主表完全没有的标的** ⇒ 与 `build_industry_series` 逐字同口径）；
  ② ST 缺口**排除沪 / 北重建覆盖名单**（`load_st_coverage`，与跑批 `unknown_bare` 同口径 ⇒ 不再把「已知非 ST」算成缺口）；
  ③ `st_source_note` 随 `st_status_pit_ann.csv` 存在与否**动态切换**；`definitions` 补 `st_gap` 与行业口径说明。
- ✅ **单测**：新增 `test_pit_coverage_counts_sw_fallback_and_ann_coverage` ⇒ `pytest manu/etf_rotation/v8/tests -q` = **340 passed**（12-14 为 339；服务器 `ql` env，21 s）。
- ✅ **全量函数级重算**（新脚本 `probes/verify_pit_coverage_fix.py`，产物 `<RESULTS_ROOT>/v8/phase3_pit_coverage_recomputed_20261215.json`）：
  用与 `main()` **逐字同源**的输入（同一 `QlibSource.instruments()` / `drop_index_like` / `resolve_fetch_start` + `fold_calendar` / `ext_root`）直接重算该函数；**同源检查 100/100 通过**（6,172 只 / 板块计数 / 剔指数 6 只 / fetch_start 2012-06-13 / 日期轴 2012-09-06~2026-12-01 / 逐年 `n_days`·`n_rows`·`shares_pit_ratio`·`st_pit_ratio` 与产物**逐位一致**）。

| 披露字段 | 产物旧值（修复前） | 修正值（权威替代口径） |
|:--|--:|--:|
| 退市股行业覆盖率（含北交所，599 只） | **1.17%** | **58.60%** |
| 退市股行业覆盖率（**剔北交所**，349 只） | — | **100.00%** |
| 退市股股本覆盖率（含北交所 / 剔北交所） | 58.26% / — | 58.26% / **100.00%** |
| 逐年行业 PIT 覆盖率 | 2012 **36.22%** → 2026 **89.45%** | 2012 **41.14%** → 2026 **95.03%**（全区间 **+4.92~5.57 pp**） |
| 沪市 ST 缺口 | **2,035 只** | **0 只** |
| ST 缺口合计 | **2,645 只** | **13 只**（＝跑批 `unknown_st.n_symbols`，逐项校验通过） |
| `st_source_note` | 「仅深市 PIT…沪市 / 北交所未施加」 | 「深市真值 + 已通过深市校验的巨潮公告重建表（沪 / 北）；覆盖名单内无 ST 事件 ＝ 已知非 ST」 |

- 🔴 **产物未重跑 ⇒ 不得声称产物已一致**：`phase3_strict_full_2012_v8.1.json`（及 800 只对照产物）**仍是修复前披露值**，本次**未修改任何已交付产物**；按 `rules.md §十四.202` 第 2 条，**未重跑前不得声称产物已一致** ⇒ 引用披露字段时**一律以 `phase3_pit_coverage_recomputed_20261215.json` 为权威替代口径**。
- ✅ **800 只同源对照产物同样重算**（脚本走 `main()` 的同一条 `sample_symbols` 抽样路径 ⇒ 同源检查 **101/101**，含 `sample_board_counts` 逐位一致）：产物 `phase3_pit_coverage_recomputed_800_20261215.json`；退市股行业覆盖率 **0.00% → 100.00%**（40 只，样本已剔北交所）；沪市 ST 缺口 **363 → 0**、合计 **365 → 2**（＝跑批 `unknown_st=2`）。⇒ **两份已交付产物都有权威替代口径**。
- **复现**（服务器 `ql` env）：
  `/home/huangzhe/anaconda3/envs/ql/bin/python manu/etf_rotation/v8/probes/verify_pit_coverage_fix.py --artifact /mnt/data/siping/runs/etf_rotation_results/v8/phase3_strict_full_2012_v8.1.json --out /mnt/data/siping/runs/etf_rotation_results/v8/phase3_pit_coverage_recomputed_20261215.json`（0.7 s，退出码 0）。

### 9.11 2026-12-15：**v8.2 自洽重跑完成（现役交付件）** ＋ 与 v8.1 逐字段比对

> 用户 12-15 授权重跑（`rules.md §十四.202` 第 5 条）。**v8.2 ＝ 现役口径 ＋ 修复后披露字段的自洽产物**；v8.1 降级为「修复前披露值的历史产物」。

- **全量 v8.2**：`phase3_strict_full_2012_v8.2.json`（pid 2677935，**17,185.417 s / 4.77 h**），**46/46 折**、OOS **2,898 日**、`deliverables.complete=true` / `missing=[]`；序列 `phase3_strict_full_2012_v8.2_series/`。
  - 口径：start 2012-09-06 / end 2026-12-01 / fetch_start 2012-06-13 / warmup 60 / n_symbols **6,172**（板块和 = 6,172，剔指数 6）/ **drop_previous_test** / **all_60d** / threads 4；universe **21,694,580 行 × 3,515 日**、可交易 **12,532,167（0.5777）**。
  - **信号**：IC **0.09994** / IC std 0.10639 / ICIR **0.93939**（年化 14.9124）/ 胜率 **83.954%** / 2,898 日；decile 单调性 1.0。
  - **费后绩效**：Exp-1 **26.068%** / 夏普 0.90730 / MDD −48.286% / 卡玛 0.53986 / NAV 14,353,465；Exp-2 **27.505%** / **0.94217** / **−49.448%** / 0.55624 / **16,351,607**；Exp-3 **25.809%** / 0.90198 / −48.133% / 0.53621 / 14,018,423。
  - **ST 未知 13 只**（ann 覆盖 3,075）；`w_unk` 均值 **0.00234~0.00248** ⇒ 压力测试不改变结论。
  - **`pit_coverage`（自洽）**：退市股行业 **58.598%**（**剔北交所 100.00%**，349 只）/ 股本 58.26%（剔北交所 100%）；沪 ST 缺口 **0**；合计 **13**（＝`unknown_st`）；2026 行业覆盖 **95.027%**；`st_source_note` ＝ 新文案。
- **800 只同源对照 v8.2**：`phase3_same_source_800_2012_v8.2.json`（**3,383.971 s**，46 折 / 2,898 日 / `same_source_sample=true`）；IC **0.08875** / ICIR 0.80545 / 胜率 **79.538%**；费后 Exp-1 **18.234%** / Exp-2 **18.536%** / Exp-3 **17.456%**（夏普 0.7160 / 0.7257 / 0.6932，MDD −48.858% / −48.032% / −49.333%）；ST 未知 **2**；`pit_coverage` 退市股行业 **100.00%**（40 只）、沪缺口 0、合计 2。
- ✅ **独立重算**：`verify_metrics.py` 全量 v8.2 ＋ 800 只 v8.2 各 **69 项 0 失败 pass=true**。
- ✅ **`pit_coverage` 自洽复核**：`verify_pit_coverage_fix.py` 对 v8.2 两份产物 ⇒ **100/100 与 101/101，差异全为 0**（v8.2 产物已是修复后口径）。
- ✅ **与 v8.1 逐字段比对（零漂移铁证）**：全量 1,201→1,202 字段仅 **56** 处差异、800 只 **52** 处，**全部**落在 `pit_coverage`（修复项）＋ timing / resources / 路径元数据；**signal / performance / stress / stages 逐位一致** ⇒ 重跑只改披露、核心数字零漂移。
- **命名**：12-14 ＝ **v8.1**（全量 ＋ 800 只对照，含 12 项改名）；本次 ＝ **v8.2**。v1~v7 零改动。
