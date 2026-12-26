"""AI 设计轴承座（ADR-0332）：条件核对、手算、造型回读、循环结局。AI 与有限元用给定的结果代替"""

from __future__ import annotations

import copy
import math
from pathlib import Path

import pytest

from assist import housing_design as D
from assist import part_loop as L
from engine import bolt_group as B

TEXT = D.EXAMPLE.read_text(encoding="utf-8").replace("\r\n", "\n")
ONE = {"width_mm": 90, "length_mm": 18, "base_thickness_mm": 9, "barrel_diameter_mm": 52, "holes_per_side": 1, "hole_pitch_y_mm": 72, "hole_pitch_x_mm": 0,
       "rib_thickness_mm": 0, "reason": "每侧 1 个螺钉"}
RIB = {"width_mm": 100, "length_mm": 38, "base_thickness_mm": 8, "barrel_diameter_mm": 52, "holes_per_side": 2, "hole_pitch_y_mm": 76, "hole_pitch_x_mm": 24,
       "rib_thickness_mm": 5, "reason": "加筋"}


def q(value, quote, unit=None):
    return {"value": value, "quote": quote, **({"unit": unit} if unit else {})}


def load(name, f, word, d):
    return {"name": name, "alternating": True, "nature_quote": "都是反复作用的", "radial_force": q(f, f"{word} {f} N", "N"), "direction": d, "direction_quote": f"{word} {f} N"}


CONDS = {
    "bearing": {"model": "6201", "quote": "深沟球轴承 6201"}, "axis_height": q(45, "轴线到安装底面高 45 mm", "mm"),
    "outer_ring_still_quote": "轴承外圈不转，载荷方向不随外圈转", "speed": q(5500, "转速 5500 r/min", "r/min"), "life": q(20000, "寿命不少于 20000 h", "h"),
    "equivalent_load": q(371, "当量载荷 371 N", "N"), "loads": [load("向上", 555, "向上", "up"), load("向下", 270, "向下", "down"), load("水平", 297, "水平", "side")],
    "cover_screws": {"size": {"value": "M4", "quote": "4 个 M4 螺钉"}, "count": q(4, "4 个 M4 螺钉")},
    "bolts_base": {"size": {"value": "M6", "quote": "M6 的 8.8 级"}, "property_class": {"value": "8.8", "quote": "8.8 级"}, "tightening_torque": q(9, "拧紧力矩 9 N·m", "N·m"),
                   "friction": q(0.12, "螺钉的摩擦系数 0.12")},
    "interface_friction": q(0.15, "摩擦系数 0.15"), "material": {"id": "HT200", "quote": "材料 HT200"}, "required_safety": q(2, "安全系数不小于 2"),
    "max_displacement": q(0.01, "位移不超过 0.01 mm", "mm"), "max_width": q(120, "底脚宽不超过 120 mm", "mm"), "questions": []}


class Script:
    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def complete(self, req):
        self.requests.append(req)
        return {"id": f"s{len(self.requests)}", "tool_input": copy.deepcopy(self.answers.pop(0)), "simulated": True}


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


def test_bearing_dimensions_come_from_the_library(cond):
    b = cond["bearing"]
    assert (b["outer_d_mm"], b["width_mm"], b["shoulder_max_d_mm"], b["fillet_max_mm"], b["cr_n"]) == (32, 10, 28, 0.6, 7500)
    g = D.geometry(ONE, cond)
    assert (g["bore_d_mm"], g["bore_depth_mm"], g["shoulder_d_mm"], g["bore_fillet_mm"], g["hole_x_mm"]) == (32, 12, 28, 0.6, [7.0])


@pytest.mark.parametrize(("path", "word"), [
    (("outer_ring_still_quote",), "外圈转不转"), (("loads", 1, "direction_quote"), "径向力朝哪个方向"), (("bolts_base", "tightening_torque"), "底脚螺钉的拧紧力矩"),
    (("axis_height",), "轴线高度"), (("speed",), "转速"), (("life",), "轴承寿命要求"), (("cover_screws", "count"), "端盖螺钉的个数"), (("bolts_base", "size"), "底脚螺钉的规格"),
    (("bearing",), "轴承（零件库"), (("interface_friction",), "接合面摩擦系数")])
def test_a_missing_condition_is_asked_for(lib, path, word):
    c = copy.deepcopy(CONDS)
    d = c
    for k in path[:-1]:
        d = d[k]
    del d[path[-1]]
    res = D.design(TEXT, Script(c), lib)
    assert res["status"] == "needs_input" and any(word in m for m in res["missing"]), res["missing"]


def test_axial_force_needs_an_equivalent_load_and_cover_screw_torque(lib):
    text = TEXT.replace("没有轴向力", "轴向力 100 N").replace("当量载荷 371 N，", "")
    c = copy.deepcopy(CONDS)
    del c["equivalent_load"]
    c["loads"][0]["axial_force"] = q(100, "轴向力 100 N", "N")
    miss = " ".join(D.check_conditions(c, text, lib)[2])
    assert "当量载荷" in miss and "端盖螺钉的拧紧力矩" in miss


def test_other_materials_are_refused(lib):
    c = {**copy.deepcopy(CONDS), "material": {"id": "Q235", "quote": "材料 Q235"}}
    _, rejected, missing, _ = D.check_conditions(c, TEXT.replace("材料 HT200", "材料 Q235"), lib)
    assert any("只会 HT200" in r for r in rejected) and any("材料" in m for m in missing)


@pytest.mark.parametrize(("wall", "static", "fatigue"), [(8, 200, 50), (18, 180, 45), (38, 155, 38.75), (60, 130, 32.5)])
def test_grey_iron_gets_weaker_with_thickness(wall, static, fatigue):
    a = D.allowable("HT200", wall)
    assert (a["static_mpa"], a["fatigue_mpa"]) == pytest.approx((static, fatigue))
    assert D.allowable("HT200", 4)["scale"] is None and D.allowable("Q235", 20)["scale"] is None


def test_bearing_life_by_hand(cond):
    assert D.life_item(cond)["value"] == pytest.approx(1e6 / (60 * 5500) * (7500 / 371) ** 3, abs=1)


def test_bolts_in_one_line_carry_the_moment_that_tips_the_line():
    r = B.check([(7, -36), (7, 36)], 9000, 0.15, fy=297, mx=-13.365)       # 13.365 N·m / 72 mm = 185.6 N
    assert [b["axial_n"] for b in r["bolts"]] == pytest.approx([185.625, -185.625])
    with pytest.raises(B.BoltGroupError, match="绕这条线"):
        B.check([(7, -36), (7, 36)], 9000, 0.15, my=1.0)
    s = 1 / math.sqrt(2)
    r = B.forces([(-10 * s, -10 * s), (10 * s, 10 * s)], mx=0.2 * s, my=-0.2 * s)      # 斜着的一排：0.2 N·m / 20 mm = 10 N
    assert [b["axial_n"] for b in r] == pytest.approx([-10, 10])


def test_lift_off_margin_by_hand(cond):
    """底面 90 × 18，螺钉在 x = 7（底面形心 9）：预紧压力扣掉偏心；向上 555 N 作用在 x = 7"""
    f0 = D.F.preload(cond["bolts_base"])["preload_n"]
    a, wy = 90 * 18, 90 * 18 ** 2 / 6
    want = (2 * f0 / a - 2 * f0 * 2 / wy) / (555 / a + 555 * 2 / wy)
    assert items(D.evaluate(ONE, cond))["底脚不掀起（向上）"]["value"] == pytest.approx(want, abs=0.01)


def test_foot_and_ring_stress_by_hand(cond):
    it = items(D.evaluate(ONE, cond))
    foot = 6 * (555 / 2) * (72 - 52) / 2 / ((18 - 6.6) * 81)
    side = 6 * (297 * 45 / 72) * (72 - 52) / 2 / ((18 - 6.6) * 81)
    ring = 6 * 0.318 * 555 * 21 / (18 * 100) + 555 / (2 * 18 * 10)
    assert it["底脚的名义强度"]["value"] == pytest.approx(45 / max(foot, side), abs=0.01)
    assert it["孔筒的名义强度"]["value"] == pytest.approx(45 / ring, abs=0.01)


@pytest.mark.parametrize(("base", "change", "item"), [
    (ONE, {"barrel_diameter_mm": 48}, "孔壁厚"), (ONE, {"length_mm": 16}, "挡肩厚"), (ONE, {"base_thickness_mm": 4}, "底脚厚"), (ONE, {"hole_pitch_y_mm": 68}, "螺钉头到立座的间隙"),
    (ONE, {"hole_pitch_y_mm": 80}, "底脚孔边到外边"), (ONE, {"width_mm": 122}, "底脚宽度"), (ONE, {"length_mm": 24}, "底脚不掀起（向上）"), (ONE, {"base_thickness_mm": 6}, "底脚的名义强度"),
    (RIB, {"rib_thickness_mm": 7}, "螺钉头到筋的间隙"), (RIB, {"hole_pitch_x_mm": 32}, "底脚孔边到端面"), (RIB, {"rib_thickness_mm": 0, "hole_pitch_x_mm": 10}, "前后螺钉头的间隙")])
def test_bad_proposals_fail_on_the_right_item(cond, base, change, item):
    rep = D.evaluate({**base, **change}, cond)
    assert item in [i["item"] for i in rep["items"] if i["status"] == "fail"], [i for i in rep["items"] if i["status"] != "pass"]


def test_a_margin_just_short_is_not_shown_as_met(cond):
    it = items(D.evaluate({**ONE, "width_mm": 84, "length_mm": 17, "base_thickness_mm": 8, "hole_pitch_y_mm": 70}, cond))["底脚的名义强度"]
    assert it["status"] == "fail" and it["value"] < it["limit"]


@pytest.mark.parametrize("change", [{"rib_thickness_mm": 5}, {"holes_per_side": 3}, {"length_mm": 12}, {"width_mm": 50}, {"width_mm": "宽"}])
def test_shapes_that_cannot_be_made_are_refused(cond, change):
    with pytest.raises(D.Invalid):
        D.geometry({**ONE, **change}, cond)


def test_axial_force_needs_two_screws_a_side(cond):
    c = copy.deepcopy(cond)
    c["loads"][0]["axial_force_n"] = 100.0
    c["cover_screws"].update(property_class="8.8", tightening_torque_nm=2.8, friction=0.12)
    assert items(D.evaluate(ONE, c))["底脚螺钉数"]["status"] == "fail"
    it = items(D.evaluate(RIB, c))
    f0 = D.F.preload(c["cover_screws"])["preload_n"]
    assert it["端盖不分开"]["value"] == pytest.approx(f0 / 25, abs=0.01) and it["端盖螺纹咬合强度"]["status"] == "pass"


@pytest.mark.parametrize("p", [ONE, RIB], ids=["one", "rib"])
def test_step_reads_back_and_a_wrong_model_is_caught(cond, tmp_path, p):
    pytest.importorskip("gmsh")
    from assist import housing_model as M

    rep = D.evaluate(p, cond)
    assert rep["overall"] == "pass", L.feedback(rep)
    M.build_step(rep["geometry"], tmp_path / "a.step")
    rb = M.readback(rep["geometry"], tmp_path / "a.step", "HT200")
    assert rb["overall"] == "pass", rb["problems"]
    assert rb["measurement"]["mass_kg"] == pytest.approx(rep["mass_kg"], rel=2e-3)
    for change in ({"length_mm": p["length_mm"] + 1}, {"hole_pitch_y_mm": p["hole_pitch_y_mm"] + 1}, {"barrel_diameter_mm": 53}, {"base_thickness_mm": 10}):
        assert M.readback(D.geometry({**p, **change}, cond), tmp_path / "a.step", "HT200")["overall"] == "fail", change


def test_fea_study_loads_the_bore_and_holds_the_feet(cond, tmp_path):
    pytest.importorskip("gmsh")
    from assist import housing_model as M

    g = D.evaluate(RIB, cond)["geometry"]
    M.build_step(g, tmp_path / "a.step")
    s = M.study(g, tmp_path / "a.step", "HT200", cond["loads"][2])
    assert len(s["supports"][0]["faces"]) == 4 and [(x["type"], x["force_n"]) for x in s["loads"]] == [("bearing_load", [0.0, 297.0, 0.0])]
    probes = [{"id": f"seat{i}", "distance_mm": 0.1, "u_mm": [0, u, 0.002]} for i, u in enumerate((0.001, 0.003, 0.004, 0.0), 1)]
    assert M.center_shift({"probes": probes}) == pytest.approx(math.hypot(0.002, 0.002)) and M.center_shift({"probes": probes[:3]}) is None


def test_fea_strength_uses_the_reduced_limits(cond):
    from assist import flange_model as FM

    res = {"status": "ok", "data": {"steps": [{"trust": {"verdict": "pass"}, "safety_factor": 10.0, "vm_max_mpa": 20.0}]}}
    lim = D.allowable("HT200", 38)
    assert FM.judge(res, "HT200", {"name": "a", "alternating": True}, 2.0, lim)["value"] == 1.94
    assert FM.judge(res, "HT200", {"name": "a", "alternating": False}, 2.0, lim)["value"] == 7.75
    assert FM.judge(res, "HT200", {"name": "a", "alternating": True}, 2.0)["status"] == "unknown"       # 材料库没有收灰铸铁的疲劳极限


def test_impossible_requirement_stops_without_a_model(lib, tmp_path):
    from freecad_addon.core import ai_design as C

    c = copy.deepcopy(CONDS)
    c["life"] = q(200000, "寿命不少于 200000 h", "h")
    text = TEXT.replace("20000 h", "200000 h")
    out = C.run(text, Script(c, *[{**ONE, "width_mm": 90 + 2 * k} for k in range(4)]), lib, tmp_path, kind="轴承座")
    assert out["result"]["status"] == "stuck" and out["model"] is None and not (tmp_path / "part.step").exists()


REC = Path(D.RECORDINGS_DIR)


@pytest.mark.skipif(not (REC / "fea.json").is_file(), reason="还没有录制")
def test_recorded_design_replays(lib, tmp_path):
    from freecad_addon.core import ai_design as C

    kind = "轴承座"
    out = C.run(C.example_text(kind), C.example_client(kind), lib, tmp_path, kind=kind, replay=True)
    assert out["result"]["status"] == "pass", [r["feedback"] for r in out["result"]["rounds"]]
    assert not out["result"]["rejected"]
