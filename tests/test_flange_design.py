"""AI 设计法兰盘（ADR-0330）：条件核对、手算校核、循环的几种结局。AI 与有限元都用给定的结果代替"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from assist import flange_design as F
from assist import part_loop as L

TEXT = F.EXAMPLE.read_text(encoding="utf-8").replace("\r\n", "\n")
GOOD = {"diameter_mm": 86, "thickness_mm": 10, "boss_diameter_mm": 62, "center_bore_mm": 20, "b_count": 8, "b_pcd_mm": 74, "b_offset_deg": 22.5,
        "reason": "起步"}
LIGHT = {**GOOD, "thickness_mm": 9, "diameter_mm": 84, "b_pcd_mm": 72, "reason": "减薄"}


def q(value, quote, unit=None):
    return {"value": value, "quote": quote, **({"unit": unit} if unit else {})}


def bolts(side_t, t_quote):
    return {"property_class": {"value": "12.9", "quote": "12.9 级"}, "tightening_torque": q(side_t, t_quote, "N·m"), "friction": q(0.12, "螺钉的摩擦系数 0.12")}


CONDS = {
    "upstream": {"model": "CSF-25-100-2UH", "quote": "谐波减速器 CSF-25-100-2UH 的输出端"},
    "loads": [{"name": "正常搬运", "alternating": True, "nature_quote": "正常搬运时反复作用的载荷", "torque": q(89.5, "扭矩 89.5 N·m", "N·m"),
               "radial_force": q(185, "径向力 185 N", "N"), "radial_offset": q(60, "离减速器输出端面 60 mm", "mm")},
              {"name": "急停", "alternating": False, "nature_quote": "偶尔一次的急停", "torque": q(284, "扭矩 284 N·m", "N·m"),
               "radial_force": q(185, "径向力 185 N", "N"), "radial_offset": q(60, "离减速器输出端面 60 mm", "mm")}],
    "bolts_a": bolts(37, "拧紧力矩 37 N·m"), "bolts_b": {**bolts(15, "拧紧力矩 15 N·m"), "size": {"value": "M6", "quote": "12.9 级 M6 内六角螺钉"}},
    "interface_friction": q(0.15, "接合面摩擦系数 0.15"), "material": {"id": "45-QT", "quote": "材料 45 钢调质"},
    "required_safety": q(1.5, "安全系数不小于 1.5"), "max_diameter": q(110, "法兰外径不超过 110 mm", "mm"),
    "boss_max_diameter": q(62, "凸台直径不超过 62 mm", "mm"), "boss_height": q(3, "凸台高 3 mm", "mm"),
    "center_hole": {"needed": True, "quote": "中间开走线孔", "min_diameter": q(18, "直径不小于 18 mm", "mm")}, "questions": []}


class Script:
    """按顺序给出条件和方案"""

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def complete(self, req):
        self.requests.append(req)
        return {"id": f"s{len(self.requests)}", "tool_input": copy.deepcopy(self.answers.pop(0)), "simulated": True}


@pytest.fixture(scope="module")
def lib():
    from kb.library import JsonLibrary

    return JsonLibrary(F.ROOT / "data" / "library")


@pytest.fixture(scope="module")
def cond(lib):
    c, rejected, missing, _ = F.check_conditions(CONDS, TEXT, lib)
    assert not rejected and not missing
    return c


def fea(status, seen=None):
    def f(rd, cond, work):
        if seen is not None:
            seen.append(rd["proposal"]["thickness_mm"])
        st = status.pop(0) if isinstance(status, list) else status
        return {"items": [L.item("有限元强度（急停）", st, 1.2, 1.5, "测试给的")], "overall": st}
    return f


def test_conditions_come_from_the_text_and_the_library(cond):
    assert cond["bolts_a"]["size"] == "M8" and cond["bolts_a"]["count"] == 8 and cond["bolts_a"]["pcd_mm"] == 42     # 零件库
    assert cond["bolts_b"] == {"property_class": "12.9", "tightening_torque_nm": 15, "friction": 0.12, "size": "M6"}
    assert [x["torque_nm"] for x in cond["loads"]] == [89.5, 284] and [x["alternating"] for x in cond["loads"]] == [True, False]


@pytest.mark.parametrize(("drop", "word"), [
    (("bolts_a", "tightening_torque"), "A 面螺钉的拧紧力矩"), (("bolts_b", "friction"), "B 面螺钉的拧紧力矩和摩擦系数"),
    (("interface_friction",), "接合面摩擦系数"), (("required_safety",), "安全系数"), (("material",), "材料"), (("bolts_b", "size"), "B 面螺钉的规格"),
    (("bolts_a", "property_class"), "A 面螺钉的性能等级"), (("loads",), "载荷"), (("center_hole", "min_diameter"), "中间的孔要多大")])
def test_a_missing_condition_is_asked_for_not_assumed(lib, drop, word):
    c = copy.deepcopy(CONDS)
    d = c
    for k in drop[:-1]:
        d = d[k]
    del d[drop[-1]]
    ai = Script(c)
    res = F.design(TEXT, ai, lib, finish=fea("pass"))
    assert res["status"] == "needs_input" and any(word in m for m in res["missing"]) and not res["rounds"] and len(ai.requests) == 1


def test_a_number_not_in_the_text_is_rejected(lib):
    c = copy.deepcopy(CONDS)
    c["interface_friction"] = q(0.2, "接合面摩擦系数 0.15")
    got, rejected, missing, _ = F.check_conditions(c, TEXT, lib)
    assert "interface_friction" not in got and rejected and missing


def test_hand_checks_against_closed_form(cond):
    rep = F.evaluate(GOOD, cond)
    assert rep["overall"] == "pass"
    v = {i["item"]: i for i in rep["items"]}
    f0 = F.preload(cond["bolts_a"])["preload_n"]
    q_max = 284e3 / (8 * 21) + 185 / 8
    pull = 2 * 185 * 60 / (8 * 21)
    assert v["A 面防滑（急停）"]["value"] == pytest.approx(0.15 * (f0 - pull) / q_max, rel=0.01)       # 两个最不利方向不同时出现，略偏大
    assert v["A 面不分开（急停）"]["value"] == pytest.approx(f0 / pull, rel=1e-3)
    assert v["A 面螺钉头下压强 MPa"]["value"] == pytest.approx((f0 + pull) / 55.8, rel=1e-3)
    assert rep["mass_kg"] == pytest.approx(0.3668, abs=1e-3)


@pytest.mark.parametrize(("change", "item"), [
    ({"b_pcd_mm": 60}, "B 面孔到凸台边（不骑边）"), ({"b_pcd_mm": 64, "b_offset_deg": 0}, "沉孔与 B 面孔的净距"), ({"thickness_mm": 8}, "沉孔底到 A 面的厚度"),
    ({"diameter_mm": 80}, "B 面孔边到外圆"), ({"diameter_mm": 112}, "外径"), ({"boss_diameter_mm": 64}, "凸台直径"), ({"center_bore_mm": 26}, "中心孔到沉孔的净距"),
    ({"b_count": 5}, "B 面防滑（急停）"),
    ({"center_bore_mm": 0}, "中心孔直径")])              # 第一次录制时 AI 没开走线孔，校核也没发现（2026-12-25）
def test_bad_proposals_fail_on_the_right_item(cond, change, item):
    rep = F.evaluate({**GOOD, **change}, cond)
    assert rep["overall"] == "fail" and item in [i["item"] for i in rep["items"] if i["status"] == "fail"], [i for i in rep["items"] if i["status"] != "pass"]


def test_material_without_surface_pressure_is_unknown(cond):
    rep = F.evaluate(GOOD, {**cond, "material": "20CrMnTi-CQ"})
    assert next(i for i in rep["items"] if i["item"].startswith("A 面螺钉头下压强"))["status"] == "unknown" and rep["overall"] == "unknown"


def test_loop_takes_the_lightest_and_runs_fea_once(lib):
    seen = []
    res = F.design(TEXT, Script(CONDS, GOOD, LIGHT, LIGHT), lib, finish=fea("pass", seen))
    assert res["status"] == "pass" and res["chosen_round"] == 2 and seen == [9]
    assert res["rounds"][1]["items"][-1]["item"] == "有限元强度（急停）"


def test_loop_revises_after_a_failed_fea(lib):
    ai = Script(CONDS, LIGHT, LIGHT, GOOD)
    res = F.design(TEXT, ai, lib, finish=fea(["fail", "pass"]))
    assert res["status"] == "pass" and res["rounds"][res["chosen_round"] - 1]["proposal"]["thickness_mm"] == 10
    assert "有限元强度（急停）" in ai.requests[-1]["user"]


def test_loop_gives_up_after_two_fea_revisions(lib):
    ai = Script(CONDS, LIGHT, LIGHT, dict(GOOD, thickness_mm=10), dict(GOOD, thickness_mm=11), dict(GOOD, thickness_mm=12))
    res = F.design(TEXT, ai, lib, finish=fea("fail"))
    assert res["status"] == "stuck" and "chosen_round" not in res and len(ai.answers) == 1


def test_fea_without_a_verdict_is_not_a_pass(lib):
    res = F.design(TEXT, Script(CONDS, GOOD, GOOD), lib, finish=fea("unknown"))
    assert res["status"] == "unconfirmed"


def test_impossible_requirement_stops_without_a_model(lib, tmp_path):
    from freecad_addon.core import ai_design as C

    text = TEXT.replace("284 N·m", "2840 N·m")
    c = copy.deepcopy(CONDS)
    c["loads"][1]["torque"] = q(2840, "扭矩 2840 N·m", "N·m")
    props = [dict(GOOD, thickness_mm=10 + k) for k in range(4)]
    out = C.run(text, Script(c, *props), lib, tmp_path, kind="法兰盘")
    assert out["result"]["status"] == "stuck" and out["model"] is None and not (tmp_path / "part.step").exists()
    assert "A 面防滑" in C.rounds_html(out["result"])


def test_step_reads_back_and_a_wrong_model_is_caught(cond, tmp_path):
    pytest.importorskip("gmsh")
    from assist import flange_model as M

    g = F.evaluate(GOOD, cond)["geometry"]
    M.build_step(g, tmp_path / "a.step")
    assert M.readback(g, tmp_path / "a.step", "45-QT")["overall"] == "pass"
    wrong = json.loads(json.dumps(g))
    wrong["b"]["offset_deg"] = 20
    assert M.readback(wrong, tmp_path / "a.step", "45-QT")["overall"] == "fail"


def test_unconfirmed_part_cannot_enter_the_enterprise_library(cond):
    from freecad_addon.core import ai_design as C

    run = {"result": {"status": "unconfirmed", "part_type": "flange"}, "model": {"readback": "pass"}, "out_dir": ".", "kind": "法兰盘"}
    with pytest.raises(C.ConfirmError, match="有限元"):
        C.confirm(None, run, drawing_no="1", name="n", enterprise="e", actor="a")


REC = Path(F.RECORDINGS_DIR)


@pytest.mark.skipif(not (REC / "fea.json").is_file(), reason="还没有录制")
def test_recorded_design_replays(lib, tmp_path):
    from freecad_addon.core import ai_design as C

    out = C.run(C.example_text("法兰盘"), C.example_client("法兰盘"), lib, tmp_path, kind="法兰盘", replay=True)
    assert out["result"]["status"] == "pass", [r["feedback"] for r in out["result"]["rounds"]]
    assert not out["result"]["rejected"]


REC_J3 = Path(__file__).parent / "recordings" / "flange_j3_design"


@pytest.mark.skipif(not (REC_J3 / "fea.json").is_file(), reason="还没有录制")
def test_joint_module_flange_replays(lib):
    """示范臂 J3 的输出法兰（细则-对标SW-33）：真实 AI 录制，4 轮；急停扭矩是选型校验 C6 的那个数"""
    from assist import part_loop as L
    from ingest.llm_extract import RecordedClient

    text = (Path(__file__).parents[1] / "examples/ai-design/cobot-j3-flange/requirement.txt").read_text(encoding="utf-8")
    res = L.design(F, text, RecordedClient(REC_J3), lib, model=F.DEFAULT_MODEL, finish=L.fea_replaying(REC_J3 / "fea.json", F.finish))
    assert res["status"] == "pass" and not res["rejected"] and not res["missing"]
    assert {x["torque_nm"] for x in res["conditions"]["loads"]} == {31.8, 171.7}
    masses = [r["mass_kg"] for r in res["rounds"]]
    assert masses == sorted(masses, reverse=True) and masses[-1] < 0.3
