"""AI 设计电机安装支架（ADR-0331）：条件核对、手算、造型回读、循环结局。AI 与有限元用给定的结果代替"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from assist import bracket_design as D
from assist import part_loop as L

TEXT = D.EXAMPLE.read_text(encoding="utf-8").replace("\r\n", "\n")
RIBS = {"length_mm": 90, "width_mm": 98, "base_thickness_mm": 8, "plate_thickness_mm": 8, "rib_thickness_mm": 5, "hole_x1_mm": 22, "hole_x2_mm": 80,
        "hole_pitch_y_mm": 60, "reason": "加筋"}
PLAIN = {"length_mm": 80, "width_mm": 86, "base_thickness_mm": 12, "plate_thickness_mm": 13, "rib_thickness_mm": 0, "hole_x1_mm": 27, "hole_x2_mm": 70,
         "hole_pitch_y_mm": 66, "reason": "不加筋"}


def q(value, quote, unit=None):
    return {"value": value, "quote": quote, **({"unit": unit} if unit else {})}


def bolts(t, quote):
    return {"property_class": {"value": "8.8", "quote": "8.8 级"}, "tightening_torque": q(t, quote, "N·m"), "friction": q(0.12, "螺钉的摩擦系数 0.12")}


def load(name, alt, nature, f, t):
    return {"name": name, "alternating": alt, "nature_quote": nature, "belt_force": q(f, f"皮带力 {f} N", "N"), "direction": "down",
            "direction_quote": "皮带力方向竖直向下", "offset": q(25, "带轮中心离电机安装面 25 mm", "mm"), "torque": q(t, f"扭矩 {t} N·m", "N·m")}


CONDS = {
    "motor": {"model": "SGM7J-08A", "quote": "伺服电机 SGM7J-08A"}, "axis_height": q(80, "轴线到支架安装底面高 80 mm", "mm"),
    "loads": [load("平时运转", True, "平时运转反复作用的载荷", 300, 2.39), load("急加速", False, "偶尔一次的急加速", 700, 8.36)],
    "bolts_motor": bolts(9, "拧紧力矩 9 N·m"), "bolts_base": {**bolts(22, "拧紧力矩 22 N·m"), "size": {"value": "M8", "quote": "4 个 M8 的 8.8 级"}},
    "interface_friction": q(0.15, "接合面摩擦系数 0.15"), "material": {"id": "6061-T6", "quote": "材料 6061-T6 铝合金"},
    "required_safety": q(1.5, "安全系数不小于 1.5"), "max_displacement": q(0.05, "位移不超过 0.05 mm", "mm"),
    "max_width": q(120, "支架宽不超过 120 mm", "mm"), "max_length": q(120, "底板长不超过 120 mm", "mm"), "questions": []}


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
    assert not rejected and not missing
    return c


def items(rep):
    return {i["item"]: i for i in rep["items"]}


def test_motor_interface_comes_from_the_library(cond):
    m = cond["motor"]
    assert (m["size"], m["count"], m["pcd_mm"], m["pilot_mm"], m["mass_kg"], m["body_length_mm"]) == ("M6", 4, 90, 70, 2.2, 97)      # Ø7 通孔 → 攻 M6
    assert cond["bolts_motor"]["size"] == "M6" and cond["bolts_base"]["size"] == "M8"


@pytest.mark.parametrize(("path", "word"), [
    (("loads", 1, "direction_quote"), "皮带力朝哪个方向"), (("loads", 0, "offset"), "皮带轮中心离电机安装面多远"), (("bolts_base", "tightening_torque"), "底板螺钉的拧紧力矩"),
    (("bolts_motor", "friction"), "电机螺钉的拧紧力矩和摩擦系数"), (("axis_height",), "电机轴线高度"), (("bolts_base", "size"), "底板螺钉的规格"), (("motor",), "电机（零件库")])
def test_a_missing_condition_is_asked_for(lib, path, word):
    c = copy.deepcopy(CONDS)
    d = c
    for k in path[:-1]:
        d = d[k]
    del d[path[-1]]
    res = D.design(TEXT, Script(c), lib)
    assert res["status"] == "needs_input" and any(word in m for m in res["missing"]), res["missing"]


def test_resultants_by_hand(cond):
    """底板螺栓组形心处的弯矩：皮带 700 N 在 x = 8 − 25 = −17，自重 21.58 N 在 x = 8 + 48.5；形心 x = 51"""
    g = D.geometry(RIBS, cond)
    f, m = D.resultant(cond["loads"][1], g, cond, (51.0, 0.0, 0.0))
    assert f == pytest.approx([0, 0, -721.582])
    assert m == pytest.approx([8.36, -(700 * 68 - 21.582 * 5.5) / 1000, 0], abs=1e-6)


def test_lift_off_margin_by_hand(cond):
    """接触面 90 × 98：预紧 4·F0 / A 减去偏心（孔形心比底面形心偏 6 mm）；外载弯矩 / 截面系数"""
    from assist.flange_design import preload

    g = D.geometry(RIBS, cond)
    f0 = preload(cond["bolts_base"])["preload_n"]
    a, wy, wx = 90 * 98, 98 * 90 ** 2 / 6, 90 * 98 ** 2 / 6
    my = 700 * (45 + 17) - 21.582 * (56.5 - 45)
    want = (4 * f0 / a - 4 * f0 * 6 / wy) / (my / wy + 8360 / wx)
    assert items(D.evaluate(RIBS, cond))["底板不掀起（急加速）"]["value"] == pytest.approx(want, abs=0.01)
    assert g["height_mm"] == 120


def test_upright_displacement_matches_the_beam_formula(cond):
    """不加筋、止口孔缩到几乎没有、只有恒定弯矩：位移 = M·h² / (2·E·I)"""
    c = copy.deepcopy(cond)
    c["motor"].update(pilot_mm=1e-3, mass_kg=1e-9, pcd_mm=60.0)
    c["loads"] = [{**c["loads"][1], "torque_nm": 0.0}]
    c["max_displacement_mm"] = 1.0
    m, h, i = 700 * (25 - 6.5), 80 - 12, 86 * 13 ** 3 / 12
    assert items(D.evaluate(PLAIN, c))["立板弯曲位移（手算）"]["value"] == pytest.approx(m * h ** 2 / (2 * 68900 * i), rel=0.02)


@pytest.mark.parametrize(("base", "change", "item"), [
    (RIBS, {"width_mm": 92}, "筋到电机的间隙"), (RIBS, {"hole_pitch_y_mm": 72}, "螺钉头到筋的间隙"), (RIBS, {"hole_x1_mm": 17}, "螺钉头到立板的间隙"),
    (RIBS, {"hole_x2_mm": 85}, "底板孔边到外端"), (RIBS, {"width_mm": 122}, "支架宽度"), (RIBS, {"length_mm": 125}, "底板长度"), (PLAIN, {"width_mm": 78}, "支架宽比电机法兰宽"),
    (PLAIN, {"base_thickness_mm": 33}, "电机下方放得下螺钉头"), (PLAIN, {"plate_thickness_mm": 8, "hole_x1_mm": 22}, "立板弯曲位移（手算）")])
def test_bad_proposals_fail_on_the_right_item(cond, base, change, item):
    rep = D.evaluate({**base, **change}, cond)
    assert item in [i["item"] for i in rep["items"] if i["status"] == "fail"], [i for i in rep["items"] if i["status"] != "pass"]


@pytest.mark.parametrize("p", [RIBS, PLAIN], ids=["ribs", "plain"])
def test_step_reads_back_and_a_wrong_model_is_caught(cond, tmp_path, p):
    pytest.importorskip("gmsh")
    from assist import bracket_model as M

    g = D.evaluate(p, cond)["geometry"]
    M.build_step(g, tmp_path / "a.step")
    rb = M.readback(g, tmp_path / "a.step", "6061-T6")
    assert rb["overall"] == "pass", rb["problems"]
    assert rb["measurement"]["mass_kg"] == pytest.approx(D.evaluate(p, cond)["mass_kg"], rel=2e-3)
    for change in ({"hole_x1_mm": 24}, {"plate_thickness_mm": p["plate_thickness_mm"] + 1}, {"rib_thickness_mm": 6}):
        assert M.readback(D.geometry({**p, **change}, cond), tmp_path / "a.step", "6061-T6")["overall"] == "fail", change


def test_displacement_beyond_the_limit_goes_back_to_the_ai(lib):
    calls = []

    def fin(rd, cond, work):
        calls.append(rd["proposal"]["plate_thickness_mm"])
        st = "fail" if len(calls) == 1 else "pass"
        return {"items": [L.item("有限元位移（急加速）", st, 0.06, "≤ 0.05 mm")], "overall": st}
    res = D.design(TEXT, Script(CONDS, RIBS, RIBS, {**RIBS, "plate_thickness_mm": 9, "hole_x1_mm": 23}), lib, finish=fin)
    assert res["status"] == "pass" and calls == [8, 9]


def test_impossible_requirement_stops_without_a_model(lib, tmp_path):
    from freecad_addon.core import ai_design as C

    c = copy.deepcopy(CONDS)
    c["max_displacement"] = q(0.0001, "位移不超过 0.0001 mm", "mm")
    text = TEXT.replace("0.05 mm", "0.0001 mm")
    props = [{**PLAIN, "plate_thickness_mm": 13 + k, "hole_x1_mm": 27 + k} for k in range(4)]
    out = C.run(text, Script(c, *props), lib, tmp_path, kind="电机安装支架")
    assert out["result"]["status"] == "stuck" and out["model"] is None and not (tmp_path / "part.step").exists()


REC = Path(D.RECORDINGS_DIR)


@pytest.mark.skipif(not (REC / "fea.json").is_file(), reason="还没有录制")
def test_recorded_design_replays(lib, tmp_path):
    from freecad_addon.core import ai_design as C

    kind = "电机安装支架"
    out = C.run(C.example_text(kind), C.example_client(kind), lib, tmp_path, kind=kind, replay=True)
    assert out["result"]["status"] == "pass", [r["feedback"] for r in out["result"]["rounds"]]
    assert not out["result"]["rejected"]
