---
name: mmx-quota-router
description: Route MiniMax API quota across multiple accounts and machines - probe per-account token headroom (interval + weekly windows), inventory every consumer (each CODEX_HOME config.toml + mmx config.json) to see which account it burns, then auto-allocate with hysteresis and hard blocks. Use when two or more MiniMax accounts exist (e.g. a big local one and a small server one), when you need to know which machine is burning which account, when quota is running low, or when a machine's Codex/mmx silently points at the wrong account.
---

# MiniMax 多账号配额感知路由（检查消耗 → 自动分配）

一个人有多个 MiniMax 订阅账号时，**每台机器上的每个「消费者」各自硬编码了一个 API Key** ——
谁在烧哪个账号全靠人记。本 skill 把它机器化。

## 1. 三个概念（先分清，否则一定配错）

| 概念 | 是什么 | 落在哪 |
|:--|:--|:--|
| **账号（account）** | 一个 MiniMax 订阅 Key | 注册表 `~/.mmx/router.json`（**0600，不入库**） |
| **消费者（consumer）** | 一个**读 key 的配置文件** | ① 每个 `CODEX_HOME` 的 `config.toml` 里的 `experimental_bearer_token`<br>② `mmx` CLI 的 `~/.mmx/config.json` 里的 `api_key` |
| **host** | 一台机器 | 本地直读；远端走 ssh |

🔴 **最容易踩的坑：一台机器可以有多个 `CODEX_HOME`，各自用不同账号。**
实测某服务器同时存在 `~/.codex`（默认 home）与 `/mnt/data/.codex`（接力 home），
两者指向**不同**账号 ⇒ 只登记一个就会漏掉一半的消耗。

🔴 **第二个坑：Codex 用的不是 `~/.mmx/config.json`。**
Codex 读 `~/.codex/config.toml` 的 `experimental_bearer_token`；`mmx` CLI 读 `~/.mmx/config.json`。
**两个文件可以指向不同账号**（实测就是这样），必须分别盘点、分别切换。

## 2. 配额字段语义（实测 `mmx quota show`）

`model_remains[]` 每个 bucket 一条（`general` / `video` …）：

| 字段 | 含义 | 用法 |
|:--|:--|:--|
| `current_interval_remaining_percent` | **短窗口**剩余百分比（`general` 实测 5 小时） | 硬门槛 |
| `current_weekly_remaining_percent` | **周窗口**剩余百分比（实测 7 天，周一 00:00 滚动） | 硬门槛 |
| `current_interval_status` / `current_weekly_status` | 状态码（实测见过 `1` / `3`） | 只记录，不做判据 |
| `*_total_count` / `*_usage_count` | 次数口径 | 🔴 **`general` 常为 0，不要拿它当余量** |
| `start_time` / `end_time` / `weekly_*_time` | 窗口边界（epoch ms） | 报「什么时候恢复」 |

**打分 = `min(interval%, weekly%)`** —— 短板决定能不能跑。

## 3. 用法

```bash
export PATH="$HOME/.local/bin:$PATH"     # mmx 可能在 nvm / ~/.local/bin

# ① 只读盘点（不需要注册表）：谁在用哪个 key（全程脱敏）
python3 manu/tools/mmx_quota_router.py discover

# ② 建注册表（--account 格式 = NAME@HOST:PATH，读到 key 后写进 ~/.mmx/router.json）
python3 manu/tools/mmx_quota_router.py init \
  --account 'cale@local:/home/manu/.mmx/config.json' \
  --account 'utral@server:/home/huangzhe/.mmx/config.json.bak_20261204_164554' \
  --ssh 'server=ssh -F /dev/null -p 32222 -o BatchMode=yes huangzhe@192.168.99.40' \
  --codex-home 'local=/home/manu/.codex' \
  --codex-home 'server=/home/huangzhe/.codex' \
  --codex-home 'server=/mnt/data/.codex' \
  --mmx-config 'local=/home/manu/.mmx/config.json' \
  --mmx-config 'server=/home/huangzhe/.mmx/config.json' \
  --home 'local=cale' --home 'server=utral' --region cn

# ③ 查配额 / 看分配
python3 manu/tools/mmx_quota_router.py probe
python3 manu/tools/mmx_quota_router.py status

# ④ 只算不落 / 落盘（必须显式 --yes）
python3 manu/tools/mmx_quota_router.py plan
python3 manu/tools/mmx_quota_router.py apply --yes

# ⑤ 决策审计
python3 manu/tools/mmx_quota_router.py audit --tail 20
```

`init` 的 flag 全部是 `HOST=VAL` 形式；**`--codex-home` 可重复且会累加**（一台机器多个 home）。

## 4. 分配策略（可被注册表 `policy` 覆盖）

| 键 | 默认 | 含义 |
|:--|--:|:--|
| `bucket` | `general` | 用哪个 bucket 的余量做判据 |
| `min_interval_remaining_pct` | 20 | 短窗口低于此 ⇒ 判不达标 |
| `min_weekly_remaining_pct` | 15 | 周窗口低于此 ⇒ 判不达标 |
| `switch_back_margin_pct` | 10 | **防抖**：借道期间 home 必须回到 `阈值 + margin` 才切回 |

**决策三态**：
- `keep` —— 目标 == 当前，不动。
- `switch` —— 目标 != 当前，落盘（备份 → 改 → 读回校验 → 审计）。
- `halt` —— **所有账号都不达标** ⇒ 不许硬跑，退出码 1 且**不改任何文件**（没有安全账号可切）。

**就近原则**：每个 host 有 `home_account`（本地→大账号、服务器→小账号），默认就用 home，
只有 home 不达标**且**别的账号达标时才借道；借道后要等 home 明显恢复才切回（防来回横跳）。

## 5. 🔴 安全红线

1. **Key 绝不进仓库、绝不进日志、绝不进命令行 argv**（argv 会出现在 `ps` 里）。
   - 注册表 `~/.mmx/router.json` 强制 `0600`，且**必须**在版本库之外。
   - 远端落盘时 key 走 **ssh stdin**；远端脚本 `~/.mmx/router_apply.py`（0700）**不含任何 key**。
2. **所有输出只打印脱敏指纹**：`前缀6…尾4 (md5=前12 len=N)`。审计日志同理（只含尾 4 位）。
3. **落盘前必须备份**（`<path>.bak_router_<时间戳>`），**写完必须读回校验**，校验失败自动回滚。
4. **改 `config.toml` 只替换 `experimental_bearer_token` 一行**，其余字段（`model` /
   `default_subagent_model` / `model_catalog_json` / provider 段）逐字保留 —— 已被测试断言。
5. 🔴 **Codex 在会话启动时读 `config.toml`** ⇒ 换号后**已开的会话不会自动切换**，必须重启会话。

## 6. 排障（实测踩过的坑）

| 现象 | 根因 | 处置 |
|:--|:--|:--|
| `在 ... 里没找到 key（kind=toml）` | 路径不以 `.json` 结尾（如 `config.json.bak_...`）被误判类型 | 已改为**按内容探测**（`sniff_kind`）；别只看扩展名 |
| `python3: can't open file '~/.mmx/router_apply.py'` | `shlex.quote` 把 `~` 引住 ⇒ shell 不展开 | 远端改用 `runpy` + `os.path.expanduser`（路径走 argv） |
| 某台机器的消费者整台消失 | host 集合只从 `--ssh` 生成 | 已改为取**所有 flag 的 host 并集**（本地没有 ssh 也要登记） |
| 同一 host 只登记到最后一个 `--codex-home` | `HOST=VAL` 被当 dict 覆盖 | `--codex-home` 改为**累加** |
| 两账号都健康却报「需切换」 | 该机器的 home 账号与实际用的不一致 | 这是**真问题**（配置漂移），按 `status` 的「应为」列修 |
| `probe` 报 `无 bucket=general` | 该账号套餐没有这个 bucket | 换 `policy.bucket` 或改用 `all_buckets` 字段核对 |

## 7. 验收清单（改完必做）

```bash
# ① 脱敏自检：任何输出都不得含明文 key
python3 - <<'PY'
import json,pathlib,subprocess
reg=json.load(open('/home/manu/.mmx/router.json'))
keys=[a['api_key'] for a in reg['accounts'].values()]
out=subprocess.run(['python3','manu/tools/mmx_quota_router.py','status'],capture_output=True,text=True).stdout
print('输出含明文 key:', any(k in out for k in keys))   # 必须 False
PY

# ② 注册表权限必须是 600
stat -c '%a %n' ~/.mmx/router.json

# ③ 审计日志不得含明文 key
python3 -c "
import json,pathlib
reg=json.load(open('/home/manu/.mmx/router.json'))
keys=[a['api_key'] for a in reg['accounts'].values()]
t=pathlib.Path('/home/manu/.mmx/router_audit.jsonl').read_text()
print('审计含明文 key:', any(k in t for k in keys))"   # 必须 False

# ④ 落盘后复跑 status ⇒ 应全部 keep、0 待切换
python3 manu/tools/mmx_quota_router.py status
```

## 8. 什么时候不要用它

- 只有一个账号 ⇒ 没必要，直接 `mmx quota` 看余量即可。
- 需要**按任务成本**（而不是按账号余量）做调度 ⇒ 本工具只看余量，不估任务成本。
- 想在**运行中的 Codex 会话**里热切账号 ⇒ 做不到，必须重启会话。

## 9. 无人值守（要不要开由你定）

本工具的**决策与落盘已全自动**（`plan` 算、`apply --yes` 落），但**没有内置定时器** ——
因为本工程此前已按用户要求卸掉全部 crontab（改为「按需分析」）。

若要真正无人值守，一条命令即可（**幂等 ＋ 已备份 ＋ 已校验 ＋ 已审计**）：

```bash
# 每 30 分钟跑一次；无待办时 rc=0 且不改任何文件
*/30 * * * * cd <工程根> && PATH="$HOME/.local/bin:$PATH" \
  python3 manu/tools/mmx_quota_router.py apply --yes \
  >> "$HOME/.mmx/router_cron.log" 2>&1
```

🔴 **开之前必须想清三件事**：
1. `halt`（全部账号不达标）**不会**自动降级 —— 它只报红 + 退出码 1 + 记审计。
   真正的降级（少开子代理 / 换便宜模型 / 停手）需要人或上层调度。
2. 换号只对**新开的** Codex 会话生效；跑着的会话会继续烧旧账号。
3. 定时器跑在**哪台机器**决定它能改哪些消费者：本地跑只能改本地 + 走 ssh 改远端。
