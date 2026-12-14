"""v8 ST 历史重建抓取器（**只在 `ak` env 跑**）：巨潮公告标题 → raw json → 深市校验 → 落表。

🔴 背景：`st_status_pit.csv` 只有深市（深交所「简称变更」bulk 带日期）；沪市 2,473 只 / 北交所 607 只
的历史 ST 区间 akshare 无 bulk 源 ⇒ 用**巨潮公告标题**重建，**先用深市 ground truth 验精确率 / 召回率**，
达标（默认 precision ≥ 0.97 且 recall ≥ 0.95）才允许落表上沪 / 北（`rules.md §十四.199` 第 1 条 ②）。

🔴 HTTP 通道：**必须走 `akshare.utils.http`**（2026-12-14 实测：裸 `requests` 直连同一端点会走慢路径
并返回不一致的 `totalAnnouncement`）⇒ 本脚本不自己拼 requests。

用法（服务器 `ak` env，项目根）：
    python manu/etf_rotation/v8/data/fetch_st_announcements.py --stage fetch --symbols-file <6 位代码清单> --workers 3
    python manu/etf_rotation/v8/data/fetch_st_announcements.py --stage validate
    python manu/etf_rotation/v8/data/fetch_st_announcements.py --stage consolidate
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.data.st_announcements import (  # noqa: E402
    SOURCE,
    build_intervals,
    clean_title,
    day_level_metrics,
    events_from_announcements,
    parse_name_change_text,
)

DATASET_ROOT = Path("/mnt/data/siping/datasets/manu/etf_rotation/datasets")
EXT_ROOT = DATASET_ROOT / "v8" / "external"
RAW_ST = EXT_ROOT / "raw" / "st_ann"
RAW_NAME = EXT_ROOT / "raw" / "st_name_ann"
RAW_PDF = EXT_ROOT / "raw" / "st_ann_pdf"
NAME_EVENTS = EXT_ROOT / "raw" / "st_name_events"
CALENDAR = DATASET_ROOT / "qlib" / "cn_data" / "calendars" / "day.txt"
INSTRUMENTS = DATASET_ROOT / "qlib" / "cn_data" / "instruments" / "all.txt"
GT_ST = EXT_ROOT / "st_status_pit.csv"
NAMES_CURRENT = EXT_ROOT / "names_current.csv"
OUT_TABLE = EXT_ROOT / "st_status_pit_ann.csv"
#: 🔴 覆盖名单（2026-12-14）：**raw 抓取成功的全部沪 / 北标的**。
#: 表里没有 ≠ ST 未知 —— 覆盖名单内无 ST 事件 ＝ **已知非 ST**（`external.load_st_coverage`）。
COVERAGE_CSV = EXT_ROOT / "st_ann_coverage.csv"
VALIDATION_JSON = EXT_ROOT / "st_ann_validation.json"
MANIFEST_JSON = EXT_ROOT / "st_ann_manifest.json"

URL_QUERY = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
URL_STOCKS = "http://www.cninfo.com.cn/new/data/szse_stock.json"
PAGE_SIZE = 30

#: 3 年一窗（实测：keyword 查询 3 年窗与逐年窗结果集合一致；分页不完整时自动拆成年窗重抓）
WINDOWS = [
    ("2000-01-01", "2002-12-31"),
    ("2003-01-01", "2005-12-31"),
    ("2006-01-01", "2008-12-31"),
    ("2009-01-01", "2011-12-31"),
    ("2012-01-01", "2014-12-31"),
    ("2015-01-01", "2017-12-31"),
    ("2018-01-01", "2020-12-31"),
    ("2021-01-01", "2023-12-31"),
    ("2024-01-01", "2026-12-31"),
]
#: 🔴 2026-12-14 实测补 `退市风险`：000677 的 2016-03-24「关于公司撤销股票交易退市风险的公告」
#: 不含「风险警示」四字 ⇒ 旧关键词表**整条漏抓**（keyword 查询 total=1，只返回 03-10 的申请公告），
#: 导致 *ST 区间永远关不掉（fp=2453）。`st_announcements._RISK` 已同步补该措辞。
#: 🔴 2026-12-14 实测再加 `撤销`（实测 000677 / 000703 / 002217 全区间仅 4~8 条，体积可忽略）：
#: 撤销公告的措辞千奇百怪（「撤销股票交易退市风险」），枚举风险词永远漏 ⇒ 用「撤销」兜底抓全部撤销类标题，
#: 噪声由 `st_announcements._REVOKE`（必须 20 字内跟风险词）过滤。
KEYWORDS = ["风险警示", "退市整理期", "退市风险", "撤销"]
#: 旧制度措辞（「实行特别处理」）—— 2005 年底之前的主口径，保留全区间查询以还原 2012 年的初始状态
OLD_REGIME_KEYWORDS = ["特别处理"]
#: 证券简称变更公告补齐标题状态机缺失的「*ST→ST / ST→正常」转换。
NAME_KEYWORDS = ["证券简称", "股票简称"]
#: 🔴 2026-12-14 实测：keyword 查询**全区间一次**与 3 年窗并集逐条一致（5 只样本，含 1 只并集漏 1 条）
#: ⇒ 主查询用全区间；分页取不全（fetched < total）才退回 3 年窗 → 年窗。
FULL_RANGE = ("2000-01-01", "2026-12-31")
PDF_BASE = "https://static.cninfo.com.cn/"

#: 校验窗口 ＝ 全量面板窗口（warmup 60 ⇒ 面板起点 2012-06-13）
PANEL_START = "2012-06-13"
PANEL_END = "2026-12-01"


def md5_file(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_json(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def load_calendar() -> pd.DatetimeIndex:
    days = [ln.strip() for ln in CALENDAR.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return pd.DatetimeIndex(pd.to_datetime(days)).normalize()


def load_active_ranges() -> dict[str, tuple[pd.Timestamp, pd.Timestamp]]:
    """`instruments/all.txt` → `{6 位代码: (上市首日, 最后交易日)}`。

    ST 校验只应统计标的仍在面板中的日期；退市后 GT 的开放区间不能被算进分母。
    """
    ins = pd.read_csv(INSTRUMENTS, sep="\t", header=None, names=["sym", "start", "end"], dtype=str)
    ins["code"] = ins["sym"].astype(str).str[-6:]
    out: dict[str, tuple[pd.Timestamp, pd.Timestamp]] = {}
    for code, grp in ins.groupby("code", sort=False):
        out[str(code)] = (pd.Timestamp(grp["start"].min()).normalize(), pd.Timestamp(grp["end"].max()).normalize())
    return out


def _is_index_like(symbol: str) -> bool:
    """与跑批同一口径：cn_data `all.txt` 混入的指数不得进入 ST 抓取 / 落表。"""
    return str(symbol).upper()[:5] in ("SH000", "SZ399")


def load_org_map() -> dict[str, str]:
    from akshare.utils import http as akhttp

    j = akhttp.get(URL_STOCKS).json()
    return {str(x["code"]): str(x["orgId"]) for x in j["stockList"]}


def _post(payload: dict, retries: int, base_sleep: float, label: str):
    from akshare.utils import http as akhttp

    last = None
    for attempt in range(retries + 1):
        try:
            resp = akhttp.post(URL_QUERY, data=payload)
            if getattr(resp, "status_code", 200) != 200:
                raise RuntimeError(f"HTTP {resp.status_code}")
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            last = exc
            wait = base_sleep * (2**attempt)
            print(f"[retry] {label} 第 {attempt + 1} 次失败：{type(exc).__name__}: {str(exc)[:120]}（{wait:.1f}s 后重试）", flush=True)
            time.sleep(wait)
    raise last


def query_window(code: str, org_id: str, keyword: str, a: str, b: str, *, retries: int, base_sleep: float) -> tuple[list[dict], int, bool]:
    """返回 `(rows, total, complete)`；分页取不全时 `complete=False`（调用方拆年窗重抓）。"""
    rows: list[dict] = []
    page, total = 1, 0
    while True:
        payload = {
            "pageNum": str(page),
            "pageSize": str(PAGE_SIZE),
            "column": "szse",
            "tabName": "fulltext",
            "plate": "",
            "stock": f"{code},{org_id}",
            "searchkey": keyword,
            "secid": "",
            "category": "",
            "trade": "",
            "seDate": f"{a}~{b}",
            "sortName": "",
            "sortType": "",
            "isHLtitle": "true",
        }
        j = _post(payload, retries, base_sleep, f"{code} {keyword} {a}~{b} p{page}")
        total = int(j.get("totalAnnouncement") or 0)
        anns = j.get("announcements") or []
        rows += [
            {
                "title": x.get("announcementTitle"),
                "date": x.get("announcementTime"),
                "url": x.get("adjunctUrl"),
            }
            for x in anns
        ]
        if not anns or page * PAGE_SIZE >= total:
            break
        page += 1
    return rows, total, len(rows) >= total


def fetch_one(code: str, org_map: dict[str, str], *, retries: int, base_sleep: float, sleep: float) -> dict:
    org_id = org_map.get(code)
    if org_id is None:
        return {"code": code, "error": "org_id 缺失（巨潮股票表里没有该代码）", "rows": [], "windows": []}
    seen: set[tuple] = set()
    rows: list[dict] = []
    win_meta: list[dict] = []
    for kw in list(KEYWORDS) + list(OLD_REGIME_KEYWORDS):
        rs, total, complete = query_window(code, org_id, kw, FULL_RANGE[0], FULL_RANGE[1], retries=retries, base_sleep=base_sleep)
        mode = "full"
        if not complete:  # 退回 3 年窗 → 年窗
            mode = "3y"
            rs = []
            for a, b in WINDOWS:
                r2, t2, c2 = query_window(code, org_id, kw, a, b, retries=retries, base_sleep=base_sleep)
                if not c2:
                    for y in range(int(a[:4]), int(b[:4]) + 1):
                        r3, t3, c3 = query_window(code, org_id, kw, f"{y}-01-01", f"{y}-12-31", retries=retries, base_sleep=base_sleep)
                        if not c3:
                            raise RuntimeError(f"{code} {kw} {y} 年窗分页仍不完整（total={t3}, got={len(r3)}）")
                        rs += r3
                        time.sleep(sleep)
                    mode = "1y"
                else:
                    rs += r2
                time.sleep(sleep)
            total = len(rs)
        win_meta.append({"kw": kw, "mode": mode, "total": total, "rows": len(rs), "complete": True})
        for r in rs:
            key = (r["title"], r["date"])
            if key not in seen:
                seen.add(key)
                rows.append(r)
        time.sleep(sleep)
    return {"code": code, "fetched_at": time.strftime("%F %T"), "windows": win_meta, "rows": rows}


def stage_fetch(args) -> dict:
    RAW_ST.mkdir(parents=True, exist_ok=True)
    if args.symbols_file:
        codes = [ln.strip() for ln in Path(args.symbols_file).read_text(encoding="utf-8").splitlines() if ln.strip()]
    else:
        ins = pd.read_csv(INSTRUMENTS, sep="\t", header=None, names=["sym", "start", "end"], dtype=str)
        codes = sorted({s[-6:] for s in ins["sym"] if not _is_index_like(s)})
    codes = [c.zfill(6) for c in codes]
    if args.limit:
        codes = codes[: args.limit]
    todo = [c for c in codes if args.force or not (RAW_ST / f"{c}.json").exists()]
    print(f"[fetch] 标的 {len(codes)} 只，待抓 {len(todo)} 只（已存在 {len(codes) - len(todo)}），workers={args.workers}", flush=True)
    org_map = load_org_map()
    done = {"ok": 0, "error": 0, "rows": 0}
    t0 = time.time()

    def work(code: str):
        try:
            obj = fetch_one(code, org_map, retries=args.retries, base_sleep=2.0, sleep=args.sleep)
            atomic_write_json(RAW_ST / f"{code}.json", obj)
            return code, obj
        except Exception as exc:  # noqa: BLE001 —— 单只失败不拖垮整批，但必须留痕
            # 🔴 失败**不写 raw 文件**（否则下次 resume 会把它当「已抓」跳过）；只留 failures 日志
            with open(EXT_ROOT / "st_ann_failures.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"code": code, "ts": time.strftime("%F %T"), "error": f"{type(exc).__name__}: {str(exc)[:200]}"}, ensure_ascii=False) + "\n")
            return code, None

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        for i, (code, obj) in enumerate(ex.map(work, todo), 1):
            if obj is None:
                done["error"] += 1
            else:
                done["ok"] += 1
                done["rows"] += len(obj["rows"])
            if i % 100 == 0 or i == len(todo):
                el = time.time() - t0
                print(f"[fetch] {i}/{len(todo)} ok={done['ok']} err={done['error']} rows={done['rows']} | {el:.0f}s | {el / i * (len(todo) - i):.0f}s 剩余", flush=True)
    summary = {"stage": "fetch", "n_codes": len(codes), "n_fetched": len(todo), **done, "finished_at": time.strftime("%F %T")}
    atomic_write_json(EXT_ROOT / "run_summary_st_ann_fetch.json", summary)
    return summary


def _load_raw(code: str) -> dict | None:
    p = RAW_ST / f"{code}.json"
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _load_name_events(code: str) -> dict:
    p = NAME_EVENTS / f"{code}.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def _ann_day(raw):
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return pd.Timestamp(int(raw), unit="ms", tz="UTC").tz_convert("Asia/Shanghai").normalize().tz_localize(None)
    return pd.Timestamp(str(raw)[:10]).normalize()


def _query_complete(code: str, org_id: str, keyword: str, *, retries: int, base_sleep: float, sleep: float):
    """全区间查询；分页不完整时依次退到 3 年窗 / 年窗。"""
    rows, total, complete = query_window(code, org_id, keyword, FULL_RANGE[0], FULL_RANGE[1], retries=retries, base_sleep=base_sleep)
    mode = "full"
    if complete:
        return rows, mode
    rows = []
    mode = "3y"
    for a, b in WINDOWS:
        r2, _t2, c2 = query_window(code, org_id, keyword, a, b, retries=retries, base_sleep=base_sleep)
        if not c2:
            mode = "1y"
            for y in range(int(a[:4]), int(b[:4]) + 1):
                r3, t3, c3 = query_window(code, org_id, keyword, f"{y}-01-01", f"{y}-12-31", retries=retries, base_sleep=base_sleep)
                if not c3:
                    raise RuntimeError(f"{code} {keyword} {y} 年窗分页仍不完整（total={t3}, got={len(r3)}）")
                rows += r3
                time.sleep(sleep)
        else:
            rows += r2
        time.sleep(sleep)
    return rows, mode


def _pdf_candidate(title) -> bool:
    """只下载可能含**实际状态转换**的公告；预警 / 申请 / 进展不取 PDF。"""
    t = clean_title(title)
    if not t or any(x in t for x in ("可能", "风险提示", "申请", "进展", "拟变更")):
        return False
    return any(x in t for x in ("简称", "撤销", "撤消", "实施", "实行", "特别处理", "退市整理期"))


class _HTMLText(HTMLParser):
    """最小 HTML 文本提取器：跳过 script/style，保留正文。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag.lower() in ("script", "style"):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag.lower() in ("script", "style") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.parts.append(data)


def _decode_bytes(data: bytes) -> str:
    for enc in ("utf-8", "gb18030", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="ignore")


def _html_to_text(data: bytes) -> str:
    parser = _HTMLText()
    parser.feed(_decode_bytes(data))
    return html.unescape("\n".join(parser.parts))


def _js_to_text(data: bytes) -> str:
    """巨潮旧版 `.js` 公告：`var affiches=[{"Title","Zw",...}]`。"""
    text = _decode_bytes(data)
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return text
    try:
        rows = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return text
    parts = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        parts.append(str(row.get("Title", "")))
        parts.append(_html_to_text(str(row.get("Zw", "")).encode("utf-8")))
    return "\n".join(parts)


def _fetch_pdf(code: str, row: dict, *, force: bool, sleep: float) -> tuple[Path, Path]:
    from akshare.utils import http as akhttp

    RAW_PDF.mkdir(parents=True, exist_ok=True)
    name = row["url"].split("/")[-1]
    pdf = RAW_PDF / f"{code}_{name}"
    txt = pdf.with_suffix(".txt")
    if force or not pdf.exists():
        last = None
        for attempt in range(4):
            try:
                resp = akhttp.get(PDF_BASE + row["url"])
                if getattr(resp, "status_code", 200) != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}")
                tmp = pdf.with_suffix(pdf.suffix + ".tmp")
                tmp.write_bytes(resp.content)
                tmp.replace(pdf)
                last = None
                break
            except Exception as exc:  # noqa: BLE001
                last = exc
                time.sleep(2.0 * (2**attempt))
        if last is not None:
            raise last
        time.sleep(sleep)
    if force or not txt.exists():
        suffix = Path(name).suffix.lower()
        if suffix == ".pdf":
            proc = subprocess.run(["pdftotext", "-layout", str(pdf), str(txt)], capture_output=True, text=True, timeout=90)
            if proc.returncode != 0:
                raise RuntimeError(f"pdftotext rc={proc.returncode}: {proc.stderr[:200]}")
        elif suffix in (".html", ".htm"):
            txt.write_text(_html_to_text(pdf.read_bytes()), encoding="utf-8")
        elif suffix == ".js":
            txt.write_text(_js_to_text(pdf.read_bytes()), encoding="utf-8")
        else:
            raise RuntimeError(f"不支持的公告附件类型: {suffix or '<无后缀>'}")
    return pdf, txt


def fetch_name_one(
    code: str,
    org_map: dict[str, str],
    calendar,
    *,
    retries: int,
    sleep: float,
    force: bool,
    reparse_only: bool = False,
) -> dict:
    """查询简称变更公告 + 现有风险公告 PDF，提取**实际生效**的名称状态事件。"""
    org_id = org_map.get(code)
    if org_id is None:
        raise RuntimeError(f"{code} org_id 缺失")
    RAW_NAME.mkdir(parents=True, exist_ok=True)
    NAME_EVENTS.mkdir(parents=True, exist_ok=True)
    name_raw_path = RAW_NAME / f"{code}.json"
    if reparse_only and name_raw_path.exists():
        cached = json.loads(name_raw_path.read_text(encoding="utf-8"))
        name_rows, win_meta = list(cached.get("rows", [])), list(cached.get("windows", []))
    else:
        name_rows, win_meta = [], []
        seen = set()
        for kw in NAME_KEYWORDS:
            rows, mode = _query_complete(code, org_id, kw, retries=retries, base_sleep=2.0, sleep=sleep)
            win_meta.append({"kw": kw, "mode": mode, "rows": len(rows)})
            for row in rows:
                key = (row.get("title"), row.get("date"), row.get("url"))
                if key not in seen:
                    seen.add(key)
                    name_rows.append(row)
            time.sleep(sleep)
        atomic_write_json(name_raw_path, {"code": code, "fetched_at": time.strftime("%F %T"), "windows": win_meta, "rows": name_rows})

    risk = _load_raw(code) or {}
    candidates = [r for r in name_rows if _pdf_candidate(r.get("title"))]
    candidates += [r for r in risk.get("rows", []) if _pdf_candidate(r.get("title"))]
    uniq, urls = [], set()
    for row in candidates:
        if row.get("url") and row["url"] not in urls:
            urls.add(row["url"])
            uniq.append(row)

    events, failures = [], []
    for row in uniq:
        try:
            _pdf, txt = _fetch_pdf(code, row, force=force, sleep=sleep)
            ev = parse_name_change_text(txt.read_text(encoding="utf-8", errors="ignore"), row.get("title"), _ann_day(row.get("date")), calendar)
            if ev is not None:
                ev["url"] = row.get("url")
                events.append(ev)
        except Exception as exc:  # noqa: BLE001
            failures.append({"url": row.get("url"), "title": clean_title(row.get("title")), "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
    events.sort(key=lambda e: (e["eff_date"], e["ann_date"]))
    out = {
        "code": code,
        "fetched_at": time.strftime("%F %T"),
        "n_name_query_rows": len(name_rows),
        "n_pdf_candidates": len(uniq),
        "n_events": len(events),
        "events": events,
        "failures": failures,
    }
    atomic_write_json(NAME_EVENTS / f"{code}.json", out)
    return out


def stage_fetch_name(args) -> dict:
    if args.symbols_file:
        codes = [ln.strip() for ln in Path(args.symbols_file).read_text(encoding="utf-8").splitlines() if ln.strip()]
    else:
        ins = pd.read_csv(INSTRUMENTS, sep="\t", header=None, names=["sym", "start", "end"], dtype=str)
        codes = sorted({s[-6:] for s in ins["sym"] if not _is_index_like(s)})
    codes = [c.zfill(6) for c in codes]
    if args.limit:
        codes = codes[: args.limit]
    todo = []
    for code in codes:
        obj = _load_name_events(code)
        if args.reparse_only or args.force or not obj or obj.get("failures"):
            todo.append(code)
    print(f"[fetch-name] 标的 {len(codes)} 只，待处理 {len(todo)} 只，workers={args.workers}", flush=True)
    org_map = load_org_map()
    calendar = load_calendar()
    done = {"ok": 0, "error": 0, "events": 0, "pdf_failures": 0}
    t0 = time.time()

    def work(code: str):
        try:
            return code, fetch_name_one(
                code,
                org_map,
                calendar,
                retries=args.retries,
                sleep=args.sleep,
                force=args.force,
                reparse_only=bool(args.reparse_only),
            )
        except Exception as exc:  # noqa: BLE001
            return code, {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        for i, (code, obj) in enumerate(ex.map(work, todo), 1):
            if obj.get("error"):
                done["error"] += 1
                print(f"[fetch-name][error] {code}: {obj['error']}", flush=True)
            else:
                done["ok"] += 1
                done["events"] += int(obj.get("n_events", 0))
                done["pdf_failures"] += len(obj.get("failures", []))
            if i % 50 == 0 or i == len(todo):
                el = time.time() - t0
                print(f"[fetch-name] {i}/{len(todo)} ok={done['ok']} err={done['error']} events={done['events']} pdf_fail={done['pdf_failures']} | {el:.0f}s", flush=True)
    summary = {"stage": "fetch-name", "n_codes": len(codes), "n_processed": len(todo), **done, "finished_at": time.strftime("%F %T")}
    atomic_write_json(EXT_ROOT / "run_summary_st_name_fetch.json", summary)
    return summary


def _intervals_for(codes, calendar) -> tuple[list[dict], list[str]]:
    rows, missing = [], []
    for code in codes:
        obj = _load_raw(code)
        if obj is None or obj.get("error"):
            missing.append(code)
            continue
        ev = events_from_announcements(obj["rows"], calendar)
        ev += _load_name_events(code).get("events", [])
        rows += build_intervals(code, ev)
    return rows, missing


def stage_validate(args) -> dict:
    calendar = load_calendar()
    active_ranges = load_active_ranges()
    dates = calendar[(calendar >= pd.Timestamp(PANEL_START)) & (calendar <= pd.Timestamp(PANEL_END))]
    gt = pd.read_csv(GT_ST, dtype=str)
    gt["symbol"] = gt["symbol"].astype(str).str.zfill(6)
    sz = sorted({c for c in gt["symbol"].unique() if c.startswith(("00", "30"))})
    have = [c for c in sz if _load_raw(c) is not None]
    if args.sample_n and len(have) > args.sample_n:
        have = sorted(pd.Series(have).sample(n=args.sample_n, random_state=20261214).tolist())
    pred_rows, missing = _intervals_for(have, calendar)
    m = day_level_metrics(pd.DataFrame(pred_rows), gt, have, dates, active_ranges=active_ranges)
    # 逐只 FP / FN（诊断用）
    per = []
    for c in have:
        mm = day_level_metrics(
            pd.DataFrame([r for r in pred_rows if r["symbol"] == c]),
            gt,
            [c],
            dates,
            active_ranges=active_ranges,
        )
        if mm["fp"] or mm["fn"]:
            per.append({"symbol": c, "fp": mm["fp"], "fn": mm["fn"]})
    per.sort(key=lambda x: -(x["fp"] + x["fn"]))
    out = {
        "stage": "validate",
        "generated_at": time.strftime("%F %T"),
        "n_sz_symbols_in_gt": len(sz),
        "n_with_raw": len(have),
        "n_with_name_events": sum(1 for c in have if _load_name_events(c).get("events")),
        "n_missing_raw": len(missing),
        "thresholds": {"precision": args.min_precision, "recall": args.min_recall},
        "metrics": m,
        "worst_symbols": per[:30],
        "pass": bool(m["precision"] >= args.min_precision and m["recall"] >= args.min_recall),
    }
    atomic_write_json(VALIDATION_JSON, out)
    print(json.dumps({k: out[k] for k in ("n_with_raw", "thresholds", "metrics", "pass")}, ensure_ascii=False, indent=1), flush=True)
    return out


def stage_consolidate(args) -> dict:
    calendar = load_calendar()
    ins = pd.read_csv(INSTRUMENTS, sep="\t", header=None, names=["sym", "start", "end"], dtype=str)
    all_codes = sorted({s[-6:] for s in ins["sym"] if not _is_index_like(s)})
    non_sz = [c for c in all_codes if not c.startswith(("00", "30"))]
    rows, missing = _intervals_for(non_sz, calendar)
    df = pd.DataFrame(rows, columns=["symbol", "start_date", "end_date", "name", "is_st", "source"])
    df.to_csv(OUT_TABLE, index=False, encoding="utf-8")
    covered = [c for c in non_sz if c not in set(missing)]
    pd.DataFrame({"symbol": covered, "source": SOURCE}).to_csv(COVERAGE_CSV, index=False, encoding="utf-8")
    # 期末状态与当前快照交叉核对（只披露，不 fail-closed：快照本身是「今天是不是 ST」）
    chk = {"n_checked": 0, "n_mismatch": 0, "examples": []}
    if NAMES_CURRENT.exists():
        cur = pd.read_csv(NAMES_CURRENT, dtype=str)
        cur["symbol"] = cur["symbol"].astype(str).str.zfill(6)
        last = pd.Timestamp(PANEL_END)
        state = {}
        for r in rows:
            if pd.Timestamp(r["start_date"]) <= last and (not r["end_date"] or pd.Timestamp(r["end_date"]) > last):
                state[r["symbol"]] = True
        for _, rec in cur.iterrows():
            c = rec["symbol"]
            if c in non_sz and c not in missing:
                chk["n_checked"] += 1
                if bool(state.get(c, False)) != (str(rec["is_st"]) == "True"):
                    chk["n_mismatch"] += 1
                    if len(chk["examples"]) < 15:
                        chk["examples"].append({"symbol": c, "reconstructed": bool(state.get(c, False)), "snapshot": rec["is_st"], "name": rec.get("name")})
    out = {
        "stage": "consolidate",
        "generated_at": time.strftime("%F %T"),
        "table": {"path": str(OUT_TABLE), "rows": int(len(df)), "n_symbols": int(df["symbol"].nunique()) if len(df) else 0, "md5": md5_file(OUT_TABLE), "source": SOURCE},
        "coverage": {"path": str(COVERAGE_CSV), "n_symbols": int(len(covered)), "md5": md5_file(COVERAGE_CSV), "note": "raw 抓取成功即视为已覆盖；无 ST 事件 ＝ 已知非 ST"},
        "n_non_sz_symbols": len(non_sz),
        "n_missing_or_error_raw": len(missing),
        "n_with_name_events": sum(1 for c in non_sz if _load_name_events(c).get("events")),
        "missing_examples": missing[:15],
        "end_state_crosscheck": chk,
    }
    atomic_write_json(MANIFEST_JSON, out)
    print(json.dumps(out, ensure_ascii=False, indent=1), flush=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="fetch", choices=["fetch", "fetch-name", "validate", "consolidate"])
    ap.add_argument("--symbols-file", default="", help="6 位代码清单；缺省 = cn_data instruments 全量")
    ap.add_argument("--workers", type=int, default=2, help="并发线程数（≤3，第三方限流自我保护；实测 3 线程 + 0.1s 间隔会触发 JSONDecodeError 限流）")
    ap.add_argument("--sleep", type=float, default=0.3, help="单线程两次请求之间的间隔秒")
    ap.add_argument("--retries", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0, help="只抓前 N 只（冒烟）")
    ap.add_argument("--force", action="store_true", help="已有 raw 也重抓")
    ap.add_argument("--reparse-only", action="store_true", help="复用简称查询 raw 与已下载附件，只按最新解析器重建事件")
    ap.add_argument("--sample-n", type=int, default=0, help="validate：只抽 N 只深市标的")
    ap.add_argument("--min-precision", type=float, default=0.97)
    ap.add_argument("--min-recall", type=float, default=0.95)
    args = ap.parse_args()
    EXT_ROOT.mkdir(parents=True, exist_ok=True)
    if args.stage == "fetch":
        stage_fetch(args)
        return 0
    if args.stage == "fetch-name":
        stage_fetch_name(args)
        return 0
    if args.stage == "validate":
        out = stage_validate(args)
        return 0 if out["pass"] else 1
    stage_consolidate(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
