"""诺瑞勒 2022 目录 04080 直压板、04070 阶梯脚压板（M12 规格）的录入：录入表解析、生成的元件、库里文件与录入程序输出一致。
不联网、不需要 FreeCAD，不对 PDF 做文字抽取（录入表是对照原页图像核对的原文）。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from engine.fixture import connect as K
from engine.fixture import elements as E
from engine.fixture.assemble import Box, ClampZone, LocPoint, Part, Problem, elem_info, search
from engine.result import PASS
from ingest import norelem_straps as N

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "data" / "library" / "fixture_element"
PREFIX = "fixture_element.norelem-normelemente-gmbh-co-kg."
MODELS = ["04080-12", "04080-14", "04080-212", "04080-214", "04070-12", "04070-212"]


def lib(model: str) -> dict:
    return json.loads((LIB / f"{PREFIX}{model}.json").read_text(encoding="utf-8"))


def mount(comp: dict) -> dict:
    return next(p for p in comp["ports"] if p["id"] == "mount")


PLATE12 = lib("01126-21240060")
PLATE12_ORIGIN = next(p for p in PLATE12["ports"] if p["id"] == "grid_top")["frame"]["origin_mm"]


def test_rows_parse():
    r = N.parse_row("04080-14 04080-214 125 20 14 40 14 28 36 20,2 M12/M14")
    assert r == {"steel": "04080-14", "alu": "04080-214", "L": 125.0, "A": 20.0, "B1": 14.0, "B2": 40.0, "B3": 14.0,
                 "E1": 28.0, "E2": 36.0, "F": "20,2", "screw": "M12/M14"}
    assert N.stud_from_nose_mm(r) == 46.0
    assert [q.split()[0] for _, _, q in N.ROWS] == ["04080-12", "04080-14", "04070-12"]
    assert all("M12" in N.parse_row(q)["screw"].split("/") for _, _, q in N.ROWS)       # 只收 for screw 含 M12 的


def test_other_screw_sizes_are_not_taken():
    with pytest.raises(ValueError, match="不配 M12"):
        N.strap("04080", 425, "04080-10 04080-210 80 15 11 30 12 20,5 19 13,9 M10", "steel")


def test_files_match_the_ingest_and_cover_six_straps():
    comps = N.build()
    assert len(comps) == 6 and sorted(c["model"] for c in comps) == sorted(MODELS)
    for c in comps:
        assert json.loads((LIB / f"{c['id']}.json").read_text(encoding="utf-8")) == json.loads(json.dumps(c))


def test_values_trace_to_the_catalogue_row():
    a, b, c = lib("04080-14"), lib("04080-214"), lib("04070-12")
    p = a["params"]
    assert p["element_kind"]["value"] == "clamp_strap" and p["layer"]["value"] == "holding"
    assert (p["length_mm"]["value"], p["width_mm"]["value"], p["height_mm"]["value"]) == (125, 40, 20)
    assert p["material"]["value"] == "steel" and b["params"]["material"]["value"] == "aluminum_alloy"
    assert (lib("04080-12")["params"]["length_mm"]["value"], lib("04080-212")["params"]["length_mm"]["value"]) == (100, 100)
    assert (c["params"]["length_mm"]["value"], c["params"]["width_mm"]["value"], c["params"]["height_mm"]["value"]) == (100, 40, 20)
    for x in (a, b, c):
        for name in ("length_mm", "width_mm", "height_mm", "thread"):
            src = x["params"][name]["source"]
            assert src["doc"] == N.DOC and src["page"] in (424, 425) and "原文" in src["note"], name
        assert x["params"]["thread"]["value"] == "M12"


def test_reach_is_slot_centre_to_nose_end_with_formula_and_page():
    for model, reach, x in (("04080-12", 41, 9), ("04080-14", 46, 16.5), ("04080-212", 41, 9), ("04080-214", 46, 16.5),
                            ("04070-12", 41, 9), ("04070-212", 41, 9)):
        c = lib(model)
        pv = c["params"]["clamp_reach_mm"]
        assert pv["value"] == reach and pv["method"] == "computed" and pv["reviewed"] is False
        assert "E1 + E2/2" in pv["source"]["formula"] and pv["source"]["page"] in (424, 425) and pv["condition"]
        assert mount(c)["frame"]["origin_mm"][0] == x            # 螺栓轴线 = L/2 − reach
        assert mount(c)["frame"]["origin_mm"][0] == c["params"]["length_mm"]["value"] / 2 - reach


def test_nothing_the_catalogue_does_not_say():
    for model in MODELS:
        c = lib(model)
        for name in ("clamp_height_range_mm", "clamping_force_n", "clamping_force_torque_table", "max_tightening_torque_nm",
                     "mass_kg", "max_load_n"):
            assert name not in c["params"], (model, name)
        assert "locating_bore_diameter_mm" not in mount(c)["spec"]


def test_connects_to_the_m12_grid_by_thread_only():
    for model in MODELS:
        c = lib(model)
        con = K.check(next(p for p in PLATE12["ports"] if p["id"] == "grid_top"), mount(c))
        assert con.status == PASS, (model, con.message)


def test_assembler_reads_the_offset_mount_and_reports_missing_height_range():
    e = elem_info(lib("04080-14"))
    assert e.kind == "clamp_strap" and e.reach == 46 and abs(e.mount[0] - 16.5) < 1e-9 and e.mount[1] == 0
    assert e.clamp_h is None and e.clamp_lack()                 # 目录没给压紧高度范围：现在拼装搜索不用它


HS = E.HoleSystem(50, 50, 12, "M12")


def test_with_a_height_range_supplied_by_hand_the_strap_presses_one_reach_from_the_bolt():
    """试验：人给压紧高度范围（目录没给，这里只验证安装孔偏移和压紧距离在拼装里的用法）"""
    strap = copy.deepcopy(lib("04080-14"))
    strap["params"]["clamp_height_range_mm"] = {"value": [30.0, 40.0], "source": {"formula": "测试用"}, "method": "design",
                                                 "confidence": 1.0, "reviewed": False}
    L, W, H = 200, 120, 20
    pts = [LocPoint("A1", (25, 25, 0), (0, 0, 1), 20), LocPoint("A2", (175, 25, 0), (0, 0, 1), 20),
           LocPoint("A3", (100, 95, 0), (0, 0, 1), 20),
           LocPoint("B1", (40, 0, 10), (0, 1, 0), 20), LocPoint("B2", (160, 0, 10), (0, 1, 0), 20),
           LocPoint("C1", (0, 60, 10), (1, 0, 0), 20)]
    zone = ClampZone("压紧", ((10, 10), (L - 10, 10), (L - 10, W - 10), (10, W - 10)), H, 1, 5.0)
    comps = [E.element("stop", system=HS, length_mm=40, width_mm=20, height_mm=30), strap,
             E.element("support_block", system=HS, length_mm=50, width_mm=50, height_mm=15)]
    prob = Problem(Part("测试件", [Box((0, 0, 0), (L, W, H))]), pts, [zone], {c["id"]: 4 for c in comps},
                   {c["id"]: c for c in comps})
    a = search([PLATE12], prob)
    assert a.status == "ok", a.stuck
    c = next(c for c in a.columns if c.parts[-1].elem.kind == "clamp_strap")
    top = c.parts[-1]
    bolt = (top.origin[0] + 16.5, top.origin[1])                # 元件中心 + 螺栓偏移 = 螺栓所在的孔
    assert abs((bolt[0] - PLATE12_ORIGIN[0]) / 50 - round((bolt[0] - PLATE12_ORIGIN[0]) / 50)) < 1e-6   # 落在孔距 50 的孔上
    assert abs(c.press[0] - bolt[0] - 46) < 1e-6 and abs(c.press[1] - bolt[1]) < 1e-6        # 压紧点离螺栓 46 mm


def test_components_validate_against_the_schemas():
    from kb import validation as V

    for model in MODELS:
        c = lib(model)
        assert V.errors("component.schema.json", c) == [] and V.errors("categories/fixture_element.schema.json", c) == [], model
