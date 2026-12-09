"""支承钉、外螺纹拧进孔网（ADR-0205）：连接核对、诺瑞勒 2022 目录 02040 定位支脚的录入、拼装搜索、F7 误差源。
不联网、不需要 FreeCAD，不对 PDF 做文字抽取（录入表是对照原页图像核对的原文）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.fixture import connect as K
from engine.fixture import elements as E
from engine.fixture.assemble import (
    Box,
    ClampZone,
    LocPoint,
    Part,
    Problem,
    _Search,
    elem_info,
    plate_info,
    search,
)
from engine.result import FAIL, PASS, UNKNOWN
from engine.workholding import locacc as A
from engine.workholding import locjac as J
from engine.workholding.contacts import Contact
from ingest import norelem_cat2022 as N

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "data" / "library" / "fixture_element"
PREFIX = "fixture_element.norelem-normelemente-gmbh-co-kg."


def lib(model: str) -> dict:
    return json.loads((LIB / f"{PREFIX}{model}.json").read_text(encoding="utf-8"))


def grid(comp: dict) -> dict:
    return next(p for p in comp["ports"] if p["id"] == "grid_top")


def mount(comp: dict) -> dict:
    return next(p for p in comp["ports"] if p["id"] == "mount")


PLATE12, PLATE16 = lib("01126-21240060"), lib("01126-21640060")      # 600 × 400，M12 / M16 孔系


# ---------------------------------------------------------------- 连接核对
def test_thread_mount_connects_by_thread_only():
    foot = lib("02040-115")
    assert "locating_bore_diameter_mm" not in mount(foot)["spec"]
    c = K.check(grid(PLATE12), mount(foot))
    assert c.status == PASS and len(c.placements) == 12 * 8 * 4
    c = K.check(grid(PLATE16), mount(foot))
    assert c.status == FAIL and "螺纹不同" in c.message
    assert K.check(grid(PLATE16), mount(lib("02040-3151"))).status == PASS


def test_thread_mount_on_a_grid_without_thread_is_unknown():
    g = json.loads(json.dumps(grid(PLATE12)))
    del g["spec"]["thread"]
    c = K.check(g, mount(lib("02040-115")))
    assert c.status == UNKNOWN and "螺纹缺数据" in c.message


def test_other_mounts_still_need_the_locating_bore():
    """原来的装法照旧比定位孔直径；缺了仍判 unknown"""
    block = E.element("support_block", system=E.HoleSystem(50, 50, 12, "M12"), length_mm=50, width_mm=50, height_mm=30)
    m = json.loads(json.dumps(mount(block)))
    assert K.check(grid(PLATE12), m).status == PASS
    del m["spec"]["locating_bore_diameter_mm"]
    assert K.check(grid(PLATE12), m).status == UNKNOWN


# ---------------------------------------------------------------- 录入
def test_rows_parse_and_files_match_the_ingest():
    comps = [c for c in N.build() if c["model"].startswith("02040")]
    assert len(comps) == 20 and {c["model"] for c in comps} == {r[1].split()[0] for r in N.ROWS_02040}
    for c in comps:
        on_disk = json.loads((LIB / f"{c['id']}.json").read_text(encoding="utf-8"))
        assert on_disk == json.loads(json.dumps(c))          # 库里的文件就是录入程序的输出
    r = N.parse_02040("02040-115 A 14 22 M12 15 25,2 22 60")
    assert r == {"order": "02040-115", "form": "A", "B": 14.0, "D1": 22.0, "G": "M12", "H": 15.0, "E": 25.2, "SW": 22.0,
                 "torque": 60.0}
    assert N.parse_02040("02040-2201 B 19 M16 20 33 30 140")["D1"] is None


def test_internal_thread_forms_are_not_taken():
    with pytest.raises(ValueError, match="不是外螺纹型"):
        N.foot_02040(132, "02040-x10 D 14 22 M12 10 25,2 22 60")


def test_values_trace_to_the_catalogue_page():
    a, b, c, l_ = lib("02040-115"), lib("02040-215"), lib("02040-315"), lib("02040-815")
    p = a["params"]
    assert p["element_kind"]["value"] == "rest_pad" and p["layer"]["value"] == "contact"
    assert p["height_mm"]["nominal"] == 15 and p["height_mm"]["tol_upper"] == 0.01 and p["height_mm"]["tol_lower"] == -0.01
    assert b["params"]["height_mm"]["tol_upper"] == 0.1
    assert p["length_mm"]["value"] == 25.2 and p["max_tightening_torque_nm"]["value"] == 60
    assert p["contact_shape"]["value"] == "flat" and p["contact_diameter_mm"]["value"] == 22
    assert "contact_shape" not in b["params"] and "contact_diameter_mm" not in b["params"]      # 只说凸面，不推成球面
    assert lib("02040-1201")["params"]["contact_diameter_mm"]["value"] == 30 and lib("02040-8201")["params"]["height_mm"]["nominal"] == 20
    for x in (c, l_):                                       # 齿面、POM 嵌件：F9 不按平面算
        assert "contact_shape" not in x["params"] and x["params"]["contact_diameter_mm"]["value"] == 22
    for x in (a, b, c, l_):
        for name, pv in x["params"].items():
            src = pv.get("source", {})
            assert "formula" in src or (src.get("doc") == N.DOC and src.get("page") in (130, 131) and "原文" in src["note"]), name


# ---------------------------------------------------------------- 拼装
HS = E.HoleSystem(50, 50, 12, "M12")


def _problem(extra, z_part):
    """平底板件 200 × 120 × 20，底面离底板 z_part；三个底面支承点、三个侧面点、上面压两点"""
    L, W, H = 200, 120, 20
    pts = [LocPoint("A1", (25, 25, 0), (0, 0, 1), 20), LocPoint("A2", (175, 25, 0), (0, 0, 1), 20),
           LocPoint("A3", (100, 95, 0), (0, 0, 1), 20),
           LocPoint("B1", (40, 0, 10), (0, 1, 0), 20), LocPoint("B2", (160, 0, 10), (0, 1, 0), 20),
           LocPoint("C1", (0, 60, 10), (1, 0, 0), 20)]
    zone = ClampZone("压紧", ((10, 10), (L - 10, 10), (L - 10, W - 10), (10, W - 10)), H, 2, 5.0)
    side = [E.element("stop", system=HS, length_mm=40, width_mm=20, height_mm=z_part + 15),
            E.element("clamp_strap", system=HS, length_mm=80, width_mm=30, height_mm=30, clamp_reach_mm=50,
                      clamp_height_range_mm=(10, 120), clamping_force_n=5000, clamping_force_condition="测试用")]
    comps = [*side, *extra]
    return Problem(Part("测试件", [Box((0, 0, 0), (L, W, H))]), pts, [zone], {c["id"]: 4 for c in comps},
                   {c["id"]: c for c in comps})


def test_feet_carry_the_part_directly_on_the_plate():
    feet = [lib("02040-115"), lib("02040-215")]
    a = search([PLATE12], _problem(feet, 15.0))
    assert a.status == "ok", a.stuck
    sup = [c for c in a.columns if c.target.startswith("A")]
    assert len(sup) == 3 and all(len(c.parts) == 1 and c.parts[0].elem.kind == "rest_pad" for c in sup)
    for c in sup:
        top = c.parts[0]
        cx, cy = top.origin[0], top.origin[1]
        r = ((c.contact[0] - cx) ** 2 + (c.contact[1] - cy) ** 2) ** 0.5
        assert r <= ((top.elem.stiff.diameter or 0.0) / 2) + 1e-6           # A 型 Ø22 圆内，B 型凸面（没写直径）只在中心
        assert abs(c.contact[2] - 15.0) < 1e-6
    assert any("拧紧力矩不超过 60 N·m" in s for s in a.steps)


def test_height_message_lists_foot_heights():
    """叠不到要的高度时，提示里列出的能叠高度含支承钉（15）"""
    from engine.fixture.assemble import _height_check
    prob = _problem([lib("02040-115")], 40.0)
    st = _height_check(_Search(plate_info(PLATE12), prob), prob, 40.0)
    assert "含支承钉" in st["A1"] and "15" in st["A1"].split("：", 1)[1]


def test_foot_stacks_only_on_a_matching_thread():
    """支承钉可以拧在支承块顶面孔网上，但顶面孔网的螺纹要一样（没写螺纹算不行）；支承钉上面不能再叠"""
    foot = lib("02040-115")
    m12 = E.element("support_block", system=HS, length_mm=50, width_mm=50, height_mm=30)
    plain = E.element("support_block", system=E.HoleSystem(50, 50, 12), length_mm=50, width_mm=50, height_mm=30)

    def pads(block):
        s = _Search(plate_info(PLATE12), _problem([foot, block], 45.0))
        return {tuple(p.elem.kind for p in sh.parts): round(sh.top.origin[2] + sh.top.elem.H, 6) for sh in s.shapes["pad"]}
    assert pads(m12) == {("rest_pad",): 15.0, ("support_block", "rest_pad"): 45.0,
                         ("support_block", "support_block", "rest_pad"): 75.0,
                         ("support_block", "support_block", "support_block", "rest_pad"): 105.0}
    assert pads(plain) == {("rest_pad",): 15.0}
    m16 = E.element("support_block", system=E.HoleSystem(50, 50, 12, "M16"), length_mm=50, width_mm=50, height_mm=30)
    assert pads(m16) == {("rest_pad",): 15.0}                                 # 螺纹不一样也不能拧
    assert elem_info(foot).mount_thread == "M12" and elem_info(foot).top is None and elem_info(plain).top_thread is None


# ---------------------------------------------------------------- F7 误差源
def test_thread_mount_position_and_height_sources():
    cs = [Contact.make(f"s{i}", (x, y, 0), (0, 0, 1)) for i, (x, y) in enumerate(((0, 0), (100, 0), (50, 80)))]
    cs += [Contact.make("t1", (0, -10, 5), (0, 1, 0)), Contact.make("t2", (100, -10, 5), (0, 1, 0)),
           Contact.make("u1", (-10, 40, 5), (1, 0, 0))]
    s = J.Setup("S", cs)
    foot = lib("02040-115")
    pos = A.add_mount_position(s, "挡块 t1", mount(foot)["spec"], ["t1"])
    assert len(pos) == 2 and all(x.half_mm is None and "ISO 965" in x.missing for x in pos)
    h = A.element_height(s, "支承 s1", foot["params"], (0, 0, 1), ["s1"])
    assert h.half_mm == pytest.approx(0.01) and "第 130 页" in h.source
    assert A.add_mount_position(s, "别的", {"mount_kind": {"value": "pin"}}, ["s2"]) == []
    pv = {"value": 15.0, "source": {"formula": "测试"}}
    assert A.element_height(s, "支承 s2", {"height_mm": pv}, (0, 0, 1), ["s2"]).half_mm is None
