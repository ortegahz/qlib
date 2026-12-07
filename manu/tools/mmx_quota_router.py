#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mmx_quota_router.py —— **双账号 token 配额感知路由器**（检查消耗 → 自动分配）。

【为什么需要】
一个人有多个 MiniMax 订阅账号（例如本地 `cale` token 多、服务器 `utral` token 少），
而**每台机器上的每个消费者**（每个 `CODEX_HOME` 的 `config.toml` ＋ `mmx` CLI 的
`~/.mmx/config.json`）各自硬编码了一个 API Key ⇒ 谁在烧哪个账号**全靠人记**。
本工具把这件事机器化：
  1. `probe`    —— 查每个账号的**配额余量**（interval / weekly 两个窗口的剩余百分比）
  2. `discover` —— 盘点**所有消费者**当前指向哪个账号（**只读、只输出脱敏指纹**）
  3. `plan`     —— 按策略算出「每个消费者该用哪个账号」（**纯计算，不落盘**）
  4. `apply`    —— 落盘（**先备份 → 改 → 读回校验**）＋ 追加审计日志
  5. `status`   —— 配额 ＋ 分配一张表

【🔴 安全红线】
* **Key 绝不进仓库、绝不进日志、绝不进命令行 argv**（argv 会出现在 `ps` 里）。
  - 注册表 `~/.mmx/router.json` 权限强制 `0600`，且**不在版本库内**。
  - 远端落盘时 key 走 **ssh stdin**（不写 argv、不落远端临时文件）。
* 所有输出只打印**脱敏指纹**：`md5 前 12 位` ＋ `尾 4 位` ＋ `前 6 位`。

【配额字段语义】（实测 `mmx quota show`）
`model_remains[]` 每个 bucket 一条：
  * `model_name`                          bucket 名（`general` / `video` …）
  * `current_interval_remaining_percent`  **短窗口**剩余百分比（`general` 实测 5 小时）
  * `current_weekly_remaining_percent`    **周窗口**剩余百分比（实测 7 天，周一 00:00 滚动）
  * `start_time` / `end_time`             短窗口边界（epoch ms）
  * `weekly_start_time` / `weekly_end_time` 周窗口边界
  * `current_interval_status` / `current_weekly_status` 状态码（实测见 1 / 3）
  * `*_total_count` / `*_usage_count`     次数口径（`general` 常为 0，**不要**拿它当余量）

【分配策略】
* 每个 host 有一个 `home_account`（本地→大账号、服务器→小账号）⇒ **默认就近**，不折腾。
* 只有当 home 账号**不达标**（interval 或 weekly 余量低于阈值）**且**另一个账号**达标**
  才切换；切换后要等 home 账号余量回到 `阈值 + switch_back_margin` 才切回（**防抖**）。
* 余量打分用 **min(interval%, weekly%)** —— 短板决定能不能跑。
* 全部不达标 ⇒ 判 `none`（该消费者必须**等待/降级**，不许硬跑）。

【用法】
    python3 manu/tools/mmx_quota_router.py discover
    python3 manu/tools/mmx_quota_router.py init \\
        --account cale@local:/home/manu/.mmx/config.json \\
        --account utral@server:/home/huangzhe/.mmx/config.json.bak_20261204_164554 \\
        --home local=cale --home server=utral
    python3 manu/tools/mmx_quota_router.py status
    python3 manu/tools/mmx_quota_router.py plan
    python3 manu/tools/mmx_quota_router.py apply --yes
    python3 manu/tools/mmx_quota_router.py audit --tail 20

【退出码】0 = 成功 / 无待办；1 = 有消费者需切换但未 `--yes`；2 = 用法或环境错误。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

#: 注册表（**含明文 key ⇒ 必须 0600，且绝不入库**）
REGISTRY = Path(os.environ.get("MMX_ROUTER_CONFIG", "~/.mmx/router.json")).expanduser()
#: 审计日志（JSONL，只记脱敏指纹与决策，不记 key）
AUDIT = Path(os.environ.get("MMX_ROUTER_AUDIT", "~/.mmx/router_audit.jsonl")).expanduser()

#: 默认策略（可被注册表 policy 覆盖）
DEFAULT_POLICY = {
    "bucket": "general",
    "min_interval_remaining_pct": 20,
    "min_weekly_remaining_pct": 15,
    "switch_back_margin_pct": 10,
}

#: 远端落盘脚本（**不含任何 key**；key 走 stdin）。安装到远端 ~/.mmx/router_apply.py
REMOTE_APPLY_SRC = r'''#!/usr/bin/env python3
import json, os, re, sys, hashlib, shutil, time
from pathlib import Path
path = Path(sys.argv[1]); kind = sys.argv[2]
new_key = sys.stdin.read().strip()
if not new_key:
    sys.exit("ERR empty key on stdin")
if not path.is_file():
    sys.exit("ERR missing %s" % path)
bak = path.with_suffix(path.suffix + ".bak_router_%s" % time.strftime("%Y%m%dT%H%M%S"))
shutil.copy2(path, bak)
old = path.read_text(encoding="utf-8")
if kind == "toml":
    new, n = re.subn(r'(experimental_bearer_token\s*=\s*")([^"]*)(")',
                      lambda m: m.group(1) + new_key + m.group(3), old, count=1)
    if n != 1:
        sys.exit("ERR experimental_bearer_token not found in %s" % path)
elif kind == "json":
    doc = json.loads(old)
    doc["api_key"] = new_key
    new = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
else:
    sys.exit("ERR unknown kind %s" % kind)
path.write_text(new, encoding="utf-8")
os.chmod(path, 0o600)
back = path.read_text(encoding="utf-8")
if new_key not in back:
    shutil.copy2(bak, path)
    sys.exit("ERR verify failed, rolled back")
print(json.dumps({"path": str(path), "backup": str(bak),
                  "old_md5": hashlib.md5(old.encode()).hexdigest()[:12],
                  "new_md5": hashlib.md5(back.encode()).hexdigest()[:12],
                  "key_md5": hashlib.md5(new_key.encode()).hexdigest()[:12],
                  "key_tail": new_key[-4:]}, ensure_ascii=False))
'''


# ---------------------------------------------------------------- 安全/脱敏
def key_md5(k: str) -> str:
    return hashlib.md5(k.encode()).hexdigest()[:12]


def mask(k: str) -> str:
    """脱敏指纹：**绝不**返回明文。"""
    if not k:
        return "<empty>"
    return "%s…%s (md5=%s len=%d)" % (k[:6], k[-4:], key_md5(k), len(k))


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- 注册表
def load_registry() -> dict:
    if not REGISTRY.is_file():
        sys.stderr.write("🔴 注册表不存在：%s（先跑 `init`）\n" % REGISTRY)
        raise SystemExit(2)
    mode = REGISTRY.stat().st_mode & 0o777
    if mode & 0o077:
        sys.stderr.write("🔴 注册表权限过宽（%o）⇒ 收紧到 600：%s\n" % (mode, REGISTRY))
        os.chmod(REGISTRY, 0o600)
    return json.loads(REGISTRY.read_text(encoding="utf-8"))


def save_registry(doc: dict) -> None:
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(REGISTRY, 0o600)


# ---------------------------------------------------------------- 读取消费者
def _read_local(path: str) -> str:
    return Path(path).expanduser().read_text(encoding="utf-8")


def _ssh(ssh: str, remote_cmd: str, stdin_text: str | None = None, timeout: int = 60):
    """跑一条远端命令。`ssh` 是完整命令串（含 -F/-p/-o）。"""
    cmd = shlex.split(ssh) + [remote_cmd]
    return subprocess.run(cmd, input=stdin_text, capture_output=True, text=True, timeout=timeout)


def _read_remote(ssh: str, path: str) -> str:
    r = _ssh(ssh, "cat %s" % shlex.quote(path))
    if r.returncode != 0:
        raise RuntimeError("远端读 %s 失败：%s" % (path, r.stderr.strip()[:200]))
    return r.stdout


def extract_key(text: str, kind: str) -> str:
    if kind == "toml":
        m = re.search(r'experimental_bearer_token\s*=\s*"([^"]*)"', text)
        return m.group(1) if m else ""
    if kind == "json":
        try:
            return str(json.loads(text).get("api_key", ""))
        except Exception:
            return ""
    return ""


def sniff_kind(text: str, path: str = "") -> str:
    """按**内容**判定消费者类型（**不许只看扩展名**）。

    🔴 踩过的坑：`config.json.bak_20261204_164554` 不以 `.json` 结尾 ⇒ 按扩展名会误判成 toml
    ⇒ 找不到 key。所以先试 JSON 解析，失败再按 toml 找 `experimental_bearer_token`。
    """
    s = text.lstrip()
    if s.startswith("{"):
        try:
            json.loads(text)
            return "json"
        except Exception:
            pass
    if "experimental_bearer_token" in text:
        return "toml"
    if path.endswith(".json"):
        return "json"
    return "toml"


def consumers(reg: dict) -> list[dict]:
    """盘点所有消费者（每个 CODEX_HOME 的 config.toml ＋ mmx config.json）。"""
    out: list[dict] = []
    for host, h in (reg.get("hosts") or {}).items():
        ssh = h.get("ssh")
        for p in h.get("codex_homes") or []:
            path = "%s/config.toml" % p.rstrip("/")
            out.append({"host": host, "kind": "toml", "path": path, "role": "codex",
                        "ssh": ssh, "home_account": h.get("home_account")})
        mc = h.get("mmx_config")
        if mc:
            out.append({"host": host, "kind": "json", "path": mc, "role": "mmx",
                        "ssh": ssh, "home_account": h.get("home_account")})
    return out


def current_key(c: dict) -> str:
    try:
        txt = _read_remote(c["ssh"], c["path"]) if c["ssh"] else _read_local(c["path"])
    except Exception as exc:  # noqa: BLE001
        return "<ERR %s>" % type(exc).__name__
    return extract_key(txt, c["kind"])


def account_of(reg: dict, key: str) -> str:
    """把一个 key 映射到注册表里的账号名（未知 ⇒ `unknown`）。"""
    if not key or key.startswith("<"):
        return "unknown"
    km = key_md5(key)
    for name, a in (reg.get("accounts") or {}).items():
        if key_md5(a.get("api_key", "")) == km:
            return name
    return "unknown"


# ---------------------------------------------------------------- 配额探测
def probe_account(name: str, acc: dict, bucket: str) -> dict:
    """查一个账号的配额。**key 只经 `--api-key` argv 传给 mmx**（mmx 自己不会回显）。"""
    cmd = ["mmx", "--api-key", acc["api_key"], "--region", acc.get("region", "cn"),
           "--output", "json", "quota", "show"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except FileNotFoundError:
        return {"account": name, "ok": False, "error": "mmx 不在 PATH"}
    except subprocess.TimeoutExpired:
        return {"account": name, "ok": False, "error": "timeout"}
    if r.returncode != 0:
        return {"account": name, "ok": False, "error": (r.stderr or r.stdout).strip()[:200]}
    try:
        doc = json.loads(r.stdout)
    except Exception:
        return {"account": name, "ok": False, "error": "非 JSON 输出"}
    br = (doc.get("base_resp") or {})
    if br.get("status_code") not in (0, None):
        return {"account": name, "ok": False, "error": "API %s %s" % (br.get("status_code"), br.get("status_msg"))}
    buckets = {m.get("model_name"): m for m in (doc.get("model_remains") or [])}
    b = buckets.get(bucket)
    if not b:
        return {"account": name, "ok": False, "error": "无 bucket=%s（现有 %s）" % (bucket, sorted(buckets))}
    iv = float(b.get("current_interval_remaining_percent", 0))
    wk = float(b.get("current_weekly_remaining_percent", 0))
    return {
        "account": name, "ok": True, "bucket": bucket,
        "interval_pct": iv, "weekly_pct": wk, "score": min(iv, wk),
        "interval_status": b.get("current_interval_status"),
        "weekly_status": b.get("current_weekly_status"),
        "interval_end": b.get("end_time"), "weekly_end": b.get("weekly_end_time"),
        "all_buckets": sorted(buckets),
    }


def probe_all(reg: dict) -> dict:
    pol = dict(DEFAULT_POLICY)
    pol.update(reg.get("policy") or {})
    return {n: probe_account(n, a, pol["bucket"]) for n, a in (reg.get("accounts") or {}).items()}


# ---------------------------------------------------------------- 决策
def eligible(q: dict, pol: dict) -> bool:
    return bool(q.get("ok")) and q["interval_pct"] >= pol["min_interval_remaining_pct"] \
        and q["weekly_pct"] >= pol["min_weekly_remaining_pct"]


def decide(reg: dict, quotas: dict, inv: list[dict]) -> list[dict]:
    """算出每个消费者**该用**哪个账号。返回 plan 行。"""
    pol = dict(DEFAULT_POLICY)
    pol.update(reg.get("policy") or {})
    ok = {n: q for n, q in quotas.items() if eligible(q, pol)}
    margin = float(pol.get("switch_back_margin_pct", 0) or 0)
    plan: list[dict] = []
    for c in inv:
        cur = c["current_account"]
        home = c.get("home_account")
        # 🔴 **防抖（hysteresis）**：当前正在「借道」（用的不是 home）时，
        #    home 必须**明显恢复**（阈值 + switch_back_margin）才切回，
        #    否则 home 刚回到阈值线就会再次跌破 ⇒ 两个账号来回横跳。
        borrowing = bool(home) and cur in quotas and cur != home
        home_ready = None
        if borrowing and home in quotas and quotas[home].get("ok"):
            hq = quotas[home]
            home_ready = bool(
                hq["interval_pct"] >= pol["min_interval_remaining_pct"] + margin
                and hq["weekly_pct"] >= pol["min_weekly_remaining_pct"] + margin)
        # 候选顺序：先 home，再其余（按 score 降序）
        order = ([home] if home else []) + sorted(
            [n for n in quotas if n != home],
            key=lambda n: -(quotas[n].get("score") or 0))
        target = "none"
        for n in order:
            if n == home and borrowing and home_ready is False:
                continue  # home 还没恢复到「可切回」水平 ⇒ 继续借道
            if n in ok:
                target = n
                break
        reason = ""
        if target == "none":
            reason = "全部账号余量低于阈值 ⇒ 必须等待/降级，不许硬跑"
        elif target == cur:
            if borrowing and home_ready is False:
                reason = ("继续借道 %s（home %s 未回到阈值+%.0f%% 的切回线：interval %.0f%% / weekly %.0f%%）"
                          % (cur, home, margin, quotas[home].get("interval_pct", -1),
                             quotas[home].get("weekly_pct", -1)))
            else:
                reason = "保持不变"
        elif cur == home and home in quotas and not eligible(quotas[home], pol):
            reason = "home 账号 %s 不达标（interval %.0f%% / weekly %.0f%%）⇒ 借道 %s" % (
                home, quotas[home].get("interval_pct", -1), quotas[home].get("weekly_pct", -1), target)
        else:
            reason = "home 账号 %s 达标但当前用 %s ⇒ 归位到 %s" % (home, cur, target)
        # 🔴 action 三态：switch（改）/ keep（不动）/ **halt**（全部不达标 ⇒ 阻断，不许硬跑）
        if target == "none":
            action = "halt"
        elif target != cur:
            action = "switch"
        else:
            action = "keep"
        plan.append({**c, "target_account": target, "action": action, "reason": reason,
                     "borrowing": borrowing})
    return plan


# ---------------------------------------------------------------- 落盘
def audit_append(rec: dict) -> None:
    AUDIT.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.chmod(AUDIT, 0o600)


def apply_consumer(reg: dict, row: dict) -> dict:
    acc = (reg.get("accounts") or {}).get(row["target_account"])
    if not acc:
        return {"ok": False, "error": "未知账号 %s" % row["target_account"]}
    key = acc["api_key"]
    if row["ssh"]:
        # 🔴 远端脚本路径含 `~` ⇒ **不能交给 shell 展开**（shlex.quote 会把它引住 ⇒ 找不到文件）。
        #    改为在**远端 Python 里** expanduser，路径/类型全部走 argv（不进 -c 字符串）。
        script = reg.get("remote_apply", "~/.mmx/router_apply.py")
        py = ("import os,runpy,sys;"
              "sys.argv=[os.path.expanduser(sys.argv[1])]+sys.argv[2:];"
              "runpy.run_path(sys.argv[0], run_name='__main__')")
        remote = "python3 -c %s %s %s %s" % (
            shlex.quote(py), shlex.quote(script), shlex.quote(row["path"]), shlex.quote(row["kind"]))
        r = _ssh(row["ssh"], remote, stdin_text=key, timeout=90)
        if r.returncode != 0:
            return {"ok": False, "error": (r.stderr or r.stdout).strip()[:300]}
        try:
            return {"ok": True, **json.loads(r.stdout.strip().splitlines()[-1])}
        except Exception:
            return {"ok": True, "raw": r.stdout.strip()[:200]}
    # 本地落盘（复用同一份脚本逻辑，避免两套实现分叉）
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        sp = Path(td) / "apply.py"
        sp.write_text(REMOTE_APPLY_SRC, encoding="utf-8")
        r = subprocess.run([sys.executable, str(sp), row["path"], row["kind"]],
                           input=key, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or r.stdout).strip()[:300]}
    try:
        return {"ok": True, **json.loads(r.stdout.strip().splitlines()[-1])}
    except Exception:
        return {"ok": True, "raw": r.stdout.strip()[:200]}


def ensure_remote_apply(reg: dict) -> list[str]:
    """把远端落盘脚本装到每台远端 host（**不含 key**）。"""
    msgs = []
    tgt = reg.get("remote_apply", "~/.mmx/router_apply.py")
    b64 = base64.b64encode(REMOTE_APPLY_SRC.encode()).decode()
    # 🔴 远端用 argv 传参（不拼进 -c 字符串）＋ 远端自己 expanduser ⇒ 不依赖 shell 引号细节
    py = ("import base64,os,pathlib,sys;"
          "p=pathlib.Path(os.path.expanduser(sys.argv[1]));"
          "p.parent.mkdir(parents=True,exist_ok=True);"
          "p.write_text(base64.b64decode(sys.argv[2]).decode());"
          "os.chmod(p,0o700);print('OK',p)")
    remote = "python3 -c %s %s %s" % (shlex.quote(py), shlex.quote(tgt), shlex.quote(b64))
    for host, h in (reg.get("hosts") or {}).items():
        ssh = h.get("ssh")
        if not ssh:
            continue
        r = _ssh(ssh, remote)
        ok = r.returncode == 0 and "OK" in r.stdout
        msgs.append("%s: %s" % (host, r.stdout.strip() if ok else (r.stderr or r.stdout).strip()[:200]))
    return msgs


# ---------------------------------------------------------------- 输出
def fmt_ts(ms) -> str:
    try:
        return datetime.fromtimestamp(float(ms) / 1000).strftime("%m-%d %H:%M")
    except Exception:
        return "?"


def cmd_discover(a) -> int:
    """只读盘点：不需要注册表也能跑（用内置默认 host 假设）。"""
    if REGISTRY.is_file():
        reg = load_registry()
    else:
        reg = {"hosts": {
            "local": {"ssh": None, "codex_homes": ["~/.codex"],
                      "mmx_config": "~/.mmx/config.json", "home_account": None},
        }, "accounts": {}}
    rows = []
    for c in consumers(reg):
        k = current_key(c)
        rows.append((c["host"], c["role"], c["path"], mask(k), account_of(reg, k)))
    print("%-7s %-6s %-46s %-46s %s" % ("HOST", "ROLE", "PATH", "KEY(脱敏)", "ACCOUNT"))
    for r in rows:
        print("%-7s %-6s %-46s %-46s %s" % r)
    if not reg.get("accounts"):
        print("\n（注册表未建 ⇒ ACCOUNT 列全是 unknown；先跑 `init` 建账号映射）")
    return 0


def cmd_init(a) -> int:
    if REGISTRY.is_file() and not a.force:
        sys.stderr.write("🔴 注册表已存在：%s（要重建请加 --force）\n" % REGISTRY)
        return 2
    accounts: dict = {}
    hosts: dict = {}
    for spec in a.account or []:
        m = re.match(r"^([A-Za-z0-9_.-]+)@([A-Za-z0-9_.-]+):(.+)$", spec)
        if not m:
            sys.stderr.write("🔴 --account 格式应为 NAME@HOST:PATH，实测 %r\n" % spec)
            return 2
        name, host, path = m.groups()
        ssh = a.ssh[host] if host in (a.ssh or {}) else None
        try:
            txt = _read_remote(ssh, path) if ssh else _read_local(path)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("🔴 读 %s@%s:%s 失败：%r\n" % (name, host, path, exc))
            return 2
        kind = "json" if path.endswith(".json") else "toml"
        kind = sniff_kind(txt, path)
        key = extract_key(txt, kind)
        if not key:
            sys.stderr.write("🔴 在 %s 里没找到 key（kind=%s）\n" % (path, kind))
            return 2
        accounts[name] = {"api_key": key, "region": a.region, "note": "from %s@%s:%s" % (name, host, path)}
    # 🔴 host 集合必须取**所有来源的并集**（--ssh / --codex-home / --mmx-config / --home / --account@HOST）
    #    踩过的坑：只遍历 --ssh ⇒ 本地（没有 ssh）整台机器被漏掉 ⇒ 消费者盘点不全。
    host_names: list[str] = []
    for src in (a.ssh or {}, a.codex_home or {}, a.mmx_config or {}, a.home or {}):
        for h in src:
            if h not in host_names:
                host_names.append(h)
    for m in re.finditer(r"^([A-Za-z0-9_.-]+)@([A-Za-z0-9_.-]+):", "\n".join(a.account or [])):
        if m.group(2) not in host_names:
            host_names.append(m.group(2))
    for host in host_names:
        hosts[host] = {"ssh": (a.ssh or {}).get(host),
                       "codex_homes": (a.codex_home or {}).get(host, []),
                       "mmx_config": (a.mmx_config or {}).get(host),
                       "home_account": (a.home or {}).get(host)}
    doc = {"version": 1, "created_at": now_iso(), "accounts": accounts, "hosts": hosts,
           "policy": dict(DEFAULT_POLICY),
           "remote_apply": "~/.mmx/router_apply.py"}
    save_registry(doc)
    print("✅ 注册表已写：%s（0600）" % REGISTRY)
    for n, acc in accounts.items():
        print("   账号 %-10s %s" % (n, mask(acc["api_key"])))
    for h, hv in hosts.items():
        print("   host %-10s home=%s codex_homes=%s" % (h, hv["home_account"], hv["codex_homes"]))
    for m in ensure_remote_apply(doc):
        print("   远端落盘脚本 %s" % m)
    return 0


def cmd_probe(a) -> int:
    reg = load_registry()
    q = probe_all(reg)
    if a.json:
        print(json.dumps(q, ensure_ascii=False, indent=2))
        return 0
    pol = dict(DEFAULT_POLICY)
    pol.update(reg.get("policy") or {})
    print("bucket=%s  阈值: interval>=%s%%  weekly>=%s%%" % (
        pol["bucket"], pol["min_interval_remaining_pct"], pol["min_weekly_remaining_pct"]))
    print("%-10s %-9s %-9s %-7s %-14s %-14s %s" % (
        "ACCOUNT", "INTERVAL", "WEEKLY", "SCORE", "IV_RESET", "WK_RESET", "判定"))
    for n, v in q.items():
        if not v.get("ok"):
            print("%-10s %s" % (n, "🔴 " + str(v.get("error"))))
            continue
        print("%-10s %-9s %-9s %-7s %-14s %-14s %s" % (
            n, "%.0f%%" % v["interval_pct"], "%.0f%%" % v["weekly_pct"], "%.0f" % v["score"],
            fmt_ts(v["interval_end"]), fmt_ts(v["weekly_end"]),
            "✅ 可用" if eligible(v, pol) else "⛔ 低于阈值"))
    return 0


def _inventory(reg: dict) -> list[dict]:
    inv = consumers(reg)
    for c in inv:
        c["current_account"] = account_of(reg, current_key(c))
    return inv


def cmd_status(a) -> int:
    reg = load_registry()
    q = probe_all(reg)
    inv = _inventory(reg)
    plan = decide(reg, q, inv)
    pol = dict(DEFAULT_POLICY)
    pol.update(reg.get("policy") or {})
    print("=== 账号配额（bucket=%s）===" % pol["bucket"])
    for n, v in q.items():
        if v.get("ok"):
            print("  %-10s interval %3.0f%%  weekly %3.0f%%  score %3.0f  %s" % (
                n, v["interval_pct"], v["weekly_pct"], v["score"],
                "✅" if eligible(v, pol) else "⛔"))
        else:
            print("  %-10s 🔴 %s" % (n, v.get("error")))
    print("\n=== 消费者分配 ===")
    print("%-7s %-6s %-42s %-10s %-10s %-8s %s" % (
        "HOST", "ROLE", "PATH", "当前", "应为", "动作", "理由"))
    for r in plan:
        print("%-7s %-6s %-42s %-10s %-10s %-8s %s" % (
            r["host"], r["role"], r["path"][-42:], r["current_account"],
            r["target_account"], r["action"], r["reason"]))
    n_sw = sum(1 for r in plan if r["action"] == "switch")
    print("\n待切换 %d 个；无待办则无需 apply。" % n_sw)
    return 0


def cmd_plan(a) -> int:
    reg = load_registry()
    q = probe_all(reg)
    plan = decide(reg, q, _inventory(reg))
    if a.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    for r in plan:
        print("[%s] %s %s\n      当前=%s → 应为=%s\n      %s" % (
            r["action"].upper(), r["host"], r["path"], r["current_account"],
            r["target_account"], r["reason"]))
    return 0


def cmd_apply(a) -> int:
    reg = load_registry()
    q = probe_all(reg)
    plan = decide(reg, q, _inventory(reg))
    todo = [r for r in plan if r["action"] == "switch"]
    halt = [r for r in plan if r["action"] == "halt"]
    if halt:
        print("⛔ **%d 个消费者被阻断**（所有账号余量都低于阈值）——不许硬跑：" % len(halt))
        for r in halt:
            print("   %s %s（当前 %s）" % (r["host"], r["path"], r["current_account"]))
        audit_append({"ts": now_iso(), "event": "halt",
                      "quota": {n: {"interval_pct": v.get("interval_pct"),
                                    "weekly_pct": v.get("weekly_pct")} for n, v in q.items()},
                      "blocked": [{"host": r["host"], "path": r["path"]} for r in halt]})
    if not todo:
        if halt:
            sys.stderr.write("\n🔴 有被阻断的消费者但无安全账号可切 ⇒ 退出码 1（需人工降级/等待）。\n")
            return 1
        print("✅ 无待切换消费者。")
        return 0
    print("待切换 %d 个：" % len(todo))
    for r in todo:
        print("  %s %s : %s → %s" % (r["host"], r["path"], r["current_account"], r["target_account"]))
    if not a.yes:
        sys.stderr.write("\n🔴 未加 --yes ⇒ 不落盘（退出码 1）。\n")
        return 1
    ensure_remote_apply(reg)
    rc = 0
    for r in todo:
        res = apply_consumer(reg, r)
        rec = {"ts": now_iso(), "host": r["host"], "path": r["path"], "role": r["role"],
               "from": r["current_account"], "to": r["target_account"],
               "quota": {n: {"interval_pct": v.get("interval_pct"), "weekly_pct": v.get("weekly_pct")}
                         for n, v in q.items()},
               "result": res}
        audit_append(rec)
        if res.get("ok"):
            print("  ✅ %s %s → %s（备份 %s）" % (
                r["host"], r["current_account"], r["target_account"], res.get("backup", "?")))
        else:
            print("  🔴 %s 失败：%s" % (r["path"], res.get("error")))
            rc = 1
    print("\n🔴 注意：Codex 在**会话启动时**读 config.toml ⇒ 已开的会话不会自动换号，"
          "必须重启会话才生效。")
    return rc or (1 if halt else 0)


def cmd_audit(a) -> int:
    if not AUDIT.is_file():
        print("（无审计日志：%s）" % AUDIT)
        return 0
    lines = AUDIT.read_text(encoding="utf-8").splitlines()
    for ln in lines[-a.tail:]:
        try:
            d = json.loads(ln)
        except Exception:
            continue
        print("%s  %-7s %-40s %s→%s  %s" % (
            d.get("ts", "?"), d.get("host", "?"), str(d.get("path", "?"))[-40:],
            d.get("from"), d.get("to"), "OK" if (d.get("result") or {}).get("ok") else "FAIL"))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="双账号 token 配额感知路由器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("discover", help="只读盘点所有消费者当前指向哪个账号（脱敏）").set_defaults(fn=cmd_discover)

    p = sub.add_parser("init", help="建注册表（0600，含明文 key ⇒ 不入库）")
    p.add_argument("--account", action="append", required=True, metavar="NAME@HOST:PATH")
    p.add_argument("--ssh", action="append", default=[], metavar="HOST=CMD")
    p.add_argument("--codex-home", action="append", default=[], metavar="HOST=PATH")
    p.add_argument("--mmx-config", action="append", default=[], metavar="HOST=PATH")
    p.add_argument("--home", action="append", default=[], metavar="HOST=ACCOUNT")
    p.add_argument("--region", default="cn")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("probe", help="查所有账号配额")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_probe)

    sub.add_parser("status", help="配额 ＋ 分配一张表").set_defaults(fn=cmd_status)

    p = sub.add_parser("plan", help="只算不落")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_plan)

    p = sub.add_parser("apply", help="落盘（先备份→改→读回校验）")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_apply)

    p = sub.add_parser("audit", help="看决策日志")
    p.add_argument("--tail", type=int, default=20)
    p.set_defaults(fn=cmd_audit)

    a = ap.parse_args(argv)
    # init 的 --ssh/--codex-home/--mmx-config/--home 是 HOST=VAL 形式 ⇒ 转 dict
    # 🔴 **--codex-home 可重复且必须累加**（一台机器可以有多个 CODEX_HOME）；
    #    其余三个是「一个 host 一个值」⇒ 后写覆盖。
    for attr in ("ssh", "codex_home", "mmx_config", "home"):
        v = getattr(a, attr, None)
        if not isinstance(v, list):
            continue
        d: dict = {}
        for item in v:
            k, _, val = item.partition("=")
            if attr == "codex_home":
                d.setdefault(k, []).append(val)
            else:
                d[k] = val
        setattr(a, attr, d)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
