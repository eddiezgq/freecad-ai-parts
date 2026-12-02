"""ADR-0162 实现②：刀具属性 T4（能否过中心）、T5（端面槽）、T6–T8（镗杆刚度）、T9–T10（名义 / 实测刀径）；
车铣动力刀工序映射到样本工况。标准题取 CAM 书稿附录 F.9.3（9-③、9-⑦）、第 11 章（11-④）、第 37 章（37-①）。"""

from __future__ import annotations

import copy
import itertools
import json
import math

import pytest

from analysis import cam
from analysis.cam import bar as BAR
from analysis.cam import machine_sim as MS
from analysis.cam import paths as P
from analysis.cam import toolprops as TP
from analysis.cam import tools as TL
from assist import cam_process as CP
from tests.verification import record, record_verdict

EXAMPLE = json.loads(TL.EXAMPLE.read_text(encoding="utf-8"))
SRC = {"kind": "example", "ref": "测试"}


def _lib(tmp_path, mutate=None):
    d = copy.deepcopy(EXAMPLE)
    if mutate:
        mutate(d)
    p = tmp_path / "lib.json"
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return str(p)


def _em10(d, **kw):
    t = next(t for t in d["tools"] if t["id"] == "EM10")
    t.pop("center_cutting", None)
    t.update(kw)


def _program(d=10.0):
    """FreeCAD CAM 型腔那样的刀路：在块里直落下刀 8 mm，再沿 Y 走一刀"""
    mv = [{"t": "rapid", "x": 65.0, "y": 25.0, "z": 4.0}, {"t": "feed", "x": 65.0, "y": 25.0, "z": -4.0, "f": 248.3},
          {"t": "feed", "x": 65.0, "y": 35.0, "z": -4.0, "f": 744.8}, {"t": "rapid", "x": 65.0, "y": 35.0, "z": 6.0}]
    return {"number": 6001, "title": "block", "ops": [{"tool": {"n": 1, "d": d, "kind": "endmill", "name": "EM10"},
                                                      "spindle": {"rpm": 4138}, "moves": mv, "title": "pocket"}]}


def _run(lib_path, d=10.0, post=None, ack=None):
    st = {"mode": "program", "machine": "EX-VMC", "item": "blk", "program": _program(d), "stock": {"box": [0, 0, 100, 60], "height": 30},
          "machine_sim": {"work_offset_mm": [0, 0, 40], "tool_library": lib_path, "tools": {"1": {"tool": "EM10", "length_mm": 120}}}}
    if post:
        st["post"] = post
    if ack is not None:
        st["ack_unknowns"] = ack
    return cam.run(st)["data"]["programs"][0]


def _texts(p, level):
    return [c["text"] for c in p["checks"] if c["level"] == level]


# ---------------------------------------------------------------- 11-④ T4
def test_11_4_plunge_needs_center_cutting(tmp_path):
    """例 02 那样的直落下刀：刀没写 center_cutting 报未知；false 报错误并扣下程序；true 不报"""
    p = _run(_lib(tmp_path, _em10))
    assert any("没写能否过中心" in t for t in _texts(p, "unknown"))
    assert not _texts(p, "error")
    p = _run(_lib(tmp_path, lambda d: _em10(d, center_cutting=False)))
    assert any("不能过中心" in t for t in _texts(p, "error")) and p["gcode"] is None
    p = _run(_lib(tmp_path, lambda d: _em10(d, center_cutting=True)))
    assert not any("过中心" in c["text"] for c in p["checks"])
    record_verdict(("11-④ 刀没写 center_cutting：直落下刀", "Plunge, center_cutting not stated"), "unknown", "unknown")
    record_verdict(("11-④ center_cutting = false：直落下刀", "Plunge, center_cutting = false"), "fail", "fail")
    record_verdict(("11-④ center_cutting = true：直落下刀", "Plunge, center_cutting = true"), "pass", "pass")


def test_plunge_detection_ignores_air_and_tilted_axis():
    mk = lambda a, b, axis=None: {"t": "feed", "a": a, "b": b, "line": 7, "tool": 1, **({"axis": axis} if axis else {})}
    box = {"box": [0, 0, 100, 60], "top": 0.0}
    assert TP.plunges({"moves": [mk((5, 5, 3), (5, 5, -3))]}, box) == {1: [7]}
    assert not TP.plunges({"moves": [mk((5, 5, 8), (5, 5, 2))]}, box)                       # 在毛坯上方的空中
    assert not TP.plunges({"moves": [mk((-20, 5, 3), (-20, 5, -3))]}, box)                  # 毛坯外面落刀
    assert not TP.plunges({"moves": [mk((5, 5, 3), (5, 5, -3), axis=(0.5, 0, 0.866))]}, box)   # 刀轴倾斜
    drill = {"kind": "drill", "id": "D"}
    assert TP.center_cut_item(drill, 1, [7]) is None                                        # 钻头不适用


def test_pocket_draft_decides_entry(tmp_path):
    """起草：能过中心 → 现有斜线下刀；false 或没写 → 螺旋下刀（写进说明）；螺旋刀路没有直落下刀"""
    part = {"mode": "mill", "machine": "EX-VMC", "kienzle": "C45E", "stock": {"box": [0, 0, 100, 60], "height": 40},
            "features": [{"type": "pocket", "rect": [20, 15, 80, 45], "depth": 8}]}
    lib_t = TL.load(_lib(tmp_path, lambda d: [_em10(d, center_cutting=True)]))
    d = CP.draft(part, "P", lib_t)
    assert "entry" not in d["setup"]["features"][0] and not any("螺旋" in n for n in d["notes"])
    for kw, word in (({}, "没写能否过中心"), ({"center_cutting": False}, "不能过中心")):
        lib_f = TL.load(_lib(tmp_path, lambda dd, kw=kw: _em10(dd, **kw)))
        d = CP.draft(part, "P", lib_f)
        assert d["setup"]["features"][0]["entry"] == "helix"
        assert any(word in n and "螺旋下刀" in n for n in d["notes"])
        r = cam.run({**d["setup"], "machine_sim": {**d["setup"]["machine_sim"], "tool_library": str(tmp_path / "lib.json")}})
        prog = r["data"]["programs"][0]
        assert not any("直落下刀" in c["text"] for c in prog["checks"])
        assert not [c for c in prog["checks"] if c["level"] == "error"]


def test_helix_entry_path_never_plunges_and_stays_in_pocket():
    mv = P.mill_pocket((20, 15, 80, 45), 0.0, 8.0, 10.0, 0.45, 4.0, 400.0, 130.0, entry="helix")
    feeds = [m for m in mv if m["t"] == "feed"]
    prev = None
    for m in mv:
        if m["t"] == "feed" and prev is not None and prev["t"] == "feed" and m["z"] < prev["z"] - 1e-9:
            assert math.hypot(m["x"] - prev["x"], m["y"] - prev["y"]) > 1e-3        # 往下走的每一段都带横向位移
        prev = m
    assert min(m["z"] for m in feeds) == pytest.approx(-8.0)
    assert all(25 - 1e-6 <= m["x"] <= 75 + 1e-6 and 20 - 1e-6 <= m["y"] <= 40 + 1e-6 for m in feeds)   # 刀心不出可走区域
    narrow = P.mill_pocket((20, 15, 32, 45), 0.0, 4.0, 10.0, 0.45, 4.0, 400.0, 130.0, entry="helix")    # 放不下螺旋：退回斜线
    assert narrow == P.mill_pocket((20, 15, 32, 45), 0.0, 4.0, 10.0, 0.45, 4.0, 400.0, 130.0)


# ---------------------------------------------------------------- 9-③ T5
def _face_tool(tid, w, lo, hi, **kw):
    return {"id": tid, "number": 30, "kind": "groove", "insert": {"width_mm": w, "nose_radius_mm": 0.2}, "face_groove": {"first_cut_d_mm": {"min": lo, "max": hi}},
            "cutting": [{"iso_group": "P", "vc_m_min": {"min": 60, "max": 100}, "f_mm_rev": {"min": 0.02, "max": 0.06}}], "source": SRC, **kw}


def _flange(d_in, d_out):
    return {"mode": "turn", "machine": "EX-LATHE", "segments": [[60, 20], [80, 20]], "kienzle": "C45E",
            "face_grooves": [{"d_in": d_in, "d_out": d_out, "depth": 3.0}]}


def test_9_3_face_groove_never_uses_od_groove_tool():
    """法兰 Ø36–Ø48 深 3 的端面槽：库里只有外圆切槽刀 → 未知“刀具库里没有端面槽刀”，不退而用外圆切槽刀"""
    lib = copy.deepcopy(EXAMPLE)
    assert any(t["kind"] == "groove" for t in lib["tools"])
    d = CP.draft(_flange(36, 48), "P", lib)
    row = next(c for c in d["card"] if c["id"] == "face_groove1")
    assert row["tool"] == "" and row["status"] == "unknown"
    assert any("刀具库里没有端面槽刀" in n for n in d["notes"])
    assert "9" not in d["setup"]["machine_sim"]["tools"]
    record_verdict(("9-③ 端面槽：库里只有外圆切槽刀", "Face groove: library has only OD grooving tools"), "unknown", "unknown")


def test_9_3_face_tool_and_od_groove_separated():
    lib = copy.deepcopy(EXAMPLE)
    lib["tools"].append(_face_tool("FG3", 3.0, 36.0, 60.0))
    part = {**_flange(44, 56), "grooves": [{"z": -25.0, "width": 4.0, "d": 70.0}]}
    d = CP.draft(part, "P", lib)
    by = {c["id"]: c for c in d["card"]}
    assert by["face_groove1"]["tool"] == "FG3"                        # 端面槽只挑端面槽刀
    assert by["groove1"]["tool"] != "FG3"                             # 外圆槽不挑端面槽刀
    assert TP.is_face_groove(next(t for t in lib["tools"] if t["id"] == "FG3"))
    assert CP.turn_holder(next(t for t in lib["tools"] if t["id"] == "FG3"), depth=3.0) is None   # 不配外圆切槽刀杆


def test_9_3_first_cut_in_intersection():
    """Ø44–Ø56 的槽、刀宽 3、第一刀范围 Ø47–Ø53：第一刀外径落在 [50, 53] 里（槽里离内径 2w 处，书 9.3.4），之后往外再往里扩"""
    d1, ix = TP.first_cut(44.0, 56.0, 3.0, {"min": 47.0, "max": 53.0})
    assert ix == (50.0, 53.0)
    record(("9-③ 第一刀外径", "First-cut outer diameter"), d1, 50.0, tol=1.0, rel=False, unit="mm", formula="范围 Ø47–Ø53 ∩ [D_in + 2w, D_out] = Ø50–Ø53 / range ∩ slot")
    assert abs(d1 - 50.0) <= 1.0
    assert TP.first_cut(44.0, 56.0, 3.0, None) == (56.0, None)         # 没给范围：照旧从外往里
    mv = P.turn_face_groove(44.0, 56.0, 3.0, 0.04, 3.0, first_d=d1)
    xs = [m["x"] for m in mv if m["t"] == "rapid" and m.get("z") == P.CLEAR]
    xs = xs[::2] if len(xs) > len(set(xs)) else xs
    assert xs[0] == pytest.approx(50.0)
    assert max(xs) <= 56.0 + 1e-9 and min(xs) >= 44.0 + 6.0 - 1e-9
    cover = sorted((x - 3.0, x) for x in dict.fromkeys(xs))            # 刃宽 3 的刀把 [44, 56] 的半径向都扫到
    assert cover[0][0] <= 50.0 + 1e-9 and cover[-1][1] >= 56.0 - 1e-9
    assert all(b[0] <= a[1] + 1e-9 for a, b in itertools.pairwise(cover))


def test_9_3_empty_intersection_is_error():
    """Ø20–Ø26 的槽、范围 Ø47–Ø53：交集为空 → 错误（这把刀做不了这个槽）"""
    assert TP.first_cut(20.0, 26.0, 3.0, {"min": 47.0, "max": 53.0})[0] is None
    lib = copy.deepcopy(EXAMPLE)
    lib["tools"].append(_face_tool("FG3", 3.0, 47.0, 53.0))
    d = CP.draft(_flange(34, 40), "P", lib)
    assert d["setup"]["face_grooves"][0]["first_cut_d_mm"] == {"min": 47.0, "max": 53.0}
    r = cam.run(d["setup"])
    assert r["status"] != "ok" and "没有交集" in json.dumps(r, ensure_ascii=False)


# ---------------------------------------------------------------- 9-⑦ T6–T8
E_STEEL_MIN = 193053.0          # MPa：出处原文 28 million psi，换算取整（见 bar-materials.json）


def _bar(**h):
    return {"id": "BB", "kind": "bore", "stickout_mm": 80.0, "holder": {"bar_d_mm": 20.0, **h}}


def test_bar_material_table_cites_source_and_converts_psi():
    m = BAR.materials()
    assert m["source"]["url"].startswith("https://www.eisc.com/") and m["source"]["title"] == "Boring Basics"
    assert set(m["materials"]) == {"steel", "heavy_metal", "carbide"}            # 没出处的材料（减振杆）不在表里
    for name, row in m["materials"].items():
        assert row["e_given"] and row["ld_given"], name
        for k in ("min", "max"):
            assert row["e_mpa"][k] == pytest.approx(row["e_psi"][k] * 0.006894757293168, abs=1.0), (name, k)
    assert [m["materials"][k]["ld_max"] for k in ("steel", "heavy_metal", "carbide")] == [3.5, 5.0, 8.0]


def test_9_7_steel_bar_ld4_matches_cantilever_formula():
    """钢杆 Ø20、伸出 80（L/d = 4）：k = 3EI/L³；让刀 δ = F/k；L/d = 4 超过钢杆建议上限 3.5 → 提醒"""
    t = _bar(bar_material="steel")
    st = BAR.stiffness(t, t["holder"])
    k_ref = 3 * E_STEEL_MIN * (math.pi * 20.0 ** 4 / 64) / 80.0 ** 3
    record(("9-⑦ 钢杆刀尖刚度 k", "Steel bar tip stiffness k"), st["k_n_per_mm"], k_ref, tol=1e-6, unit="N/mm",
           formula="k = 3EI/L³，I = πd⁴/64，E = 193053 MPa（28×10⁶ psi）")
    assert st["basis"] == "T6" and st["k_n_per_mm"] == pytest.approx(k_ref, rel=1e-6)
    assert BAR.deflection_mm(st["k_n_per_mm"], 100.0) == pytest.approx(100.0 / k_ref)
    # 悬臂 L³ 律：伸出 60（L/d = 3）刚度是 80 的 (80/60)³ 倍
    assert BAR.stiffness(t, t["holder"], 60.0)["k_n_per_mm"] == pytest.approx(k_ref * (80 / 60) ** 3)
    cs = {c["item"]: c for c in BAR.checks(t, radial_force_n=100.0)}
    assert cs["镗杆 L/d"]["level"] == "warn" and cs["让刀"]["value"] == pytest.approx(100.0 / k_ref)
    assert BAR.checks({**t, "stickout_mm": 60.0})[1]["level"] == "pass"           # L/d = 3 在上限内
    # 同样 L/d，硬质合金杆刚得多（E 比钢大）
    tc = _bar(bar_material="carbide")
    assert BAR.stiffness(tc, tc["holder"])["k_n_per_mm"] > 2.5 * k_ref
    record(("9-⑦ 钢杆 L/d = 4 的让刀（F = 100 N）", "Steel bar deflection at L/d = 4 (F = 100 N)"),
           BAR.deflection_mm(st["k_n_per_mm"], 100.0), 100.0 / k_ref, tol=1e-6, unit="mm", formula="δ = F·L³ / 3EI")


def test_9_7_damped_bar_needs_t7_and_t7_overrides_t6():
    damped = _bar(bar_material="damped")
    assert BAR.stiffness(damped, damped["holder"])["k_n_per_mm"] is None
    cs = BAR.checks(damped)
    assert cs[0]["level"] == "unknown" and "减振杆" in cs[0]["text"]
    assert any(c["item"] == "镗杆 L/d" and c["level"] == "unknown" for c in cs)       # 减振杆没有公开的 L/d 上限
    record_verdict(("9-⑦ 减振杆没写刚度", "Damped bar without stiffness"), cs[0]["level"], "unknown")
    t7 = _bar(bar_material="damped", bar_stiffness_n_per_mm=500.0, at_overhang_mm=100.0)
    st = BAR.stiffness(t7, t7["holder"])                                              # 伸出 80：500·(100/80)³
    assert st["basis"] == "T7" and st["k_n_per_mm"] == pytest.approx(500.0 * (100 / 80) ** 3)
    both = _bar(bar_material="steel", bar_stiffness_n_per_mm=500.0, at_overhang_mm=80.0)
    assert BAR.stiffness(both, both["holder"])["k_n_per_mm"] == pytest.approx(500.0)   # T7 代替 T6 的估算


def test_9_7_missing_data_is_unknown_never_pass():
    assert BAR.checks({"id": "B", "kind": "bore"}) == []                              # 一点镗杆数据都没有：已有“没写刀杆”的未知覆盖
    t = _bar(bar_material="steel")
    t.pop("stickout_mm")
    assert BAR.checks(t)[0]["level"] == "unknown" and "伸出长" in BAR.checks(t)[0]["text"]
    nomat = _bar()
    assert BAR.checks(nomat)[0]["level"] == "unknown"
    assert BAR.checks(_bar(bar_material="steel"), stickout_mm=90.0)[0]["level"] == "pass"   # 作业里按实际装刀填伸出长


def test_bar_checks_reach_the_turning_program(tmp_path):
    """车削程序里：镗刀写了杆径、材料、伸出长，L/d 超限报提醒；缺材料报未知；没有镗杆数据不多报"""
    from freecad_addon.core import cam_study as S

    def run(bar):
        part = S.turn_part(item="轴", segments="30x40, 40x60, 35x25, 24x30", chamfer=0.0, grooves="-27, 3, 20",
                           threads="0, -26, 24, 1.5", bore="16x20, 12x15", kienzle="C45E")
        d = S.draft(part)
        d["setup"]["post"] = None
        p = _lib(tmp_path, lambda dd: next(t for t in dd["tools"] if t["id"] == "BB12").update(bar))
        d["setup"]["machine_sim"]["tool_library"] = p
        return cam.run(d["setup"])["data"]["programs"][0]

    base = run({})
    assert not any("镗杆" in c["text"] for c in base["checks"])
    bar = {"vendor_code": "TEST-BAR", "bar_d_mm": 20.0, "l1_mm": 150.0, "f_mm": 14.0, "min_bore_mm": 12.0}
    warn = run({"stickout_mm": 90.0, "holder": {**bar, "bar_material": "steel"}})
    assert any(c["level"] == "warn" and "L/d" in c["text"] for c in warn["checks"])
    unk = run({"holder": bar})
    assert any(c["level"] == "unknown" and "镗杆" in c["text"] for c in unk["checks"])


# ---------------------------------------------------------------- 37-① T9、T10
def _meas(dia, **kw):
    return {"measured": {"diameter_mm": dia, "date": "2026-12-02", "by": "测试员", "instrument": "千分尺", "u_mm": 0.005}, **kw}


def test_37_1_four_tiers(tmp_path):
    """K1 型腔：程序按实测 Ø9.98 出，名义 Ø10、容差 0.05 → 出程序并提醒、程序头写明；实测 9.5（超容差）→ 错误；没写容差 → 未知"""
    lib = _lib(tmp_path, lambda d: _em10(d, center_cutting=True, **_meas(9.98, wear_tolerance_mm=0.05)))
    p = _run(lib, d=10.0)
    assert not [c for c in p["checks"] if "实测" in c["text"]]                         # 名义：通过，一条不多
    p = _run(lib, d=9.98, post="fanuc")
    assert any("按实测 Ø9.98" in t for t in _texts(p, "warn")) and not _texts(p, "error")
    assert p["gcode"]                                                                 # 提醒不扣程序；有未知项要确认才出正式程序，下面确认后核对程序头
    unk = [c["text"] for c in p["checks"] if c["level"] == "unknown"]
    p = _run(lib, d=9.98, post="fanuc", ack=[cam.unknown_id(t) for t in unk])
    assert p["release"] and "MEASURED DIAMETER T1 D9.98 [NOMINAL D10]" in p["release"]["text"]
    record_verdict(("37-① 实测 9.98、容差 0.05", "Measured 9.98, tolerance 0.05"), "pass" if p["release"] else "fail", "pass")
    lib2 = _lib(tmp_path, lambda d: _em10(d, center_cutting=True, **_meas(9.5, wear_tolerance_mm=0.05)))
    p = _run(lib2, d=9.5)
    assert any("超过允许的 0.05" in t for t in _texts(p, "error")) and p["gcode"] is None
    record_verdict(("37-① 实测 9.5（偏差 0.5 > 容差）", "Measured 9.5 (0.5 off, over tolerance)"), "fail", "fail")
    lib3 = _lib(tmp_path, lambda d: _em10(d, center_cutting=True, **_meas(9.98)))
    p = _run(lib3, d=9.98)
    assert any("没写 wear_tolerance_mm" in t for t in _texts(p, "unknown")) and not _texts(p, "error")
    record_verdict(("37-① 实测 9.98、没写容差", "Measured 9.98, no tolerance"), "unknown", "unknown")
    p = _run(lib, d=9.9)                                                              # 既不是名义也不是实测
    assert any("刀具库里对应的刀是 Ø10" in t for t in _texts(p, "error"))


def test_nominal_diameter_never_overwritten():
    t = {"id": "T", "diameter_mm": 10.0, **_meas(9.98, wear_tolerance_mm=0.05)}
    before = copy.deepcopy(t)
    assert TP.diameter_check(t, 10.0) is None and TP.diameter_check(t, 9.98)["level"] == "warn"
    assert t == before and t["diameter_mm"] == 10.0
    assert TP.diameter_check({"id": "T", "diameter_mm": 10.0}, 9.98)["level"] == "error"      # 没有实测：照旧硬比


def test_new_fields_do_not_change_simulation_fingerprint(tmp_path):
    """T4–T10 的属性不进仿真指纹：给刀具库补这些字段，已有程序的指纹不变"""
    a = _run(_lib(tmp_path, lambda d: _em10(d, center_cutting=True)))["machine_sim"]["fingerprint"]
    b = _run(_lib(tmp_path, lambda d: _em10(d, center_cutting=True, wear_tolerance_mm=0.05, **_meas(9.98))))["machine_sim"]["fingerprint"]
    assert a == b
    assert MS._fp_tool({"id": "x", "holder": {"bar_d_mm": 20, "bar_material": "steel"}}) == {"id": "x", "holder": {"bar_d_mm": 20}}


# ---------------------------------------------------------------- 车铣动力刀工序映射
def test_live_tool_kinds_map_to_operations():
    assert TL.operation_for("live_face") == "face" and TL.operation_for("live_keyway") == "slot" and TL.operation_for("live_flat") == "side"
    slot_only = {"id": "E", "kind": "flat_endmill", "cutting": [{"iso_group": "P", "operation": "side", "vc_m_min": {"min": 1, "max": 2}}]}
    r = TL.check_cutting(slot_only, "P", vc=1.5, operation=TL.operation_for("live_keyway"))
    assert r[0]["level"] == "unknown"                                                  # 键槽不借用侧铣的点


def test_bar_materials_file_is_not_a_tool_library():
    assert all("bar-materials" not in x["path"] for x in TL.libraries())
