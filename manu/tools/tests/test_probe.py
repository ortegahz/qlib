#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe() 回归测试（无网络、无真实 mmx、不碰真实 key / 真实 config）。

用 fake mmx 记录它自己看到的 argv / MMX_CONFIG_DIR / 临时配置文件权限与内容，
再按用例输出 JSON 或报错。钉住三条红线：
  ① key 绝不进 argv（ps 里可见）；
  ② 临时 config 目录 0700、文件 0600，用完即删；
  ③ 任何报错文本都不得把 key 带进日志 / 终端 / state.json。
另外钉住「配额字段为 null 时不许抛 traceback」（fail-safe：按 0% 处理）。

用法：python3 manu/tools/tests/test_probe.py
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import mmx_quota_router as R  # noqa: E402

OK = 0
FAIL = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


#: fake mmx：把「自己看到的东西」写进 $FAKE_MMX_SIDE/seen.json，再按 out/err/rc 回应
FAKE_MMX = r'''#!/usr/bin/env python3
import json, os, stat, sys, time
side = os.environ["FAKE_MMX_SIDE"]
d = os.environ.get("MMX_CONFIG_DIR", "")
seen = {"argv": sys.argv[1:], "cfg_dir": d,
        "api_key_env": {k: bool(os.environ.get(k)) for k in sorted(os.environ)
                        if "API_KEY" in k or "TOKEN" in k}}
if d:
    try:
        seen["dir_mode"] = stat.S_IMODE(os.stat(d).st_mode)
        p = os.path.join(d, "config.json")
        seen["file_mode"] = stat.S_IMODE(os.stat(p).st_mode)
        with open(p, encoding="utf-8") as fh:
            seen["cfg"] = json.load(fh)
    except OSError as exc:
        seen["err"] = repr(exc)
with open(os.path.join(side, "seen.json"), "w", encoding="utf-8") as fh:
    json.dump(seen, fh)


def rd(n):
    try:
        with open(os.path.join(side, n), encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


time.sleep(float(rd("sleep") or 0))
sys.stdout.write(rd("out"))
sys.stderr.write(rd("err"))
sys.exit(int(rd("rc") or "0"))
'''

KEY = "sk-cp-" + "A" * 119          # 形状同真实 key（125 字符），内容是假的
OTHER = "sk-cp-" + "B" * 119


def quota_doc(iv=80.0, wk=48.0, status=0, bucket="general"):
    return json.dumps({
        "base_resp": {"status_code": status, "status_msg": "ok" if status == 0 else "boom"},
        "model_remains": [
            {"model_name": "video", "current_interval_remaining_percent": 1.0,
             "current_weekly_remaining_percent": 1.0},
            {"model_name": bucket, "current_interval_remaining_percent": iv,
             "current_weekly_remaining_percent": wk,
             "current_interval_status": 1, "current_weekly_status": 1,
             "end_time": 1794000000000, "weekly_end_time": 1794000000000},
        ],
    })


def run_probe(out="", err="", rc=0, key=KEY, timeout=10, sleep=0.0, bin_override=None):
    side = Path(tempfile.mkdtemp(prefix="fakemmx_"))
    (side / "out").write_text(out, encoding="utf-8")
    (side / "err").write_text(err, encoding="utf-8")
    (side / "rc").write_text(str(rc), encoding="utf-8")
    (side / "sleep").write_text(str(sleep), encoding="utf-8")
    script = side / "mmx"
    script.write_text(FAKE_MMX, encoding="utf-8")
    script.chmod(0o755)
    old_bin = R.MMP_BIN
    old_side = os.environ.get("FAKE_MMX_SIDE")
    R.MMP_BIN = bin_override or str(script)
    os.environ["FAKE_MMX_SIDE"] = str(side)
    exc = None
    try:
        res = R.probe(key, timeout=timeout)
    except BaseException as e:  # noqa: BLE001 —— 测试要抓 traceback
        res, exc = None, e
    finally:
        R.MMP_BIN = old_bin
        if old_side is None:
            os.environ.pop("FAKE_MMX_SIDE", None)
        else:
            os.environ["FAKE_MMX_SIDE"] = old_side
    seen = {}
    if (side / "seen.json").is_file():
        seen = json.loads((side / "seen.json").read_text(encoding="utf-8"))
    shutil.rmtree(side, ignore_errors=True)     # 不给 /tmp 留垃圾
    return res, seen, exc


# ---- 1) 正常路径：字段口径 + key 只走临时配置文件（不进 argv / env）
ENV_KEYISH = sorted(k for k in os.environ if "API_KEY" in k or "TOKEN" in k)
res, seen, exc = run_probe(out=quota_doc(80.0, 48.0))
check("正常：ok + interval/weekly/score", exc is None and res.get("ok")
      and res["interval_pct"] == 80.0 and res["weekly_pct"] == 48.0
      and res["score"] == 48.0 and res["bucket"] == "general", (exc, res))
check("正常：argv 只有 --output json quota show",
      seen.get("argv") == ["--output", "json", "quota", "show"], seen.get("argv"))
check("正常：argv 不含 key", KEY not in " ".join(seen.get("argv") or []))
check("正常：key 通过临时 config.json 交给 mmx",
      (seen.get("cfg") or {}).get("api_key") == KEY, seen.get("cfg", {}).get("region"))
check("正常：临时目录 0700 / 文件 0600",
      seen.get("dir_mode") == 0o700 and seen.get("file_mode") == 0o600,
      (seen.get("dir_mode"), seen.get("file_mode")))
check("正常：probe 没有额外往 env 里塞任何 API_KEY / TOKEN（只多一个 MMX_CONFIG_DIR）",
      sorted(seen.get("api_key_env") or {}) == ENV_KEYISH
      and not any((seen.get("api_key_env") or {}).values()),
      (seen.get("api_key_env"), ENV_KEYISH))
check("正常：临时目录用完即删", seen.get("cfg_dir") and not Path(seen["cfg_dir"]).exists(),
      seen.get("cfg_dir"))
check("正常：结果只带脱敏指纹，不带 key",
      KEY not in json.dumps(res, ensure_ascii=False) and "md5=" in res.get("key_fingerprint", ""),
      res.get("key_fingerprint"))

# ---- 2) mmx 报错时把 key 回显到 stderr ⇒ 报错文本必须被抹掉
err = "error: invalid api key %s (401)" % KEY
res, seen, exc = run_probe(out="", err=err, rc=1)
check("非零退出：ok=False 且不抛异常", exc is None and res.get("ok") is False, (exc, res))
check("非零退出：报错文本不含完整 key", KEY not in (res.get("error") or ""), res.get("error"))
check("非零退出：报错文本不含 key 片段", "AAAAAAAA" not in (res.get("error") or "")
      and "sk-cp-" not in (res.get("error") or ""), res.get("error"))

# ---- 2b) key 被截断/变形回显（只露后半段）⇒ 正则兜底也要抹
res, seen, exc = run_probe(out="", err="auth failed for sk-cp-ZZZZ" + "C" * 60, rc=1)
check("变形回显：sk- 长 token 被抹", "sk-cp-" not in (res.get("error") or "")
      and "CCCCCCCC" not in (res.get("error") or ""), res.get("error"))

# ---- 2c) API 层报错（base_resp.status_code != 0）的 status_msg 里带 key
doc = json.dumps({"base_resp": {"status_code": 1004, "status_msg": "bad key %s" % OTHER},
                  "model_remains": []})
res, seen, exc = run_probe(out=doc)
check("API 报错：ok=False", exc is None and res.get("ok") is False, (exc, res))
check("API 报错：status_msg 里的 key 被抹", OTHER not in (res.get("error") or "")
      and "BBBBBBBB" not in (res.get("error") or ""), res.get("error"))

# ---- 3) 配额字段为 null ⇒ 不许 traceback（按 0% fail-safe）
doc = json.dumps({"base_resp": {"status_code": 0},
                  "model_remains": [{"model_name": "general",
                                     "current_interval_remaining_percent": None,
                                     "current_weekly_remaining_percent": None}]})
res, seen, exc = run_probe(out=doc)
check("null 配额：不抛异常", exc is None, repr(exc))
check("null 配额：按 0% 处理（fail-safe，不会被当成可派发）",
      bool(res) and res.get("ok") and res["interval_pct"] == 0.0
      and res["weekly_pct"] == 0.0 and res["score"] == 0.0, res)

# ---- 4) 其它失败形状都不许抛异常、都不许带 key
res, seen, exc = run_probe(out="not json at all")
check("非 JSON 输出：ok=False", exc is None and res.get("ok") is False
      and "JSON" in (res.get("error") or ""), (exc, res))

res, seen, exc = run_probe(out=json.dumps({"base_resp": {"status_code": 0},
                                          "model_remains": [{"model_name": "video"}]}))
check("缺 bucket：ok=False 且点名 bucket", exc is None and res.get("ok") is False
      and "general" in (res.get("error") or ""), (exc, res))

res, seen, exc = run_probe(out=quota_doc(), key="")
check("空 key：ok=False 且不调 mmx", exc is None and res.get("ok") is False
      and not seen, (exc, res, seen.get("argv")))

res, seen, exc = run_probe(out=quota_doc(), bin_override="/nonexistent/dir/mmx")
check("mmx 不在 PATH：ok=False", exc is None and res.get("ok") is False
      and "PATH" in (res.get("error") or ""), (exc, res))

res, seen, exc = run_probe(out=quota_doc(), sleep=3.0, timeout=1)
check("mmx 超时：ok=False=timeout", exc is None and res.get("ok") is False
      and res.get("error") == "timeout", (exc, res))

print("\n[PASS] %d/%d 断言通过" % (OK, OK + FAIL) if not FAIL else
      "\n[FAIL] %d/%d 断言通过" % (OK, OK + FAIL))
sys.exit(1 if FAIL else 0)
