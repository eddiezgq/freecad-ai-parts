"""夹具元件表单（ADR-0164 第 1a 步）：分类树叶节点对应种类；表单变成工具入参；孔系必填、不猜；种类专属必填项；
夹紧力与工况一起填。纯函数，不依赖 FreeCAD、Qt。"""

from __future__ import annotations

import pytest

from engine.fixture import elements as E
from freecad_addon.core import fixture_form as F

SYS = {"pitch_x_mm": "50", "pitch_y_mm": "50", "locating_bore_diameter_mm": "12", "thread": "M12"}


def dims(kind):
    return {k: f"{v:g}" for k, _, v in F.DIMENSIONS[kind]}


def test_every_tree_leaf_maps_to_a_kind_and_every_kind_has_a_form():
    assert set(F.KINDS.values()) == set(E.KINDS) and set(F.DIMENSIONS) == set(E.KINDS)
    # 其余叶节点只能从目录入库（ADR-0177）：没有生成器，也不在表单里
    assert set(F.KINDS) | set(F.CATALOG_ONLY) == set(F._LEAVES) and not set(F.KINDS) & set(F.CATALOG_ONLY)
    assert not set(F.CATALOG_ONLY.values()) & set(E.KINDS)


def test_form_to_tool_args():
    a = F.tool_args("v_block", dims("v_block"), SYS, "steel", {"v_angle_deg": "90", "v_width_mm": "30"})
    assert a == {"kind": "v_block", "dimensions": {"length_mm": 100.0, "width_mm": 50.0, "height_mm": 40.0},
                 "system": {"pitch_x_mm": 50.0, "pitch_y_mm": 50.0, "locating_bore_diameter_mm": 12.0, "thread": "M12"},
                 "material": "steel", "options": {"v_angle_deg": 90.0, "v_width_mm": 30.0}}
    assert F.MEMORY.system["pitch_x_mm"] == "50"                   # 下次打开表单带上次的孔系
    j = F.tool_args("adjustable_support", dims("adjustable_support"), SYS, "steel", {"height_max_mm": "60"})
    assert j["options"] == {"height_range_mm": [45.0, 60.0]}
    c = F.tool_args("base_cube", dims("base_cube"), SYS, "cast_iron", {}, ["top", "left"])
    assert c["options"] == {"faces": ["top", "left"]}


@pytest.mark.parametrize(("kind", "system", "options", "faces", "why"), [
    ("spacer", {"pitch_x_mm": "50"}, {}, None, "程序不猜"),
    ("spacer", dict(SYS, pitch_y_mm="abc"), {}, None, "要填数字"),
    ("locating_pin_round", SYS, {}, None, "销径"),
    ("clamp_strap", SYS, {"clamping_force_n": "5000"}, None, "一起填"),
    ("base_cube", SYS, {}, None, "至少选一个"),
])
def test_bad_forms_say_which_field(kind, system, options, faces, why):
    with pytest.raises(F.FormError, match=why):
        F.tool_args(kind, dims(kind), system, "steel", options, faces)


def test_each_tree_lists_only_its_own_parts():
    parts = [{"category": "fixture_element", "id": "a"}, {"category": "reducer", "id": "b"}]
    assert [c["id"] for c in F.parts_for("fixture", parts)] == ["a"]
    assert [c["id"] for c in F.parts_for("robot", parts)] == ["b"]


def test_clamp_height_range_from_the_form():
    sysd = {"pitch_x_mm": "50", "pitch_y_mm": "50", "locating_bore_diameter_mm": "12"}
    dims = {"length_mm": "80", "width_mm": "30", "height_mm": "30"}
    a = F.tool_args("clamp_strap", dims, sysd, "steel", {"clamp_height_min_mm": "20", "clamp_height_max_mm": "120"})
    assert a["options"]["clamp_height_range_mm"] == [20.0, 120.0]
    with pytest.raises(F.FormError, match="一起填"):
        F.tool_args("clamp_strap", dims, sysd, "steel", {"clamp_height_min_mm": "20"})
