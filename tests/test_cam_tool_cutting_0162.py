"""ADR-0162 实现①：刀具库切削参数分工况（T1）、参考切宽与切屑变薄（T2）、切深下限（T3）；P1-H 选刀与参数。
标准题的数取自 CAM 书稿（cam-ai-textbook）：附录 F.32.3（铣槽、切深下限、组合、精车 Ra、切屑变薄）、F.16.3（残料清角），
以及 results/ch32/ex32_9_wq_issues.json、ex32_1_catalog.json、results/ch16/ex16_8_wq_issues.json 的值。"""

from __future__ import annotations

import copy
import math

import pytest

from analysis import cam
from analysis.cam import roughness as RG
from analysis.cam import tools as TL
from assist import cam_process as CP
from tests.verification import record, record_verdict

ZCC = TL.load(TL.BUILTIN / "zcc-ct.json")
TG = TL.load(TL.BUILTIN / "tungaloy.json")
MILL = {"mode": "mill", "machine": "EX-VMC", "kienzle": "C45E", "stock": {"box": [0, 0, 100, 60], "height": 40},
        "features": [{"type": "slot", "a": [10, 30], "b": [90, 30], "width": 10, "depth": 5},
                     {"type": "pocket", "rect": [20, 15, 80, 45], "corner_r": 6, "depth": 8},
                     {"type": "contour", "rect": [0.5, 0.5, 99.5, 59.5], "depth": 10}]}
TURN = {"mode": "turn", "machine": "HAAS-ST-10", "segments": [[60, 80], [72, 60]], "chamfer_mm": 1, "kienzle": "C45E"}


def _rng(lo, hi):
    return {"min": lo, "max": hi}


def _em(**kw):
    t = {"id": "EMX", "number": 1, "kind": "flat_endmill", "diameter_mm": 10.0, "flutes": 4, "source": {"kind": "example", "ref": "测试"}}
    t.update(kw)
    return t


def _lib(*tools):
    return {"format": "cam-tool/1", "name": "t", "tools": list(tools)}


def _strip_slot(lib):
    """把铣槽条目拿掉：模拟 ADR-0162 以前的刀具库（没有 operation）"""
    out = copy.deepcopy(lib)
    for t in out["tools"]:
        if t.get("cutting"):
            t["cutting"] = [{k: v for k, v in c.items() if k not in ("operation", "ref_ae_mm")} for c in t["cutting"] if c.get("operation") != "slot"]
    return out


# ---------------------------------------------------------------- T1 选条目
def test_cutting_for_picks_by_operation_and_never_borrows_side_for_slot():
    side = {"iso_group": "P", "operation": "side", "vc_m_min": _rng(100, 120), "fz_mm": _rng(0.03, 0.05)}
    slot = {"iso_group": "P", "operation": "slot", "vc_m_min": _rng(50, 60), "fz_mm": _rng(0.02, 0.03)}
    old = {"iso_group": "P", "vc_m_min": _rng(100, 120), "fz_mm": _rng(0.03, 0.05)}
    gen = {"iso_group": "P", "operation": "general", "vc_m_min": _rng(1, 2), "fz_mm": _rng(0.1, 0.2)}
    t = _em(cutting=[side, slot])
    assert TL.cutting_for(t, "P", "slot") is slot and TL.cutting_for(t, "P", "side") is side and TL.cutting_for(t, "P") is side
    # 老条目（没写工况）：侧铣类照用，铣槽、面铣不用
    t = _em(cutting=[old])
    assert TL.cutting_for(t, "P") is old and TL.cutting_for(t, "P", "side") is old
    assert TL.cutting_for(t, "P", "slot") is None and TL.cutting_for(t, "P", "face") is None
    # general 条目所有工况都可用；车刀、钻头的条目都当 general
    assert TL.cutting_for(_em(cutting=[gen]), "P", "slot") is gen
    drill = {"id": "D", "number": 2, "kind": "drill", "diameter_mm": 6, "source": {"kind": "example", "ref": "x"}, "cutting": [old]}
    assert TL.cutting_for(drill, "P") is old and TL.cutting_for(drill, "P", "slot") is old
    assert TL.cutting_for(t, "M") is None


def test_check_cutting_slot_without_slot_entry_is_unknown_not_side_values():
    t = _em(cutting=[{"iso_group": "P", "vc_m_min": _rng(100, 160), "fz_mm": _rng(0.03, 0.06), "ap_max_mm": 15.0, "ae_max_mm": 2.5}])
    side = TL.check_cutting(t, "P", vc=130.0, operation="side")
    assert TL.verdict(side) == "pass"
    slot = TL.check_cutting(t, "P", vc=130.0, operation="slot")       # 侧铣的点在范围内，但铣槽不借用
    assert TL.verdict(slot) == "unknown" and "不借用" in slot[0]["text"] and "铣槽" in slot[0]["text"]


def test_load_rejects_duplicate_operation_and_ap_min_above_ap_max(tmp_path):
    c = {"iso_group": "P", "operation": "side", "vc_m_min": _rng(1, 2), "fz_mm": _rng(0.01, 0.02)}
    with pytest.raises(TL.ToolError, match="两条样本参数"):
        TL.check(_lib(_em(cutting=[c, copy.deepcopy(c)])))
    TL.check(_lib(_em(cutting=[c, {**c, "operation": "slot"}])))           # 工况不同可以并存
    with pytest.raises(TL.ToolError, match="ap_min_mm"):
        TL.check(_lib(_em(cutting=[{**c, "ap_min_mm": 5.0, "ap_max_mm": 3.0}])))
    assert any("ap_min_mm" in e for e in TL.engineering_errors(_lib(_em(cutting=[{**c, "ap_min_mm": 5.0, "ap_max_mm": 3.0}]))))
    with pytest.raises(TL.ToolError):
        TL.save(_lib(_em(cutting=[c, copy.deepcopy(c)])), tmp_path / "x.json")


# ---------------------------------------------------------------- 入库：株洲钻石铣槽条目（样本注 1）
def test_zcc_flat_endmills_have_slot_entries_from_note_1_and_balls_do_not():
    t = TL.get(ZCC, "GM-2E-D10.0")
    side, slot = TL.cutting_for(t, "P", "side"), TL.cutting_for(t, "P", "slot")
    assert side["operation"] == "side" and side["ref_ae_mm"] == side["ae_max_mm"] == pytest.approx(1.0)
    n_lo, n_hi = 1000 * slot["vc_m_min"]["min"] / (math.pi * 10), 1000 * slot["vc_m_min"]["max"] / (math.pi * 10)
    assert (n_lo, n_hi) == (pytest.approx(2100, abs=0.5), pytest.approx(2940, abs=0.5))        # 书 F.32.3：S 2100–2940
    # F = fz·Z·n：下限 0.4·485 = 194、上限 0.6·485 = 291（书：F 194–291），n 与 F 的组合取两端
    assert slot["fz_mm"]["min"] * 2 * n_hi == pytest.approx(194, abs=0.5) and slot["fz_mm"]["max"] * 2 * n_lo == pytest.approx(291, abs=0.5)
    assert slot["ap_max_mm"] == pytest.approx(3.0) and slot["ae_max_mm"] == slot["ref_ae_mm"] == pytest.approx(10.0)    # 铣槽 ap ≤ 0.3D（D ≥ 3）
    assert TL.cutting_for(TL.get(ZCC, "GM-2E-D2.0"), "P", "slot")["ap_max_mm"] == pytest.approx(0.3)                   # 0.15D（D < 3）
    assert "B500" in t["source"]["page"] and "注 1" in t["source"]["page"]
    record(("GM-2E Ø10 铣槽转速下限 S（r/min）", "GM-2E Ø10 slot spindle speed, lower limit (r/min)"), n_lo, 2100.0, tol=1e-3,
           unit="r/min", formula="样本 B500：n = 4200 × 50% / catalogue B500: n = 4200 × 50 %")
    record(("GM-2E Ø10 铣槽转速上限 S（r/min）", "GM-2E Ø10 slot spindle speed, upper limit (r/min)"), n_hi, 2940.0, tol=1e-3,
           unit="r/min", formula="样本 B500：n = 4200 × 70% / catalogue B500: n = 4200 × 70 %")
    ball = next(x for x in ZCC["tools"] if x["kind"] == "ball_endmill" and x.get("cutting"))
    assert TL.cutting_for(ball, "P", "slot") is None                                              # 球头页没有铣槽注：不推
    for tid in ("GM-2E-D10.0", "GM-3E-D6.0", "GM-4E-D10.0", "GM-4E-D10.0-G"):
        x = TL.get(ZCC, tid)
        assert {c["iso_group"] for c in x["cutting"] if c.get("operation") == "slot"} == {"K", "P", "M"}


def test_tungaloy_turning_inserts_carry_ap_min():
    tm = TL.get(TG, "TG-CNMG090408E-TM")
    c = TL.cutting_for(tm, "P")
    assert (c["ap_min_mm"], c["ap_max_mm"]) == (1.0, 3.0)                              # 样本 TM：ap 1–3
    rows = [{"breaker": "XX", "grade": "T9215", "ap": (0.5, 3.0), "f": (0.1, 0.2), "vc": [(1, 2), (3, 4), (5, 6)]},
            {"breaker": "XX", "grade": "T9225", "ap": (1.0, 2.0), "f": (0.1, 0.3), "vc": [(1, 2), (3, 5), (5, 6)]}]
    import ingest.cam_tungaloy as ING

    e = ING.cutting_table(rows)["XX"]["P"]
    assert (e["ap_min"], e["ap_max"]) == (1.0, 2.0)                                      # 各材质交集（书 32 章④）：下限取最大、上限取最小
    assert (e["vc"], e["f"], e["grades"]) == ([3, 4], [0.1, 0.2], ["T9215", "T9225"])


# ---------------------------------------------------------------- 32-①：铣槽用铣槽条目；没有就待确认
def test_32_1_slot_uses_slot_entry_and_missing_entry_is_unknown():
    d = CP.draft(MILL, "P", lib=ZCC)
    f1 = {c["id"]: c for c in d["card"]}["f1"]
    t = TL.get(ZCC, f1["tool"])
    assert t["diameter_mm"] == 10.0 and f1["status"] == "pass"
    n = 1000 * f1["params"]["vc"] / (math.pi * 10)
    F = f1["params"]["fz"] * t["flutes"] * n
    assert 2100 <= n <= 2940 and 194 <= F <= 291                                         # 书的验证题：本例槽改用铣槽条目后 S、F 的范围
    record_verdict(("铣槽 S 在样本铣槽范围 2100–2940 内", "Slot S within the catalogue slot range 2100–2940"),
                   "pass" if 2100 <= n <= 2940 else "fail", "pass")
    record_verdict(("铣槽 F 在样本铣槽范围 194–291 内", "Slot F within the catalogue slot range 194–291"),
                   "pass" if 194 <= F <= 291 else "fail", "pass")
    assert f1["params"]["ap"] <= 3.0
    # 没有铣槽条目的库（ADR-0162 以前的）：待确认，用教学示意值，不取侧铣的 S4198 / F484
    old = CP.draft(MILL, "P", lib=_strip_slot(ZCC))
    g1 = {c["id"]: c for c in old["card"]}["f1"]
    assert g1["status"] == "unknown" and g1["params"] == CP.TEACH["slot"]
    assert any("铣槽" in n_ and "不借用" in n_ and "待确认" in n_ for n_ in old["notes"])
    record_verdict(("库里没有铣槽条目：铣槽报待确认，不取侧铣的点", "No slot entry in the library: slotting is to be confirmed, side-milling values are not borrowed"),
                   g1["status"] if g1["status"] == "unknown" else "pass", "unknown")
    # 型腔、外轮廓照旧用侧铣的点
    assert {c["id"]: c for c in old["card"]}["f2"]["status"] == "pass"


def test_32_1_old_example_library_slot_goes_from_pass_to_unknown():
    lib = TL.load()                                                                       # 示例库：EM10 的条目没写工况
    part = {**MILL, "features": [{"type": "slot", "a": [10, 30], "b": [90, 30], "width": 10, "depth": 5}]}
    d = CP.draft(part, "P", lib=lib)
    assert d["card"][0]["tool"] == "EM10" and d["card"][0]["status"] == "unknown"
    assert any("不借用" in n for n in d["notes"])


# ---------------------------------------------------------------- 32-②：铣槽切深上限
def test_32_2_ai_slot_ap_8_is_rejected_and_replaced_by_a_value_within_0_3d():
    base = CP.draft(MILL, "P", lib=ZCC)
    rows = {c["id"]: c for c in base["card"]}
    ai = {"ops": [{"id": "f1", "tool": rows["f1"]["tool"], "vc": rows["f1"]["params"]["vc"], "fz": rows["f1"]["params"]["fz"], "ap": 8.0}], "explanation": "模拟"}
    d = CP.draft(MILL, "P", lib=ZCC, client=CP.FakeClient(ai))
    f1 = {c["id"]: c for c in d["card"]}["f1"]
    assert f1["params"]["ap"] <= 3.0 and f1["params"]["ap"] != 8.0                       # 书：退回、改用不超过 3（样本铣槽 0.3D）
    assert any("ap=8" in n and "超出刀具样本范围" in n for n in d["notes"])
    record_verdict(("AI 给铣槽 ap 8 被退回（样本铣槽 ap ≤ 3）", "AI slot ap 8 is rejected (catalogue slot ap ≤ 3)"),
                   "fail" if f1["params"]["ap"] <= 3.0 else "pass", "fail")
    ok = CP.draft(MILL, "P", lib=ZCC, client=CP.FakeClient({"ops": [{**ai["ops"][0], "ap": 2.5}], "explanation": "x"}))
    assert {c["id"]: c for c in ok["card"]}["f1"]["params"]["ap"] == 2.5


# ---------------------------------------------------------------- 32-⑤：切深下限
def test_32_5_ap_below_ap_min_is_a_warning_and_ai_value_is_not_used():
    tm = TL.get(TG, "TG-CNMG090408E-TM")
    low = TL.check_cutting(tm, "P", ap=0.5)
    assert low[0]["level"] == "warn" and "断不了屑" in low[0]["text"] and TL.verdict(low) == "warn"
    record_verdict(("TM 刀片切深 0.5 低于样本下限 1：提醒", "TM insert depth of cut 0.5 below the catalogue minimum 1: warning"),
                   "unknown" if TL.verdict(low) == "warn" else TL.verdict(low), "unknown")
    assert TL.verdict(TL.check_cutting(tm, "P", ap=1.0)) == "pass" and TL.verdict(TL.check_cutting(tm, "P", ap=3.0)) == "pass"
    assert TL.verdict(TL.check_cutting(tm, "P", ap=3.5)) == "error"
    d0 = CP.draft(TURN, "P", lib=TG)
    rough = {c["id"]: c for c in d0["card"]}["rough"]
    ai = {"ops": [{"id": "rough", "tool": rough["tool"], "vc": rough["params"]["vc"], "f": rough["params"]["f"], "ap": 0.5}], "explanation": "x"}
    d = CP.draft(TURN, "P", lib=TG, client=CP.FakeClient(ai))
    r = {c["id"]: c for c in d["card"]}["rough"]
    assert r["params"]["ap"] >= 1.0 and any("ap=0.5" in n and "断不了屑" in n for n in d["notes"])


def test_32_5_missing_ap_min_is_unknown():
    t = _em(cutting=[{"iso_group": "P", "vc_m_min": _rng(100, 160), "fz_mm": _rng(0.03, 0.06), "ap_max_mm": 15.0}])
    res = TL.check_cutting(t, "P", ap=1.0)                                              # ADR-0162 T3：原来静默通过，现报未知
    assert TL.verdict(res) == "unknown"
    assert [i["level"] for i in res if i["item"] == "切深下限"] == ["unknown"]
    # 起草里 AI 给的 ap 照收（在样本最大切深内），但写明下限没核对
    ai = {"ops": [{"id": "f1", "tool": "EMX", "vc": 120.0, "fz": 0.04, "ap": 1.0, "stepover": 0.2}], "explanation": "x"}
    part = {**MILL, "features": [{"type": "pocket", "rect": [20, 15, 80, 45], "corner_r": 6, "depth": 8}]}
    d = CP.draft(part, "P", lib=_lib(t), client=CP.FakeClient(ai))
    assert d["card"][0]["params"]["ap"] == 1.0 and any("ap_min_mm" in n and "下限没核对" in n for n in d["notes"])


def test_rule_ap_is_not_below_ap_min():
    t = {"id": "TX", "number": 1, "kind": "turn", "insert": {"nose_radius_mm": 0.8}, "source": {"kind": "example", "ref": "x"},
         "cutting": [{"iso_group": "P", "vc_m_min": _rng(100, 200), "f_mm_rev": _rng(0.2, 0.4), "ap_max_mm": 6.0, "ap_min_mm": 3.0}]}
    p, st = CP._rule_params({"kind": "rough"}, t, "P")
    assert st == "pass" and p["ap"] == 3.0                                               # 教学缺省 2.5 低于下限 3：取下限


# ---------------------------------------------------------------- 32-⑦：切屑变薄
def test_32_7_thin_chip_compensation_matches_formula_and_respects_catalogue_cap():
    D, ref, ae = 10.0, 1.0, 0.5
    t = _em(cutting=[{"iso_group": "P", "operation": "side", "vc_m_min": _rng(100, 140), "fz_mm": _rng(0.03, 0.09), "ap_max_mm": 10.0,
                      "ae_max_mm": 1.0, "ref_ae_mm": ref}])
    op = {"kind": "contour", "title": "铣外轮廓"}
    fz0 = 0.06                                                                            # 范围中点
    h = lambda ae_: 2 * math.sqrt((ae_ / D) * (1 - ae_ / D))
    want = fz0 * h(ref) / h(ae)
    p, notes = CP.thin_chip(op, t, "P", {"vc": 120.0, "fz": fz0, "ap": 5.0}, ae)
    assert p["fz"] == pytest.approx(want, abs=1e-5) and want > fz0 and p["fz"] <= 0.09
    assert p["fz"] * h(ae) == pytest.approx(fz0 * h(ref), rel=1e-4)                       # 最大切屑厚度回到样本参考条件下的值
    assert notes and "切屑变薄" in notes[0]
    record(("切屑变薄补偿后的 f_z（mm）", "Chip-thinning compensated f_z (mm)"), p["fz"], want, tol=1e-4,
           unit="mm", formula="f_z = f_z0·sin φ_e(ref) / sin φ_e(a_e)，sin φ_e = 2√(u(1−u))（推论 32.3.3）")
    # 补偿后超样本 fz 上限：封顶
    t2 = _em(cutting=[{**t["cutting"][0], "fz_mm": _rng(0.03, 0.065)}])
    p2, n2 = CP.thin_chip(op, t2, "P", {"vc": 120.0, "fz": 0.05, "ap": 5.0}, 0.2)
    assert p2["fz"] == pytest.approx(0.065) and "样本 f_z 上限" in n2[0]
    # 切宽比参考宽：只提醒、不改
    p3, n3 = CP.thin_chip(op, t, "P", {"vc": 120.0, "fz": fz0, "ap": 5.0}, 2.0)
    assert p3["fz"] == fz0 and "比样本给这组参数时的参考切宽" in n3[0]
    # 样本没给 ref_ae_mm：不补偿，写明待确认
    t4 = _em(cutting=[{k: v for k, v in t["cutting"][0].items() if k != "ref_ae_mm"}])
    p4, n4 = CP.thin_chip(op, t4, "P", {"vc": 120.0, "fz": fz0, "ap": 5.0}, ae)
    assert p4["fz"] == fz0 and "ref_ae_mm" in n4[0] and "待确认" in n4[0]
    # 切宽 ≥ D/2 时最大切屑厚度 = fz，不补偿
    assert CP.thin_chip(op, t, "P", {"vc": 120.0, "fz": fz0, "ap": 5.0}, 5.0)[0]["fz"] == fz0


def test_32_7_draft_compensates_contour_with_wide_fz_range():
    lib = _lib(_em(id="EMW", diameter_mm=20.0, cutting=[{"iso_group": "P", "operation": "side", "vc_m_min": _rng(100, 140),
                                                         "fz_mm": _rng(0.01, 0.5), "ap_max_mm": 20.0, "ae_max_mm": 2.0, "ref_ae_mm": 2.0}]))
    part = {**MILL, "features": [{"type": "contour", "rect": [0.5, 0.5, 99.5, 59.5], "depth": 10}]}
    d = CP.draft(part, "P", lib=lib)
    fz = d["card"][0]["params"]["fz"]
    assert fz == pytest.approx(0.255 * 2 * math.sqrt(0.1 * 0.9) / (2 * math.sqrt(0.025 * 0.975)), abs=1e-4)      # 书：外轮廓离毛坯 0.5、Ø20、参考 0.1D
    assert d["setup"]["features"][0]["cut"]["fz"] == fz and any("切屑变薄" in n for n in d["notes"])


# ---------------------------------------------------------------- 32-③：组合核对
def test_32_3_high_speed_and_high_feed_together_is_a_warning():
    tm = TL.get(TG, "TG-CNMG090408E-TM")
    res = TL.check_cutting(tm, "P", vc=300.0, f=0.5, ap=3.0)                              # 书：三项各在范围内、组合寿命只剩几分之一（范围按各材质交集 150–300，书 32 章④）
    combo = [i for i in res if i["item"] == "速度与进给的组合"]
    assert combo and combo[0]["level"] == "warn" and TL.verdict(res) == "warn"
    rho = (300 / 225) * (0.5 / 0.35) ** 0.5
    assert combo[0]["value"] == pytest.approx(rho, abs=1e-3) and f"{rho ** -4:.1%}" in combo[0]["text"]
    record_verdict(("泰珂洛 TM 粗车 vc 300、f 0.5、ap 3（各项在范围内）：组合提醒", "Tungaloy TM roughing vc 300, f 0.5, ap 3 (each in range): combination warning"),
                   "unknown" if TL.verdict(res) == "warn" else TL.verdict(res), "unknown")
    assert all(i["level"] == "pass" for i in TL.check_cutting(tm, "P", vc=225.0, f=0.35, ap=2.5))
    ai = {"ops": [{"id": "rough", "tool": "TG-CNMG090408E-TM", "vc": 300, "f": 0.5, "ap": 3.0}], "explanation": "x"}
    d = CP.draft(TURN, "P", lib=TG, client=CP.FakeClient(ai))
    assert any("同时偏高" in n and "待确认" in n for n in d["notes"])
    assert {c["id"]: c for c in d["card"]}["rough"]["params"]["vc"] == 300.0              # 提醒，不换值


# ---------------------------------------------------------------- 32-⑥：精车按粗糙度
def test_32_6_ra_closed_form_matches_book():
    assert RG.ra_um(0.09, 0.2) == pytest.approx(1.312, abs=1e-3) and RG.ra_um(0.15, 0.2) == pytest.approx(3.716, abs=1e-3)
    assert RG.ra_um(0.25, 0.4) == pytest.approx(5.114, abs=1e-3)
    assert RG.f_for_ra(1.6, 0.2) == pytest.approx(0.0993, abs=1e-4)                       # 书式 32.5.1
    record(("Ra 1.6 μm、rε 0.2 的进给上限 f（mm/r）", "Feed limit f (mm/r) for Ra 1.6 μm, rε 0.2"), RG.f_for_ra(1.6, 0.2), 0.0993, tol=1e-3,
           unit="mm/r", formula="Ra 的闭式的逆（书式 32.5.1，书中值 0.0993）")
    record(("f 0.15、rε 0.2 的理论 Ra（μm）", "Theoretical Ra (μm) for f 0.15, rε 0.2"), RG.ra_um(0.15, 0.2), 3.716, tol=1e-3,
           unit="μm", formula="Ra 的闭式（第 4 章命题 4.7.2，书中值 3.716）")
    with pytest.raises(ValueError):
        RG.ra_um(0.5, 0.2)


def test_32_6_finish_feed_is_limited_by_required_ra_and_ai_value_is_replaced():
    part = {**TURN, "finish_ra_um": 1.6}
    base = CP.draft(part, "P", lib=TG)
    fin = {c["id"]: c for c in base["card"]}["finish"]
    t = TL.get(TG, fin["tool"])
    re = t["insert"]["nose_radius_mm"]
    assert fin["params"]["f"] <= RG.f_for_ra(1.6, re) + 1e-9 and RG.ra_um(fin["params"]["f"], re) <= 1.6
    assert "finish_ra_um" not in base["setup"]
    # TF、rε 0.2：f ≤ 0.0993（书），AI 给 0.15 被退回
    tf = TL.get(TG, "TG-CNMG090402E-TF")
    assert tf["insert"]["nose_radius_mm"] == 0.2
    lo = TL.cutting_for(tf, "P")["f_mm_rev"]
    ai = {"ops": [{"id": "finish", "tool": tf["id"], "vc": 240.0, "f": 0.15}], "explanation": "x"}
    d = CP.draft(part, "P", lib=TG, client=CP.FakeClient(ai))
    f = {c["id"]: c for c in d["card"]}["finish"]["params"]["f"]
    assert f <= 0.0993 and f >= lo["min"] and f != 0.15 and any("Ra 1.6" in n for n in d["notes"])
    assert RG.ra_um(f, 0.2) <= 1.6
    record_verdict(("精车 Ra 1.6、TF rε 0.2：AI 给 f 0.15 被退回，f ≤ 0.0993", "Finishing Ra 1.6, TF rε 0.2: AI f 0.15 is rejected, f ≤ 0.0993"),
                   "fail" if f <= 0.0993 else "pass", "fail")


def test_32_6_unreachable_ra_and_missing_requirement_are_not_silent():
    d = CP.draft({**TURN, "finish_ra_um": 0.2}, "P", lib=TG)
    fin = {c["id"]: c for c in d["card"]}["finish"]
    fmin = TL.cutting_for(TL.get(TG, fin["tool"]), "P")["f_mm_rev"]["min"]
    assert fin["status"] == "unknown" and fin["params"]["f"] == fmin and any("达不到这个粗糙度" in n for n in d["notes"])
    none = CP.draft(TURN, "P", lib=TG)
    assert any("没给表面粗糙度要求" in u for u in none["unchecked"]) and not any("Ra" in n for n in none["notes"])
    bad = CP.draft({**TURN, "finish_ra_um": float("nan")}, "P", lib=TG)
    assert any("不是大于 0 的有限数" in n for n in bad["notes"])


# ---------------------------------------------------------------- 16-①④：残料清角按转角圆角选刀
def _ends(*ds):
    return [{"id": f"EM{d:g}", "number": i + 1, "kind": "flat_endmill", "diameter_mm": float(d)} for i, d in enumerate(ds)]


def test_16_1_rest_cleanup_picks_by_corner_radius_not_next_smaller():
    corner = lambda r, rho: (r - rho) * (math.sqrt(2) - 1)
    # 书的第一组：示例库（Ø10、Ø6），转角 R2：Ø10 开粗每角剩 1.243；Ø6 仍剩 0.4142（清不到，待确认）
    ends = _ends(10, 6)
    assert CP.corner_left_mm(5, 2) == pytest.approx(1.243, abs=1e-3)
    r = CP.rest_cleanup(ends[0], 2.0, ends)
    assert r["need"] and r["tool"]["id"] == "EM6" and r["unknown"] and r["left_mm"] == pytest.approx(0.4142, abs=1e-4)
    assert "清不到" in r["note"] and "待确认" in r["note"]
    # 书的第二组：Ø12…Ø2，转角 R2：最后一把取半径 ≤ 2 的最大的 Ø4（正好清到），不是“小一号”的 Ø10
    book = _ends(12, 10, 8, 6, 5, 4, 3, 2)
    r = CP.rest_cleanup(book[0], 2.0, book)
    assert r["tool"]["diameter_mm"] == 4.0 and r["left_mm"] == 0.0 and not r["unknown"] and r["note"] == ""
    record(("残料清角：转角 R2、Ø10 开粗、最后一把刀径（mm）", "Rest roughing: corner R2, Ø10 roughing tool, last tool diameter (mm)"),
           r["tool"]["diameter_mm"], 4.0, tol=1e-9, rel=False, unit="mm", formula="取半径 ≤ 转角圆角的最大一把（书 F.16.3 第 1 条）")
    record(("转角 R2、Ø10 开粗每角剩料（mm）", "Material left per corner after a Ø10 tool in an R2 corner (mm)"), CP.corner_left_mm(5, 2), 1.243, tol=1e-3,
           unit="mm", formula="(R − ρ)(√2 − 1)（命题 16.4.3，书中值 1.243）")
    assert corner(5, 2) == pytest.approx(CP.corner_left_mm(5, 2))
    # 书的第三组：转角 R6，Ø10 已经清到：不加残料清角
    r = CP.rest_cleanup(ends[0], 6.0, ends)
    assert not r["need"] and r["tool"] is None and "不加残料清角" in r["note"]
    # 转角圆角没读出来：保留“小一号”，但写明；没有更小的刀：写明每角还剩多少
    r = CP.rest_cleanup(book[0], None, book)
    assert r["tool"]["diameter_mm"] == 10.0 and r["unknown"] and "没读出" in r["note"]
    r = CP.rest_cleanup(ends[1], 2.0, ends)
    assert r["tool"] is None and r["left_mm"] == pytest.approx(0.4142, abs=1e-4) and "没有比 Ø6" in r["note"]


def test_16_4_draft_says_so_when_the_library_cannot_clear_the_corner():
    # 示例库只有 EM10（放得进 40×30 的型腔）：转角 R2 → 起草不再“没有能用的刀”，取 Ø10 并写明每角还剩 1.243
    lib = _lib(_em(id="EM10", diameter_mm=10.0, cutting=[{"iso_group": "P", "vc_m_min": _rng(100, 160), "fz_mm": _rng(0.03, 0.06),
                                                         "ap_max_mm": 15.0, "ae_max_mm": 2.5}]))
    part = {**MILL, "features": [{"type": "pocket", "rect": [20, 15, 60, 45], "corner_r": 2.0, "depth": 8}]}
    d = CP.draft(part, "P", lib=lib)
    row = d["card"][0]
    assert row["tool"] == "EM10" and row["status"] == "unknown"
    assert any("转角圆角 R2" in n and "1.243" in n and "待确认" in n for n in d["notes"])
    record_verdict(("库里清不到转角：起草时说清每角剩料并待确认", "Library cannot clear the corner: drafting states the leftover and asks for confirmation"),
                   row["status"], "unknown")
    # 库里有能清到的刀：照旧取刀径 ≤ 2R 的最大一把，没有这条说明
    lib2 = _lib(lib["tools"][0], _em(id="EM4", number=2, diameter_mm=4.0, cutting=lib["tools"][0]["cutting"]))
    d2 = CP.draft(part, "P", lib=lib2)
    assert d2["card"][0]["tool"] == "EM4" and not any("转角圆角" in n for n in d2["notes"])
    # 没有任何放得进型腔的刀：还是报错
    with pytest.raises(CP.ProcessError):     # 窄到 EM10 都放不进去
        CP.draft({**part, "features": [{"type": "pocket", "rect": [20, 15, 24, 45], "corner_r": 1.0, "depth": 8}]}, "P", lib=_lib(lib["tools"][0]))


# ---------------------------------------------------------------- 老用法不变、整体能跑
def test_full_run_with_zcc_slot_parameters_still_releases_a_program():
    d = CP.draft(MILL, "P", lib=ZCC, tool_lengths={"GM-2E-D10.0": 120, "GM-2E-D12.0": 120, "GM-4E-D20.0": 120})
    s = d["setup"]
    s["machine_sim"]["work_offset_mm"] = [0, 0, 40]
    s["machine_sim"]["tool_library"] = str(TL.BUILTIN / "zcc-ct.json")
    r = cam.run({**s, "post": "fanuc"})
    assert r["status"] == "ok", r.get("messages")


# ---------------------------------------------------------------- 切宽超过样本参考（T2）：mill 模式与 program 模式都报
def test_cut_limit_checks_warns_when_ae_exceeds_reference_width():
    mv = [{"t": "feed", "tool": 1, "ap": 2.0, "ae": 10.0, "line": 12, "a": (0, 0, -2), "b": (50, 0, -2)}]
    old = cam.cut_limit_checks({"moves": mv}, {1: {"name": "A", "ap_max": 10.0, "ae_max": 1.0}})
    assert [c["level"] for c in old] == ["unknown"]                                       # 没有 ref_ae：同以前
    new = cam.cut_limit_checks({"moves": mv}, {1: {"name": "A", "ap_max": 10.0, "ae_max": 1.0, "ref_ae": 1.0}})
    assert [c["level"] for c in new] == ["warn"] and "更窄的切宽" in new[0]["text"]
    mid = cam.cut_limit_checks({"moves": [{**mv[0], "ae": 2.0}]}, {1: {"name": "A", "ap_max": 10.0, "ae_max": 5.0, "ref_ae": 1.0}})
    assert [c["level"] for c in mid] == ["warn"] and "参考切宽 1 mm" in mid[0]["text"]
    assert cam.cut_limit_checks({"moves": [{**mv[0], "ae": 0.5}]}, {1: {"name": "A", "ap_max": 10.0, "ae_max": 5.0, "ref_ae": 1.0}}) == []


def test_mill_mode_run_reports_full_width_cuts_against_the_catalogue():
    d = CP.draft(MILL, "P", lib=ZCC, tool_lengths={"GM-2E-D10.0": 120, "GM-2E-D12.0": 120, "GM-4E-D20.0": 120})
    s = d["setup"]
    assert s["features"][1]["cut"]["ref_ae"] == pytest.approx(1.2) and s["features"][0]["cut"]["ae_max"] == pytest.approx(10.0)
    s["machine_sim"]["work_offset_mm"] = [0, 0, 40]
    s["machine_sim"]["tool_library"] = str(TL.BUILTIN / "zcc-ct.json")
    r = cam.run({**s, "post": "fanuc"})
    texts = [c["text"] for c in r["data"]["programs"][0]["checks"]]
    assert any("T2" in t and "参考切宽" in t or ("T2" in t and "更窄的切宽" in t) for t in texts), texts      # 型腔第一圈满刀宽，样本参数是 0.1D 下给的
    assert not any(t.startswith("T1") and "切宽 ae 超过" in t for t in texts)                                  # 铣槽用的是 ae = D 的铣槽条目
