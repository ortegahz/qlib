---
name: codex-minimax-config
description: Configure OpenAI Codex CLI to run MiniMax M-series models - main agent on MiniMax-M4 and sub-agents on MiniMax-M3.1-Flash - via ~/.codex/config.toml plus the model capability catalog, with the mmx agent setup wizard, verification commands and remote-server handover. Use when installing or repairing Codex+MiniMax, switching model / reasoning effort / context window / sub-agent model, syncing a Codex box to another machine, or when a Codex session does not pick up the intended model, skills or agent roles.
---

# Codex × MiniMax 配置手册（主 agent M4 ＋ 子代理 Flash）

> ⚠️ **本机（host）已是双 provider**：`model_provider = "minimax_scale"` ＋ 另有 `minimax_ultra`，由 `mmx-quota-router` skill 管理。
> **本手册的「单一 provider `minimax`」模板不要直接套到本机** —— 会覆盖掉双 provider 配置。
> 要先看现状，跑 `python3 manu/tools/mmx_quota_router.py status`。


把 Codex CLI 接到 MiniMax：**主 agent 用 `MiniMax-M4`（思考强度 max）**，**子代理用 `MiniMax-M3.1-Flash`（思考强度 max）**。

## 1. 适用场景

- 新机器 / 新用户第一次把 Codex 接到 MiniMax。
- 改主模型、思考强度、上下文窗口、**子代理模型**。
- 让另一台机器（服务器、夜间接力机）与本机保持同一套配置。
- 排查「模型没生效 / 思考强度不生效 / 401 / skill 不见了 / 角色不见了」。

## 2. 前置条件

| 项 | 要求 |
| --- | --- |
| Node.js | **≥ 18**（`node --version` / `npm --version` 都要能跑） |
| Codex CLI | **≥ 0.146.0**（`codex --version`） |
| Key | 订阅 Key（`sk-cp-…`）或按量 Key（`sk-api-…`）；**只在终端里贴，不交给 Agent** |
| 区域 | 国内 `cn` / 海外 `global`（`mmx auth status` 可查当前区域） |
| 写权限 | 能改 `~/.codex/`（含 `config.toml` 与能力目录 JSON） |

## 3. 步骤

### 3.1 路线 A：官方向导（推荐）

```bash
npx -y mmx-cli@latest agent setup            # 交互式：选工具 → 选区域 → 贴 Key
```

- 非交互（脚本 / CI）：

```bash
npx -y mmx-cli@latest agent setup \
  --agent codex --api-key "$MINIMAX_API_KEY" --region cn \
  [--model MiniMax-M4] [--dry-run] [--output json]
```

- 向导行为：改前**备份**（`.bak_<时间戳>`）→ 只改 MiniMax 相关字段、保留别的 Provider → **失败自动回滚**。
- Codex 侧写入两个文件：`~/.codex/config.toml` ＋ `~/.codex/mmx-model-catalog.json`。
- ⚠️ 若 `config.toml` 的 `model_catalog_json` 已指向**自定义目录**，向导会**停下不写** ⇒ 改走路线 B。
- ⚠️ 改配置前**先关掉 Codex 和任何打开 `config.toml` 的编辑器**，否则老进程会用旧内容覆盖新写入。

### 3.2 路线 B：手工配置（要精确控制主/子模型分档时走这条）

完整模板见 `references/config-templates.md`。关键字段：

| 字段 | 作用 | 取值 |
| --- | --- | --- |
| `model_provider` | provider 名 | `"minimax"` |
| `model` | **主 agent 模型** | `"MiniMax-M4"` |
| `model_reasoning_effort` | 主 agent 思考强度 | `"max"` |
| `model_context_window` | 上下文窗口 | `524288`（512K）/ `1048576`（1M） |
| `model_catalog_json` | 能力目录路径（相对 `CODEX_HOME` 或绝对路径均可） | `"mmx-model-catalog.host.json"` |
| `[model_providers.minimax].base_url` | API 端点 | 国内 `https://api.minimax.cn/v1`；海外 `https://api.minimaxi.com/v1` |
| `[model_providers.minimax].wire_api` | 协议 | `"responses"` |
| `experimental_bearer_token` | Key | `sk-…`（**不进对话、不进仓库**） |
| `preferred_auth_method` / `forced_login_method` | 手工路线建议写死 | `"apikey"` / `"api"` |

### 3.3 🔴 主 agent ＝ M4 ＋ 子代理 ＝ Flash（重点）

```toml
model_provider = "minimax"
model = "MiniMax-M4"                 # ← 主 agent
model_reasoning_effort = "max"
model_catalog_json = "mmx-model-catalog.host.json"

[agents]
max_concurrent_threads_per_session = 4
max_depth = 1
default_subagent_model = "MiniMax-M3.1-Flash"            # ← 子代理默认模型
default_subagent_reasoning_effort = "max"

[features.multi_agent_v2]
expose_spawn_agent_model_overrides = false                 # 不允许按调用点临时换模型
```

配套要求（缺一不可）：

1. **能力目录里必须同时登记 `MiniMax-M4` 与 `MiniMax-M3.1-Flash`**。只登记 M4 时 `/model` 列表里没有 Flash，子代理档位不可选。
2. `expose_spawn_agent_model_overrides = false` ⇒ `spawn_agent` 时不能按调用点传 `model` 覆盖 ⇒ **模型分档只能全局定**。要按调用点换模型就置 `true`，并用 `fork_turns = "none"` + 显式 `model`（全历史 fork 继承父模型、不接受覆盖）。
3. **验收判据**（只认 rollout，不认配置文本）：主会话 `turn_context` = `MiniMax-M4` / `max`；子代理 `turn_context` = `MiniMax-M3.1-Flash` / `max`。判读脚本见 `references/verification.md`。

### 3.4 模型能力目录（catalog）

字段逐条说明见 `references/config-templates.md`。两条**硬规则**：

1. ⚠️ **不要给 M4 加 `{ "effort": "none" }`**：Codex 会发 `reasoning: {"effort":"none"}`，MiniMax-M4 API 直接返回 **400**。M4 支持 `low / medium / high / xhigh / max`。
2. **`supports_reasoning_summaries` 必须为 `true`**：否则 Codex **根本不发** `reasoning` 字段，`default_reasoning_level` 形同虚设。

### 3.5 上下文窗口：512K vs 1M（官方文档数据）

| 对比项 | 1M 窗口 | 512K 窗口 | 512K 相比 1M |
| --- | --- | --- | --- |
| 模型表现 | 接近 | 接近 | 未检出明确差异 |
| 平均每任务总 token | 136.76 百万 | 111.42 百万 | **-18.5%** |
| 用量计费预估 | 100% | 80.1% | **-19.9%** |

建议：日常编程 / 多轮任务用 **512K**（更早管理历史，省约两成费用）；需要长时间保留大量代码或文档细节时用 **1M**。
512K 目录下的生效窗口 = **498073**（= 524288 × 95% `effective_context_window_percent`）。

### 3.6 验收四步（改完必做，别只看配置文件）

```bash
codex doctor                      # 配置 / 鉴权 / 运行时体检
codex debug models                # /model 列表：M4、Flash、档位、上下文窗口
codex debug prompt-input hi       # 模型侧真实可见：skills / agent 角色 / 权限
codex exec "只回答 OK"            # 真发一次请求
```

判定「真的换了模型」只认 rollout：

```bash
grep -o '"model":"[^"]*"' ~/.codex/sessions/<日期>/*.jsonl | sort -u
grep -o '"model_reasoning_effort":"[^"]*"' ~/.codex/sessions/<日期>/*.jsonl | sort -u
```

### 3.7 服务器接力机（夜间接力）

- **非交互 ssh 的 PATH**：`~/.bashrc` 顶部加补丁（Ubuntu `.bashrc` 有「非交互直接 return」守卫，否则 `ssh host 'mmx …'` 报 `command not found`）：

  ```bash
  # CODEX_HANDOVER_PATH_PATCH
  case ":$PATH:" in
    *:"$HOME/.local/bin:"*) ;;
    *) export PATH="$HOME/.local/bin:$PATH" ;;
  esac
  ```

- **角色目录**：`~/.codex/agents/{planner,coder,tester,reviewer}.toml`（缺这目录时 Codex 只有内置 `default`，多角色委派直接失效）。
- **全局铁律**：`~/.codex/AGENTS.md`（否则远端会话拿不到铁律与委派策略，只剩 memory 四层）。
- **接力调用**：`codex exec fork <SESSION_ID> "<接班提示>"（Codex CLI 0.166.0 的 `exec fork` **不支持** `--last` / `-C`；cwd 取进程 cwd ⇒ 先 `cd` 到工程根）。
- **落点纪律**：远端别把输出重定向到 `/tmp`（违反 `rules.md §十六` 痕迹清零，闸门会红）。

## 4. 产出物

| 产出物 | 位置 | 说明 |
| --- | --- | --- |
| Codex 配置 | `~/.codex/config.toml` | 主模型 M4 / 子代理 Flash / provider / 上下文窗口 / 角色目录策略 |
| 能力目录 | `~/.codex/mmx-model-catalog*.json` | **M4 与 M3.1-Flash 都登记**；档位表、上下文窗口、`supports_reasoning_summaries=true` |
| 运行时 skill 目录 | `~/.codex/skills/<name>/`、`~/.agents/skills/<name>/` | 真实目录（**不能用符号链接**：运行时枚举用 `isDirectory()` 过滤，symlink 会被静默跳过） |
| 登记条目 | 各工程 `manu/skills/REGISTRY.md` | 名称 / 一句话能力 / 典型触发语 / 正文路径 |
| 验收记录 | rollout JSONL + `codex doctor` 输出 | 主/子代理各自实际用的模型与思考强度（**事实源**） |

## 5. 失败模式

| 现象 | 根因 | 处置 |
| --- | --- | --- |
| 调用返回 **401** | 区域不对 | `mmx config set --key region --value cn` → `mmx auth status`；国内套餐别开 VPN/代理 |
| `agent setup` 命令找不到 | 未装 CLI 或 node 太老 | 用 `npx -y mmx-cli@latest agent setup`；确认 `node --version` ≥ 18 |
| 向导报工具 **not detected on PATH** | 工具不在 `PATH` | 把 `~/.local/bin` 加进 `PATH`（见 §3.7 补丁），或先用 `--dry-run` 看会改哪些文件 |
| 配完仍连到别的服务 | 环境变量覆盖 | 查 `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_BASE_URL` / `OPENAI_API_KEY` / `OPENAI_BASE_URL` |
| 向导拒绝写入 | `model_catalog_json` 指向自定义目录 | 保留手工维护（向导会停，不覆盖） |
| `/model` 里没有 Flash | 能力目录没登记该 slug | 补条目（见 §3.4） |
| 思考强度不生效 | 目录里 `supports_reasoning_summaries` ≠ `true` | 改目录；Codex 不发 `reasoning` 字段时 effort 形同虚设 |
| 调用 **400** 且报 effort | 目录给 M4 加了 `"effort":"none"` | 删掉该档位 |
| 改了配置但会话没变 | 会话启动时才读配置 | 重启 Codex 后复验（§3.6） |
| 远端 `mmx: command not found` | 非交互 ssh 的 PATH | 见 §3.7 补丁（改 `.bashrc` 顶部，备份原文件） |
| 远端 skill / 角色不见了 | 缺 `~/.agents/skills` 或 `~/.codex/agents` | 补目录后 `codex debug prompt-input hi` 复核 |
| skill 装上但不生效 | 用了符号链接 | 改成**真实目录复制**（见 §4 产出物表） |

## 6. 安全红线

- Key **只在终端/配置文件里**：不进对话、不进仓库、不进 skill 文件、不打进日志。
- `config.toml` 权限保持 `600`；改前备份（向导自动 `.bak_<时间戳>`，手工改自己 `cp -p`）。
- 改完 **重启 Codex** 才生效。
- 对外汇报只说「已配置 / 未配置」，**不贴 Key 片段**。

## 7. 参考文件

- `references/config-templates.md` —— 完整 `config.toml` ＋ 能力目录 JSON（主 M4 / 子 Flash；512K 与 1M 两版）+ 字段速查。
- `references/verification.md` —— 验收四步、rollout 判读脚本、故障定位树、只读体检脚本。
