# 部署实录 ＋ 策略调参

## 一、2026-12-07 首次部署实录（真实数据）

### 1.1 盘点结果：`status` 抓出的真实漂移

| host | 消费者 | 改前 | 改后 | 说明 |
|:--|:--|:--|:--|:--|
| local | `~/.codex/config.toml` | cale | cale | 正确 |
| local | `~/.mmx/config.json` | cale | cale | 正确 |
| server | `~/.codex/config.toml` | **cale** | utral | 🔴 **默认 home 却烧大账号** |
| server | `/mnt/data/.codex/config.toml` | utral | utral | 接力 home，正确 |
| server | `~/.mmx/config.json` | **cale** | utral | 🔴 12-04 16:45 被改成大账号 |

**结论**：三处里两处漂移。服务器「token 少」的前提只在 `CODEX_HOME=/mnt/data/.codex` 下成立；
默认 `codex` 与 `mmx` 都在烧大账号 ⇒ **大账号被两台机器同时消耗、小账号几乎闲置**。
`apply --yes` 一次修好，备份为 `<path>.bak_router_<时间戳>`。

### 1.2 顺带发现的两个配置问题（**不属于本 skill 职责，但必须报出来**）

1. **`/mnt/data/.codex/config.toml` 的 `model` 是 `MiniMax-M3.1-Flash`，且 `default_subagent_model` 缺失**
   ⇒ 该 CODEX_HOME 下主 agent 跑的是 Flash、没有 M4/Flash 分档。与 `codex-minimax-config` skill
   要求的「主 agent M4 ＋ 子代理 Flash」不符。
2. **服务器 `~/.codex/config.toml` 与 `/mnt/data/.codex/config.toml` 是两套独立配置**
   ⇒ 改一处不影响另一处；接力会话用的是后者。

### 1.3 落盘验证（全部实测通过）

- 3 个服务器消费者的 key 指纹从 `dc5d9c917f10…B6aM` 变为 `0660b2936d06…-vZw`
- `config.toml` 其余字段（`model` / `model_provider` / `model_reasoning_effort` /
  `default_subagent_model` / `model_catalog_json` / provider 段）**逐字保留**
- `mmx config.json` 的 `region` 保留
- 落盘后 `status` 全部 `keep`、待切换 0
- 审计日志 4 条（2 条首次失败留痕 + 2 条成功），**不含任何明文 key**

## 二、决策语义（`decide()` 的精确行为）

```
for 每个消费者 c:
    home   = c.home_account
    cur    = c.current_account
    borrow = (cur != home) and cur 是已知账号          # 正在借道
    home_ready = None
    if borrow and home 可探测:
        home_ready = home.interval >= 阈值I + margin
                     and home.weekly  >= 阈值W + margin   # 防抖切回线
    候选顺序 = [home] + 其余按 score 降序
    target = 第一个满足 eligible 的候选（home 在 borrow 且 home_ready=False 时跳过）
    action = halt   if target == "none"
           = switch if target != cur
           = keep   否则
```

**六类场景的实测输出**（阈值 I=20 / W=15 / margin=10）：

| 场景 | local(home=cale) | server(home=utral) |
|:--|:--|:--|
| 两账号都健康 | keep cale | keep utral |
| cale 周余量 12% | **switch → utral** | keep utral |
| cale 短窗 15% | **switch → utral** | keep utral |
| utral 周余量 10% | keep cale | **switch → cale** |
| 全部不达标 | **halt** | **halt** |
| utral 探测失败 | keep cale | **switch → cale**（探测失败按不达标处理） |

**防抖三档**（借道期间 home 恢复中）：

| home 余量 | 行为 | 理由 |
|:--|:--|:--|
| weekly 15%（刚到阈值线） | **继续借道** | 未达切回线 25%，防来回横跳 |
| weekly 25%（= 阈值+margin） | switch 切回 | 达切回线 |
| weekly 40% | switch 切回 | 明确恢复 |

## 三、调参建议

| 想要 | 怎么调 |
|:--|:--|
| 更保守（别把账号烧穿） | 调高 `min_weekly_remaining_pct`（如 25~30） |
| 更少切换（少折腾） | 调高 `switch_back_margin_pct`（如 20~30） |
| 小账号只当备份 | 把小账号那台 host 的 `home_account` 指向小账号，并把阈值调高 ⇒ 只有大账号真不行时才借道 |
| 按别的 bucket 判 | 改 `policy.bucket`（先看 `probe --json` 的 `all_buckets` 有哪些） |

🔴 **不要把 `min_*_remaining_pct` 设成 0** —— 那等于关掉整个路由器。

## 四、已知边界（本工具**不做**什么）

1. **不估任务成本**：只看账号余量，不预测「这个任务要烧多少」。
2. **不能热切**：Codex 在会话启动时读 `config.toml`，运行中的会话不会自动换号。
3. **`halt` 只阻断不修复**：所有账号都不达标时，它不改文件、只报红（退出码 1）＋ 记审计。
   真正的降级（少开子代理 / 换便宜模型 / 停手）要靠人或上层调度。
4. **探测有缓存延迟**：MiniMax 的余量是它自己的口径，短窗口边界固定（`general` 实测 5 小时一轮），
   不要指望秒级实时。
