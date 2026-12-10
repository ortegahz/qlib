# v8 工程诊断报告（A 股中短频宽截面选股 + 事件驱动回测）

> 日期：2026-12-10 ｜ 执行机：**服务器** `192.168.99.40:32222`（`/tmp/pycharm_project_3b68a403`，env `ql`，Py3.12.16 / qlib 0.9.8）
> 代码根：`manu/etf_rotation/v8/`（**与 `v5/` `v6/` 平级、零 import / 零读 / 零写**）
> 产物根：`<RESULTS_ROOT>/v8/`（`/mnt/data/siping/runs/etf_rotation_results/v8/`）——**仓库内零数据件**
> 🔴 **全量 universe 未跑、未授权**（`full_run=false` / `full_run_authorized=false` 已写进每个产物 JSON）。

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
   北交所配额 30% 远高于其全市场占比 ⇒ **覆盖率与收益绝对值不可外推**到 6,178 只全市场。**全量未跑、未授权。**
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
