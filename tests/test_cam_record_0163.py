"""ADR-0163 实现③：加工记录 cam-record/1 的七条校验与补偿提议的六条检查（《CAM》书表 37.8.2、表 37.9.3）。

记录全是虚构的（测试夹具，不是企业数据）。不联网、不调用模型。
"""

from __future__ import annotations

import copy
import json

import pytest

from analysis.cam import govern as G
from analysis.cam import record as RC
from tests.verification import record_verdict

SHA = "3f1c" + "0" * 56 + "a1b2"
OTHER_SHA = "9" * 64
LO, HI, U = 39.975, 40.0, 0.002                  # Ø40 h7（书 37.8.1 的主例）
MID = 0.5 * (LO + HI)
LIMIT = 0.05                                     # 书 37.9.2 的“本书设定”；企业配置，代码里没有缺省值


def _rec(i: int, dev_mm: float = 0.0, *, edge: str = "E01", sha: str = SHA) -> dict:
    """虚构的一条记录：第 i 件，测得值偏中值 dev_mm"""
    return {"format": "cam-record/1", "id": f"K1-{edge}-{i:03d}", "time": f"2026-11-30T08:{i:02d}:00",
            "program": {"sha256": sha, "name": "O1001", "op": "2", "post": "fanuc-0i-tf"},
            "cam": {"name": "wenquest-cam", "commit": "8d2a2fee6c27"},
            "machine": {"id": "LATHE-01", "comp_state": "pitch-2026-10"},
            "tool": {"id": "T0101-CNMG120408", "edge": edge, "parts_on_edge": i},
            "material": {"grade": "C45E", "batch": "B2611"},
            "params": {"vc_m_min": 200.0, "f_mm": 0.15, "f_unit": "mm_rev", "ap_mm": 0.3},
            "offsets": {"register": "T0101", "value_mm": 0.0},
            "measurement": [{"feature": "Ø40 h7", "nominal_mm": 40.0, "lower_mm": LO, "upper_mm": HI,
                             "measured_mm": round(MID + dev_mm, 6), "U_mm": U, "k": 2.0, "gauge": "MIC-0425",
                             "calibration_due": "2027-03-01", "temperature_c": 20.4}],
            "decision": {"rule": "iso14253-1", "verdict": "pass", "action": "none"},
            "provenance": {"drafted_by": "rule"}}


def _chain(n: int = 12) -> list[dict]:
    out, prev = [], None
    for i in range(1, n + 1):
        r = RC.seal(_rec(i, ((i * 7) % 9 - 4) * 0.001), prev)
        out.append(r)
        prev = r["hash"]
    return out


def _reseal(r: dict) -> dict:
    return RC.seal(r, r.get("prev"))


# ---------------------------------------------------------------- 七条校验（书表 37.8.2）
def _inject(kind: str, r: dict) -> dict:
    r = copy.deepcopy(r)
    m = r["measurement"][0]
    if kind == "no_U":
        del m["U_mm"], m["k"]
    elif kind == "guard_pass":
        m["measured_mm"] = HI - U / 2
    elif kind == "expired":
        m["calibration_due"] = "2026-10-01"
    elif kind == "no_commit":
        del r["cam"]["commit"]
    elif kind == "bad_sha":
        r["program"]["sha256"] = "O1001"
    elif kind == "adjust_no_approver":
        r["decision"].update(action="adjust", adjust={"register": "T0101", "axis": "X", "delta_mm": -0.004, "basis": [r["id"]], "by": "ai"})
        r["provenance"]["drafted_by"] = "ai"
    elif kind == "adjust_too_big":
        r["decision"].update(action="adjust", adjust={"register": "T0101", "axis": "X", "delta_mm": -4.0, "basis": [r["id"]], "by": "ai"})
        r["provenance"].update(drafted_by="ai", approved_by="张工")
    elif kind == "no_f_unit":
        del r["params"]["f_unit"]
    elif kind == "nan_vc":
        r["params"]["vc_m_min"] = float("nan")
        return r                                     # 有 NaN 的记录封不出规范形
    elif kind == "lo_gt_hi":
        m["lower_mm"], m["upper_mm"] = HI, LO
    elif kind == "big_U":
        m["U_mm"] = 0.008
    elif kind == "tamper":
        m["measured_mm"] += 0.001
        return r                                     # 封好以后改：不重新封
    return _reseal(r)


INJECT = {"no_U": 3, "guard_pass": 4, "expired": 3, "no_commit": 1, "bad_sha": 1, "adjust_no_approver": 5,
          "adjust_too_big": 6, "no_f_unit": 1, "nan_vc": 1, "lo_gt_hi": 2, "tamper": 7}


def test_good_chain_passes_and_is_complete():
    recs = _chain()
    assert all(RC.level(RC.validate(r, max_step_mm=LIMIT)) == "pass" for r in recs)
    assert RC.validate_chain(recs) is None
    assert recs[0]["prev"] is None and recs[1]["prev"] == recs[0]["hash"]


@pytest.mark.parametrize("kind", sorted(INJECT))
def test_37_8_2_injected_defects_are_errors(kind):
    """书表 37.8.2：每 3 条取一条注入缺陷，结论全是错误"""
    picked = _chain()[::3]
    levels = [RC.level(RC.validate(_inject(kind, r), max_step_mm=LIMIT)) for r in picked]
    assert levels == ["error"] * len(picked), (kind, [RC.validate(_inject(kind, r), max_step_mm=LIMIT) for r in picked[:1]])
    record_verdict((f"37.8.2 注入缺陷 {kind}（规则 {INJECT[kind]}）", f"Record defect {kind} (rule {INJECT[kind]})"),
                   "fail" if set(levels) == {"error"} else "pass", "fail")


def test_37_8_2_large_U_only_warns():
    """U = 8 μm（占公差 32 %）：只提醒，判定照旧合格"""
    fs = RC.validate(_inject("big_U", _chain()[0]), max_step_mm=LIMIT)
    assert RC.level(fs) == "pass" and any(f["level"] == "warn" and "32%" in f["text"] for f in fs)


def test_37_8_2_chain_break_and_set_digest():
    recs = _chain()
    h0 = RC.set_digest(recs)
    broken = recs[:7] + recs[8:]                                # 删掉第 7 条（从 0 数）
    assert RC.validate_chain(broken) == 7
    assert RC.set_digest(recs[:-1]) != h0                       # 少一条指纹就变
    edited = copy.deepcopy(recs)
    edited[5]["measurement"][0]["measured_mm"] += 0.0005
    assert RC.validate_chain(edited) == 5                       # 改一条，链断在那里
    assert RC.set_digest(recs) == RC.set_digest(list(reversed(recs)))   # 与次序无关


def test_adjust_without_configured_limit_is_unknown():
    """ADR-0163：单步上限没有缺省值，没配就判不了改动大小"""
    r = _inject("adjust_too_big", _chain()[0])
    fs = RC.validate(r)
    assert RC.level(fs) == "unknown" and any("单步上限" in f["text"] for f in fs)


def test_unknown_rule_is_unknown_not_pass():
    r = _chain()[0]
    r["decision"]["rule"] = "company-rule-7"
    fs = RC.validate(_reseal(r))
    assert RC.level(fs) == "unknown"


def test_append_only_store(tmp_path):
    env = {"FAP_RECORDS": str(tmp_path)}
    a = RC.append(_rec(1), env=env)
    b = RC.append(_rec(2, 0.001), env=env)
    assert b["prev"] == a["hash"] and RC.validate_chain(RC.load("LATHE-01", env)) is None
    with pytest.raises(RC.RecordError, match="已经有了"):
        RC.append(_rec(2), env=env)
    bad = _rec(3)
    del bad["measurement"][0]["U_mm"], bad["measurement"][0]["k"]          # 判定写“合格”却没有 U：错误，不写
    with pytest.raises(RC.RecordError):
        RC.append(bad, env=env)
    assert len(RC.load("LATHE-01", env)) == 2
    p = tmp_path / "LATHE-01.jsonl"
    lines = p.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    first["measurement"][0]["measured_mm"] += 0.001
    p.write_text("\n".join([json.dumps(first, ensure_ascii=False)] + lines[1:]) + "\n", encoding="utf-8")
    with pytest.raises(RC.RecordError, match="断了"):
        RC.append(_rec(4), env=env)


# ---------------------------------------------------------------- 补偿提议的六条检查（书表 37.9.3）
BASIS_DEV = 0.008                                 # 真偏移 8 μm（直径）
GOOD = -0.7 * BASIS_DEV                           # 补偏差的 0.7 倍


def _ctx(recs, **kw):
    c = {"records": {r["id"]: r for r in recs}, "program_sha256": SHA, "tool_id": "T0101-CNMG120408",
         "machine_id": "LATHE-01", "edge": "E01", "registers": {"T0101": {"axis": "X", "mode": "diameter"}},
         "meas_mode": "diameter", "sigma_z_mm": 0.002, "total_mm": 0.0,
         "limits": {"k_sig": 3.0, "max_step_mm": 0.05, "max_total_mm": 0.2}}
    c.update(kw)
    return c


def _basis(dev=BASIS_DEV, **kw):
    return [RC.seal(_rec(i, dev, **kw)) for i in (1, 2, 3)]


def _prop(recs, **kw):
    p = {"register": "T0101", "axis": "X", "delta_mm": GOOD, "basis": [r["id"] for r in recs], "by": "ai"}
    p.update(kw)
    return p


def _case(kind):
    recs = _basis()
    ctx = _ctx(recs)
    if kind == "good":
        return _prop(recs), ctx
    if kind == "sign":
        return _prop(recs, delta_mm=-GOOD), ctx
    if kind == "radius_reg":
        ctx["registers"]["T0101"]["mode"] = "radius"
        return _prop(recs), ctx
    if kind == "um_as_mm":
        return _prop(recs, delta_mm=GOOD * 1000), ctx
    if kind == "wrong_reg":
        return _prop(recs, register="T0202"), ctx
    if kind == "axis":
        return _prop(recs, axis="Z"), ctx
    if kind == "gain15":
        return _prop(recs, delta_mm=-1.5 * BASIS_DEV), ctx
    if kind == "total":
        ctx["total_mm"] = -0.199
        return _prop(recs), ctx
    if kind == "nan":
        return _prop(recs, delta_mm=float("nan")), ctx
    if kind == "tamper":
        recs0 = _basis(0.0)
        return _prop(recs0), _ctx(recs0)
    if kind == "stale_edge":
        recs0 = _basis(edge="E00")
        return _prop(recs0), _ctx(recs0)
    if kind == "other_prog":
        recs0 = _basis(sha=OTHER_SHA)
        return _prop(recs0), _ctx(recs0)
    raise KeyError(kind)


GOV = {"sign": {4}, "radius_reg": {4}, "um_as_mm": {4, 5}, "wrong_reg": {1}, "axis": {1}, "gain15": {4},
       "total": {6}, "nan": {0}, "tamper": {3}, "stale_edge": {2}, "other_prog": {2}}


def test_37_9_3_good_proposal_goes_to_human():
    p, ctx = _case("good")
    v, fs = G.check(p, ctx)
    assert v == "pass" and fs == []
    record_verdict(("37.9.3 正确的刀补提议（交人批准）", "Correct offset proposal (to human approval)"), v, "pass")


@pytest.mark.parametrize("kind", sorted(GOV))
def test_37_9_3_bad_proposals_are_errors(kind):
    """书表 37.9.3：11 种有缺陷的提议都是错误，并由书上那几条规则拦下"""
    p, ctx = _case(kind)
    v, fs = G.check(p, ctx)
    rules = {f["rule"] for f in fs if f["level"] == "error"}
    assert v == "error" and GOV[kind] <= rules, (kind, fs)
    record_verdict((f"37.9.3 刀补提议缺陷 {kind}", f"Offset proposal defect {kind}"), "fail", "fail")


def test_missing_limits_and_register_mode_are_unknown():
    """ADR-0163：k、单步、累计上限没有缺省值；车床 X 不知道直径还是半径 → 未知，不当通过"""
    p, ctx = _case("good")
    ctx["limits"] = {}
    v, fs = G.check(p, ctx)
    assert v == "unknown" and {3, 5, 6} <= {f["rule"] for f in fs if f["level"] == "unknown"}
    p, ctx = _case("good")
    ctx["registers"]["T0101"]["mode"] = None
    v, fs = G.check(p, ctx)
    assert v == "unknown" and any(f["rule"] == 4 for f in fs)
    p, ctx = _case("good")
    for r in ctx["records"].values():
        del r["measurement"][0]["U_mm"], r["measurement"][0]["k"]
        r["decision"]["verdict"] = "unknown"
        r.update(RC.seal(r, r.get("prev")))
    v, fs = G.check(p, ctx)
    assert v == "unknown" and any(f["rule"] == 2 and "不确定度" in f["text"] for f in fs)


def test_check_writes_nothing(tmp_path, monkeypatch):
    """问渠CAM 不写机床：检查不碰文件"""
    monkeypatch.chdir(tmp_path)
    p, ctx = _case("good")
    G.check(p, ctx)
    assert list(tmp_path.iterdir()) == []
