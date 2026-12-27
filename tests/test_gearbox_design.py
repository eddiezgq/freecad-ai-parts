"""AI 设计减速箱箱体（ADR-0335）：条件核对、手算、两件造型回读、两套网格的判定、入库。AI 与有限元用给定的结果代替"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import pytest

from assist import gearbox_design as D
from assist import part_loop as L

TEXT = D.EXAMPLE.read_text(encoding="utf-8").replace("\r\n", "\n")
OK = {"wall_mm": 8, "flange_thickness_mm": 15, "side_flange_mm": 19.5, "end_flange_mm": 19.5, "foot_thickness_mm": 14, "foot_end_mm": 38, "boss_wall_mm": 12,
      "rib_thickness_mm": 8, "reason": "几何下限附近"}


def q(value, quote, unit=None):
    return {"value": value, "quote": quote, **({"unit": unit} if unit else {})}


def bolt(size, quote, torque):
    return {"size": {"value": size, "quote": quote}, "property_class": {"value": "8.8", "quote": quote}, "tightening_torque": q(torque, f"拧紧力矩 {torque} N·m", "N·m"),
            "friction": q(0.12, "螺钉的摩擦系数都是 0.12")}


CONDS = {
    "center_distance": q(120, "中心距 120 mm", "mm"),
    "pinion": {"pitch_diameter": q(60, "小齿轮分度圆直径 60 mm", "mm"), "tip_diameter": q(65, "齿顶圆直径 65 mm", "mm")},
    "gear": {"pitch_diameter": q(180, "大齿轮分度圆直径 180 mm", "mm"), "tip_diameter": q(185, "齿顶圆直径 185 mm", "mm")},
    "face_width": q(30, "齿宽 30 mm", "mm"), "pressure_angle": q(20, "压力角 20°"), "centered_quote": "两个齿轮都装在两轴承的正中间",
    "torque": q(50, "扭矩 50 N·m", "N·m"), "alternating": True, "nature_quote": "长期反复作用，正反转都有", "no_overhung_quote": "没有外加的径向力和轴向力",
    "pinion_bearing": {"model": "6008", "quote": "深沟球轴承 6008"}, "gear_bearing": {"model": "6010", "quote": "深沟球轴承 6010"},
    "axis_height": q(135, "轴线到安装底面高 135 mm", "mm"), "side_clearance": q(10, "齿轮端面到箱体内壁 10 mm", "mm"), "tip_clearance": q(12, "箱顶的内壁 12 mm", "mm"),
    "bottom_clearance": q(25, "到箱底内壁不小于 25 mm", "mm"), "cover_screws": {"size": {"value": "M5", "quote": "4 个 M5 螺钉"}, "count": q(4, "4 个 M5 螺钉")},
    "bolts_joint": bolt("M8", "M8 的 8.8 级内六角螺钉", 22), "bolts_base": bolt("M10", "4 个 M10 的 8.8 级内六角螺钉", 44),
    "interface_friction": q(0.15, "摩擦系数 0.15"), "material": {"id": "HT200", "quote": "材料 HT200"}, "required_safety": q(2, "安全系数不小于 2"),
    "max_center_change": q(0.02, "中心距变化不超过 0.02 mm", "mm"), "questions": []}


class Script:
    def __init__(self, *answers):
        self.answers = list(answers)

    def complete(self, req):
        return {"id": "s", "tool_input": copy.deepcopy(self.answers.pop(0)), "simulated": True}


@pytest.fixture(scope="module")
def lib():
    from kb.library import JsonLibrary

    return JsonLibrary(D.ROOT / "data" / "library")


@pytest.fixture(scope="module")
def cond(lib):
    c, rejected, missing, _ = D.check_conditions(CONDS, TEXT, lib)
    assert not rejected and not missing, (rejected, missing)
    return c


def items(rep):
    return {i["item"]: i for i in rep["items"]}


def test_bearing_sizes_come_from_the_library(cond):
    assert (cond["pinion_bearing"]["outer_d_mm"], cond["pinion_bearing"]["width_mm"], cond["gear_bearing"]["outer_d_mm"], cond["gear_bearing"]["width_mm"]) == (68, 15, 80, 16)


@pytest.mark.parametrize(("path", "word"), [
    (("centered_quote",), "正中间"), (("no_overhung_quote",), "外伸端"), (("pressure_angle",), "压力角"), (("pinion", "tip_diameter"), "小齿轮的分度圆直径和齿顶圆直径"),
    (("gear_bearing",), "大齿轮轴的轴承"), (("bottom_clearance",), "箱底的最小距离"), (("cover_screws", "count"), "端盖螺钉的规格"),
    (("bolts_joint", "tightening_torque"), "合箱螺钉的拧紧力矩"), (("bolts_base", "size"), "地脚螺钉的规格"), (("interface_friction",), "接合面摩擦系数"), (("material",), "材料")])
def test_a_missing_condition_is_asked_for(lib, path, word):
    c = copy.deepcopy(CONDS)
    d = c
    for k in path[:-1]:
        d = d[k]
    del d[path[-1]]
    res = D.design(TEXT, Script(c), lib)
    assert res["status"] == "needs_input" and any(word in m for m in res["missing"]), res["missing"]


def test_centre_distance_must_agree_with_the_gears(lib):
    c = copy.deepcopy(CONDS)
    c["center_distance"] = q(125, "中心距 125 mm", "mm")
    assert any("对不上" in m for m in D.check_conditions(c, TEXT.replace("中心距 120 mm", "中心距 125 mm"), lib)[2])


def test_forces_by_hand(cond):
    """圆周力 2 × 50 N·m / 60 mm = 1666.7 N；径向力 × tan 20°；两根轴上大小相等、方向相反；总力矩 = 两轴扭矩之和"""
    fwd, rev = D.cases(cond)
    ft = 2 * 50e3 / 60
    assert fwd["tangential_n"] == pytest.approx(ft) and fwd["radial_n"] == pytest.approx(ft * math.tan(math.radians(20)))
    for c in (fwd, rev):
        assert [sum(b[i] for b in c["bearings"]) for i in (1, 2)] == pytest.approx([0, 0])
        assert c["bearings"][0][1] < 0 < c["bearings"][1][1]                                     # 两轮互相推开
        assert abs(2 * sum(y * fz for y, _, fz in c["bearings"])) / 1000 == pytest.approx(50 + 50 * 180 / 60)
    assert fwd["bearings"][1][2] == -rev["bearings"][1][2] > 0


def test_inside_size_and_screw_places(cond):
    g = D.geometry(OK, cond)
    assert g["inner_half_mm"] == 25 and g["inner_y_mm"] == [-44.5, 224.5] and g["roof_mm"] == 239.5 and g["height_mm"] == 247.5
    s1, s2 = -g["joint"]["y_mm"][0], g["joint"]["y_mm"][2] - 120
    for s, r in ((s1, 46), (s2, 52)):                        # 螺钉头（Ø13）整个落在凸台根部圆角以外的平面上
        assert s - 6.5 >= math.sqrt((r + 4) ** 2 - (15 + 4) ** 2) + 1
    assert s1 + 6.5 + 1 <= g["joint"]["y_mm"][1] + 6.5 and all(y * 2 == int(y * 2) for y in g["joint"]["y_mm"])
    assert g["base"]["y_mm"][0] + 8 < g["inner_y_mm"][0] - 8 - 19.5                            # 地脚螺钉头在凸缘外面


def test_a_far_flange_end_gets_another_row(cond):
    wide = {**cond, "tip_clearance_mm": 30.0}
    assert len(D.geometry(OK, wide)["joint"]["y_mm"]) > len(D.geometry(OK, cond)["joint"]["y_mm"])


def test_joint_and_foundation_by_hand(cond):
    rep = D.evaluate(OK, cond)
    it, g = items(rep), rep["geometry"]
    ft, fr = 2 * 50e3 / 60, 2 * 50e3 / 60 * math.tan(math.radians(20))
    f0 = D.F.preload(cond["bolts_joint"])["preload_n"]
    y = g["joint"]["y_mm"]
    a, b = 120 - y[1], y[2] - 120
    assert it["合箱面不分开（大齿轮轴轴承）"]["value"] == pytest.approx(f0 / (ft / 2 * max(a, b) / (a + b)), abs=0.01)
    assert it["合箱面防滑（大齿轮轴轴承）"]["value"] == pytest.approx((2 * f0 - ft / 2) * 0.15 / (fr / 2), abs=0.01)
    f1 = D.F.preload(cond["bolts_base"])["preload_n"]
    span = g["base"]["y_mm"][1] - g["base"]["y_mm"][0]
    assert it["地脚不分开"]["value"] == pytest.approx(f1 / (200e3 / span / 2), abs=0.01)
    lx, wy = 2 * g["half_length_mm"], 224.5 + 44.5 + 2 * (8 + 38)
    assert it["地脚不掀起"]["value"] == pytest.approx(4 * f1 / (lx * wy) / (200e3 / (lx * wy ** 2 / 6)), abs=0.01)
    f = math.hypot(ft, fr) / 2
    ring = 6 * 0.318 * f * 46 / (27.5 * 144) + f / (2 * 27.5 * 12)
    assert it["轴承孔壁的名义强度"]["value"] == pytest.approx(D.H.allowable("HT200", 15)["fatigue_mpa"] / ring, abs=0.01)


@pytest.mark.parametrize(("change", "item"), [
    ({"wall_mm": 6}, "箱壁厚"), ({"boss_wall_mm": 10}, "轴承孔壁厚"), ({"flange_thickness_mm": 18}, "相邻壁厚比"), ({"wall_mm": 7}, "相邻壁厚比"), ({"side_flange_mm": 18}, "轴承一侧伸出"),
    ({"end_flange_mm": 12}, "两端凸缘伸出"), ({"foot_end_mm": 32}, "地脚孔边到底脚外边"), ({"foot_thickness_mm": 18, "wall_mm": 9}, "大齿轮齿顶到箱底"), ({"rib_thickness_mm": 6}, "筋厚"),
    ({"boss_wall_mm": 11, "flange_thickness_mm": 16}, "轴承孔壁的名义强度")])
def test_bad_proposals_fail_on_the_right_item(cond, change, item):
    rep = D.evaluate({**OK, **change}, cond)
    assert item in [i["item"] for i in rep["items"] if i["status"] == "fail"], [i for i in rep["items"] if i["status"] != "pass"]


def test_no_room_for_the_middle_screw(cond):
    tight = {**cond, "center_distance_mm": 105.0}
    assert "中间合箱螺钉头的位置" in [i["item"] for i in D.evaluate(OK, tight)["items"] if i["status"] == "fail"]


@pytest.mark.parametrize("change", [{"wall_mm": 0}, {"wall_mm": "厚"}, {"boss_wall_mm": 25}, {"end_flange_mm": 5}, {"flange_thickness_mm": 45}])
def test_shapes_that_cannot_be_made_are_refused(cond, change):
    with pytest.raises(D.Invalid):
        D.geometry({**OK, **change}, cond)


def test_two_models_read_back_and_a_wrong_one_is_caught(cond, tmp_path):
    pytest.importorskip("gmsh")
    from assist import gearbox_model as M

    rep = D.evaluate(OK, cond)
    assert rep["overall"] == "pass", L.feedback(rep)
    g, mass = rep["geometry"], 0.0
    for k, (part, _) in enumerate(M.PARTS):
        f = tmp_path / f"{part}.step"
        b = M.build_part(g, f, part)
        assert D.volumes_mm3(g)[k] <= b["volume_mm3"] <= D.volumes_mm3(g)[k] + 1.5 * D.fillet_gain_mm3(g)[k]
        rb = M.readback(g, f, "HT200", part)
        assert rb["overall"] == "pass", rb["problems"]
        mass += rb["measurement"]["mass_kg"]
        for change in ({"wall_mm": 8.5}, {"flange_thickness_mm": 14}, {"boss_wall_mm": 12.5}, {"end_flange_mm": 21}):
            assert M.readback(D.geometry({**OK, **change}, cond), f, "HT200", part)["overall"] == "fail", (part, change)
    assert mass == pytest.approx(rep["mass_kg"], rel=3e-3)


def test_fea_model_is_one_half_with_a_symmetry_face(cond, tmp_path):
    pytest.importorskip("gmsh")
    from assist import gearbox_model as M

    g = D.evaluate(OK, cond)["geometry"]
    b = M.build_part(g, tmp_path / "h.step", "both", half=True)
    s = M.study(g, b["step"], "HT200", D.cases(cond)[0], 16.0)
    assert [x["type"] for x in s["supports"]] == ["fixed", "symmetry"] and len(s["supports"][0]["faces"]) == 2 and s["supports"][1]["faces"]
    assert [x["force_n"] for x in s["loads"]] == [[0.0, *x[1:]] for x in D.cases(cond)[0]["bearings"]]
    n, c = 2 * len(g["joint"]["y_mm"]), lambda d: math.pi * d * d / 4
    whole = sum(D.volumes_mm3(g)) + n * 15 * (c(6.75) + c(9)) + 16 * c(4.2) * 12.4                    # 整箱 = 两件加回合箱螺孔、端盖螺孔
    assert whole <= 2 * b["volume_mm3"] <= whole + 1.5 * sum(D.fillet_gain_mm3(g))


def _step(vm, moves, **kw):
    probes = [{"id": f"{t}{k}{i}", "distance_mm": 0.1, "u_mm": [0, moves[k] * (1.5 if t == "o" else 1.0), 0]} for t in "mio" for k in (0, 1) for i in range(4)]
    items = [{"name": "网格质量", "verdict": "pass", "text": ""}, {"name": "网格收敛", "verdict": "unknown", "text": "没做"}]
    return {"status": "ok", "data": {"steps": [{"vm_max_mpa": vm, "probes": probes, "trust": {"items": items}, **kw}]}}


def test_mesh_error_is_added_before_judging(cond):
    from assist import gearbox_model as M

    g = D.evaluate(OK, cond)["geometry"]
    r = M.MESH_MM[0] / M.MESH_MM[1]
    err = 3 * (12 - 10) / (r * r - 1)
    got, run = M.judge(g, cond, D.cases(cond)[0], [_step(10.0, (-0.001, 0.002)), _step(12.0, (-0.001, 0.003))])
    limit = D.H.allowable("HT200", 15)["fatigue_mpa"]
    assert got[0]["value"] == pytest.approx(limit / (12 + err), abs=0.011) and run["vm_error_mpa"] == pytest.approx(err, abs=1e-3)
    assert got[1]["value"] == pytest.approx(0.004 + 3 * 0.001 / (r * r - 1), abs=1e-5) and got[1]["status"] == "pass"
    assert run["movement"]["tilt"] == pytest.approx(0.0015 / g["boss_length_mm"])
    bad = _step(12.0, (0, 0))
    bad["data"]["steps"][0]["trust"]["items"][0]["verdict"] = "unknown"
    assert M.judge(g, cond, D.cases(cond)[0], [_step(10.0, (0, 0)), bad])[0][0]["status"] == "unknown"
    assert M.judge(g, cond, D.cases(cond)[0], [{"status": "error", "messages": ["x"]}, bad])[0][0]["status"] == "unknown"


def test_both_halves_go_into_the_enterprise_library(lib, cond, tmp_path):
    pytest.importorskip("gmsh")
    from freecad_addon.core import ai_design as C
    from kb.enterprise import EnterpriseLibrary

    good = {"items": [L.item("有限元强度（正转）", "pass", 5.0, 2.0)], "overall": "pass", "runs": []}
    res = D.design(TEXT, Script(CONDS, OK, OK), lib, finish=lambda *_: good)
    assert res["status"] == "pass", [r["feedback"] for r in res["rounds"]]
    out = tmp_path / "o"
    from assist import gearbox_model as M

    gen = M.generate(res, out)
    assert gen["readback"] == "pass" and [p["part"] for p in gen["parts"]] == ["base", "lid"] and "箱座" in C.model_line(gen)
    assert [(r["kind"], r["qty"]) for r in gen["bom"]] == [("custom_part", 1), ("custom_part", 1), ("fastener", 2 * len(res["rounds"][0]["geometry"]["joint"]["y_mm"])), ("fastener", 4)]
    (out / "design-record.json").write_text(json.dumps(res, ensure_ascii=False, default=str), encoding="utf-8")
    assert "合箱螺钉" in C.rounds_html(res)
    ent = EnterpriseLibrary(tmp_path / "ent", create=True)
    comp = C.confirm(ent, {"result": res, "model": gen, "out_dir": str(out), "replay": False, "kind": "减速箱箱体"}, drawing_no="GB-1", name="箱体", enterprise="示范（虚构）", actor="张工")
    ids = comp["id"].split("、")
    assert len(ids) == 2 and all(ent.get(i) is not None for i in ids)


def test_impossible_requirement_stops_without_a_model(lib, tmp_path):
    from freecad_addon.core import ai_design as C

    c = copy.deepcopy(CONDS)
    c["torque"] = q(900, "扭矩 900 N·m", "N·m")
    out = C.run(TEXT.replace("扭矩 50 N·m", "扭矩 900 N·m"), Script(c, *[{**OK, "foot_end_mm": 38 + k} for k in range(4)]), lib, tmp_path, kind="减速箱箱体")
    assert out["result"]["status"] == "stuck" and out["model"] is None and not (tmp_path / "base.step").exists()


REC = Path(D.RECORDINGS_DIR)


@pytest.mark.skipif(not (REC / "fea.json").is_file(), reason="还没有录制")
def test_recorded_design_replays(lib, tmp_path):
    from freecad_addon.core import ai_design as C

    kind = "减速箱箱体"
    out = C.run(C.example_text(kind), C.example_client(kind), lib, tmp_path, kind=kind, replay=True)
    assert out["result"]["status"] == "pass", [r["feedback"] for r in out["result"]["rounds"]]
    assert not out["result"]["rejected"] and out["model"]["readback"] == "pass"
