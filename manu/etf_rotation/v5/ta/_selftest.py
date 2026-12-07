#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 3 · 模块自测（**服务器跑**：host 无 pandas）。

用法：
    python manu/etf_rotation/v5/ta/_selftest.py

产物落 <RESULTS_ROOT>/v5/stage3/_selftest/selftest_report.json（🔴 禁落 /tmp）。

覆盖：
  A 载荷：Top-8 × 5 维的形状与口径（含深市中性 0.5）＋ **无前视扰动反证**
  B 校验器行为矩阵：合法 / 越界 / 非法枚举 / 缺字段 / 散文 / 超长 / 日期错 / 多字段
     ＋ **手写判定 == jsonschema 标准判定**（旁路交叉校验）
  C 硬边界钳位：equity_cap → [0, 0.80]；rationale 截断（**都不降级**）
  D 安全降级：不合规输出 ⇒ 降级 + 目标权重一字不改
  E 一票否决与仓位上限真的落地（且 TA 不能放松规则层）
  F 确定性：同输入 ⇒ 逐字节相同
  G 盲段闸门：碰 2024+ 而没有 --blind-ack ⇒ 拒绝执行
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
from arms.score import score_arm  # noqa: E402
from ta.client import MockTaBackend  # noqa: E402
from ta.distill import build_payload  # noqa: E402
from ta.merge import merge_ta_into_targets  # noqa: E402
from ta.schema import TA_JSON_SCHEMA, jsonschema_crosscheck, validate_ta_json  # noqa: E402

OUT_DIR = C.V5_RESULTS_ROOT / "stage3" / "_selftest"

RESULTS: list = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name, ("|" + detail) if detail else ""), flush=True)


def _load_features() -> pd.DataFrame:
    feat = pd.read_csv(C.FEATURES_CSV, dtype={"code": str})
    feat["date"] = feat["date"].astype(str)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    feat = feat[feat["date"] < "2021-01-01"].copy()
    return feat


def _scores(feat: pd.DataFrame) -> dict:
    train = feat[(feat["date"] >= "2018-01-01") & (feat["date"] <= "2018-12-31")]
    sc = score_arm("arm3", feat, train)
    return {str(d): g[["code", "score", "score_raw"]].copy() for d, g in sc.groupby("date")}


def _good_json(date: str, cap: float = 0.5) -> dict:
    return {
        "asof_date": date,
        "market_regime": "trend",
        "equity_cap": cap,
        "defensive_allocation": "neutral",
        "veto_list": [],
        "rationale": "测试用裁决",
    }


def main() -> int:
    feat = _load_features()
    smaps = _scores(feat)
    dates = sorted(d for d in smaps if d >= "2019-01-01")
    d0 = dates[0]
    d1 = dates[1]
    st = {"breadth": 0.44, "dispersion": 0.12, "dispersion_threshold": 0.2, "low_snr": False, "equity_cap": 0.8, "hold_buffer": 2, "pool_size": 25}

    # ---------- A 载荷 ----------
    payload = build_payload(feat, smaps, d0, market_state=st)
    check("A1 payload 形状", payload["asof_date"] == d0 and payload["dims"] == list(C.TA_FEATURE_DIMS) and payload["n_candidates"] <= int(C.TA_TOP_K), "n_candidates=%d dims=%s" % (payload["n_candidates"], payload["dims"]))
    check("A2 每个候选恰好 5 维 + 上下文字段", all(len(c["dims"]) == len(C.TA_FEATURE_DIMS) for c in payload["candidates"]) and all(set(C.TA_CONTEXT_FIELDS).issubset(set(c["context"])) for c in payload["candidates"]))
    check("A3 维度键与 config 一致", all(set(c["dims"].keys()) == set(C.TA_FEATURE_DIMS) for c in payload["candidates"]))
    sz = [c for c in payload["candidates"] if str(c["code"]).startswith("159")]
    if sz:
        vals = {round(float(c["dims"]["flow"]), 6) for c in sz}
        check("A4 深市 flow 维 = 中性 0.5", vals == {round(float(C.RANK_NEUTRAL_FILL), 6)}, "codes=%s flow=%s" % ([c["code"] for c in sz], sorted(vals)))
    else:
        check("A4 深市 flow 维 = 中性 0.5", True, "跳过：该日 Top-%d 里没有深市代码" % int(C.TA_TOP_K))
    p1 = build_payload(feat, smaps, d1, market_state=st)
    rd = [float(c["dims"]["rank_delta"]) for c in p1["candidates"]]
    check("A5 上期排名变化 ∈ [0,1]", all(0.0 <= x <= 1.0 for x in rd), "n=%d min=%.4f max=%.4f" % (len(rd), min(rd), max(rd)))

    # ---------- A6 无前视扰动反证（特征层）----------
    feat2 = feat.copy()
    num_cols = [c for c in feat2.columns if pd.api.types.is_numeric_dtype(feat2[c])]
    mask = feat2["date"] > d0
    feat2.loc[mask, num_cols] = feat2.loc[mask, num_cols] * 1.10
    payload_b = build_payload(feat2, smaps, d0, market_state=st)
    same = json.dumps(payload, ensure_ascii=False, sort_keys=True) == json.dumps(payload_b, ensure_ascii=False, sort_keys=True)
    check("A6 无前视扰动反证（改信号日之后的特征 ⇒ 当日 payload 逐字节不变）", same)

    # ---------- B 校验器行为矩阵 ----------
    cand_codes = [c["code"] for c in payload["candidates"]]
    cases = []
    cases.append(("valid", json.dumps(_good_json(d0)), "ok"))
    cases.append(("over_cap", json.dumps(_good_json(d0, 0.95)), "clamped"))
    cases.append(("negative_cap", json.dumps(_good_json(d0, -0.1)), "clamped"))
    bad_enum = _good_json(d0)
    bad_enum["market_regime"] = "unknown"
    cases.append(("bad_enum", json.dumps(bad_enum), "degraded"))
    missing = _good_json(d0)
    missing.pop("rationale")
    cases.append(("missing_field", json.dumps(missing), "degraded"))
    cases.append(("prose", "综合来看建议权益仓位 48% 左右，512880 暂时观望。", "degraded"))
    cases.append(("not_json", "{这不是 JSON", "degraded"))
    cases.append(("empty", "", "degraded"))
    long_rat = _good_json(d0)
    long_rat["rationale"] = "长" * 200
    cases.append(("long_rationale", json.dumps(long_rat), "truncated"))
    bad_date = _good_json(d0)
    bad_date["asof_date"] = "1999-01-01"
    cases.append(("bad_asof_date", json.dumps(bad_date), "degraded"))
    extra = _good_json(d0)
    extra["unknown_field"] = 1
    cases.append(("extra_field", json.dumps(extra), "degraded"))
    veto_bad = _good_json(d0)
    veto_bad["veto_list"] = [{"code": "999999", "reason_type": "POLICY_RISK", "summary": "非候选代码"}]
    cases.append(("veto_non_candidate", json.dumps(veto_bad), "dropped"))
    veto_ok = _good_json(d0)
    veto_ok["veto_list"] = [{"code": cand_codes[0], "reason_type": "POLICY_RISK", "summary": "政策风险"}]
    cases.append(("veto_candidate", json.dumps(veto_ok), "ok"))

    matrix = []
    xcheck_ok = True
    for name, raw, expect in cases:
        dec = validate_ta_json(raw, signal_date=d0, candidate_codes=cand_codes)
        if dec.degraded:
            got = "degraded"
        elif dec.equity_cap_clamped:
            got = "clamped"
        elif dec.rationale_truncated:
            got = "truncated"
        elif len(dec.veto_codes) == 0 and "veto_non_candidate" == name:
            got = "dropped"
        else:
            got = "ok"
        row = {"case": name, "expect": expect, "got": got, "degraded": dec.degraded, "degrade_reason": dec.degrade_reason, "equity_cap": dec.equity_cap, "equity_cap_raw": dec.equity_cap_raw, "rationale_len": len(dec.rationale), "warnings": dec.warnings}
        # 旁路交叉校验：手写判定 vs jsonschema 标准判定
        try:
            doc = json.loads(raw)
        except Exception:
            doc = None
        if doc is not None:
            jerr = jsonschema_crosscheck(doc)
            mine = (dec.degrade_reason or "").startswith("JSON Schema 校验失败")
            row["jsonschema_invalid"] = bool(jerr)
            row["handwritten_invalid"] = bool(mine)
            if bool(jerr) != bool(mine):
                xcheck_ok = False
                row["crosscheck_mismatch"] = True
        matrix.append(row)
        check("B:%s ⇒ %s" % (name, expect), got == expect, "got=%s reason=%s" % (got, dec.degrade_reason[:60]))
    check("B* 手写判定 == jsonschema 标准判定（旁路交叉校验）", xcheck_ok)

    # ---------- C 硬边界钳位 ----------
    dec = validate_ta_json(json.dumps(_good_json(d0, 0.95)), signal_date=d0, candidate_codes=cand_codes)
    check("C1 equity_cap 0.95 ⇒ 钳到 0.80 且不降级", (not dec.degraded) and abs(dec.equity_cap - float(C.TA_EQUITY_CAP_MAX)) < 1e-12 and dec.equity_cap_clamped)
    dec = validate_ta_json(json.dumps(_good_json(d0, -0.1)), signal_date=d0, candidate_codes=cand_codes)
    check("C2 equity_cap -0.1 ⇒ 钳到 0.00 且不降级", (not dec.degraded) and abs(dec.equity_cap - float(C.TA_EQUITY_CAP_MIN)) < 1e-12)
    dec = validate_ta_json(json.dumps(long_rat), signal_date=d0, candidate_codes=cand_codes)
    check("C3 rationale 超长 ⇒ 截断到 %d 字且不降级" % int(C.TA_RATIONALE_MAX_CHARS), (not dec.degraded) and dec.rationale_truncated and len(dec.rationale) == int(C.TA_RATIONALE_MAX_CHARS))

    # ---------- D 降级 ----------
    tgt = pd.DataFrame([{"signal_date": d0, "code": cand_codes[0], "weight": 0.4}, {"signal_date": d0, "code": cand_codes[1] if len(cand_codes) > 1 else cand_codes[0], "weight": 0.4}])
    dec_bad = validate_ta_json("这不是 JSON，是散文。", signal_date=d0, candidate_codes=cand_codes)
    mr = merge_ta_into_targets(tgt, dec_bad, rules_cap=0.8, signal_date=d0)
    same = tgt.reset_index(drop=True).equals(mr.targets.reset_index(drop=True))
    check("D1 TA 降级 ⇒ 目标权重一字不改", mr.degraded and same and mr.degrade_reason)

    # ---------- E 一票否决与仓位上限 ----------
    veto_doc = _good_json(d0, 0.5)
    veto_doc["veto_list"] = [{"code": cand_codes[0], "reason_type": "POLICY_RISK", "summary": "政策风险"}]
    dec = validate_ta_json(json.dumps(veto_doc), signal_date=d0, candidate_codes=cand_codes)
    mr = merge_ta_into_targets(tgt, dec, rules_cap=0.8, signal_date=d0)
    left = cand_codes[0] in set(mr.targets["code"].astype(str))
    tot = float(mr.targets["weight"].sum())
    check("E1 一票否决落地（被否决代码不在目标权重里）", (not left) and mr.vetoed_codes == [cand_codes[0]])
    check("E2 TA equity_cap 压仓生效（总权重 ≤ 0.5）", tot <= 0.5 + 1e-9, "total=%.6f" % tot)
    dec_hi = validate_ta_json(json.dumps(_good_json(d0, 0.8)), signal_date=d0, candidate_codes=cand_codes)
    mr_hi = merge_ta_into_targets(tgt, dec_hi, rules_cap=0.2, signal_date=d0)
    check("E3 TA 不能放松规则层上限（rules 0.2 ⇒ final 0.2）", abs(mr_hi.final_cap - 0.2) < 1e-12 and float(mr_hi.targets["weight"].sum()) <= 0.2 + 1e-9)
    # 🔴 E4 回归守卫：**避险资产停泊的权重不受 equity_cap 约束**
    #    （规则层 LOW_SNR：equity_cap=0.20 但总权重 0.80 = 0.20 权益 + 0.60 避险）
    eq_code = cand_codes[0]
    def_code = cand_codes[-1]
    tgt2 = pd.DataFrame([{"signal_date": d0, "code": eq_code, "weight": 0.2}, {"signal_date": d0, "code": def_code, "weight": 0.6}])
    mr2 = merge_ta_into_targets(tgt2, dec_hi, rules_cap=0.2, signal_date=d0, equity_codes={eq_code})
    check("E4 避险停泊权重不受 equity_cap 约束（总权重 0.8 > cap 0.2 合法）", abs(mr2.total_weight_after - 0.8) < 1e-9 and abs(mr2.equity_weight_after - 0.2) < 1e-9 and abs(mr2.final_cap - 0.2) < 1e-12, "total=%.4f equity=%.4f cap=%.4f" % (mr2.total_weight_after, mr2.equity_weight_after, mr2.final_cap))

    # ---------- F 确定性 ----------
    backend = MockTaBackend(mode="valid")
    o1 = backend.call(payload)
    o2 = backend.call(payload)
    check("F1 mock 后端确定性（同输入 ⇒ 逐字节相同）", o1 == o2)
    p_a = build_payload(feat, smaps, d0, market_state=st)
    p_b = build_payload(feat, smaps, d0, market_state=st)
    check("F2 蒸馏确定性", json.dumps(p_a, sort_keys=True, default=str) == json.dumps(p_b, sort_keys=True, default=str))

    # ---------- G 盲段闸门 ----------
    from ta.rehearse import run_rehearsal  # noqa: E402
    blocked = False
    try:
        run_rehearsal(window="%s:%s" % (C.BLIND_SEGMENT_START, C.BLIND_SEGMENT_END))
    except SystemExit:
        blocked = True
    check("G1 碰盲段而无 --blind-ack ⇒ 拒绝执行", blocked)

    n_fail = len([r for r in RESULTS if not r["ok"]])
    report = {"total": len(RESULTS), "passed": len(RESULTS) - n_fail, "failed": n_fail, "results": RESULTS, "behavior_matrix": matrix, "schema": TA_JSON_SCHEMA}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with (OUT_DIR / "selftest_report.json").open("w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2, default=str)
    print("\n[selftest] 总计：%d 项，PASS %d / FAIL %d" % (len(RESULTS), len(RESULTS) - n_fail, n_fail))
    print("[selftest] 报告落盘：%s" % (OUT_DIR / "selftest_report.json"))
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
