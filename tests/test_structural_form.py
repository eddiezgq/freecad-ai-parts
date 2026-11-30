"""“按尺寸生成”表单（ADR-0142 第 2 步）：可照抄的端口、可按它生成 U 型支架的执行器、表单 → 工具入参。
纯函数，不联网、不调用 LLM、不需要 FreeCAD。"""

from __future__ import annotations

from pathlib import Path

import pytest

from freecad_addon.core import structural_form as F
from kb.library import JsonLibrary, WithGenerated
from mcp_server import tools

LIB = JsonLibrary(Path(__file__).resolve().parent.parent / "data" / "library")
XM = "smart_actuator.robotis.xm540-w270"


def test_mates_and_actuators_come_from_the_library():
    refs = {m.ref: m.label for m in F.mates(LIB.all())}
    assert f"{XM}.output_flange" in refs and "8 × Ø2.9 @ PCD 22" in refs[f"{XM}.output_flange"]
    assert f"{XM}.mount_bottom" in refs and "4 × Ø2.9 @ 20 × 16" in refs[f"{XM}.mount_bottom"]
    acts = dict(F.actuators(LIB.all()))
    assert XM in acts
    assert all(LIB.get(cid)["category"] == "smart_actuator" for cid in acts)   # 只有带输出、惰轮两个法兰的执行器


def test_form_to_tool_args_and_generate():
    args = F.tool_args("u_bracket", {"inner_width_mm": "", "height_mm": "40", "width_mm": "32", "thickness_mm": "3"},
                       {"base": ("mate", {"mate": f"{XM}.mount_bottom"})}, for_actuator=XM)
    assert args == {"kind": "u_bracket", "dimensions": {"height_mm": 40.0, "width_mm": 32.0, "thickness_mm": 3.0},
                    "holes": {"base": {"mate": f"{XM}.mount_bottom"}}, "material": "aluminum_alloy", "for_actuator": XM}
    comp = tools.generate_structural(WithGenerated(LIB), **args)["component"]
    assert comp["params"]["inner_width_mm"]["value"] == 49.0
    link = F.tool_args("link", {"length_mm": "100", "width_mm": "24", "thickness_mm": "3"},
                       {"end_a": ("circle", {"pcd": "12", "count": "4", "hole": "2.9", "offset": ""}),
                        "end_b": ("rect", {"pitch_x": "8", "pitch_y": "8", "hole": "m3"})}, material="steel",
                       end_b_opposite=True)
    assert link["holes"] == {"end_a": {"pcd_mm": 12.0, "count": 4, "offset_deg": 0.0, "diameter_mm": 2.9},
                             "end_b": {"pitch_x_mm": 8.0, "pitch_y_mm": 8.0, "thread": "M3"}}
    assert link["end_b_opposite"] is True and link["material"] == "steel"
    fp = F.tool_args("flange_plate", {"diameter_mm": "50", "thickness_mm": "5"},
                     {"face_a": ("circle", {"pcd": "22", "count": "8", "hole": "2.9", "center": "11"}),
                      "face_b": ("circle", {"pcd": "36", "count": "4", "hole": "M3", "center": " "})})
    assert fp["holes"]["face_a"]["center_hole_mm"] == 11.0 and "center_hole_mm" not in fp["holes"]["face_b"]
    comp = tools.generate_structural(WithGenerated(LIB), **fp)["component"]
    assert comp["ports"][0]["spec"]["center_hole_diameter_mm"]["value"] == 11.0


@pytest.mark.parametrize(("kind", "dims", "holes", "why"), [
    ("flange_plate", {"diameter_mm": "abc", "thickness_mm": "5"}, {}, "要填数字"),
    ("flange_plate", {"diameter_mm": "44", "thickness_mm": "5"},
     {"face_a": ("circle", {"pcd": "22", "count": "8", "hole": ""}), "face_b": ("mate", {"mate": None})}, "填孔径"),
    ("flange_plate", {"diameter_mm": "44", "thickness_mm": "5"},
     {"face_a": ("mate", {"mate": None}), "face_b": ("mate", {"mate": None})}, "选一个对接端口"),
])
def test_form_errors_say_what_to_fix(kind, dims, holes, why):
    with pytest.raises(F.FormError, match=why):
        F.tool_args(kind, dims, holes)
