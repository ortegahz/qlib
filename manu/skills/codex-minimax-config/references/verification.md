# 验收与定位

## A. 改完配置的验收四步

```bash
codex doctor                          # ① 配置 / 鉴权 / 运行时
codex debug models                    # ② /model 列表：M4、Flash、档位、上下文窗口
codex debug prompt-input hi           # ③ 模型侧真实可见：skills、agent 角色、权限
codex exec "只回答 OK"                # ④ 真发一次请求
```

### ① `codex doctor` 期望

- `✓ config config loaded`
- `✓ runtime` 给出安装方式与版本（standalone / npm）
- `✓ auth` 能读到 API Key（**只显示打码前缀**）
- 可忽略的两条 warning：`mcp`（缺 MCP env vars）、`threads`（rollout 未入 state DB）

### ② `codex debug models` 期望

- `MiniMax-M4` 与 `MiniMax-M3.1-Flash` **都在**列表里；
- M4 的 `supported_reasoning_levels` = `low/medium/high/xhigh/max`（**没有 `none`**）；
- `context_window` 与 `config.toml` 的 `model_context_window` 一致。

### ③ `codex debug prompt-input hi` 期望

- `skills_instructions` 里列出已装 skill（本机：`mmx-cli`、`mmx-h3-video` ＋ 本 skill）；
- `spawn_agent` 的角色清单里出现 `planner` / `coder` / `tester` / `reviewer`（依赖 `~/.codex/agents/*.toml`，**缺目录就只有内置角色**）；
- `<permissions instructions>` 反映 `sandbox_mode` 与可写根。

### ④ 判定「真的换了模型」——只认 rollout

```bash
# 主会话与子代理分别读 turn_context
python3 - <<'PY'
import json,glob,os,collections
for f in sorted(glob.glob(os.path.expanduser('~/.codex/sessions/YYYY/MM/DD/*.jsonl')),key=os.path.getmtime)[-8:]:
    c=collections.Counter()
    for line in open(f):
        d=json.loads(line); p=d.get('payload') or {}
        if d.get('type')=='turn_context' and p.get('model'):
            c[(p['model'],p.get('model_reasoning_effort'))]+=1
    if c: print(os.path.basename(f)[:44], dict(c))
PY
```

- 主会话 ⇒ `('MiniMax-M4','max')`
- 子代理 ⇒ `('MiniMax-M3.1-Flash','max')`
- **看到 `turn_context` 才是事实；配置文本/自述不算证据。**

## B. 故障定位树

```
模型没按预期生效
├─ rollout 里还是旧模型？→ 配置改了但**没重启 Codex**（会话启动时读配置）
├─ rollout 里是 Flash 但你以为是主会话？→ 看文件对应的会话/线程，别看目录里的配置
├─ /model 里根本没有该模型？→ 能力目录没登记 slug（补条目）
├─ 思考强度不生效（无 reasoning 字段）？→ 目录 supports_reasoning_summaries ≠ true
└─ 调用 400 且报 effort → 目录给 M4 加了 "effort":"none"（删掉）

skill / 角色不见了
├─ skills_instructions 里没有 → skill 目录不在 skill roots（默认 ~/.agents/skills、~/.codex/skills/.system）
├─ 角色清单里只有 default/explorer → ~/.codex/agents/*.toml 没装或写错（写错被静默丢弃）
└─ 改完不生效 → 重启 Codex；`codex debug prompt-input hi` 复核

服务器接力时踩坑
├─ mmx/codex: command not found → 非交互 ssh 的 PATH（见 SKILL.md §7 补丁）
├─ codex exec fork 报 unexpected argument '--last' → 0.166.0 的 exec fork 必须给 SESSION_ID
├─ fork 出来的会话 cwd 不对 → exec fork 不支持 -C，先 cd 到工程根再执行
└─ 落点闸门报 /tmp 痕迹未清零 → 别把输出重定向到 /tmp
```

## C. 一键体检脚本（只读）

```bash
bash -lc '
echo "== config =="; sed -e "s/sk-[A-Za-z0-9_-]*/sk-***/g" ~/.codex/config.toml | grep -E "^(model|model_provider|model_reasoning_effort|model_context_window|model_catalog_json)|default_subagent_model|default_subagent_reasoning_effort|base_url"
echo "== catalog =="; python3 -c "import json,glob;f=glob.glob(\"~/.codex/mmx-model-catalog*.json\")[0];d=json.load(open(f));[print(\" -\",m[\"slug\"],\"ctx\",m.get(\"context_window\"),\"levels\",[l[\"effort\"] for l in m.get(\"supported_reasoning_levels\",[])],\"reasoning_summaries\",m.get(\"supports_reasoning_summaries\")) for m in d[\"models\"]]"
echo "== roles =="; ls ~/.codex/agents/ 2>/dev/null || echo "(缺 ~/.codex/agents ⇒ 只有内置角色)"
echo "== skills =="; ls ~/.agents/skills/ ~/.codex/skills/ 2>/dev/null
'
```

> ⚠️ 该脚本会打印 `config.toml` 里的 `base_url` 与被打码的 Key；**别把输出贴进对话或仓库**。
