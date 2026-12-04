"""孔系组合夹具元件（ADR-0164 第 1a 步）：按尺寸生成的元件合乎 schema、落在夹具元件库的对的叶节点；
孔系连接核对（能不能连、能放在哪里、缺数据报 unknown）。不联网、不调用 LLM。数值是测试用的，不是厂商数据。"""

from __future__ import annotations

from pathlib import Path

import pytest

from engine.fixture import connect as C
from engine.fixture import elements as E
from kb import taxonomy as T
from kb.validation import errors

ROOT = Path(__file__).resolve().parents[1]
HS = E.HoleSystem(50.0, 50.0, 12.0, "M12", "H7", "测试孔系")
TREE = T.load(ROOT / "data" / "taxonomy" / "fixture.json")

KIND_ARGS = {
    "base_plate": {"length_mm": 400, "width_mm": 400, "height_mm": 40, "material": "cast_iron"},
    "base_angle": {"length_mm": 200, "width_mm": 100, "height_mm": 150},
    "base_cube": {"length_mm": 150, "width_mm": 150, "height_mm": 150, "faces": ("top", "front", "back", "left", "right")},
    "support_block": {"length_mm": 100, "width_mm": 50, "height_mm": 40},
    "spacer": {"length_mm": 50, "width_mm": 50, "height_mm": 10},
    "adjustable_support": {"length_mm": 30, "width_mm": 30, "height_mm": 45, "height_range_mm": (45, 60)},
    "locating_pin_round": {"length_mm": 20, "width_mm": 20, "height_mm": 30, "pin_diameter_mm": 10},
    "locating_pin_diamond": {"length_mm": 20, "width_mm": 20, "height_mm": 30, "pin_diameter_mm": 10, "pin_land_width_mm": 3},
    "locating_plate": {"length_mm": 50, "width_mm": 20, "height_mm": 30},
    "v_block": {"length_mm": 100, "width_mm": 50, "height_mm": 40, "v_angle_deg": 90, "v_width_mm": 30},
    "stop": {"length_mm": 40, "width_mm": 20, "height_mm": 25},
    "clamp_strap": {"length_mm": 80, "width_mm": 30, "height_mm": 30, "clamp_reach_mm": 35},
    "side_clamp": {"length_mm": 50, "width_mm": 40, "height_mm": 30},
    "toggle_clamp": {"length_mm": 60, "width_mm": 40, "height_mm": 50},
    "connection_plate": {"length_mm": 150, "width_mm": 50, "height_mm": 20},
    "hydraulic_swing_clamp": {"length_mm": 60, "width_mm": 60, "height_mm": 80, "clamp_height_range_mm": (90, 110),
                              "arm_length_range_mm": (50, 120), "swing_angle_deg": 90, "swing_direction": "cw",
                              "clamp_stroke_mm": 12, "operating_pressure_range_mpa": (5, 25), "swing_stroke_mm": 10, "body_diameter_mm": 50, "flange_thickness_mm": 15, "rod_diameter_mm": 25,
                              "arm_width_mm": 25, "arm_thickness_mm": 25, "contact_bolt_diameter_mm": 8, "contact_bolt_length_mm": 15,
                              "clamping_force_table": [[10, 60, 3000], [25, 60, 7000], [10, 100, 2200], [25, 100, 5000]]},
    "hydraulic_block_cylinder": {"length_mm": 60, "width_mm": 50, "height_mm": 60, "clamp_reach_mm": 40,
                                 "clamping_force_table": [[10, 0, 4000], [25, 0, 10000]]},
    "pneumatic_swing_clamp": {"length_mm": 50, "width_mm": 50, "height_mm": 80, "swing_angle_deg": 90,
                              "swing_direction": "ccw"},
    "pneumatic_cylinder": {"length_mm": 50, "width_mm": 40, "height_mm": 60, "operating_pressure_range_mpa": (0.3, 0.8)},
    "hydraulic_work_support": {"length_mm": 40, "width_mm": 40, "height_mm": 60, "height_range_mm": (60, 68),
                               "body_height_mm": 45, "body_diameter_mm": 36, "flange_thickness_mm": 10,
                               "plunger_diameter_mm": 16, "support_load_table": [[10, 4000], [25, 10000]]},
}


def make(kind: str, **over):
    return E.element(kind, system=HS, **{**KIND_ARGS[kind], **over})


def test_every_kind_has_test_args():
    assert set(KIND_ARGS) == set(E.KINDS)


@pytest.mark.parametrize("kind", E.KINDS)
def test_generated_element_is_schema_valid_and_lands_in_its_leaf(kind):
    comp = make(kind)
    assert errors("component.schema.json", comp) == []
    groups = T.classify(TREE, [comp])
    hit = [k for k, v in groups.items() if v]
    assert len(hit) == 1 and hit[0] != T.UNCLASSIFIED
    leaf = next(n for n in T.leaves(TREE) if n["id"] == hit[0])
    assert leaf["match"]["params"]["element_kind"] == kind
    for pv in comp["params"].values():
        assert pv["method"] == "computed" and pv["source"]["formula"]


def test_same_input_same_id_and_dims_change_id():
    assert make("support_block")["id"] == make("support_block")["id"]
    assert make("support_block")["id"] != make("support_block", height_mm=50)["id"]


def test_base_plate_grid_is_centred():
    gp = make("base_plate")["ports"][0]
    v = {k: p["value"] for k, p in gp["spec"].items() if isinstance(p, dict)}
    assert (v["count_x"], v["count_y"]) == (8, 8)
    assert gp["frame"]["origin_mm"] == [-175.0, -175.0, 40.0]           # 400 / 50 = 8 孔，第一孔离边 25
    assert gp["frame"]["axis"] == [0.0, 0.0, 1.0]


def test_mount_positions_follow_the_footprint():
    sb = make("support_block")
    mount = next(p for p in sb["ports"] if p["id"] == "mount")
    assert mount["spec"]["positions_mm"] == [[0.0, 0.0], [50.0, 0.0]]
    assert mount["frame"] == {"origin_mm": [-25.0, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]}
    pin = make("locating_pin_round")["ports"][0]
    assert pin["spec"]["positions_mm"] == [[0.0, 0.0]] and pin["spec"]["mount_kind"]["value"] == "pin"


def test_clamping_force_needs_condition_and_is_only_for_clamps():
    with pytest.raises(E.FixtureError, match="工况"):
        make("clamp_strap", clamping_force_n=5000)
    c = make("clamp_strap", clamping_force_n=5000, clamping_force_condition="M12 拧紧力矩 40 N·m 时（测试用）")
    assert c["params"]["clamping_force_n"]["condition"].startswith("M12")
    with pytest.raises(E.FixtureError, match="压紧件"):
        make("stop", clamping_force_n=100, clamping_force_condition="x")


@pytest.mark.parametrize("kind,over,msg", [
    ("locating_pin_round", {"pin_diameter_mm": None}, "销径|直径"),
    ("locating_pin_diamond", {"pin_land_width_mm": 12}, "圆弧带宽"),
    ("v_block", {"v_angle_deg": 200}, "夹角"),
    ("v_block", {"v_width_mm": 60}, "V 口太大"),
    ("adjustable_support", {"height_range_mm": (50, 60)}, "最小值"),
    ("support_block", {"height_mm": 0}, "为正"),
    ("base_cube", {"faces": ("top", "top")}, "不重复"),
    ("spacer", {"material": "brass"}, "材料"),
])
def test_bad_input_is_refused(kind, over, msg):
    with pytest.raises(E.FixtureError, match=msg):
        make(kind, **over)


def test_bore_not_smaller_than_pitch_is_refused():
    with pytest.raises(E.FixtureError, match="孔距"):
        E.element("spacer", system=E.HoleSystem(10, 10, 12), length_mm=50, width_mm=50, height_mm=10)


# ---------------------------------------------------------------- 孔系连接

def _grid(comp, pid="grid_top"):
    return next(p for p in comp["ports"] if p["id"] == pid)


def _mount(comp):
    return next(p for p in comp["ports"] if p["id"] == "mount")


def test_block_on_plate_all_placements():
    r = C.check(_grid(make("base_plate")), _mount(make("support_block")))
    assert r.status == "pass"
    # 两个位置相距一个孔距：每个转角 7 × 8 个位置，四个转角
    assert len(r.placements) == 4 * 7 * 8
    assert C.check(_mount(make("support_block")), _grid(make("base_plate"))).status == "pass"   # 顺序不限


def test_stacking_block_on_block():
    r = C.check(_grid(make("support_block")), _mount(make("spacer")))
    assert r.status == "pass" and {p.rot_deg for p in r.placements} == {0, 90, 180, 270}


def test_mismatched_bore_or_thread_fails():
    other = E.element("support_block", system=E.HoleSystem(50, 50, 16, "M16"), length_mm=100, width_mm=50, height_mm=40)
    assert C.check(_grid(make("base_plate")), _mount(other)).status == "fail"
    m12x = E.element("support_block", system=E.HoleSystem(50, 50, 12, "M12x1.5"), length_mm=100, width_mm=50,
                     height_mm=40)
    r = C.check(_grid(make("base_plate")), _mount(m12x))
    assert r.status == "fail" and "螺纹" in r.message


def test_off_grid_positions_fail():
    coarse = E.element("support_block", system=E.HoleSystem(40, 40, 12, "M12"), length_mm=80, width_mm=40,
                       height_mm=40)
    r = C.check(_grid(make("base_plate")), _mount(coarse))          # 40 的整数倍不是 50 的整数倍
    assert r.status == "fail" and "格点" in r.message


def test_too_big_fails():
    small = make("base_plate", length_mm=100, width_mm=50)
    big = make("connection_plate", length_mm=300)
    r = C.check(_grid(small), _mount(big))
    assert r.status == "fail" and "放不下" in r.message


def test_missing_data_is_unknown_not_pass():
    g = _grid(make("base_plate"))
    m = _mount(make("support_block"))
    m = {**m, "spec": {k: v for k, v in m["spec"].items() if k != "locating_bore_diameter_mm"}}
    assert C.check(g, m).status == "unknown"
    g2 = {**g, "spec": {k: v for k, v in g["spec"].items() if k != "count_x"}}
    assert C.check(g2, _mount(make("support_block"))).status == "unknown"


def test_two_grids_or_two_mounts_fail():
    assert C.check(_grid(make("base_plate")), _grid(make("support_block"))).status == "fail"
    assert C.check(_mount(make("spacer")), _mount(make("support_block"))).status == "fail"


# ---------------------------------------------------------------- 实体描述

@pytest.mark.parametrize("kind", E.KINDS)
def test_solid_description_has_body_and_shows_grid_holes(kind):
    comp = make(kind)
    d = E.solid(comp)
    assert d["add"]
    grids = [p for p in comp["ports"] if p["spec"]["role"]["value"] == "grid"]
    n = sum(p["spec"]["count_x"]["value"] * p["spec"]["count_y"]["value"] for p in grids)
    holes = [c for c in d["cut"] if c["shape"] == "cylinder"]
    assert len(holes) == n


def test_v_groove_depth_from_angle_and_width():
    d = E.solid(make("v_block"))
    prism = next(c for c in d["cut"] if c["shape"] == "prism")
    bottom = min(p[1] for p in prism["points_yz_mm"])
    assert bottom == pytest.approx(40 - 15.0)            # 90°、开口 30：深 15


def test_grid_hole_cuts_start_outside_the_face_and_point_inwards():
    d = E.solid(make("base_plate"))
    c = d["cut"][0]
    assert c["base_mm"][2] == pytest.approx(41.0) and c["dir"] == [0.0, 0.0, -1.0]


def test_clamp_height_range_is_kept_and_regenerated():
    """压紧高度范围（第 4 步拼装搜索要用）：只给压紧件，范围要 0 < 最小 ≤ 最大，恢复时照样生成"""
    hs = E.HoleSystem(50, 50, 12, "M12")
    c = E.element("clamp_strap", system=hs, length_mm=80, width_mm=30, height_mm=30, clamp_reach_mm=50,
                  clamp_height_range_mm=(20, 120))
    assert c["params"]["clamp_height_range_mm"]["value"] == [20.0, 120.0]
    assert E.regenerate(c)["id"] == c["id"]
    with pytest.raises(E.FixtureError, match="只有压紧件"):
        E.element("stop", system=hs, length_mm=40, width_mm=20, height_mm=60, clamp_height_range_mm=(20, 120))
    with pytest.raises(E.FixtureError, match="0 < 最小"):
        E.element("clamp_strap", system=hs, length_mm=80, width_mm=30, height_mm=30, clamp_height_range_mm=(120, 20))
