---
name: mmx-quota-router
description: Pure-local dual-account MiniMax quota router - probe the 5h/weekly headroom of the local minimax_ultra and minimax_scale providers, decide which provider a new session should use, and delegate heavy self-contained work to minimax_ultra in the background (codex exec -c model_provider=...) while the main session stays on minimax_scale. Use when two MiniMax accounts are registered on one machine and you want the secondary account burned first without ever interrupting the main session.
---

# MiniMax 纯本地双账号配额路由（Scale 主力 / Ultra 优先消耗）

同一台机器上注册`两个` MiniMax provider，用余量决定「谁该干活」：
`minimax_scale` 是主力账号、主交互会话常驻它（永不中断）；
`minimax_ultra` 是优先消耗账号，把`可独立执行的重活`丢给它烧。

🔴 **本 skill 只管本机**。不 SSH、不跨机接力、不搭本地 HTTP 转发代理。

## 1. 模型：两个 provider，一个 config.toml

两个 provider 都写在`同一个` `~/.codex/config.toml` 里：

| provider | 角色 | 什么时候用 |
|:--|:--|:--|
| `minimax_scale` | **主力** | 默认 `model_provider`；主交互会话常驻，任何时候都不能被打断 |
| `minimax_ultra` | **优先消耗** | 把`能独立跑完`的重活派过去（后台另起进程） |

配好后 `status` 应该长这样（实测）：

| PROVIDER | 5h(interval) | weekly | score | 5h 重置 | 周重置 | 判定 |
|:--|--:|--:|--:|:--|:--|:--|
| `minimax_ultra` | 60% | 95% | 60 | 12-07 15:00 | 12-14 00:00 | ✅ 可派发 |
| `minimax_scale` | 100% | 85% | 85 | 12-07 15:00 | 12-14 08:59 | ✅ 可派发 |

## 2. 🔴 为什么`不能`用内置 spawn_agent 跨号

Codex 内置 `spawn_agent` **强制继承父会话的 `model_provider`** ⇒ 子代理永远跟主会话烧同一个账号。
想跨账号，只有`另起一个独立进程`这一条路：

`codex exec -c model_provider="minimax_ultra" ...`

这就是本 skill 的全部技术前提。

## 3. 七个子命令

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
python3 $R use-provider minimax_ultra      # 或 minimax_scale

# ⑥ poll：轮询后台进程
python3 $R poll --pid 12345 --log-path /tmp/ultra_run_20261207T120000.log
python3 $R poll --state /tmp/ultra_run_20261207T120000.state.json

# ⑦ autoswitch：★ 定时器入口 —— 按 ultra 5h 余量自动翻**默认** provider（带滞回）
python3 $R autoswitch                 # 真落盘
python3 $R autoswitch --dry-run       # 只判不落盘
```

**退出码**：`0` 成功；`1` 额度不足 / 被限频（**可以继续在主力账号上做**）；`2` 用法或环境错误。

### delegate-ultra 的产物

| 文件 | 内容 |
|:--|:--|
| `/tmp/ultra_run_<ts>.log` | 后台进程的 stdout + stderr |
| `/tmp/ultra_run_<ts>.rc` | 退出码（父进程已退出 ⇒ 拿不到 waitpid ⇒ 靠包装脚本写文件） |
| `/tmp/ultra_run_<ts>.last` | codex 的最后一条消息（`-o` 落盘）＝**任务摘要** |
| `/tmp/ultra_run_<ts>.state.json` | pid / log / rc / last / task_file / workdir / 派发时刻的 ultra 余量 |

`delegate-ultra` 的 stdout 是一行 JSON：

```json
{"delegated": true, "pid": 12345, "log_path": "...", "ultra_5h_remaining": 60.0, ...}
```

余量不够时是 `{"delegated": false, "reason": "..."}` 并返回退出码 1 ⇒ **不要派**。

## 3.5 ★ 期望逻辑：先烧 ultra，5h 触顶后改烧 scale

**一句话**：**ultra 的 5h 窗口还有 > 5% 就一直烧 ultra；一旦触顶（已消耗 > 95%），自动改烧 scale。**

这个逻辑落在**三个层次**上（都要用起来，缺一层就只生效一半）：

| 层 | 载体 | 谁来选 provider | 触发时机 |
|:--|:--|:--|:--|
| **L1 后台重活** | `delegate`（可带 `--fork`） | 路由器自己判（ultra 优先，触顶即 scale） | 每次派发时 |
| **L2 新开会话** | `cx` 包装函数（已装进 `~/.bashrc`） | `select-provider` 实时判 | 每次开新 shell 时 |
| **L3 默认 provider** | `~/.codex/config.toml` 的 `model_provider` | 人/脚本用 `use-provider` 改 | 需要时手动（**定时器已停用**） |

🔴 **一条硬约束**：**Codex 在会话启动时读 config.toml，运行中的会话不会换 provider。**
⇒ L3 改默认值**只对之后新开的会话生效**；想让当前会话换号，必须**重开**。
⇒ 所以「自动」真正能做到的是：**L1 每次派发都重判一次**（已实现）+ **L2 每次开新会话都重判一次**（已实现）。

`delegate` 的判定与实测：

```text
ultra 5h 余量 60% > 5%   ⇒ provider=minimax_ultra   （实测：日志头 provider: minimax_ultra）
ultra 5h 余量 59% ≤ 5%   ⇒ provider=minimax_scale   （实测：日志头 provider: minimax_scale）
```

`--fork <SESSION_ID>`：用 `codex exec fork` 起后台 session，**带原会话上下文**（实测：fork 一个旧会话问它上下文里的事，能答对）。
🔴 `codex exec fork` **没有** `-C/--cd` 与 `-s/--sandbox` ⇒ 工作目录靠进程 cwd、沙箱用 `-c sandbox_mode="workspace-write"` 传（已写进包装脚本）。

## 3.6 ★ L3 自动化：systemd user timer（**本机已停用**，日常改用 `cx`）

> 🔴 **当前状态：disabled + inactive**（2026-12-07 用户决定不用 L3，改为手动用 `cx` 起会话）。
> 单元文件仍在 `~/.config/systemd/user/mmx-provider-autoswitch.{service,timer}`，**要重新开**：
> `systemctl --user enable --now mmx-provider-autoswitch.timer`
> **要彻底删掉**：先 `disable --now`，再删这两个文件，然后 `systemctl --user daemon-reload`。

让 `/new` 也自动的办法 —— **每 5 分钟判一次余量，超限就翻默认 provider**：

```ini
# ~/.config/systemd/user/mmx-provider-autoswitch.service
[Service]
Type=oneshot
Environment=HOME=/home/manu
# 🔴 mmx 在 nvm 路径下，systemd 默认 PATH 里没有 ⇒ 必须显式给
Environment=PATH=/home/manu/.local/bin:/home/manu/.nvm/versions/node/v26.13.1/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/home/manu/.local/bin/mmx-quota-router autoswitch

# ~/.config/systemd/user/mmx-provider-autoswitch.timer
[Timer]
OnStartupSec=1min
OnUnitActiveSec=5min
Persistent=true
```

**判定规则（带滞回，防来回横跳）**

| ultra 5h 余量 | 默认 provider 改成 |
|:--|:--|
| ≤ 5%（已消耗 > 95%） | `minimax_scale` |
| > 15%（阈值 + 滞回 10） | `minimax_ultra` |
| 落在 (5%, 15%] 滞回带 | **不动** |
| 探测失败 | `minimax_scale`（fail-safe，避免 429） |

**运维命令**

```bash
systemctl --user status mmx-provider-autoswitch.timer
systemctl --user list-timers mmx-provider-autoswitch.timer
journalctl --user -u mmx-provider-autoswitch.service -n 20 --no-pager   # 每次判定是一行 JSON
systemctl --user disable --now mmx-provider-autoswitch.timer             # 不要了就停
```

🔴 **三条必须知道的**

1. **只影响之后新开的会话**：Codex 启动时读 config.toml，运行中的会话不换号。
2. **备份只留最近 5 个**（`--keep-backups`），都是 0600、在仓库外、**含明文 token**（与 config.toml 同等保护级别）。
3. **未开 linger**（`loginctl show-user manu --property=Linger` = no）⇒ 只有你**登录着**的时候定时器才跑。要脱离登录也跑：`loginctl enable-linger manu`。

## 4. 标准委托工作流（4 步闭环）

1. **额度检查**：主会话（scale）收到可独立执行的重活 ⇒ 先跑 `status`（或 `select-provider`）看 ultra 的 5h 余量。
2. **后台派发**：ultra 5h **> 5%** ⇒ 把任务目标、约束、涉及文件路径写进 `/tmp/ultra_task_<id>.md`，
   调 `delegate-ultra` 起后台进程（`codex exec -c model_provider="minimax_ultra"`）。
   **主会话保持打开**，继续做自己的事。
   （被派进程的日志头会打印 `provider: minimax_ultra` —— 派完先扫一眼这行，确认没串号。）
3. **静默轮询**：每 30~60 秒跑一次 `poll`。轮询本身**几乎不消耗 scale 的 token**
   （一次 subprocess + 一次配额探测，没有 LLM 调用）。
4. **完工接回**：后台进程正常结束（`finished: true`，带 exit_code）**或**被限频退出（`rate_limited: true`）⇒
   读 `.last` 摘要 + `git diff` 核对改动；**没做完的部分直接在当前 scale 会话里接手**。

## 5. 新开会话时的启动路由

把 `select-provider` 接进 shell 函数，`新会话`自动挑 provider：

```bash
cx() {
  local prov
  prov=$(python3 /path/to/qlib/manu/tools/mmx_quota_router.py select-provider --threshold 5)
  codex -c model_provider="$prov" "$@"
}
```

✅ **本机已装进** `~/.bashrc`（标记块 `# >>> mmx dual-provider auto route >>>`）。

```bash
cx() {
  local prov
  prov=$(mmx-quota-router select-provider --threshold 5 2>/dev/null)
  case "$prov" in
    minimax_ultra|minimax_scale) ;;
    *) prov=minimax_scale ;;
  esac
  codex -c model_provider="$prov" "$@"
}
```

（用 `mmx-quota-router` 这个 PATH 上的薄包装，不写死仓库路径。）

🔴 **默认 provider 已是** `minimax_ultra`（=「先烧 ultra」）：
裸跑 `codex` 也会起在 ultra 上；ultra 触顶后**用** `cx` **起新会话**即可自动落到 scale。
想改默认值：`mmx-quota-router use-provider minimax_scale`。

## 6. 配置形态（~/.codex/config.toml，**不入库**）

```toml
model_provider = "minimax_ultra"        # ★ 默认先烧 ultra（用 use-provider 可改）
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

1. **Key 绝不进仓库、绝不进日志、绝不进命令行 argv**（argv 会出现在 `ps` 里）。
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
| 两个 provider 探测结果**一模一样** | 用了 `--api-key` 之外的写法导致 key 没生效 | 用本 skill 的 `MMX_CONFIG_DIR` 方案；两个账号的余量应当**不同**（实测 scale 100/85、ultra 60/95） |
| 设了 `MINIMAX_API_KEY` 却没生效 | 这版 mmx **不认**该环境变量 | 改用 `MMX_CONFIG_DIR` |
| `poll` 报 `alive: false` 但没退出码 | 进程被外部杀掉，包装脚本没来得及写 rc | 看 `.log` 末尾；rc 文件只在正常退出路径写 |
| `poll` 一直 `alive: true` | ultra 进程还活着（长任务正常现象） | 继续等；别重复 `delegate-ultra` |
| `delegate-ultra` 返回 `delegated: false` | ultra 5h ≤ 阈值或探测失败 | **不要硬派**；在当前 scale 会话里做，或等窗口恢复 |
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
keys = re.findall(r'experimental_bearer_token\s*=\s*"([^"]+)"', t)
out = subprocess.run(["python3", "/path/to/qlib/manu/tools/mmx_quota_router.py", "status"],
                     capture_output=True, text=True).stdout
print("输出含明文 key:", any(k in out for k in keys))   # 必须 False
PY

# ⑤ config.toml 里没有 http_headers
grep -c http_headers ~/.codex/config.toml              # 必须 0

# ⑥ 自动选 provider 的分支（--threshold 99 模拟 ultra 触顶 ⇒ 应选 scale）
python3 $R delegate --task-file /tmp/t.md --workdir /tmp --threshold 99 | head -1
#    ⇒ JSON 里 provider 应为 minimax_scale

# ⑦ 默认 provider 与 cx 可用
grep '^model_provider' ~/.codex/config.toml
bash -ic 'type cx' 2>/dev/null | head -1

# ⑧ 定时器活着且下次触发已排上
systemctl --user is-active mmx-provider-autoswitch.timer      # 应为 active
systemctl --user list-timers mmx-provider-autoswitch.timer    # NEXT 必须是具体时间，不是 -
journalctl --user -u mmx-provider-autoswitch.service -n 1 --no-pager   # 最后一行是判定 JSON
```

## 10. 与旧版（多机注册表）的关系

旧版是「**注册表 + SSH 多机**」模型（`~/.mmx/router.json` ＋ `discover/init/probe/plan/apply/audit`）：
它把 key 写进注册表、再用 ssh 去改远端消费者的配置。
**当前版本已彻底移除远程依赖**：SSH、远端探测、远端落盘脚本、注册表读写全部删掉，只保留四个纯本地子命令。

- 旧的 `~/.mmx/router.json` 是**遗留物**，当前版本**不读它**（key 直接从 `~/.codex/config.toml` 读）。
  它仍在仓库外、权限 0600，删不删由你定。
- 历史部署实录见 `references/deployment-and-tuning.md`（**旧版模型**，已标注）。

## 11. 边界（本工具`不做`什么）

1. **不估任务成本**：只看余量，不预测任务要烧多少。
2. **不能热切**：换 provider 只对`新会话`生效。
3. **不做降级**：ultra 触顶时它只会**不派发**（退出码 1）；真正的降级（少开子代理 / 换便宜模型 / 停手）要靠人或上层调度。
4. **不跨机**：只管本机。
5. **探测有延迟**：余量是 MiniMax 自己的口径，短窗口边界固定（`general` 实测 5 小时一轮），别指望秒级实时。
