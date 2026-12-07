# 可复制的配置模板

> 全部模板取自 **2026-12-04 实测通过**的机器：`/home/manu/.codex/config.toml` ＋ `/home/manu/.codex/mmx-model-catalog.host.json`（host）与
> `/home/huangzhe/.codex/config.toml` ＋ `/home/huangzhe/.codex/mmx-model-catalog.json`（服务器 `192.168.99.40`）。
> Key 一律写成占位符 `sk-...`，**不许**把真 Key 复制进本文件。

---

## 模板 1：主 agent ＝ M4 ＋ 子代理 ＝ Flash（推荐，本机成功样例）

`~/.codex/config.toml`

```toml
model_provider = "minimax"
model = "MiniMax-M4"                       # ← 主 agent
model_reasoning_effort = "max"
model_context_window = 524288              # 512K；改 1048576 即 1M
telemetry = false
check_for_updates = false
model_catalog_json = "mmx-model-catalog.host.json"   # 相对 CODEX_HOME；绝对路径亦可

[model_providers.minimax]
name = "MiniMax"
base_url = "https://api.minimax.cn/v1"      # 海外站改 https://api.minimaxi.com/v1
wire_api = "responses"
http_headers = { "Authorization" = "Bearer sk-..." }

experimental_bearer_token = "sk-..."
preferred_auth_method = "apikey"           # 手工路线建议写死
forced_login_method = "api"

[sandbox_workspace_write]
network_access = true
writable_roots = ["/home/manu/.codex", "/home/manu/.minimax"]

[tui]
screen_reader_detection_done = true

[projects."<绝对路径>"]
trust_level = "trusted"

[agents]
max_concurrent_threads_per_session = 4
max_depth = 1
default_subagent_model = "MiniMax-M3.1-Flash"      # ← 子代理
default_subagent_reasoning_effort = "max"

[features.multi_agent_v2]
expose_spawn_agent_model_overrides = false           # 模型分档只能全局定
```

`~/.codex/mmx-model-catalog.host.json`（**M4 与 Flash 都要登记**）

```json
{
  "_managed_by": "mmx agent setup + host override (subagent default = MiniMax-M3.1-Flash)",
  "models": [
    {
      "slug": "MiniMax-M4",
      "display_name": "MiniMax-M4",
      "description": "MiniMax M4",
      "default_reasoning_level": "max",
      "supported_reasoning_levels": [
        { "effort": "low", "description": "Low" },
        { "effort": "medium", "description": "Medium" },
        { "effort": "high", "description": "High" },
        { "effort": "xhigh", "description": "Extra high" },
        { "effort": "max", "description": "Maximum" }
      ],
      "shell_type": "shell_command",
      "visibility": "list",
      "supported_in_api": true,
      "priority": 0,
      "base_instructions": "You are Codex, a coding agent based on MiniMax-M4. You and the user share the same workspace and collaborate to achieve the user's goals.",
      "supports_reasoning_summaries": true,
      "default_reasoning_summary": "none",
      "support_verbosity": false,
      "truncation_policy": { "mode": "tokens", "limit": 10000 },
      "supports_parallel_tool_calls": true,
      "experimental_supported_tools": [],
      "prefer_websockets": false,
      "apply_patch_tool_type": "freeform",
      "web_search_tool_type": "text",
      "supports_image_detail_original": false,
      "tool_mode": "code_mode_only",
      "multi_agent_version": "v2",
      "use_responses_lite": false,
      "effective_context_window_percent": 95,
      "auto_compact_token_limit": null,
      "reasoning_summary_format": "experimental",
      "supports_search_tool": true,
      "context_window": 524288,
      "max_context_window": 524288,
      "input_modalities": ["text", "image"]
    },
    {
      "slug": "MiniMax-M3.1-Flash",
      "display_name": "MiniMax-M3.1-Flash",
      "description": "MiniMax M3.1 Flash",
      "default_reasoning_level": "max",
      "supported_reasoning_levels": [
        { "effort": "low", "description": "Low" },
        { "effort": "medium", "description": "Medium" },
        { "effort": "high", "description": "High" },
        { "effort": "xhigh", "description": "Extra high" },
        { "effort": "max", "description": "Maximum" }
      ],
      "shell_type": "shell_command",
      "visibility": "list",
      "supported_in_api": true,
      "priority": 2,
      "base_instructions": "You are Codex, a coding agent based on MiniMax-M3.1-Flash. You and the user share the same workspace and collaborate to achieve the user's goals.",
      "supports_reasoning_summaries": true,
      "default_reasoning_summary": "none",
      "support_verbosity": false,
      "truncation_policy": { "mode": "tokens", "limit": 10000 },
      "supports_parallel_tool_calls": true,
      "experimental_supported_tools": [],
      "prefer_websockets": false,
      "apply_patch_tool_type": "freeform",
      "web_search_tool_type": "text",
      "supports_image_detail_original": false,
      "tool_mode": "code_mode_only",
      "multi_agent_version": "v2",
      "use_responses_lite": false,
      "effective_context_window_percent": 95,
      "auto_compact_token_limit": null,
      "reasoning_summary_format": "experimental",
      "supports_search_tool": true,
      "context_window": 524288,
      "max_context_window": 524288,
      "input_modalities": ["text", "image"]
    }
  ]
}
```

---

## 模板 2：服务器接力机（海外端点 ＋ 1M 上下文 ＋ 零审批）

`/home/huangzhe/.codex/config.toml`（实测已生效）

```toml
model_provider = "minimax"
model = "MiniMax-M4"
model_reasoning_effort = "max"
model_context_window = 1048576           # 1M（服务器保留长上下文余量）
telemetry = false
check_for_updates = false
model_catalog_json = "mmx-model-catalog.json"

[model_providers.minimax]
name = "MiniMax"
base_url = "https://api.minimaxi.com/v1" # 海外站
wire_api = "responses"
http_headers = { "Authorization" = "Bearer sk-..." }

approval_policy = "never"
sandbox_mode = "workspace-write"

[agents]
max_concurrent_threads_per_session = 4
max_depth = 1
default_subagent_model = "MiniMax-M3.1-Flash"      # ← 与 host 对齐（需目录里也登记 Flash）
default_subagent_reasoning_effort = "max"

[projects."<服务器工程根>"]
trust_level = "trusted"
```

---

## 模板 3：只装 CLI + Skill（不动 Codex 配置）

```bash
npm install -g mmx-cli          # Node ≥ 18
mmx --version
mmx auth login --api-key sk-... # 不要把 Key 交给 Agent 代劳
mmx quota                        # 能看用量才算装好
npx skills add MiniMax-AI/cli -y -g   # 官方 SKILL（装到 ~/.agents/skills/ 等）
```

## 能力目录字段速查

| 字段 | 含义 | 注意 |
| --- | --- | --- |
| `slug` / `display_name` | `/model` 里显示与 API 用的模型名 | 必须与 API 模型名一致 |
| `default_reasoning_level` | 默认思考强度 | M4 = `max` |
| `supported_reasoning_levels` | 可切换档位 | **M4 不支持 `none`**（会 400） |
| `supports_reasoning_summaries` | 是否让 Codex 发送 `reasoning.effort` | **必须 `true`**，否则思考强度不生效 |
| `context_window` / `max_context_window` | 上下文窗口 | 512K = 524288；1M = 1048576 |
| `effective_context_window_percent` | 有效预算比例 | 95 ⇒ 512K 实测生效 498073 |
| `base_instructions` | 附加 system prompt | 决定模型在会话里的自称 |
| `shell_type` | 工具适配 | `"shell_command"` |
| `tool_mode` | 工具形态 | `"code_mode_only"` |
| `multi_agent_version` | 多代理版本 | `"v2"` |
| `apply_patch_tool_type` | 补丁工具形态 | `"freeform"` |
| `truncation_policy` | 截断策略 | 按 tokens 计数 |
| `supports_parallel_tool_calls` | 并行工具调用 | `true` |
| `input_modalities` | 输入模态 | `["text","image"]` |
