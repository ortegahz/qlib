---
name: mmx-quota-router
description: Pure-local dual-account MiniMax quota router - the main session always stays on minimax_scale, and substantial multi-step work (coding, refactoring, tests, debugging) is forked into a background minimax_ultra session that inherits the full conversation, while a watcher polls the ultra 5h headroom and hard-kills the whole background process tree the moment it drops to <=5% or hits 429, so the main session can take over from the log tail and git diff. Use when two MiniMax accounts are registered on one machine and you want the secondary account burned first without ever interrupting the main session. Do not fork single-turn questions - answer those directly on scale.
---

# MiniMax 纯本地双账号配额路由（前台 Scale 稳坐 / 后台 Ultra 优先烧）

同一台机器上注册`两个` MiniMax provider：

| provider | 角色 | 什么时候用 |
|:--|:--|:--|
| `minimax_scale` | **前台主力** | 默认 `model_provider`；主交互会话常驻，任何时候都不能被打断 |
| `minimax_ultra` | **后台优先消耗** | 只以「带上下文的 fork 后台会话」形式用，由 `watch` 盯着，触顶就掐 |

🔴 **本 skill 只管本机**。不 SSH、不跨机接力、不搭本地 HTTP 转发代理。

## 0. ★ 当前固定形态（2026-12-07 定稿）

**一句话**：**默认 provider 永远 `minimax_scale`；`minimax_ultra` 只通过 `delegate --fork <当前SESSION_ID>` 在后台烧，
`watch` 实时盯 ultra 5h 余量，一旦 ≤ 5% 或撞 429 就主动掐断整棵后台进程树，前台读日志末尾 + `git diff` 无缝接回。**

| 层 | 载体 | 谁来选 provider | 状态 |
|:--|:--|:--|:--|
| 前台会话 | `~/.codex/config.toml` 的 `model_provider = "minimax_scale"` | 固定 scale，裸跑 `codex` / 聊天框 `/new` 都落 scale | ✅ 已固定 |
| 后台重活 | `delegate --fork <SESSION_ID>`（ultra 5h > 5% 才派） | 路由器自己判 | ✅ 已实现 |
| 监控掐断 | `watch --state <state.json>` | ultra ≤ 5% / 429 / 探测连败 ⇒ SIGTERM **整棵进程树** | ✅ 已实现 |
| ~~定时器~~ | ~~`autoswitch` + systemd user timer~~ | ~~自动翻默认 provider~~ | ❌ **已停用**（disabled + inactive） |
| ~~`cx` 包装~~ | ~~`~/.bashrc` 里的 `cx`~~ | ~~开新会话时实时选号~~ | ⚠️ **不再需要**（默认已是 scale） |

🔴 **为什么不能靠「改默认 provider」实现先烧 ultra**：Codex 在**会话启动时**读 config.toml，运行中的会话不会换号。
把默认值设成 ultra ⇒ 前台也押在 ultra 上，一旦触顶前台直接 429 卡死，连接管的人都没有。
⇒ 所以 ultra **只能出现在后台 fork 里**：前台永远稳，随时可以掐掉后台并接管。

### 触发策略（分流粒度，重要）

| 任务形态 | 处置 |
|:--|:--|
| **实质性任务**：多步操作 / 写代码 / 重构 / 跑测试 / 排查报错（预计几分钟、多次工具调用） | 先看 ultra 5h：**> 5%** ⇒ `delegate --fork <当前SESSION_ID>` 派后台 ultra，前台静默 `watch` 监控 |
| **单轮简单问答**（这行报错什么意思 / 查个路径 / 确认个事实，几百 token 就结束） | **直接在当前 scale 会话回答，不派生** —— fork 光加载上下文 + 交接摘要的 token 就超过问题本身 |
| ultra 5h **≤ 5%** 或探测失败 | 不派；前台 scale 自己干（`delegate` 会自动落到 scale，或干脆前台做） |

`delegate` 的判定与实测：

```text
ultra 5h 余量 60% > 5%   ⇒ provider=minimax_ultra   （实测：日志头 provider: minimax_ultra）
ultra 5h 余量 59% ≤ 5%   ⇒ provider=minimax_scale   （实测：日志头 provider: minimax_scale）
```

`--fork <SESSION_ID>`：用 `codex exec fork` 起后台 session，**带原会话完整上下文**（实测：fork 一个旧会话问它上下文里的事，能答对）。
🔴 `codex exec fork` **没有** `-C/--cd` 与 `-s/--sandbox` ⇒ 工作目录靠进程 cwd、沙箱用 `-c sandbox_mode="workspace-write"` 传（已写进包装脚本）。

## 1. 模型：两个 provider，一个 config.toml

两个 provider 都写在`同一个` `~/.codex/config.toml` 里（见 `6` 的配置形态）。

配好后 `status` 应该长这样（实测）：

| PROVIDER | 5h(interval) | weekly | score | 5h 重置 | 周重置 | 判定 |
|:--|--:|--:|--:|:--|:--|:--|
| `minimax_ultra` | 59% | 95% | 59 | 12-07 15:00 | 12-14 00:00 | ✅ 可派发 |
| `minimax_scale` | 100% | 85% | 85 | 12-07 15:00 | 12-14 08:59 | ✅ 可派发 |

## 2. 🔴 为什么`不能`用内置 spawn_agent 跨号

Codex 内置 `spawn_agent` **强制继承父会话的 `model_provider`** ⇒ 子代理永远跟主会话烧同一个账号。
想跨账号，只有`另起一个独立进程`这一条路：

`codex exec -c model_provider="minimax_ultra" ...`

这就是本 skill 的全部技术前提。

## 3. 八个子命令

```bash
R=/path/to/qlib/manu/tools/mmx_quota_router.py     # 也可直接用 mmx-quota-router（~/.local/bin 薄包装）

# ① status：查本机两个 provider 的 5h / 周余量
python3 $R status

# ② select-provider：输出`单 token`（ultra 5h > 阈值 ⇒ minimax_ultra，否则 minimax_scale）
python3 $R select-provider --threshold 5
python3 $R select-provider --threshold 5 --json     # 要带余量/理由时用这个

# ③ delegate：★ 自动选 provider 的后台派发（ultra 优先，触顶即 scale）
python3 $R delegate --task-file /tmp/ultra_task_20261207.md --workdir /path/to/repo
python3 $R delegate --task-file /tmp/ultra_task_20261207.md --fork <SESSION_ID>   # ★ 带上下文 fork

# ④ delegate-ultra：显式指定 ultra（不够就**不派发**，不自动降级）
python3 $R delegate-ultra --task-file /tmp/ultra_task_20261207.md --workdir /path/to/repo

# ⑤ use-provider：改**默认** model_provider（带备份 → 改 → 读回校验）
python3 $R use-provider minimax_scale      # 或 minimax_ultra

# ⑥ poll：轮询后台进程（会带上 watch 的结果与 killed_by_watch）
python3 $R poll --pid 12345 --log-path /tmp/ultra_run_20261207T120000.log
python3 $R poll --state /tmp/ultra_run_20261207T120000.state.json

# ⑦ watch：★ 监控后台派发 —— ultra 触顶 / 429 / 探测连败就**主动掐断整棵进程树**
python3 $R watch --state /tmp/ultra_run_<ts>.state.json --interval 30 --threshold 5
python3 $R watch --state /tmp/ultra_run_<ts>.state.json --once      # 只查一轮

# ⑧ autoswitch：定时器入口（🔴 本机已停用，日常不用）
python3 $R autoswitch --dry-run
```

**退出码**（`delegate` / `poll` / `select-provider`）：`0` 成功；`1` 额度不足 / 被限频 / **被掐断**（**可以继续在主力账号上做**）；`2` 用法或环境错误。
**`watch` 的退出码**：`0` 后台正常结束；`1` **被掐断/触顶 ⇒ 主会话应接管**；`2` 环境错误。

## 4. 后台派发的产物

| 文件 | 内容 |
|:--|:--|
| `/tmp/ultra_run_<ts>.log` | 后台进程的 stdout + stderr |
| `/tmp/ultra_run_<ts>.rc` | 退出码（父进程已退出 ⇒ 拿不到 waitpid ⇒ 靠包装脚本写文件） |
| `/tmp/ultra_run_<ts>.last` | codex 的最后一条消息（`-o` 落盘）＝**任务摘要** |
| `/tmp/ultra_run_<ts>.state.json` | pid / log / rc / last / task_file / workdir / fork_session_id / 派发时刻的 ultra 余量 |
| `/tmp/ultra_run_<ts>.watch.json` | `watch` 的判定结果（event / reason / kill 细节） |

`delegate` 的 stdout 是一行 JSON：

```json
{"delegated": true, "pid": 12345, "log_path": "...", "state_path": "...", "ultra_5h_remaining": 59.0, ...}
```

余量不够时是 `{"delegated": false, "reason": "..."}` 并返回退出码 1 ⇒ **不要派**。

## 5. 标准委托工作流（fork → watch → 接回，4 步闭环）

1. **判形态**：实质性任务才派生；单轮问答直接在当前 scale 会话回答（见 `0` 触发策略）。
2. **后台派发**：把任务目标、约束、涉及文件路径写进 `/tmp/ultra_task_<id>.md`，然后

   ```bash
   python3 $R delegate --task-file /tmp/ultra_task_<id>.md --workdir <repo> --fork <当前SESSION_ID>
   ```

   `delegated: false`（ultra ≤ 5% 或探测失败）⇒ **不要硬派**，前台自己做。
   派完扫一眼日志头的 `provider: minimax_ultra`，确认没串号。
3. **静默监控**：前台只跑 `watch`，等它退出（**不要 busy-loop 重开 watch**）：

   ```bash
   python3 $R watch --state /tmp/ultra_run_<ts>.state.json --interval 30 --threshold 5
   ```

   监控本身**几乎不烧 scale 的 token**（一次 subprocess + 一次配额探测，没有 LLM 调用）。
   想中途看一眼用 `poll --state ...`（它会带 `watch` 结果和 `killed_by_watch`）。
4. **接回**（不需要重开会话）：
   - `event=finished` ⇒ 读 `.last` 摘要 + `git diff` 核对改动。
   - `event=killed`（ultra ≤ 5% / 429 / 探测连败）⇒ 后台**整棵进程树已被主动掐断**，
     读 `.log` 末尾 + `.last` + `git diff`，**没做完的部分直接在当前 scale 会话里接手**。
   - 🔴 掐断后 ultra 窗口恢复前不要再派；前台继续用 scale。

## 6. 配置形态（~/.codex/config.toml，**不入库**）

```toml
model_provider = "minimax_scale"       # ★ 前台永远 scale（用 use-provider 可改，但不建议改成 ultra）
model = "MiniMax-M4"                    # 主 agent 跑 M4
default_subagent_model = "MiniMax-M3.1-Flash"   # 子代理跑 Flash

[model_providers.minimax_scale]
name = "MiniMax Scale"
base_url = "https://api.minimax.cn/v1"
wire_api = "responses"
experimental_bearer_token = "sk-cp-…"    # 只留这一行，不要 http_headers

[model_providers.minimax_ultra]
name = "MiniMax Ultra"
base_url = "https://api.minimax.cn/v1"
wire_api = "responses"
experimental_bearer_token = "sk-cp-…"

[features.multi_agent_v2]
expose_spawn_agent_model_overrides = false
```

🔴 **provider 段里只保留 `experimental_bearer_token`**，冗余的 `http_headers` 一律删掉。

## 7. 🔴 安全红线

1. **Key 绝不进仓库、绝不进日志、绝不进命令行 argv**（argv 会出现在 ps 里）。
   - 探测配额**不用** `mmx --api-key`（那会把 key 塞进 argv）⇒ 改用**一次性 `MMX_CONFIG_DIR`**
     （0600 临时目录，用完即删）。
     🔴 **实测：这版 mmx 不认 `MINIMAX_API_KEY`**（设了也无效，会回落到配置文件）—— 唯一的两种可用方式是
     `--api-key`（暴露）与 `MMX_CONFIG_DIR`（安全），**选后者**。
   - 派发任务时 `codex exec` **不带任何 key**（只带 provider 名）。
2. **所有输出只打印脱敏指纹**：`前 6 位…**** (md5=前 12 len=N)` —— **连尾 4 位都不给**。
3. **只在本机操作**：不 SSH、不改远端 config、不起本地转发代理。
4. **Codex 在会话启动时读 config.toml** ⇒ 换 provider **只对新会话生效**，跑着的会话不会自动切。

## 8. 排障（实测踩过的坑）

| 现象 | 根因 | 处置 |
|:--|:--|:--|
| 两个 provider 探测结果**一模一样** | 用了 `--api-key` 之外的写法导致 key 没生效 | 用本 skill 的 `MMX_CONFIG_DIR` 方案；两个账号的余量应当**不同**（实测 scale 100/85、ultra 59/95） |
| 设了 `MINIMAX_API_KEY` 却没生效 | 这版 mmx **不认**该环境变量 | 改用 `MMX_CONFIG_DIR` |
| **掐断后后台进程还在跑（孤儿）** | codex 的沙箱子进程 `codex-linux-sandbox` 会自己 `setsid`，逃出包装脚本的**进程组和会话**；包装脚本一死它就被 reparent 到 init ⇒ `killpg` 根本够不着 | 已修：`kill_group` 先按 `/proc` 的 **ppid 链**抓后代快照（**必须在杀父进程之前**，父死后 ppid 链就断了），再 `killpg` + 逐个后代 pid 一起 SIGTERM→SIGKILL。实测 tree_size=6、survivors=[]、零残留 |
| `poll` / `watch` 把僵尸当活着 | 进程已退出但未被回收（state=Z） | `proc_alive` 现在把 Z 判为**已死** |
| `poll` 报 `alive: false` 但没退出码 | 进程被外部杀掉，包装脚本没来得及写 rc | 看 `.log` 末尾；rc 文件只在正常退出路径写 |
| `poll` 一直 `alive: true` | ultra 进程还活着（长任务正常现象） | 继续等；别重复 `delegate` |
| `delegate` 返回 `delegated: false` | ultra 5h ≤ 阈值或探测失败 | **不要硬派**；在当前 scale 会话里做，或等窗口恢复 |
| 派出去的进程读错了 provider | `-c model_provider=...` 拼写错 / 被后续 flag 覆盖 | `cat /proc/<pid>/cmdline` 核对；本 skill 固定写 `model_provider="minimax_ultra"` |
| `codex exec --full-auto` 报 unexpected argument | codex-cli 0.171.0 **没有** `--full-auto` | 用 `-s workspace-write`。🔴 **不要**加 `-a`——那是**顶层 codex** 的 flag，`codex exec` 不认（会报 unexpected argument）；实测 exec 模式默认就是 `approval: never` |

## 9. 验收清单（改完必做）

```bash
R=/path/to/qlib/manu/tools/mmx_quota_router.py

# ① 编译 + CLI
python3 -m py_compile $R && python3 $R --help

# ② 两个 provider 都能探测，且余量不同
python3 $R status

# ③ select-provider 只输出一个 token
python3 $R select-provider --threshold 5

# ④ 脱敏自检：输出不得含明文 key
python3 - << 'PY'
import re, subprocess, pathlib
t = pathlib.Path("/home/manu/.codex/config.toml").read_text()
keys = re.findall(r'experimental_bearer_tokens*=s*"([^"]+)"', t)
out = subprocess.run(["python3", "/path/to/qlib/manu/tools/mmx_quota_router.py", "status"],
                     capture_output=True, text=True).stdout
print("输出含明文 key:", any(k in out for k in keys))   # 必须 False
PY

# ⑤ config.toml 里没有 http_headers
grep -c http_headers ~/.codex/config.toml              # 必须 0

# ⑥ 自动选 provider 的分支（--threshold 99 模拟 ultra 触顶 ⇒ 应选 scale）
python3 $R delegate --task-file /tmp/t.md --workdir /tmp --threshold 99 | head -1
#    ⇒ JSON 里 provider 应为 minimax_scale

# ⑦ 默认 provider 必须是 scale（前台永远 scale）
grep '^model_provider' ~/.codex/config.toml            # 应为 minimax_scale

# ⑧ 定时器必须是停用状态
systemctl --user is-enabled mmx-provider-autoswitch.timer   # 应为 disabled
systemctl --user is-active  mmx-provider-autoswitch.timer   # 应为 inactive

# ⑨ 掐断必须无残留（派一个 sleep 180 的 ultra 后台任务，再 watch --threshold 99）
python3 $R delegate-ultra --task-file /tmp/killtest.md --workdir /tmp
#    等日志里出现工具调用后：
python3 $R watch --state /tmp/ultra_run_<ts>.state.json --threshold 99 --once
#    ⇒ kill.killed=true、survivors=[]，且 ps -eo comm | grep -c '^sleep$' 为 0
```

## 10. 与旧版（多机注册表）的关系

旧版是「**注册表 + SSH 多机**」模型（`~/.mmx/router.json` ＋ `discover/init/probe/plan/apply/audit`）：
它把 key 写进注册表、再用 ssh 去改远端消费者的配置。
**当前版本已彻底移除远程依赖**：SSH、远端探测、远端落盘脚本、注册表读写全部删掉，只保留纯本地子命令。

- 旧的 `~/.mmx/router.json` 是**遗留物**，当前版本**不读它**（key 直接从 `~/.codex/config.toml` 读）。
  它仍在仓库外、权限 0600，删不删由你定。
- 历史部署实录见 `references/deployment-and-tuning.md`（**旧版模型**，已标注）。

## 11. 边界（本工具`不做`什么）

1. **不估任务成本**：只看余量，不预测任务要烧多少。
2. **不能热切前台**：换 provider 只对`新会话`生效；前台永远 scale 是**设计如此**。
3. **不做降级**：ultra 触顶时 `delegate` 只是**不派发**（退出码 1），`watch` 只能**掐断后台**；
   真正的降级（少开子代理 / 换便宜模型 / 停手）要靠人或上层调度。
4. **不跨机**：只管本机。
5. **探测有延迟**：余量是 MiniMax 自己的口径，短窗口边界固定（`general` 实测 5 小时一轮），别指望秒级实时。

## 附：已停用的 L3（autoswitch + systemd user timer）与 `cx`

> 🔴 **当前状态：disabled + inactive**（2026-12-07 用户决定：默认永远 scale，ultra 只走后台 fork + watch）。
> 单元文件仍在 `~/.config/systemd/user/mmx-provider-autoswitch.{service,timer}`。
> **要重新开**：`systemctl --user enable --now mmx-provider-autoswitch.timer`
> **要彻底删掉**：先 `disable --now`，再删这两个文件，然后 `systemctl --user daemon-reload`。

`autoswitch` 的判定规则（带滞回，防来回横跳），**仅在重新启用定时器时才有意义**：

| ultra 5h 余量 | 默认 provider 改成 |
|:--|:--|
| ≤ 5%（已消耗 > 95%） | `minimax_scale` |
| > 15%（阈值 + 滞回 10） | `minimax_ultra` |
| 落在 (5%, 15%] 滞回带 | **不动** |
| 探测失败 | `minimax_scale`（fail-safe，避免 429） |

```bash
systemctl --user status mmx-provider-autoswitch.timer
journalctl --user -u mmx-provider-autoswitch.service -n 20 --no-pager   # 每次判定是一行 JSON
systemctl --user disable --now mmx-provider-autoswitch.timer             # 不要了就停
```

🔴 **三条必须知道的**

1. **只影响之后新开的会话**：Codex 启动时读 config.toml，运行中的会话不换号。
2. **备份只留最近 5 个**（`--keep-backups`），都是 0600、在仓库外、**含明文 token**（与 config.toml 同等保护级别）。
3. **未开 linger**（`loginctl show-user manu --property=Linger` = no）⇒ 只有你**登录着**的时候定时器才跑。

`cx`（`~/.bashrc` 里的启动包装）**保留但不再需要**：默认 provider 已是 scale，裸跑 `codex` / `/new` 就对。
