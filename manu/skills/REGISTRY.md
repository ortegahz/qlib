# Skill Registry · qlib 量化研究工程方法论

> **定位**：本目录是**「怎么做」（SOP）**的唯一真值；`manu/memory/` 是**「做过什么 / 当前是什么」（事实）**。
> 二者严格分工：事实进 memory，方法进 skill。**不要在 skill 里写实验历史，也不要在 memory 里写操作步骤。**
> 单一真值：每个 Skill 的正文都在 `manu/skills/<name>/SKILL.md`，本文件只做**索引与触发入口**，不复制正文。

---

## 1. 当前 Skill 速查

| # | Skill | 一句话能力 | 典型触发语 |
|:--|:--|:--|:--|
| 1 | **`qlib-smtp-mail`** | **SMTP 发邮件全流程**（授权码 vs 登录密码 / 0600 凭据文件 / 连通性自检 / 流水线发信 / 定时推送 / 故障排查表） | "发封邮件给我看看" · "邮件发不出去" · "535 认证失败" · "126 授权码怎么弄" · "定时发邮件" |
| 2 | **`codex-minimax-config`** | **Codex 接 MiniMax 的配置 SOP**（向导 / 手工 `config.toml` / 能力目录 / **主 agent M4 ＋ 子代理 Flash** / 512K-1M 取舍 / 验收四步 / 远端接力机） | "把 codex 配成 minimax" · "主 agent 用 m4、子代理用 flash 怎么配" · "codex 怎么装 miniMax 模型" · "服务器上的 codex 和本机不一致" · "模型没生效怎么查" |
| 3 | `**`mmx-quota-router`**` | **纯本地双账号配额路由**（本机 `minimax_scale` 主力常驻 ＋ `minimax_ultra` 优先消耗：查两边 5h/周余量 → `select-provider` 选 provider → `delegate-ultra` 把重活后台派给 ultra → `poll` 接回；key 只走一次性 `MMX_CONFIG_DIR`，绝不进 argv/日志/仓库） | "两个账号怎么分配 token" · "优先烧哪个账号" · "配额快没了怎么办" · "重活丢给另一个账号跑" · "自动平衡 token 消耗" |

> **后续新增 Skill 时**，在本表登记：名称 / 一句话能力 / 典型触发语 / 正文路径。

---

## 2. 规划中的 Skill（待开题后落地）

| 候选 | 能力 | 依赖的研究方向 |
|:--|:--|:--|
| `qlib-data-pipeline` | 数据集构建 / point-in-time 成分股 / 特征对齐 / 数据质量断言 | 数据源确定后 |
| `qlib-backtest-protocol` | 回测口径六项声明表 / 成本模型 / 组合约束 / 基准对齐 / manifest 产出 | 主线开题后 |
| `qlib-alpha-audit` | 未来函数与幸存者偏差审计（Ref 方向核查、特征平移 sanity check） | 做因子前 |
| `qlib-eval-discipline` | 样本量与置信区间 / 配对检验 / 评估区间不参与选参 | 出结论前 |

---

## 3. 路由指南（典型任务 → 该调哪个）

| 任务形态 | 调用链 |
|:--|:--|
| "把巡检/告警邮件发出去" | `qlib-smtp-mail`（先 §3.3 连通性自检，再接流水线或定时任务） |
| "把 Codex 接到 MiniMax" / "主 agent 与子代理分档" | `codex-minimax-config`（**与本工程研究代码无关**，只管 Codex 运行时配置） |
| "两个账号的 token 怎么自动分配" / "谁在烧哪个账号" | `mmx-quota-router`（先 `status` 看两边余量 → `select-provider` 选 provider → `delegate-ultra` 派重活 → `poll` 接回） |
| "先把这个数据集准备好" | `qlib-data-pipeline` → `qlib-alpha-audit` |
| "跑个策略回测看看" | `qlib-backtest-protocol`（**先确认口径表填满**） |
| "这个因子是不是有未来函数" | `qlib-alpha-audit` |
| "这两个策略谁更好" | `qlib-eval-discipline`（配对检验，不看置信区间重叠） |
| "这个数字是哪来的 / 之前做过什么" | **不调 skill** → 读 `manu/memory/memory.md` + `manu/memory/archive/` |

⚠️ **边界**：数据 skill 不负责回测口径，回测 skill 不负责因子审计，审计 skill 不负责显著性判定。
**门禁永远是最后一道**。

---

## 4. 写 Skill 的规约

- **一个 Skill 一个目录**，内含 `SKILL.md`；正文长于 200 行时拆子文件。
- 每份 `SKILL.md` 必须含：**适用场景 / 前置条件 / 步骤 / 产出物 / 失败模式**。
- **禁止**在 Skill 正文写具体实验历史、具体指标数字、具体某次 trial 的结论 ⇒ 那些属于 memory。
- **禁止**在 Skill 正文写「铁律」原文 ⇒ 铁律属于 `manu/memory/rules.md`，Skill 引用其编号即可。
- 新增后**必须**在本文件 §1 登记，并在 `manu/memory/memory.md` §4.1 专题档索引里留一行。


## 5. 已迁出到 `workspace/skills` 的 skill（2026-12-08）

| name | 唯一真值 | 本目录副本 | 纪律 |
|:--|:--|:--|:--|
| `mmx-quota-router` | `workspace/skills/mmx-quota-router/SKILL.md`（`2de58f7e6bf7…`） | 🔴 落后镜像（`d59f341edd11…`） | 禁止部署 / 编辑 / 执行；唯一入口 = `mmx-quota-router`（→ `qlib/manu/tools/mmx_quota_router.py`） |
| `codex-minimax-config` | `workspace/skills/codex-minimax-config/SKILL.md`（`ff6d92edd568…`） | 同源镜像 | 禁止部署 / 编辑；要改改 `workspace/skills` |

> 本文件 §1 的「单一真值 = `manu/skills/<name>/SKILL.md`」只适用于**工程专属** skill（当前只有 `qlib-smtp-mail`）。

## 6. 工程专属 skill 的部署（2026-12-08）

- 白名单脚本：`bash manu/skills/install_project_skills.sh [--check]`（只装 `qlib-smtp-mail`，绝不装上面两个镜像）。
- 目标根：`qlib/.codex/skills/`（cwd=qlib 时生效）+ `~/.codex/skills/`（任意 cwd 生效）+ `~/.minimax/skills/`（存在才装）。
- 发现规则实测与总地图：`workspace/AGENTS.md`「有效 skill 位置与同步（qlib / yolo / skills 工程）」。
