# AGENTS.md — qlib 工程入口规则

> 本文件只放 qlib 工程 的入口约定；细则与铁律在 manu/AGENTS.md 与 manu/memory/rules.md。
> 上游（Microsoft qlib）代码按 manu/ 扩展层约定只读，一切自研改动走 manu/。
## 有效 skill 位置与同步（qlib）

> 总地图见 `workspace/AGENTS.md` 的「有效 skill 位置与同步（qlib / yolo / skills 工程）」；本节只写 qlib 的具体路径与纪律。

| 类别 | 唯一编辑源 | 部署副本 | 清单 |
|:--|:--|:--|:--|
| qlib 工程专属 | `qlib/manu/skills/<name>/` | `qlib/.codex/skills/<name>/` + `~/.codex/skills/<name>/` | `qlib-smtp-mail`（`3966ffc6e44d…`） |
| 跨项目通用（qlib 也在用） | `workspace/skills/<name>/` | `~/.codex/skills/<name>/` | `mmx-quota-router` `codex-minimax-config` `codex-handoff-to-server` `mcode-session-handoff` |
| qlib 内的**历史镜像** | — | — | `qlib/manu/skills/mmx-quota-router`（落后于源 `2de58f7e…`）、`qlib/manu/skills/codex-minimax-config`（同源镜像）⇒ **禁止部署 / 编辑 / 执行** |
| 系统 / 外部 | — | `~/.codex/skills/.system/`（只读）、`~/.agents/skills/mmx-cli`（外部 lock 管理，禁止覆盖） | — |

- **发现条件（2026-12-08 实测）**：Codex 只认 `~/.codex/skills/`、`~/.agents/skills/`、`<cwd>/.codex/skills/`、`<cwd>/.agents/skills/`；
  `qlib/manu/skills/` 本身**不生效**；cwd=workspace 时 `qlib/.codex/skills` **也不生效** ⇒ 工程专属 skill 必须**双部署**。
- **改 skill**：只改源 → `bash qlib/manu/skills/install_project_skills.sh`（通用 skill 用 `bash workspace/skills/sync_to_codex.sh`）
  → md5 全绿；**禁止直接改部署副本**；部署副本更新时先回灌源，不许反向覆盖。
- **生效时机**：`AGENTS.md` / `SKILL.md` 只在**新会话启动**时载入。
- **验证**：`bash qlib/manu/skills/install_project_skills.sh --check`；
  `cd qlib && codex debug prompt-input hi | tr ',' '\n' | grep -o qlib-smtp-mail`。

## 改全局 skill 必须自动同步（2026-12-08 用户定规）

> 用户原话：「以后改全局 skill 都需要自动同步，把这个写到 qlib 和 yolo 的 rule 里面。」

1. **强制自动同步**：任何对**全局（跨项目）skill** 的改动 —— 唯一编辑源 `workspace/skills/**`
   （`SKILL.md` / `references/` / `scripts/` / `AGENTS.global.md` / `REGISTRY.md` / `README.md`）——
   **必须自动同步到部署副本** `~/.codex/skills`、`~/.agents/skills`、`~/.codex/AGENTS.md`；
   **不允许「只改源不部署」**。
2. **自动机制（已落地）**：`workspace/skills` 仓库 `core.hooksPath = .githooks`，
   `post-commit` 自动执行 `bash workspace/skills/sync_to_codex.sh`，`pre-push` 先跑 `--check` 验收；
   md5 不一致 ⇒ 非零退出，并打印可复制修复命令 `bash workspace/skills/sync_to_codex.sh`。
   hook 幂等、无副作用、失败不破坏工作区。
3. **Agent 直接改文件（不 commit）时**：改完必须在**同一任务内**跑 `bash workspace/skills/sync_to_codex.sh`，
   并在最终摘要报「源 md5 / 部署 md5 / 是否一致」；`bash workspace/skills/sync_to_codex.sh --check` 必须 **exit 0** 才算改完。
4. **禁止**：直接编辑部署副本（`~/.codex/skills` / `~/.agents/skills` / `~/.codex/AGENTS.md`）；
   部署 / 编辑 / 执行工程内已迁出的历史镜像；跑 `ultralytics/manu/skills/install_to_runtime.sh`。
5. **工程专属 skill**（本工程）用白名单脚本 `bash qlib/manu/skills/install_project_skills.sh [--check]`，
   同样要求「改完即部署 + `--check` exit 0」。
6. **生效时机**：`AGENTS.md` / `SKILL.md` 只在**新会话启动**时载入；改完当前会话不会自动生效。
7. 本节为**追加条款**：本工程原有铁律全部保留、不得删改。
