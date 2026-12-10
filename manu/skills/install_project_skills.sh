#!/usr/bin/env bash
# 把**本工程专属**的 skill 部署到 Codex 能发现的根（repo 级 + 用户级）。
#
# 唯一真值：<repo>/manu/skills/<name>/   （本脚本只复制 + md5 校验，不改源）
#
# 🔴 为什么需要它：Codex 只认这些根（2026-12-08 用 `codex debug prompt-input hi` 实测）
#     ✅ $CODEX_HOME/skills/<name>/            （任意 cwd 生效）
#     ✅ <cwd>/.codex/skills/<name>/           （cwd = 该 repo 根时生效）
#     ✅ <cwd>/.agents/skills/<name>/          （cwd = 该 repo 根时生效）
#     ❌ <repo>/manu/skills/                   （源目录本身不生效）
#     ❌ cwd=workspace 时嵌套 repo 的 .codex/skills
#   ⇒ 所以工程专属 skill **双部署**：<repo>/.codex/skills + ~/.codex/skills
#
# 🔴 白名单只含**工程专属** skill。已迁到 workspace/skills 的历史镜像
#    （mmx-quota-router 落后镜像、codex-minimax-config 同源镜像）**绝不许**被本脚本装出去，
#    否则会覆盖唯一真值。
#
# 用法：
#   bash install_project_skills.sh            # 部署（覆盖前 .bak_<ts> 备份）+ 逐文件 md5 校验
#   bash install_project_skills.sh --check    # 只比对不改；任何不一致 ⇒ 退出码 1
# 退出码：0 全绿 / 1 有不一致 / 2 用法错误
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SRC_ROOT="$REPO_ROOT/manu/skills"
REPO_SKILLS="$REPO_ROOT/.codex/skills"
CODEX_SKILLS="${CODEX_HOME:-$HOME/.codex}/skills"
MINIMAX_SKILLS="${MINIMAX_DATA_DIR:-$HOME/.minimax}/skills"

# 🔴 白名单：只有工程专属 skill
SKILLS=(qlib-smtp-mail)

MODE=sync
case "${1:-}" in
  --check) MODE=check ;;
  "")      ;;
  -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
  *) echo "用法：bash $0 [--check]" >&2; exit 2 ;;
esac

TS="$(date +%Y%m%d_%H%M%S)"
md5() { md5sum "$1" | cut -d' ' -f1; }
src_files() {
  ( cd "$1" && find . -type f \
      -not -path '*/__pycache__/*' -not -name '*.pyc' -not -name '*.bak_*' \
      | sed 's|^\./||' | sort )
}

roots=("$REPO_SKILLS" "$CODEX_SKILLS")
[ -d "$MINIMAX_SKILLS" ] && roots+=("$MINIMAX_SKILLS")

echo "== install_project_skills =="
echo "源        : $SRC_ROOT"
echo "模式      : $MODE"
echo "白名单    : ${SKILLS[*]}"
echo

fail=0
for root in "${roots[@]}"; do
  echo "-- 目标根 $root"
  if [ "$MODE" = sync ]; then
    if ! mkdir -p "$root" 2>/dev/null; then
      echo "    WARN 无法创建目标根（只读？），跳过：$root"; echo; continue
    fi
    probe="$root/.install_probe.$$"
    if ! { echo ok > "$probe"; } 2>/dev/null; then
      echo "    WARN 目标根不可写，跳过：$root"; echo; continue
    fi
    unlink "$probe" 2>/dev/null || true
  fi
  for name in "${SKILLS[@]}"; do
    src="$SRC_ROOT/$name"
    dst="$root/$name"
    echo "  [$name]"
    if [ ! -f "$src/SKILL.md" ]; then
      echo "    MISMATCH 源缺失：$src/SKILL.md"; fail=1; continue
    fi
    if [ "$MODE" = sync ]; then
      mkdir -p "$dst" 2>/dev/null || { echo "    WARN 无法创建 $dst，跳过"; continue; }
      while IFS= read -r rel; do
        [ -n "$rel" ] || continue
        if [ -f "$dst/$rel" ] && [ "$(md5 "$src/$rel")" != "$(md5 "$dst/$rel")" ]; then
          cp -p "$dst/$rel" "$dst/$rel.bak_$TS"
          echo "    备份 $dst/$rel.bak_$TS"
        fi
      done < <(src_files "$src")
      rsync -a --exclude '__pycache__/' --exclude '*.pyc' --exclude '*.bak_*' "$src/" "$dst/" \
        || { echo "    MISMATCH rsync 失败：$src -> $dst"; fail=1; continue; }
    fi
    while IFS= read -r rel; do
      [ -n "$rel" ] || continue
      s="$src/$rel"; d="$dst/$rel"
      sm="$(md5 "$s")"
      if [ ! -f "$d" ]; then
        printf '    MISMATCH %-40s src=%s dst=<缺失>\n' "$rel" "$sm"; fail=1; continue
      fi
      dm="$(md5 "$d")"
      if [ "$sm" = "$dm" ]; then
        printf '    OK       %-40s %s\n' "$rel" "$sm"
      else
        printf '    MISMATCH %-40s src=%s dst=%s\n' "$rel" "$sm" "$dm"; fail=1
      fi
    done < <(src_files "$src")
  done
  echo
done

echo
if [ "$fail" -ne 0 ]; then
  echo "❌ 存在不一致（mode=$MODE）。改 <repo>/manu/skills 源后重跑：bash $0"
  exit 1
fi
echo "✅ 工程专属 skill 全部 md5 一致（mode=$MODE）。"
echo "🔴 提醒：skill 只在**新会话启动**时载入；验证：cd $REPO_ROOT && codex debug prompt-input hi | tr ',' '\n' | grep -o 'qlib-smtp-mail'"
