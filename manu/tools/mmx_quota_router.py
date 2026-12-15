#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mmx_quota_router.py —— **纯本地双账号配额路由器**（Scale 主力 / Ultra 优先消耗）。

【定位】
同一台机器上同时注册两个 MiniMax provider：

  * minimax_scale  —— **主力账号**，主交互会话常驻它（永不中断）
  * minimax_ultra  —— **优先消耗账号**，用来跑可独立执行的重活

两者都写在**同一个** ~/.codex/config.toml 里（provider 段各自一个 token），
本工具负责：查两边的余量、决定新会话该起哪个 provider、并在后台把重活派给 ultra。

【为什么不能用内置 spawn_agent 跨号】
Codex 内置 spawn_agent **强制继承父会话的 model_provider** ⇒ 子代理永远跟着主会话的账号走。
跨账号分流只能靠**另起一个独立进程**：codex exec -c model_provider="minimax_ultra" ...

【🔴 安全红线】
* **Key 绝不进仓库、绝不进日志、绝不进命令行 argv**（argv 会出现在 ps 里）。
  - 探测配额时**不**用 mmx --api-key（那会把 key 塞进 argv）；
    改用**临时 MMX_CONFIG_DIR**（0600 临时目录，用完即删）—— 已实测这版 mmx **不认 MINIMAX_API_KEY**。
  - 派发任务时 codex exec **不带任何 key**（只用 provider 名）。
* 所有输出只打印**脱敏指纹**：前 6 位…**** (md5=前 12 len=N) —— **连尾 4 位都不给**。

【配额字段语义】（实测 mmx quota show）
model_remains[] 每个 bucket 一条：
  * model_name                            bucket 名（general / video …）
  * current_interval_remaining_percent    **短窗口**剩余百分比（general 实测 5 小时）
  * current_weekly_remaining_percent      **周窗口**剩余百分比（实测 7 天，周一 00:00 滚动）
  * start_time / end_time                 短窗口边界（epoch ms）
  * weekly_start_time / weekly_end_time   周窗口边界
  * *_total_count / *_usage_count         次数口径（general 常为 0，**不要**拿它当余量）

【用法】
    python3 manu/tools/mmx_quota_router.py status
    python3 manu/tools/mmx_quota_router.py select-provider --threshold 5
    python3 manu/tools/mmx_quota_router.py delegate-ultra --task-file /tmp/ultra_task_x.md
    python3 manu/tools/mmx_quota_router.py delegate --task-file /tmp/ultra_task_x.md --fork <SESSION_ID>
    python3 manu/tools/mmx_quota_router.py watch --state /tmp/ultra_run_x.state.json --interval 30
    python3 manu/tools/mmx_quota_router.py poll --pid 12345 --log-path /tmp/ultra_run_x.log
    python3 manu/tools/mmx_quota_router.py set-max-subagents 8

【退出码】0 = 成功；1 = 额度不足/被限频（可继续在主力账号上做）；2 = 用法或环境错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path

#: Codex 主配置（双 provider 的 token 都从这里读）
CONFIG = Path(os.environ.get("MMX_CODEX_CONFIG", "~/.codex/config.toml")).expanduser()

#: provider 名（与 ~/.codex/config.toml 里的 [model_providers.*] 对齐）
ULTRA = "minimax_ultra"
SCALE = "minimax_scale"
#: 备选账号：**不参与自动选号**，只在显式指定时用（delegate --provider scale2）
SCALE2 = "minimax_scale2"

#: 后台 fork 内部的环境标记（wrapper.sh 里 export）。用来阻止「fork 里再 delegate」
CHILD_ENV = "MMX_ROUTER_CHILD"

#: 消耗模式（2026-12-09 用户定规；2026-12-10 增 `xlow`）——**所有 provider 的 fork（ultra / scale / scale2）统一跟随**：
#:   high = 子代理也用 MiniMax-M4（质量优先，额度烧得快）
#:   low  = 子代理用 MiniMax-M3.1-Flash（省额度；2026-12-08 起的既有行为）
#:   xlow = **超 low**：主 agent ＋ 子代理都用 MiniMax-M3.1-Flash（主会话也降档，最省额度）
#: 模式落盘在 MODE_FILE；`delegate` 按次用 `-c agents.default_subagent_model=...` 注入
#: （2026-12-09 实测：该 -c 覆盖**生效**，子代理 turn_context.model 随之改变），
#: 所以不改全局 config.toml 也能让本次 fork 跟随模式。
#: 🔴 只有 `xlow` 会额外注入 `-m <主模型>`（codex exec / exec fork 的专用开关）强制**主** agent 降档；
#:    high / low **不注入**主模型（主模型仍由 config.toml 决定）⇒ 既有行为零改动。
MODE_FILE = Path(os.environ.get("MMX_ROUTER_MODE_FILE", "~/.codex/mmx-router-mode.json")).expanduser()
MODE_ENV = "MMX_ROUTER_MODE"
SUBAGENT_MODELS = {"high": "MiniMax-M4", "low": "MiniMax-M3.1-Flash",
                   "xlow": "MiniMax-M3.1-Flash"}
#: 各模式期望的**主 agent** 模型。`mode <m>` 会把 config.toml 顶层 `model` 同步成它
#: （xlow ⇒ Flash；high / low ⇒ M4，所以从 xlow 切回来会把主模型恢复成 M4）。
MAIN_MODELS = {"high": "MiniMax-M4", "low": "MiniMax-M4", "xlow": "MiniMax-M3.1-Flash"}
#: 需要 wrapper 注入 `-m <主模型>`（强制主 agent 模型）的模式。high / low 不在内。
FORCE_MAIN_MODEL_MODES = ("xlow",)
#: 模式别名（用户口语「超 low」）。一律归一成规范名 `xlow` 再落盘 / 打印 / 记录。
MODE_ALIASES = {"ultralow": "xlow", "superlow": "xlow", "超low": "xlow"}
#: argparse 用的可选值（规范名 ＋ 别名）
MODE_CHOICES = tuple(SUBAGENT_MODELS) + tuple(MODE_ALIASES)
DEFAULT_MODE = "low"


def normalize_mode(mode) -> str:
    """把用户输入 / 落盘值 / env 值归一成**规范模式名**；不认识 ⇒ 返回空串。

    大小写不敏感；别名（`ultralow` / `superlow` / `超low`）一律归一为 `xlow`。
    """
    m = str(mode or "").strip().lower()
    m = MODE_ALIASES.get(m, m)
    return m if m in SUBAGENT_MODELS else ""

#: 默认阈值：ultra 的 5h 剩余高于它才派活过去
DEFAULT_THRESHOLD = 5.0

#: 用哪个 bucket 的余量做判据
BUCKET = os.environ.get("MMX_BUCKET", "general")

#: mmx 区域
REGION = os.environ.get("MMX_REGION", "cn")

#: mmx 可执行文件
MMP_BIN = os.environ.get("MMX_BIN", "mmx")

#: 429 / 限频特征（**高精度**形状，不含任何泛化上下文词）。
#:
#: 🔴 为什么要收得这么死：日志里不只有 API 输出，还有 **fork 带进来的整个对话上下文**。
#: 而我们自己的对话里到处是「429 / 限频」「触顶 / 429 时主动掐断」「429 卡死」，
#: 路由器自己的 help / SKILL 文本也含 `429`，浮点数（`70.76838914295143`）里也含子串 `429`。
#: 2026-12-07 实测：ultra 余量 100% / 93% / 74% / 65%，**四次派发全部被误杀**，
#: 包括一次已经把「限频」当作 API 错误词之后，仍被自己对话里的 `429 / 限频` 触发。
#: 所以：① 只认高精度形状；② **默认不扫日志**（`--scan-log-429` 才开），
#: 靠探测 fail-safe（`--probe-fail-kill-after`）+ 进程退出码判定。
RATE_LIMIT_PATTERNS = (
    re.compile(r"429\s+too\s+many\s+requests", re.I),
    re.compile(r"status_code\"?\s*[:=]\s*429\b", re.I),
    re.compile(r"\bhttp[/ ][^\n]{0,16}\b429\b", re.I),
    re.compile(r"\b(?:error|failed|failure|fatal)\b[^\n]{0,12}\b429\b", re.I),
    re.compile(r"rate[\s_-]*limit(?:ed|s)?\s+(?:exceeded|reached|error|hit)", re.I),
    re.compile(r"quota\s+exceeded", re.I),
    re.compile(r"usage\s+limit\s+reached", re.I),
    re.compile(r"too\s+many\s+requests", re.I),
)


def looks_rate_limited(blob: str) -> bool:
    """blob = 日志尾部。只认**高精度**的 API 限频形状（见上方注释）。

    ⚠️ 即便如此，日志里也可能出现我们自己写的「限频」叙述 → 所以默认不启用日志扫描。
    """
    for line in blob.splitlines():
        if any(p.search(line) for p in RATE_LIMIT_PATTERNS):
            return True
    return False

#: 后台派发用的包装脚本（**不含任何 key**，也不含任务正文）
WRAPPER_SRC = r"""#!/bin/sh
# usage: wrapper.sh <task_file> <workdir> <last_msg_file> <rc_file> <fork_sid>
# 包装 codex exec：结束后把退出码写进 rc_file（父进程已退出 ⇒ 拿不到 waitpid）
# __PROVIDER__ 由调用方替换；$5 非空 ⇒ 走 codex exec fork（带上下文）
# __SUBAGENT_MODEL__ 由调用方按**当前消耗模式**替换（high=MiniMax-M4 / low 与 xlow=MiniMax-M3.1-Flash）；
#   对 ultra / scale / scale2 三种 provider **一视同仁**，不因账号不同而分档不同。
# 主模型覆盖参数（下面两处占位符）由调用方按**当前消耗模式**替换：
#   **只有 xlow（超 low）** 会填成 `-m <主模型>`（codex exec / exec fork 的专用开关，强制主 agent 降档）；
#   high / low 填空串 ⇒ 主模型仍由 config.toml 决定，既有行为不变。
# 🔴 标记「我已经在路由器的后台 fork 里」：本 fork 及其子代理**禁止**再次 delegate
#    （嵌套 fork 会绕过分档/额度控制，还会去烧前台主 scale 账号）
export MMX_ROUTER_CHILD=1
trap 'kill -TERM -$$ 2>/dev/null; exit 143' TERM INT
if [ -n "$5" ]; then
  # 🔴 codex exec fork **没有** -C/--cd 与 -s/--sandbox ⇒ 工作目录靠进程 cwd，
  #    沙箱用 -c sandbox_mode= 传。
  codex exec fork -c 'model_provider="__PROVIDER__"' -c 'sandbox_mode="workspace-write"' \
    -c 'agents.default_subagent_model="__SUBAGENT_MODEL__"' \
    __MAIN_MODEL_ARGS__ \
    --skip-git-repo-check -o "$3" "$5" - < "$1"
else
  codex exec -c 'model_provider="__PROVIDER__"' \
    -c 'agents.default_subagent_model="__SUBAGENT_MODEL__"' \
    __MAIN_MODEL_ARGS__ \
    -s workspace-write --skip-git-repo-check -C "$2" -o "$3" - < "$1"
fi
echo $? > "$4"
"""


# ---------------------------------------------------------------- 安全/脱敏
def key_md5(key: str) -> str:
    return hashlib.md5(key.encode()).hexdigest()[:12]


def mask(key: str) -> str:
    """脱敏指纹。**绝不**返回明文，**连尾 4 位都不给**。"""
    if not key:
        return "<empty>"
    return "%s…**** (md5=%s len=%d)" % (key[:6], key_md5(key), len(key))


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- 读取本机配置
def load_config(path: Path = None) -> dict:
    p = path or CONFIG
    if not p.is_file():
        raise SystemExit("🔴 找不到 Codex 配置：%s" % p)
    with p.open("rb") as fh:
        return tomllib.load(fh)


def provider_keys(cfg: dict) -> dict:
    """从 [model_providers.*] 抽出每个 provider 的 token。"""
    out: dict = {}
    for name, blk in (cfg.get("model_providers") or {}).items():
        tok = (blk or {}).get("experimental_bearer_token")
        if tok:
            out[name] = tok
    return out


def current_provider(cfg: dict) -> str:
    return str(cfg.get("model_provider") or "")


# ---------------------------------------------------------------- 嵌套 fork 防护
def _ancestor_argvs(max_up: int = 40):
    """沿 /proc 的 ppid 链向上产出 (pid, argv 列表)。读不到就停。

    🔴 必须按 **argv token** 判定，不能拿整条 cmdline 字符串做子串匹配：
    前台自己敲的命令里经常出现 ``/tmp/ultra_run_xxx.state.json``（watch/poll），
    整串匹配会把**前台**误判成 fork 内部。
    """
    pid = os.getpid()
    seen = set()
    for _ in range(max_up):
        if pid <= 1 or pid in seen:
            return
        seen.add(pid)
        try:
            raw = Path("/proc/%d/stat" % pid).read_text(encoding="utf-8", errors="replace")
            argv = [x.decode("utf-8", "replace")
                    for x in Path("/proc/%d/cmdline" % pid).read_bytes().split(b"\x00")
                    if x]
        except OSError:
            return
        yield pid, argv
        try:
            # comm 可能含空格/括号 ⇒ 从最后一个 ')' 之后切；其后字段：state ppid pgrp ...
            after = raw[raw.rindex(")") + 2:].split()
            pid = int(after[1])
        except (ValueError, IndexError):
            return


def _is_router_child_argv(argv) -> str:
    """这个进程的 argv 是否「路由器起的后台 fork」本体？命中返回证据，否则 ""。"""
    if not argv:
        return ""
    exe = os.path.basename(argv[0])
    # 1) 路由器 wrapper：/bin/sh /tmp/ultra_run_<ts>.sh <task> <workdir> ...
    if exe in ("sh", "bash", "dash") and len(argv) >= 2:
        if re.match(r"^/tmp/ultra_run_[^/]*\.sh$", argv[1]):
            return "wrapper pid argv=%s" % " ".join(argv[:3])
    # 2) 后台 fork 本体：codex exec fork -c model_provider=...
    #    （argv[0] 是 codex 本体；脚本 shebang 情况下 argv[1] 才是脚本路径 ⇒ 两个都看）
    if any(os.path.basename(x) == "codex" for x in argv[:2]) and "exec" in argv and "fork" in argv:
        return "fork pid argv=%s" % " ".join(argv[:5])
    return ""


def inside_router_fork() -> str:
    """当前进程是否**已经在路由器起的后台 fork 里**（含它的 Flash 子代理）。

    两条独立证据，任一命中即算（返回证据描述；不在 fork 里返回 ""）：
      1. 环境变量 ``MMX_ROUTER_CHILD=1`` —— wrapper.sh 里 export（可能被 sandbox 清掉）；
    2. 某个祖先进程**本身就是**路由器 wrapper（``/bin/sh /tmp/ultra_run_*.sh``）
       或后台 fork 本体（``codex exec fork ...``）—— 不依赖 env，按 argv token 精确判定。

    实测（2026-12-08 14:10）：scale2 smoke fork 里的 Flash 子代理自己调 delegate，
    起了一个跑在**主 scale** 上的嵌套 fork 去干无关的 qlib 活 ⇒ 主账号被白烧。
    """
    env = os.environ.get(CHILD_ENV)
    if env:
        return "env %s=%s" % (CHILD_ENV, env)
    for pid, argv in _ancestor_argvs():
        why = _is_router_child_argv(argv)
        if why:
            return "ancestor pid=%d %s" % (pid, why)
    return ""


def nested_delegate_guard(allow_nested: bool = False) -> bool:
    """在后台 fork 里调用 delegate ⇒ 打印拒绝原因并返回 True（调用方应 ``return 2``）。"""
    if allow_nested:
        return False
    why = inside_router_fork()
    if not why:
        return False
    sys.stderr.write(
        "🔴 拒绝派发：当前进程已经在路由器起的后台 fork 里（%s）。\n"
        "   fork 及其子代理**禁止**再次 delegate —— 嵌套 fork 会绕过分档与额度控制，\n"
        "   而且会自动落到**前台主 scale 账号**上白烧额度。\n"
        "   要做的事请直接在当前 fork 内完成：自己动手，或 spawn_agent 派 Flash 子代理。\n"
        % why)
    print(json.dumps({"delegated": False, "reason": "nested-fork-refused",
                      "evidence": why}, ensure_ascii=False))
    return True


def resolved_models(cfg: dict, mode: str = None, injected_subagent: str = None,
                    injected_main: str = None) -> dict:
    """主/子模型分档体检（只读，不改配置）。

    `injected_subagent` = 本次 fork 由 wrapper 用 `-c agents.default_subagent_model=...`
    **实际注入**的模型 ⇒ 它才是 fork 里真正生效的值（2026-12-09 实测覆盖生效：
    父会话 M4 + `-c ...="MiniMax-M3.1-Flash"` ⇒ 子代理 turn_context.model = Flash）。
    不传 injected_subagent 时（纯体检）按 config.toml 的值算。

    `injected_main` = 本次 fork 由 wrapper 用 `-m <主模型>` **实际注入**的主模型
    （**只有 xlow 会注入**；high / low 不传 ⇒ 主模型仍按 config.toml 的值算）。
    """
    agents = cfg.get("agents") or {}
    feats = ((cfg.get("features") or {}).get("multi_agent_v2") or {})
    main_cfg = str(cfg.get("model") or "")
    main = str(injected_main or main_cfg)
    sub = str(agents.get("default_subagent_model") or "")
    eff = str(injected_subagent or sub)
    mode = (normalize_mode(mode) or DEFAULT_MODE)
    mode_main = MAIN_MODELS.get(mode)
    warn = ""
    if not eff:
        warn = ("🔴 [agents] default_subagent_model 未配置 ⇒ 子代理会回落成主模型 "
                "（M4 一条道烧额度）")
    elif mode == "low" and eff == main:
        warn = ("🔴 低消耗模式但子代理 == 主模型（%s）⇒ 没有分档，5h 窗口会被瞬间打满" % main)
    elif eff != SUBAGENT_MODELS.get(mode):
        extra = ("🔴 %s 模式期望子代理 = %s，实际 = %s"
                 % (mode, SUBAGENT_MODELS.get(mode), eff))
        warn = (warn + " " + extra) if warn else extra
    if mode in FORCE_MAIN_MODEL_MODES and main != mode_main:
        extra = ("🔴 %s 模式期望主 agent = %s，实际 = %s"
                 % (mode, mode_main, main or "<未设>"))
        warn = (warn + " " + extra) if warn else extra
    return {
        "main_model": main or None,               # fork 里**实际生效**的主模型
        "config_main_model": main_cfg or None,     # config.toml 里的值（非 router 会话吃它）
        "subagent_model": eff or None,          # fork 里**实际生效**的子代理模型
        "config_subagent_model": sub or None,   # config.toml 里的值（非 router 会话吃它）
        "mode": mode,
        "mode_subagent_model": SUBAGENT_MODELS.get(mode),
        "mode_main_model": mode_main,
        "main_model_injected": bool(injected_main),
        "subagent_reasoning_effort": agents.get("default_subagent_reasoning_effort"),
        "spawn_agent_model_overrides_exposed": bool(
            feats.get("expose_spawn_agent_model_overrides")),
        "agents_max_depth": agents.get("max_depth"),
        "agents_max_concurrent_threads": agents.get("max_concurrent_threads_per_session"),
        "model_tier_warn": warn or None,
    }


def need_provider_keys(cfg: dict) -> tuple:
    """返回 (ultra_key, scale_key)。缺一个就直接报错退出。"""
    keys = provider_keys(cfg)
    missing = [p for p in (ULTRA, SCALE) if not keys.get(p)]
    if missing:
        raise SystemExit(
            "🔴 配置 %s 里缺 provider：%s\n"
            "   ⇒ 先把 [model_providers.%s] 段（带 experimental_bearer_token）补齐。"
            % (CONFIG, ", ".join(missing), missing[0]))
    return keys[ULTRA], keys[SCALE]


# ---------------------------------------------------------------- 配额探测
def scrub_secrets(text, key: str = "") -> str:
    """把报错文本里可能出现的 key 抹掉（key 本身 + 任意 sk- 开头的长 token）。

    🔴 红线「key 绝不进日志 / 终端」：mmx 报错时可能把 key 原样回显到 stderr，
    而 probe() 的 error 会被 status / delegate / watch / poll 打印出来 ⇒ 这里统一脱敏。
    """
    s = str(text or "")
    if key:
        s = s.replace(key, "<redacted-key>")
    return re.sub(r"sk-[A-Za-z0-9_\-.]{8,}", "<redacted-key>", s)


def probe(key: str, bucket: str = BUCKET, timeout: int = 90) -> dict:
    """查一个 key 的配额。

    🔴 **key 不进 argv**：用一次性 MMX_CONFIG_DIR（0600）把 key 交给 mmx。
    （实测这版 mmx **不认** MINIMAX_API_KEY，只认配置文件与 --api-key；
      --api-key 会把 key 暴露在 ps 里 ⇒ 不用。）
    """
    if not key:
        return {"ok": False, "error": "没有 key"}
    tmp = Path(tempfile.mkdtemp(prefix="mmxcfg_"))
    try:
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps({"api_key": key, "region": REGION}), encoding="utf-8")
        os.chmod(cfg, 0o600)
        os.chmod(tmp, 0o700)
        env = dict(os.environ, MMX_CONFIG_DIR=str(tmp))
        try:
            r = subprocess.run([MMP_BIN, "--output", "json", "quota", "show"],
                               env=env, capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError:
            return {"ok": False, "error": "%s 不在 PATH" % MMP_BIN}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "timeout"}
        if r.returncode != 0:
            return {"ok": False,
                    "error": scrub_secrets((r.stderr or r.stdout).strip(), key)[:200]}
        try:
            doc = json.loads(r.stdout)
        except Exception:
            return {"ok": False, "error": "非 JSON 输出"}
        br = doc.get("base_resp") or {}
        if br.get("status_code") not in (0, None):
            return {"ok": False, "error": scrub_secrets(
                "API %s %s" % (br.get("status_code"), br.get("status_msg")), key)}
        buckets = {m.get("model_name"): m for m in (doc.get("model_remains") or [])}
        b = buckets.get(bucket)
        if not b:
            return {"ok": False, "error": "无 bucket=%s（现有 %s）" % (bucket, sorted(buckets))}
        # 字段可能是 null / 空串 ⇒ 按 0% 处理（fail-safe：绝不会被当成「可派发」）
        iv = float(b.get("current_interval_remaining_percent", 0) or 0)
        wk = float(b.get("current_weekly_remaining_percent", 0) or 0)
        return {
            "ok": True, "bucket": bucket,
            "interval_pct": iv, "weekly_pct": wk, "score": min(iv, wk),
            "interval_status": b.get("current_interval_status"),
            "weekly_status": b.get("current_weekly_status"),
            "interval_end": b.get("end_time"), "weekly_end": b.get("weekly_end_time"),
            "all_buckets": sorted(buckets),
            "key_fingerprint": mask(key),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def fmt_ts(ms) -> str:
    try:
        return datetime.fromtimestamp(float(ms) / 1000).strftime("%m-%d %H:%M")
    except Exception:
        return "?"



def usage_pct(q, window: str = "min") -> float:
    """把 probe() 结果换算成「用量百分比」= 100 - 剩余。探测失败按 100（已打满）处理。"""
    if not q or not q.get("ok"):
        return 100.0
    iv = float(q.get("interval_pct", 0.0))
    wk = float(q.get("weekly_pct", 0.0))
    rem = {"min": min(iv, wk), "interval": iv, "weekly": wk}.get(window, min(iv, wk))
    return max(0.0, 100.0 - rem)


def pick_delegate_provider(qu, threshold: float):
    """选**后台 fork** 用哪个 provider。返回 (provider, reason)。

    2026-12-09 用户简化：**只有两档**
      ① ultra 5h 余量 > threshold  ⇒ minimax_ultra（优先消耗 ultra）
      ② 否则                       ⇒ minimax_scale
    scale2 不参与自动选号，只能 `delegate --provider scale2` 手动指定。
    """
    if qu and qu.get("ok") and float(qu.get("interval_pct", 0.0)) > threshold:
        return ULTRA, ("ultra 5h 余量 %s%% > %g%% ⇒ 优先消耗 ultra"
                       % (qu.get("interval_pct"), threshold))
    why = ("ultra 探测失败" if not (qu and qu.get("ok"))
           else "ultra 5h 余量 %s%% ≤ %g%%" % (qu.get("interval_pct"), threshold))
    return SCALE, "%s ⇒ 落到 scale" % why


# ---------------------------------------------------------------- status
def cmd_status(a) -> int:
    cfg = load_config()
    ultra_key, scale_key = need_provider_keys(cfg)
    keys = provider_keys(cfg)
    scale2_key = keys.get(SCALE2)
    qu = probe(ultra_key)
    qs = probe(scale_key)
    qs2 = probe(scale2_key) if scale2_key else None
    cur = current_provider(cfg)
    print("=== 本机配额（bucket=%s · region=%s）===" % (BUCKET, REGION))
    print("%-16s %10s %8s %8s %-14s %-14s %s" % (
        "PROVIDER", "5h(interval)", "weekly", "score", "5h 重置", "周重置", "判定"))
    rows = [(ULTRA, qu), (SCALE, qs)]
    if scale2_key:
        rows.append((SCALE2, qs2))
    for name, q in rows:
        if not q.get("ok"):
            print("%-16s 🔴 %s" % (name, q.get("error")))
            continue
        usable = q["interval_pct"] > a.threshold
        print("%-16s %9.0f%% %7.0f%% %8.0f %-14s %-14s %s" % (
            name, q["interval_pct"], q["weekly_pct"], q["score"],
            fmt_ts(q["interval_end"]), fmt_ts(q["weekly_end"]),
            "✅ 可派发" if usable else "⛔ ≤ %g%%" % a.threshold))
    print()
    print("当前 model_provider = %s" % (cur or "<未设>"))
    print("  %-16s %s" % (ULTRA, mask(ultra_key)))
    print("  %-16s %s" % (SCALE, mask(scale_key)))
    if scale2_key:
        print("  %-16s %s" % (SCALE2, mask(scale2_key)))
    print()
    mi = read_mode()
    cfg_sub = str(((cfg.get("agents") or {}).get("default_subagent_model")) or "")
    print("消耗模式 = %s ⇒ fork 子代理 = %s（来源 %s；ultra / scale / scale2 一律跟随）"
          % (mi["mode"], mi["subagent_model"], mi["source"]))
    if mi["mode"] in FORCE_MAIN_MODEL_MODES:
        print("  ⇒ fork 主 agent = %s（%s：wrapper 注入 -m <主模型>，主会话也降档）"
              % (mi["main_model"], mi["mode"]))
    if cfg_sub and cfg_sub != mi["subagent_model"]:
        print("  ⚠️ config.toml [agents] default_subagent_model = %s 与模式不一致"
              "（非 router 会话吃 config；跑 `mode %s` 可对齐）" % (cfg_sub, mi["mode"]))
    print("主 scale 用量 %.0f%%（窗口=min；**仅供你手动决定要不要用 scale2**，自动选号不看它）"
          % usage_pct(qs, "min"))
    if scale2_key:
        print("scale2 = 手动指定：mmx-quota-router delegate --provider scale2 …（不参与自动选号）")
    picked, why = pick_delegate_provider(qu, a.threshold)
    print("⇒ 自动选号会选：%s（%s）" % (picked, why))
    return 0


# ---------------------------------------------------------------- select-provider
def cmd_select_provider(a) -> int:
    """给 shell 用的**单 token**输出：ultra 5h > threshold ⇒ minimax_ultra，否则 minimax_scale。"""
    cfg = load_config()
    ultra_key, scale_key = need_provider_keys(cfg)
    qu = probe(ultra_key)
    qs = probe(scale_key)
    picked, why = pick_delegate_provider(qu, a.threshold)
    if a.json:
        print(json.dumps({
            "provider": picked,
            "ultra_5h_remaining": qu.get("interval_pct") if qu.get("ok") else None,
            "ultra_weekly_remaining": qu.get("weekly_pct") if qu.get("ok") else None,
            "scale_5h_remaining": qs.get("interval_pct") if qs.get("ok") else None,
            "scale_weekly_remaining": qs.get("weekly_pct") if qs.get("ok") else None,
            "scale_usage_pct": usage_pct(qs, "min"),
            "threshold": a.threshold,
            "reason": why,
        }, ensure_ascii=False))
    else:
        # 🔴 stdout **只有这一个 token**，方便 PROV=$(... select-provider)
        print(picked)
    return 0


# ---------------------------------------------------------------- delegate-ultra
def _delegate_explicit(a, provider: str) -> int:
    """**显式指定** provider（`--provider ultra|scale|scale2`）：跳过自动选号；
    该账号 5h 余量不够（≤ threshold）或探测失败就**不派发**（不自动降级）。
    """
    if nested_delegate_guard(getattr(a, "allow_nested", False)):
        return 2
    cfg = load_config()
    key = provider_keys(cfg).get(provider)
    if not key:
        sys.stderr.write("🔴 配置里没有 %s 的 token（~/.codex/config.toml）\n" % provider)
        return 2
    q = probe(key)
    iv = q.get("interval_pct") if q.get("ok") else None
    if not (q.get("ok") and iv > a.threshold):
        print(json.dumps({
            "delegated": False,
            "provider": provider,
            "reason": ("%s 探测失败 ⇒ 不派发" % provider if not q.get("ok")
                       else "%s 5h 余量 %s%% ≤ %g%% ⇒ 不派发" % (provider, iv, a.threshold)),
            "provider_5h_remaining": iv,
            "threshold": a.threshold,
        }, ensure_ascii=False))
        return 1
    return _delegate(a, provider, iv, auto_selected=False,
                     reason="显式指定 %s" % provider)


def cmd_delegate_ultra(a) -> int:
    """显式把任务丢给 **ultra** 账号在后台跑；ultra 不够就**不派发**（不自动降级）。
    等价于 `delegate --provider ultra`。
    """
    return _delegate_explicit(a, ULTRA)


def cmd_delegate(a) -> int:
    """后台派发：默认**自动选号**（ultra 5h > 阈值 ⇒ ultra，否则 ⇒ scale）；
    给了 `--provider` 就**显式指定**（ultra / scale / scale2），跳过自动选号。
    """
    if nested_delegate_guard(getattr(a, "allow_nested", False)):
        return 2
    forced = (getattr(a, "provider", None) or "").strip()
    if forced:
        return _delegate_explicit(a, forced)
    cfg = load_config()
    ultra_key, _ = need_provider_keys(cfg)
    qu = probe(ultra_key)
    provider, reason = pick_delegate_provider(qu, a.threshold)
    return _delegate(a, provider, qu.get("interval_pct") if qu.get("ok") else None,
                     auto_selected=True, reason=reason)


def _delegate(a, provider: str, prov_iv, auto_selected: bool, reason: str) -> int:
    """真正起后台进程。provider 已定，prov_iv（该账号派发时的 5h 余量）只作记录。"""
    # 兜底：任何路径进到真正起进程前，都要过嵌套 fork 防护
    if nested_delegate_guard(getattr(a, "allow_nested", False)):
        return 2
    cfg = load_config()
    task_file = Path(a.task_file).expanduser()
    if not task_file.is_file():
        sys.stderr.write("🔴 任务文件不存在：%s\n" % task_file)
        return 2
    workdir = Path(a.workdir).expanduser() if a.workdir else Path.cwd()
    if not workdir.is_dir():
        sys.stderr.write("🔴 workdir 不存在：%s\n" % workdir)
        return 2

    ts = time.strftime("%Y%m%dT%H%M%S")
    fork_sid = (a.fork or "").strip()
    # 🔴 消耗模式：**与 provider 无关** —— ultra / scale / scale2 的 fork 一律跟随当前模式
    #    （先算模式再占位：非法 mode 直接退出，不在 /tmp 留下空 wrapper）
    mode_info = resolve_mode(getattr(a, "mode", None))
    sub_model = mode_info["subagent_model"]
    # 🔴 只有 xlow（超 low）强制**主 agent** 也降档：wrapper 注入 `-m <主模型>`；
    #    high / low 不注入（填空串）⇒ 主模型仍由 config.toml 决定，既有行为不变。
    injected_main = (mode_info["main_model"]
                     if mode_info["mode"] in FORCE_MAIN_MODEL_MODES else None)
    main_args = ("-m \"%s\"" % injected_main) if injected_main else ""
    # 🔴 同一秒内连续两次派发会**撞名**：wrapper / log / rc / last / state 互相覆盖。
    #    正在跑的 /bin/sh 脚本被改写会行为错乱，state.json 被覆盖会让 watch 盯错 pid。
    #    ⇒ 先看 5 个后缀有没有已存在的；wrapper 再用 O_EXCL 原子占位（防并发竞态）。
    suffixes = (".sh", ".log", ".rc", ".last", ".state.json")
    n = 0
    while True:
        base = "/tmp/ultra_run_%s" % ts if n == 0 else "/tmp/ultra_run_%s_%d" % (ts, n)
        if any(Path(base + s).exists() for s in suffixes if s != ".sh"):
            n += 1
            continue
        try:
            wfd = os.open(base + ".sh", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
        except FileExistsError:
            n += 1
            continue
        break
    log_path = base + ".log"
    rc_path = base + ".rc"
    last_path = base + ".last"
    state_path = base + ".state.json"
    wrapper = base + ".sh"

    with os.fdopen(wfd, "w", encoding="utf-8") as wfh:
        wfh.write(WRAPPER_SRC.replace("__PROVIDER__", provider)
                  .replace("__SUBAGENT_MODEL__", sub_model)
                  .replace("__MAIN_MODEL_ARGS__", main_args))
    os.chmod(wrapper, 0o700)   # O_CREAT 的 mode 会被 umask 削 ⇒ 显式补回 0700

    tiers = resolved_models(cfg, mode=mode_info["mode"], injected_subagent=sub_model,
                            injected_main=injected_main)

    try:
        fh = open(log_path, "wb")
    except OSError as exc:
        sys.stderr.write("🔴 开日志失败：%r\n" % exc)
        return 2
    try:
        # 日志头：provider + **实际生效**的主/子模型分档（证据；不含任何 key）
        fh.write(("[router] provider=%s mode=%s main_model=%s subagent_model=%s "
                  "subagent_effort=%s spawn_agent_model_overrides_exposed=%s\n"
                  % (provider, tiers["mode"], tiers["main_model"], tiers["subagent_model"],
                     tiers["subagent_reasoning_effort"],
                     tiers["spawn_agent_model_overrides_exposed"])).encode("utf-8"))
        if tiers["model_tier_warn"]:
            fh.write(("[router] %s\n" % tiers["model_tier_warn"]).encode("utf-8"))
            sys.stderr.write("%s\n" % tiers["model_tier_warn"])
        fh.flush()
        proc = subprocess.Popen(
            [wrapper, str(task_file), str(workdir), last_path, rc_path, fork_sid],
            stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
            cwd=str(workdir), start_new_session=True)
    finally:
        fh.close()

    state = {
        "pid": proc.pid, "provider": provider, "auto_selected": auto_selected,
        "reason": reason, "fork_session_id": fork_sid or None,
        "task_file": str(task_file),
        "workdir": str(workdir), "log_path": log_path, "rc_path": rc_path,
        "last_message_path": last_path, "state_path": state_path,
        "started_at": now_iso(), "provider_5h_remaining": prov_iv,
        "threshold": a.threshold,
        "mode_source": mode_info["source"],
        **tiers,
    }
    Path(state_path).write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")
    print(json.dumps({"delegated": True, **state}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- poll
def _proc_stat(pid: int):
    """读 /proc/<pid>/stat → (ppid, pgrp, sid, state)；读不到返回 None。

    comm 字段可能含空格和括号 ⇒ 从**最后一个** ')' 之后开始切。
    """
    try:
        raw = Path("/proc/%d/stat" % pid).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    try:
        rest = raw[raw.rindex(")") + 1:].split()
        return int(rest[1]), int(rest[2]), int(rest[3]), rest[0]
    except (ValueError, IndexError):
        return None


def collect_tree(pid: int) -> list:
    """收集 pid 的**全部后代**（不含自身），按 /proc 的 ppid 链递归。

    🔴 必须在杀父进程**之前**调用：父一死，后代就被 reparent 到 init，ppid 链就断了。
    codex 的沙箱子进程（codex-linux-sandbox）会自己 setsid ⇒ 既不在包装脚本的
    进程组里、也不在它的会话里，**只有 ppid 链能抓到它**。
    """
    children = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for entry in entries:
        if not entry.isdigit():
            continue
        p = int(entry)
        st = _proc_stat(p)
        if st is None:
            continue
        children.setdefault(st[0], []).append(p)
    out = []
    seen = {pid}
    stack = [pid]
    while stack:
        cur = stack.pop()
        for c in children.get(cur, ()):
            if c not in seen:
                seen.add(c)
                out.append(c)
                stack.append(c)
    return out


def proc_alive(pid: int, needle: str = "") -> bool:
    """进程是否还活着。带 needle 时再核对 cmdline（防 pid 复用误判）。

    僵尸（state=Z）算**已死**：它只是等着被回收，不会再烧 token。
    """
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    st = _proc_stat(pid)
    if st is None or st[3] == "Z":
        return False
    if needle:
        try:
            cmdline = Path("/proc/%d/cmdline" % pid).read_bytes().replace(b"\x00", b" ").decode(
                "utf-8", "replace")
        except OSError:
            return False
        if needle not in cmdline:
            return False
    return True


def tail(path: str, lines: int = 40) -> list:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[-lines:]


def cmd_poll(a) -> int:
    """轮询后台派发：还活着吗？ultra 是不是触顶了？是不是被 429 限频？日志末尾说了什么？"""
    state = {}
    if a.state and Path(a.state).is_file():
        try:
            state = json.loads(Path(a.state).read_text(encoding="utf-8"))
        except Exception:
            state = {}
    pid = a.pid or int(state.get("pid") or 0)
    log_path = a.log_path or state.get("log_path") or ""
    rc_path = state.get("rc_path") or (log_path[:-4] + ".rc" if log_path.endswith(".log") else "")
    last_path = state.get("last_message_path") or (
        log_path[:-4] + ".last" if log_path.endswith(".log") else "")

    alive = proc_alive(pid, needle="ultra_run")
    log_tail = tail(log_path) if log_path else []
    rate_limited = bool(getattr(a, "scan_log_429", 0)) and looks_rate_limited("\n".join(log_tail))

    rc = None
    if rc_path and Path(rc_path).is_file():
        try:
            rc = int(Path(rc_path).read_text(encoding="utf-8").strip() or "0")
        except Exception:
            rc = None

    summary = ""
    if last_path and Path(last_path).is_file():
        summary = Path(last_path).read_text(encoding="utf-8", errors="replace").strip()

    ultra_iv = None
    ultra_ok = False
    run_provider = str(state.get("provider") or ULTRA)
    prov_iv, prov_ok = None, False
    try:
        cfg = load_config()
        keys = provider_keys(cfg)
        ultra_key, _ = need_provider_keys(cfg)
        q = probe(ultra_key)
        ultra_ok = bool(q.get("ok"))
        ultra_iv = q.get("interval_pct") if ultra_ok else None
        if run_provider != ULTRA and keys.get(run_provider):
            qp = probe(keys[run_provider])
            prov_ok = bool(qp.get("ok"))
            prov_iv = qp.get("interval_pct") if prov_ok else None
        else:
            prov_ok, prov_iv = ultra_ok, ultra_iv
    except SystemExit:
        ultra_iv = None

    below = (not ultra_ok) or (ultra_iv is not None and ultra_iv <= a.threshold)
    below_run = (not prov_ok) or (prov_iv is not None and prov_iv <= a.threshold)
    watch_doc = read_watch_result(state.get("state_path") or "")
    out = {
        "watch": watch_doc or None,
        "killed_by_watch": (watch_doc.get("event") == "killed") if watch_doc else False,
        "pid": pid, "alive": alive, "log_path": log_path,
        "exit_code": rc,
        "ultra_5h_remaining": ultra_iv,
        "ultra_below_threshold": below,
        "provider": run_provider,
        "provider_5h_remaining": prov_iv,
        "provider_below_threshold": below_run,
        "rate_limited": rate_limited,
        "finished": (not alive) and rc is not None,
        "log_tail": log_tail,
        "summary": summary[-4000:],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if out["killed_by_watch"] or rate_limited or (below_run and alive):
        return 1
    return 0


def kill_group(pid: int, grace: float = 5.0) -> dict:
    """终止后台派发的**整棵进程树**（包装脚本 + codex + 沙箱 + 工具命令）。

    🔴 只 killpg 不够：codex 的沙箱子进程会自己 setsid 逃出进程组和会话，
    包装脚本一死它就被 reparent 到 init，killpg 根本够不着 ⇒ 留下孤儿继续烧 ultra。
    所以：先按 ppid 链抓后代快照，再对「进程组 + 每个后代 pid」一起发信号。
    先 SIGTERM 给 grace 秒，仍存活再 SIGKILL（SIGKILL 前会再抓一次新增后代）。
    """
    import signal as _sig
    if not pid or pid <= 0:
        return {"killed": False, "error": "no pid"}
    tree = collect_tree(pid)  # ① 先抓后代快照（父死后 ppid 链就断了）
    targets = [pid] + tree
    steps = []
    for sgn, wait in ((_sig.SIGTERM, grace), (_sig.SIGKILL, 0.0)):
        name = _sig.Signals(sgn).name
        try:
            os.killpg(pid, sgn)
            steps.append("killpg:%s" % name)
        except (ProcessLookupError, PermissionError):
            pass
        # ② 沙箱自建进程组 ⇒ 只能按 pid 逐个补刀
        hit = 0
        for t in targets:
            try:
                os.kill(t, sgn)
                hit += 1
            except (ProcessLookupError, PermissionError):
                pass
        steps.append("%s×%d" % (name, hit))
        if not wait:
            break
        deadline = time.time() + wait
        while time.time() < deadline:
            if not any(proc_alive(t) for t in targets):
                break
            time.sleep(0.2)
        if not any(proc_alive(t) for t in targets):
            break
        # ③ grace 期间可能又起了新子进程 ⇒ SIGKILL 前再扩一次
        if sgn == _sig.SIGTERM:
            known = set(targets)
            for t in list(targets):
                for d in collect_tree(t):
                    if d not in known:
                        known.add(d)
                        targets.append(d)
    survivors = [t for t in targets if proc_alive(t)]
    return {"killed": not survivors, "signals": steps,
            "tree_size": len(targets) - 1, "survivors": survivors}


def write_watch_result(state_path: str, doc: dict) -> None:
    try:
        Path(state_path).with_suffix(".watch.json").write_text(
            json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def read_watch_result(state_path: str) -> dict:
    if not state_path:
        return {}
    try:
        return json.loads(Path(state_path).with_suffix(".watch.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------- 改默认 provider
def set_default_provider(path: Path, name: str) -> dict:
    """把 config.toml 的默认 model_provider 改成 name。

    备份 → 改 → 读回校验，校验失败自动回滚。返回结果 dict（不打印）。
    """
    if name not in (ULTRA, SCALE):
        return {"ok": False, "error": "name 只能是 %s / %s" % (ULTRA, SCALE)}
    if not path.is_file():
        return {"ok": False, "error": "找不到配置：%s" % path}
    old = path.read_text(encoding="utf-8")
    m = re.search(r'^model_provider\s*=\s*"([^"]*)"', old, re.M)
    if not m:
        return {"ok": False, "error": "配置里没有 model_provider 行"}
    prev = m.group(1)
    bak = path.with_suffix(path.suffix + ".bak_provider_%s" % time.strftime("%Y%m%dT%H%M%S"))
    shutil.copy2(path, bak)
    new = old[:m.start()] + 'model_provider = "%s"' % name + old[m.end():]
    path.write_text(new, encoding="utf-8")
    back = path.read_text(encoding="utf-8")
    if ('model_provider = "%s"' % name) not in back:
        shutil.copy2(bak, path)
        return {"ok": False, "error": "读回校验失败，已回滚", "from": prev, "to": name,
                "backup": str(bak)}
    return {"ok": True, "from": prev, "to": name, "config": str(path), "backup": str(bak)}


# ---------------------------------------------------------------- 消耗模式（high / low / xlow）
def read_mode() -> dict:
    """读当前消耗模式。优先级：env MMX_ROUTER_MODE > MODE_FILE > DEFAULT_MODE。"""
    env = normalize_mode(os.environ.get(MODE_ENV))
    if env:
        return {"mode": env, "source": "env:" + MODE_ENV,
                "subagent_model": SUBAGENT_MODELS[env],
                "main_model": MAIN_MODELS[env], "updated_at": None}
    try:
        data = json.loads(MODE_FILE.read_text(encoding="utf-8"))
        m = normalize_mode(data.get("mode"))
        if m:
            return {"mode": m, "source": str(MODE_FILE),
                    "subagent_model": SUBAGENT_MODELS[m],
                    "main_model": MAIN_MODELS[m],
                    "updated_at": data.get("updated_at")}
    except (OSError, ValueError):
        pass
    return {"mode": DEFAULT_MODE, "source": "default",
            "subagent_model": SUBAGENT_MODELS[DEFAULT_MODE],
            "main_model": MAIN_MODELS[DEFAULT_MODE], "updated_at": None}


def resolve_mode(cli_mode: str = None) -> dict:
    """CLI --mode 优先（仅本次派发），否则读落盘模式。"""
    if cli_mode:
        m = normalize_mode(cli_mode)
        if not m:
            raise SystemExit("🔴 --mode 只能是 high / low / xlow（收到 %r）" % cli_mode)
        return {"mode": m, "source": "cli", "subagent_model": SUBAGENT_MODELS[m],
                "main_model": MAIN_MODELS[m],
                "updated_at": None}
    return read_mode()


def write_mode(mode: str) -> dict:
    """把模式落盘到 MODE_FILE（0600）。delegate 每次派发都会读它。"""
    m = normalize_mode(mode)
    if not m:
        return {"ok": False, "error": "mode 只能是 high / low / xlow"}
    MODE_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {"mode": m, "subagent_model": SUBAGENT_MODELS[m],
               "main_model": MAIN_MODELS[m], "updated_at": now_iso()}
    MODE_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    try:
        os.chmod(MODE_FILE, 0o600)
    except OSError:
        pass
    return {"ok": True, **payload, "file": str(MODE_FILE)}


def set_default_subagent_model(path: Path, model: str) -> dict:
    """把 config.toml 的 [agents] default_subagent_model 改成 model。

    备份 → 改 → 读回（tomllib 解析 + 取值）校验，校验失败自动回滚。返回结果 dict（不打印）。
    """
    if not path.is_file():
        return {"ok": False, "error": "找不到配置：%s" % path}
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    start = None
    for i, ln in enumerate(lines):
        if re.match(r"^\s*\[agents\]\s*$", ln):
            start = i
            break
    if start is None:
        return {"ok": False, "error": "配置里没有 [agents] 段"}
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if re.match(r"^\s*\[", lines[j]):
            end = j
            break
    prev = None
    replaced = False
    for k in range(start + 1, end):
        m = re.match(r'^(\s*default_subagent_model\s*=\s*)"([^"]*)"(.*)$',
                     lines[k].rstrip("\n"))
        if m:
            prev = m.group(2)
            lines[k] = '%s"%s"%s\n' % (m.group(1), model, m.group(3))
            replaced = True
            break
    if not replaced:
        if end > start + 1 and not lines[end - 1].endswith("\n"):
            lines[end - 1] += "\n"
        lines.insert(end, 'default_subagent_model = "%s"\n' % model)
    bak = path.with_suffix(path.suffix + ".bak_subagent_%s"
                           % time.strftime("%Y%m%dT%H%M%S"))
    shutil.copy2(path, bak)
    path.write_text("".join(lines), encoding="utf-8")
    try:
        cfg = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        shutil.copy2(bak, path)
        return {"ok": False, "error": "读回解析失败，已回滚：%r" % exc,
                "backup": str(bak)}
    got = str(((cfg.get("agents") or {}).get("default_subagent_model")) or "")
    if got != model:
        shutil.copy2(bak, path)
        return {"ok": False, "error": "读回校验失败，已回滚", "from": prev,
                "to": model, "backup": str(bak)}
    return {"ok": True, "from": prev, "to": model, "config": str(path),
            "backup": str(bak)}


def set_main_model(path: Path, model: str) -> dict:
    """把 config.toml **顶层** `model = "..."` 改成 model。

    备份 → 改 → 读回（tomllib 解析 + 取值）校验，校验失败自动回滚。返回结果 dict（不打印）。
    只动**第一个 `[section]` 之前**的顶层 `model` 键；`model_provider` / `model_reasoning_effort`
    等同前缀键不会被误改（正则要求 `model` 后面紧跟 `=`）。
    已经是目标值 ⇒ 直接返回 `ok + unchanged`（**不写盘、不留备份**）。
    """
    if not path.is_file():
        return {"ok": False, "error": "找不到配置：%s" % path}
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    end = len(lines)
    for j, ln in enumerate(lines):
        if re.match(r"^\s*\[", ln):
            end = j
            break
    prev = None
    replaced = False
    for k in range(0, end):
        m = re.match(r'^(\s*model\s*=\s*)"([^"]*)"(.*)$', lines[k].rstrip("\n"))
        if m:
            prev = m.group(2)
            if prev == model:
                return {"ok": True, "unchanged": True, "from": prev, "to": model,
                        "config": str(path), "backup": None}
            lines[k] = '%s"%s"%s\n' % (m.group(1), model, m.group(3))
            replaced = True
            break
    if not replaced:
        if end > 0 and not lines[end - 1].endswith("\n"):
            lines[end - 1] += "\n"
        lines.insert(end, 'model = "%s"\n' % model)
    ts = time.strftime("%Y%m%dT%H%M%S")
    bak = path.with_suffix(path.suffix + ".bak_main_%s_%d" % (ts, os.getpid()))
    n = 0
    while bak.exists():          # 同一进程同一秒内连切两次 ⇒ 不许互相覆盖备份
        n += 1
        bak = path.with_suffix(path.suffix + ".bak_main_%s_%d_%d" % (ts, os.getpid(), n))
    shutil.copy2(path, bak)
    path.write_text("".join(lines), encoding="utf-8")
    try:
        cfg = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        shutil.copy2(bak, path)
        return {"ok": False, "error": "读回解析失败，已回滚：%r" % exc,
                "backup": str(bak)}
    got = str(cfg.get("model") or "")
    if got != model:
        shutil.copy2(bak, path)
        return {"ok": False, "error": "读回校验失败，已回滚", "from": prev,
                "to": model, "backup": str(bak)}
    return {"ok": True, "from": prev, "to": model, "config": str(path),
            "backup": str(bak)}


def main_model_sync_needed(mode: str, cur_main: str) -> bool:
    """`mode <m>` 该不该动 config.toml 顶层 `model`（**「其他不修改」的边界**）。

    * `xlow`（强制主 agent 降档）⇒ **一定要写**（缺键也插入）。
    * `high` / `low` ⇒ 只有当前值是**路由器自己的模型**（`MiniMax-M4` / `MiniMax-M3.1-Flash`，
      即从 xlow 切回来要把主模型恢复成 M4）才写；**自定义主模型 / 缺键 ⇒ 不动**（保持既有行为）。
    """
    if mode in FORCE_MAIN_MODEL_MODES:
        return True
    return str(cur_main or "") in set(MAIN_MODELS.values())


# ---------------------------------------------------------------- 子代理并发上限
#: Codex 的子代理并发上限键（**没有** max_subagents 这种键；实测它就在 [agents] 段里）
MAX_SUBAGENTS_KEY = "max_concurrent_threads_per_session"
#: 允许范围（本仓库 AGENTS.md：最多同时 8 个子代理）
MIN_SUBAGENTS = 1
MAX_SUBAGENTS = 8


def _scan_toml_line(line: str, depth: int = 0, ml: str = ""):
    """扫一行 TOML，返回 (括号深度, 未闭合的多行字符串定界符)。

    只数**值层面**的 `[`/`]`/`{`/`}`；注释与字符串（单行 / 多行）里的括号不计。
    用来判断「行首是否处于顶层」，避免把多行数组里的 `[` 误当成下一个表头
    （那种误判会把段体截断 ⇒ 往错误的段里插键）。
    """
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if ml:
            if line.startswith(ml, i):
                i += 3
                ml = ""
                continue
            if ml == '"""' and c == "\\":
                i += 2
                continue
            i += 1
            continue
        if c == "#":
            break
        if line.startswith('"""', i):
            ml = '"""'
            i += 3
            continue
        if line.startswith("'''", i):
            ml = "'''"
            i += 3
            continue
        if c == '"':
            i += 1
            while i < n:
                if line[i] == "\\":
                    i += 2
                    continue
                if line[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        if c == "'":
            i += 1
            while i < n:
                if line[i] == "'":
                    i += 1
                    break
                i += 1
            continue
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth = max(0, depth - 1)
        i += 1
    return depth, ml


def _toplevel_lines(lines) -> list:
    """行首处于顶层（括号深度 0、不在多行字符串里）的行号列表。"""
    out = []
    depth, ml = 0, ""
    for i, ln in enumerate(lines):
        if depth == 0 and not ml:
            out.append(i)
        depth, ml = _scan_toml_line(ln, depth, ml)
    return out


def _agents_section(lines):
    """返回 [agents] 段的 (表头行号, 段体结束行号)；没有表头则 None。

    只把**顶层**的 `[...]` 当表头（多行数组里的 `[` 不算）。
    """
    top = _toplevel_lines(lines)
    head = None
    for pos, i in enumerate(top):
        s = lines[i].strip()
        if not s.startswith("["):
            continue
        name = s.lstrip("[").split("]", 1)[0].strip()
        if head is None:
            if name == "agents":
                head = pos
        else:
            return top[head], i
    if head is None:
        return None
    return top[head], len(lines)


def _insert_line(lines, idx: int, text: str) -> None:
    """在 idx 处插入一行（保证前一行以换行结尾，不会和插入行粘在一起）。"""
    if idx > 0 and lines and not lines[idx - 1].endswith("\n"):
        lines[idx - 1] += "\n"
    lines.insert(idx, text)


def _without_max_subagents(cfg: dict) -> dict:
    """cfg 去掉 agents.max_concurrent_threads_per_session（用于「其它字段没被动过」比对）。"""
    out = dict(cfg)
    ag = cfg.get("agents")
    if isinstance(ag, dict):
        rest = {k: v for k, v in ag.items() if k != MAX_SUBAGENTS_KEY}
        # 原来根本没有 agents / 只有这一个键 ⇒ 归一成「没有 agents」，否则新建段会被误判成改了别的字段
        if rest:
            out["agents"] = rest
        else:
            out.pop("agents", None)
    return out


def set_max_subagents(path: Path, n) -> dict:
    """把 config.toml 的 [agents] max_concurrent_threads_per_session 改成 n。

    * 幂等：已经是 n（int）就**不落盘、不备份**，返回 changed=False。
    * 只动这一个键：写完用 tomllib 读回，比对「除该键外的全部字段」是否与改前完全一致，
      不一致（解析失败 / 值不符 / 误伤其它字段）就**从备份回滚**。
    * 返回结果 dict（不打印）。
    """
    try:
        n = int(n)
    except (TypeError, ValueError):
        return {"ok": False, "error": "N 必须是整数（收到 %r）" % (n,)}
    if not (MIN_SUBAGENTS <= n <= MAX_SUBAGENTS):
        return {"ok": False, "error": "N 必须在 %d..%d 之间（收到 %d）"
                % (MIN_SUBAGENTS, MAX_SUBAGENTS, n)}
    if not path.is_file():
        return {"ok": False, "error": "找不到配置：%s" % path}
    old = path.read_text(encoding="utf-8")
    try:
        before = tomllib.loads(old)
    except Exception as exc:  # noqa: BLE001 —— 原配置就坏 ⇒ 不碰
        return {"ok": False, "error": "原配置解析失败，未改动：%r" % exc}
    prev = None
    if isinstance(before.get("agents"), dict):
        prev = before["agents"].get(MAX_SUBAGENTS_KEY)
    if type(prev) is int and prev == n:
        return {"ok": True, "changed": False, "action": "already set", "from": prev,
                "to": n, "config": str(path), "backup": None}

    key = re.escape(MAX_SUBAGENTS_KEY)
    key_re = re.compile(r'^(\s*)(?:"%s"|\'%s\'|%s)\s*=(.*)$' % (key, key, key))
    dotted_re = re.compile(r'^(\s*agents\s*\.\s*)(?:"%s"|\'%s\'|%s)\s*=(.*)$'
                           % (key, key, key))
    dotted_any_re = re.compile(r"^\s*agents\s*\.\s*[\"']?\w")
    lines = old.splitlines(keepends=True)
    top = set(_toplevel_lines(lines))
    span = _agents_section(lines)
    action = None
    if span is not None:
        head, end = span
        for k in range(head + 1, end):
            if k not in top:
                continue
            m = key_re.match(lines[k].rstrip("\n"))
            if not m:
                continue
            cm = re.search(r"\s+#.*$", m.group(2))  # 保留行尾注释
            lines[k] = "%s%s = %d%s\n" % (m.group(1), MAX_SUBAGENTS_KEY, n,
                                           cm.group(0) if cm else "")
            action = "updated existing key"
            break
        if action is None:
            _insert_line(lines, head + 1, "%s = %d\n" % (MAX_SUBAGENTS_KEY, n))
            action = "inserted into [agents]"
    else:
        dotted = [i for i in sorted(top) if dotted_any_re.match(lines[i])]
        if dotted:
            for i in dotted:
                m = dotted_re.match(lines[i].rstrip("\n"))
                if not m:
                    continue
                cm = re.search(r"\s+#.*$", m.group(2))
                lines[i] = "%s%s = %d%s\n" % (m.group(1), MAX_SUBAGENTS_KEY, n,
                                               cm.group(0) if cm else "")
                action = "updated existing dotted key"
                break
            if action is None:
                _insert_line(lines, dotted[-1] + 1,
                             "agents.%s = %d\n" % (MAX_SUBAGENTS_KEY, n))
                action = "inserted dotted key"
        elif isinstance(before.get("agents"), dict):
            return {"ok": False, "error": "agents 是内联表 / 非常规写法，未改动，请手工改：%s"
                    % path}
        else:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            if old.strip():
                lines.append("\n")
            lines.append("[agents]\n")
            lines.append("%s = %d\n" % (MAX_SUBAGENTS_KEY, n))
            action = "appended [agents] table"

    bak = path.with_suffix(path.suffix + ".bak_maxsubagents_%s"
                           % time.strftime("%Y%m%dT%H%M%S"))
    shutil.copy2(path, bak)
    path.write_text("".join(lines), encoding="utf-8")
    try:
        after = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 —— 写坏了就回滚
        shutil.copy2(bak, path)
        return {"ok": False, "error": "读回解析失败，已回滚：%r" % exc,
                "from": prev, "to": n, "backup": str(bak)}
    got = None
    if isinstance(after.get("agents"), dict):
        got = after["agents"].get(MAX_SUBAGENTS_KEY)
    if (type(got) is not int or got != n
            or _without_max_subagents(after) != _without_max_subagents(before)):
        shutil.copy2(bak, path)
        return {"ok": False, "error": "读回校验失败（值不符或其它字段被改动），已回滚",
                "from": prev, "to": n, "backup": str(bak)}
    return {"ok": True, "changed": True, "action": action, "from": prev, "to": n,
            "config": str(path), "backup": str(bak),
            "pruned_backups": prune_backups(path, keep=5, tag="maxsubagents")}


def cmd_set_max_subagents(a) -> int:
    """把 config.toml 的 [agents] max_concurrent_threads_per_session 改成 N（1..8，幂等）。

    🔴 只对**之后新开 / resume** 的会话生效（Codex 启动时读 config.toml）。
    """
    path = Path(a.config).expanduser() if a.config else CONFIG
    res = set_max_subagents(path, a.n)
    if not res.get("ok"):
        sys.stderr.write("🔴 %s\n" % res.get("error"))
        return 2
    res["note"] = "只对之后新开 / resume 的会话生效"
    print(json.dumps(res, ensure_ascii=False))
    return 0


def thread_info() -> dict:
    """当前会话的 provider / 主模型。

    优先读 Codex 自己的状态库（`~/.codex/state_5.sqlite` 的 `threads` 表）——
    **resume 用的是线程保存下来的 provider**，不是 config.toml 的默认值；
    读不到（外部 shell / 库结构变了 / 新会话还没落库）就回落 config.toml。
    只读、不联网、无副作用。
    """
    tid = (os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID") or "").strip()
    if tid:
        db = Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser() / "state_5.sqlite"
        try:
            import sqlite3
            con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
            try:
                row = con.execute(
                    "select model_provider, model from threads where id = ?", (tid,)).fetchone()
            finally:
                con.close()
            if row and row[0]:
                return {"provider": row[0], "model": row[1], "source": "thread"}
        except Exception:
            pass
    try:
        cfg = load_config()
        return {"provider": current_provider(cfg), "model": str(cfg.get("model") or ""),
                "source": "config"}
    except Exception:
        return {"provider": None, "model": None, "source": "unknown"}


def cmd_banner(a) -> int:
    """会话启动横幅：**一行**打印 provider + token 模式（无网络、无副作用）。

    AGENTS.md 要求 /new 与 /resume 都先跑它并把输出原样打给用户。
    """
    info = thread_info()
    mi = read_mode()
    line = ("【会话启动】provider = %s ｜ token 模式 = %s（子代理 %s；主会话 %s）｜ provider 来源 %s"
            % (info.get("provider") or "<未知>", mi["mode"], mi["subagent_model"],
               info.get("model") or "<未知>", info.get("source")))
    if (mi["mode"] in FORCE_MAIN_MODEL_MODES
            and (info.get("model") or "") != mi["main_model"]):
        line += (" ｜ ⚠️ 本模式主 agent 应为 %s（当前会话是 %s；新开会话 / resume 才生效）"
                 % (mi["main_model"], info.get("model") or "<未知>"))
    print(line)
    return 0


def cmd_mode(a) -> int:
    """消耗模式：high（子代理 M4）/ low（子代理 Flash）/ xlow（主 ＋ 子都 Flash）/ status（只看不动）。

    high|low|xlow 会 ① 写模式文件（delegate 按次注入用）② 改 config.toml 的
    [agents] default_subagent_model（让非 router 的普通会话也跟随）③ 顶层 `model`：
    `xlow` ⇒ **强制**写成 Flash；`high` / `low` ⇒ 只有当前值是路由器自己的模型
    （M4 / Flash，即从 xlow 切回来）才写，**自定义主模型 / 缺键一律不动**（其他不修改）。
    已经是目标值 ⇒ 不写盘、不留备份。
    🔴 只对之后新开的会话 / 之后派发的 fork 生效。
    """
    path = Path(a.config).expanduser() if a.config else CONFIG
    if a.action == "model":
        # 给 agent 用的**单 token** 输出：当前模式下子代理该用哪个模型
        # （前台 spawn_agent 直接把它传给 model 参数；见 AGENTS 路由章节）
        print(read_mode()["subagent_model"])
        return 0
    if a.action == "status":
        info = read_mode()
        cfg = load_config(path)
        cfg_sub = str(((cfg.get("agents") or {}).get("default_subagent_model")) or "")
        cfg_main = str(cfg.get("model") or "")
        info["config_subagent_model"] = cfg_sub or None
        info["config_in_sync"] = (cfg_sub == info["subagent_model"])
        info["config_main_model"] = cfg_main or None
        info["config_main_in_sync"] = (cfg_main == info["main_model"])
        info["config_main_would_sync"] = main_model_sync_needed(info["mode"], cfg_main)
        if getattr(a, "json", False):
            print(json.dumps(info, ensure_ascii=False))
            return 0
        print("mode = %s（来源 %s）" % (info["mode"], info["source"]))
        print("  该模式下 fork 子代理 = %s（ultra / scale / scale2 一律跟随）"
              % info["subagent_model"])
        print("  该模式下主 agent = %s（%s）"
              % (info["main_model"],
                 "wrapper 注入 -m <主模型>（主会话也降档）"
                 if info["mode"] in FORCE_MAIN_MODEL_MODES else "沿用 config.toml（不注入）"))
        print("  config.toml [agents] default_subagent_model = %s%s"
              % (cfg_sub or "<未设>",
                 "" if info["config_in_sync"] else
                 "  ⚠️ 与模式不一致（非 router 会话吃 config；跑「mode %s」对齐）"
                 % info["mode"]))
        print("  config.toml model = %s%s"
              % (cfg_main or "<未设>",
                 "" if info["config_main_in_sync"] else
                 ("  ⚠️ 与模式不一致（跑「mode %s」对齐）" % info["mode"])
                 if info["config_main_would_sync"] else
                 ("  ℹ️ 自定义主模型 / 缺键 ⇒ 本模式不动它（模式期望 %s）"
                  % info["main_model"])))
        print("  提示：mode high|low|xlow 会同时改 config.toml（除非 --no-config）；新会话 / resume 立即生效，"
              "运行中的会话按 mmx-quota-router mode model 的输出显式传 model")
        return 0
    res = write_mode(a.action)
    if not res.get("ok"):
        sys.stderr.write("🔴 %s\n" % res.get("error"))
        return 2
    out = {"ok": True, "mode": res["mode"], "subagent_model": res["subagent_model"],
           "main_model": res["main_model"], "mode_file": res["file"]}
    if not getattr(a, "no_config", False):
        cres = set_default_subagent_model(path, res["subagent_model"])
        out["config"] = cres
        if not cres.get("ok"):
            sys.stderr.write("🔴 改 config.toml 失败：%s\n" % cres.get("error"))
            return 2
        cur_main = str(load_config(path).get("model") or "")
        if main_model_sync_needed(res["mode"], cur_main):
            mres = set_main_model(path, res["main_model"])
        else:
            # 🔴 「其他不修改」：high / low 不碰自定义主模型 / 缺键（xlow 才会强制写）
            mres = {"ok": True, "skipped": True, "current": cur_main or None,
                    "to": res["main_model"],
                    "reason": "顶层 model 是自定义值 / 缺键 ⇒ 本模式不动它"}
        out["config_main"] = mres
        if not mres.get("ok"):
            sys.stderr.write("🔴 改 config.toml 主模型失败：%s\n" % mres.get("error"))
            return 2
    out["note"] = ("新会话 / resume / router fork 立即跟随；本会话之后再开子代理，按 "
                   "mmx-quota-router mode model 的输出显式传 model（没有 model 参数的老会话"
                   "可能要 resume 一次才刷新 config.toml）")
    print(json.dumps(out, ensure_ascii=False))
    return 0


def prune_backups(path: Path, keep: int = 5, tag: str = "provider") -> int:
    """只保留最近 keep 个 .bak_<tag>_*（防定时器反复翻号 / 反复改上限把目录撑爆）。"""
    try:
        cands = sorted(path.parent.glob(path.name + ".bak_%s_*" % tag),
                       key=lambda x: x.stat().st_mtime, reverse=True)
    except OSError:
        return 0
    n = 0
    for old in cands[keep:]:
        try:
            old.unlink()
            n += 1
        except OSError:
            pass
    return n


def cmd_use_provider(a) -> int:
    """改 ~/.codex/config.toml 里的**默认** model_provider（带备份 → 改 → 读回校验）。

    🔴 只对**之后新开**的会话生效；已经在跑的会话不会换号（Codex 启动时读配置）。
    """
    path = Path(a.config).expanduser() if a.config else CONFIG
    res = set_default_provider(path, a.name)
    if not res.get("ok"):
        sys.stderr.write("🔴 %s\n" % res.get("error"))
        return 2
    res["note"] = "只对之后新开的会话生效"
    print(json.dumps(res, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- autoswitch（定时器入口）
def cmd_autoswitch(a) -> int:
    """**定时器入口**：按 ultra 的 5h 余量自动翻默认 provider（带滞回 + 幂等）。

    规则
      * ultra 5h ≤ threshold                    ⇒ 默认改 minimax_scale
      * ultra 5h >  threshold + recover_margin   ⇒ 默认改回 minimax_ultra
      * 落在 (threshold, threshold+margin] 滞回带 ⇒ **不动**（防来回横跳）
      * 探测失败                                 ⇒ 默认改 minimax_scale（fail-safe，避免 429）

    🔴 只影响**之后新开**的会话（Codex 启动时读 config.toml）。
    """
    path = Path(a.config).expanduser() if a.config else CONFIG
    cfg = load_config(path)
    cur = current_provider(cfg)
    ultra_key = provider_keys(cfg).get(ULTRA)
    if not ultra_key:
        print(json.dumps({"ok": False, "error": "配置里没有 %s 的 token" % ULTRA},
                         ensure_ascii=False))
        return 2

    q = probe(ultra_key)
    iv = q.get("interval_pct") if q.get("ok") else None
    hi = a.threshold + a.recover_margin

    if not q.get("ok"):
        target = SCALE
        why = "ultra 探测失败（%s）⇒ fail-safe 落 scale" % q.get("error")
    elif iv <= a.threshold:
        target = SCALE
        why = ("ultra 5h 余量 %s%% ≤ %g%%（已消耗 >%g%%）⇒ 改烧 scale"
               % (iv, a.threshold, 100 - a.threshold))
    elif iv > hi:
        target = ULTRA
        why = "ultra 5h 余量 %s%% > %g%%（阈值+滞回）⇒ 改回 ultra" % (iv, hi)
    else:
        target = cur if cur in (ULTRA, SCALE) else SCALE
        why = ("ultra 5h 余量 %s%% 落在滞回带 (%g%%, %g%%] ⇒ 不动"
               % (iv, a.threshold, hi))

    out = {
        "checked_at": now_iso(),
        "ultra_5h_remaining": iv,
        "probe_ok": bool(q.get("ok")),
        "current_default": cur,
        "target": target,
        "changed": False,
        "reason": why,
    }

    if target != cur:
        if a.dry_run:
            out["reason"] += "（dry-run，未落盘）"
        else:
            res = set_default_provider(path, target)
            out["set_result"] = res
            if not res.get("ok"):
                out["ok"] = False
                print(json.dumps(out, ensure_ascii=False))
                return 2
            out["changed"] = True
            out["pruned_backups"] = prune_backups(path, keep=a.keep_backups)
    out["ok"] = True
    print(json.dumps(out, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- watch（监控 + 主动掐断）
def cmd_watch(a) -> int:
    """**监控后台派发并在 ultra 触顶时主动掐断**。

    每 interval 秒一轮：
      * 进程已结束              ⇒ event=finished（带 exit_code）
      * ultra 5h ≤ threshold    ⇒ **SIGTERM 整棵进程树**，event=killed（reason=ultra 触顶）
      * 日志里出现 429/限频     ⇒ **SIGTERM 整棵进程树**，event=killed（reason=429）
      * 探测连续失败 ≥ N 次     ⇒ 掐断（fail-safe，默认 3 次）
      * 否则继续等

    退出码：0 = 正常结束；1 = **被掐断/触顶 ⇒ 主会话应接管**；2 = 环境错误。
    """
    sp = Path(a.state).expanduser()
    if not sp.is_file():
        sys.stderr.write("🔴 state 文件不存在：%s\n" % sp)
        return 2
    try:
        state = json.loads(sp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        sys.stderr.write("🔴 state 读不了：%r\n" % exc)
        return 2

    pid = int(state.get("pid") or 0)
    log_path = state.get("log_path") or ""
    rc_path = state.get("rc_path") or ""
    if not pid or not log_path:
        sys.stderr.write("🔴 state 里缺 pid / log_path\n")
        return 2

    cfg = load_config()
    keys = provider_keys(cfg)
    provider = str(state.get("provider") or ULTRA)
    pname = "ultra" if provider == ULTRA else provider
    ultra_key = keys.get(provider) or keys.get(ULTRA)
    if not ultra_key:
        sys.stderr.write("🔴 配置里没有 %s 的 token\n" % provider)
        return 2

    fails = 0
    ticks = 0
    while True:
        ticks += 1
        alive = proc_alive(pid, needle="ultra_run")

        # ① 正常结束？
        if not alive:
            rc = None
            if rc_path and Path(rc_path).is_file():
                try:
                    rc = int(Path(rc_path).read_text(encoding="utf-8").strip() or "0")
                except (OSError, ValueError):
                    rc = None
            doc = {"event": "finished", "exit_code": rc, "ticks": ticks,
                   "pid": pid, "log_path": log_path, "provider": provider,
                   "checked_at": now_iso()}
            write_watch_result(str(sp), doc)
            print(json.dumps(doc, ensure_ascii=False))
            return 0

        # ② 429 / 限频？
        if getattr(a, "scan_log_429", 0) and looks_rate_limited("\n".join(tail(log_path, 80))):
            res = kill_group(pid)
            doc = {"event": "killed", "reason": "429 / 限频",
                   "kill": res, "ticks": ticks, "pid": pid, "provider": provider,
                   "log_path": log_path, "checked_at": now_iso(),
                   "action": "主会话应读取日志末尾 + git diff 接管"}
            write_watch_result(str(sp), doc)
            print(json.dumps(doc, ensure_ascii=False))
            return 1

        # ③ ultra 余量
        q = probe(ultra_key)
        iv = q.get("interval_pct") if q.get("ok") else None
        if not q.get("ok"):
            fails += 1
            if fails >= a.probe_fail_kill_after:
                res = kill_group(pid)
                doc = {"event": "killed",
                       "reason": "%s 探测连续失败 %d 次 ⇒ fail-safe" % (pname, fails),
                       "kill": res, "ticks": ticks, "pid": pid, "log_path": log_path,
                       "provider": provider,
                       "checked_at": now_iso(),
                       "action": "主会话应读取日志末尾 + git diff 接管"}
                write_watch_result(str(sp), doc)
                print(json.dumps(doc, ensure_ascii=False))
                return 1
        else:
            fails = 0
            if iv <= a.threshold:
                res = kill_group(pid)
                doc = {"event": "killed",
                       "reason": "%s 5h 余量 %s%% ≤ %g%%（已消耗 >%g%%）"
                                 % (pname, iv, a.threshold, 100 - a.threshold),
                       "ultra_5h_remaining": iv, "provider": provider,
                       "kill": res, "ticks": ticks,
                       "pid": pid, "log_path": log_path, "checked_at": now_iso(),
                       "action": "主会话应读取日志末尾 + git diff 接管"}
                write_watch_result(str(sp), doc)
                print(json.dumps(doc, ensure_ascii=False))
                return 1

        if a.once:
            doc = {"event": "running", "ticks": ticks, "pid": pid, "provider": provider,
                   "ultra_5h_remaining": iv, "checked_at": now_iso()}
            print(json.dumps(doc, ensure_ascii=False))
            return 0
        time.sleep(a.interval)


# ---------------------------------------------------------------- CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="纯本地双账号配额路由器（Scale 主力 / Ultra 优先消耗）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("status", help="查本机 minimax_ultra / minimax_scale 的 5h 与周余量")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                   help="ultra 5h 余量高于它才算可用（默认 %g）" % DEFAULT_THRESHOLD)
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("select-provider", help="输出该用哪个 provider（单 token，供 shell 用）")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    p.add_argument("--json", action="store_true", help="输出 JSON 而不是单 token")
    p.set_defaults(fn=cmd_select_provider)

    p = sub.add_parser("delegate", help="自动选 provider 的后台派发（ultra 优先，触顶即 scale）")
    p.add_argument("--task-file", required=True, help="任务指令文件")
    p.add_argument("--workdir", default=None, help="工作目录（默认当前目录）")
    p.add_argument("--fork", default=None, metavar="SESSION_ID",
                   help="fork 该会话（带上下文）而不是开全新会话")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    p.add_argument("--provider", choices=[ULTRA, SCALE, SCALE2], default=None,
                   help="显式指定后台 fork 用哪个账号（跳过自动选号；scale2 只能这样手动指定）")
    p.add_argument("--allow-nested", action="store_true",
                   help="🔴 允许在后台 fork 内部再次派生（默认禁止；嵌套 fork 会烧主 scale）")
    p.add_argument("--mode", choices=list(MODE_CHOICES), default=None,
                   help="本次派发的档位（默认读 mode 文件）：high=子代理 M4 / low=子代理 Flash / "
                        "xlow=主+子 Flash")
    p.set_defaults(fn=cmd_delegate)

    p = sub.add_parser("delegate-ultra", help="显式把任务丢给 ultra 账号在后台跑（不够就不派）")
    p.add_argument("--task-file", required=True, help="任务指令文件")
    p.add_argument("--workdir", default=None, help="工作目录（默认当前目录）")
    p.add_argument("--fork", default=None, metavar="SESSION_ID",
                   help="fork 该会话（带上下文）而不是开全新会话")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    p.add_argument("--allow-nested", action="store_true",
                   help="🔴 允许在后台 fork 内部再次派生（默认禁止；嵌套 fork 会烧主 scale）")
    p.add_argument("--mode", choices=list(MODE_CHOICES), default=None,
                   help="本次派发的档位（默认读 mode 文件）：high=子代理 M4 / low=子代理 Flash / "
                        "xlow=主+子 Flash")
    p.set_defaults(fn=cmd_delegate_ultra)

    p = sub.add_parser("use-provider", help="改默认 model_provider（只影响之后新开的会话）")
    p.add_argument("name", choices=[ULTRA, SCALE])
    p.add_argument("--config", default="", help="目标 config.toml（默认本机）")
    p.set_defaults(fn=cmd_use_provider)

    p = sub.add_parser("set-max-subagents",
                       help="把 [agents] max_concurrent_threads_per_session 改成 N（1..8，幂等）")
    p.add_argument("n", type=int, help="子代理并发上限（%d..%d）" % (MIN_SUBAGENTS, MAX_SUBAGENTS))
    p.add_argument("--config", default="", help="目标 config.toml（默认本机）")
    p.set_defaults(fn=cmd_set_max_subagents)

    p = sub.add_parser("banner",
                       help="会话启动横幅：一行打印 provider + token 模式（无网络、无副作用）")
    p.set_defaults(fn=cmd_banner)

    p = sub.add_parser("mode",
                       help="消耗模式：high=子代理 M4 / low=子代理 Flash / xlow=主+子 Flash / "
                            "status=只读")
    p.add_argument("action", choices=list(MODE_CHOICES) + ["status", "model"],
                   help="model = 只输出当前模式该用的子代理模型名（单 token，给 spawn_agent 用）")
    p.add_argument("--config", default="", help="目标 config.toml（默认本机）")
    p.add_argument("--no-config", action="store_true",
                   help="只写模式文件，不改 config.toml（非 router 会话仍吃旧值）")
    p.add_argument("--json", action="store_true", help="status 输出 JSON")
    p.set_defaults(fn=cmd_mode)

    p = sub.add_parser("autoswitch", help="★ 定时器入口：按 ultra 5h 余量自动翻默认 provider")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                   help="ultra 5h ≤ 它 ⇒ 翻到 scale（默认 %g）" % DEFAULT_THRESHOLD)
    p.add_argument("--recover-margin", type=float, default=10.0,
                   help="滞回：ultra 5h 要 > 阈值+margin 才翻回 ultra（默认 10）")
    p.add_argument("--keep-backups", type=int, default=5,
                   help="只保留最近 N 个 .bak_provider_*（默认 5）")
    p.add_argument("--dry-run", action="store_true", help="只判不落盘")
    p.add_argument("--config", default="", help="目标 config.toml（默认本机）")
    p.set_defaults(fn=cmd_autoswitch)

    p = sub.add_parser("watch", help="★ 监控后台派发：ultra 触顶 / 429 时主动掐断并报接管")
    p.add_argument("--state", required=True, help="delegate 写出的 state json")
    p.add_argument("--interval", type=float, default=30.0, help="轮询间隔秒（默认 30）")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                   help="ultra 5h ≤ 它就掐断（默认 %g）" % DEFAULT_THRESHOLD)
    p.add_argument("--probe-fail-kill-after", type=int, default=3,
                   help="探测连续失败多少次后 fail-safe 掐断（默认 3）")
    p.add_argument("--once", action="store_true", help="只查一轮就返回")
    p.add_argument("--scan-log-429", type=int, default=0,
                   help="1 = scan the log tail for 429 / rate-limit (default 0: the log carries "
                        "the forked conversation, which contains our own '429' narration)")
    p.set_defaults(fn=cmd_watch)

    p = sub.add_parser("poll", help="轮询后台派发进程")
    p.add_argument("--pid", type=int, default=0)
    p.add_argument("--log-path", default="")
    p.add_argument("--state", default="", help="delegate-ultra 写出的 state json")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    p.add_argument("--scan-log-429", type=int, default=0,
                   help="1 = scan the log tail for 429 / rate-limit (default 0)")
    p.set_defaults(fn=cmd_poll)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
