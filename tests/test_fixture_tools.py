"""夹具元件的工具与存取（ADR-0164 第 1a 步）：generate_fixture_element 登记到本会话后能放、能按孔位接；
存进方案后在新会话里恢复、孔位照旧；文档里的数被改过的不恢复。纯函数，不联网、不调用 LLM。数值是测试用的。"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from freecad_addon.core.project import diff, rebuild_calls, record
from kb.library import JsonLibrary, WithGenerated
from mcp_server import tools
from mcp_server.layout import LayoutSession

LIB = JsonLibrary(Path(__file__).resolve().parent.parent / "data" / "library")
SYS = {"pitch_x_mm": 50, "pitch_y_mm": 50, "locating_bore_diameter_mm": 12, "thread": "M12", "source": "测试用孔系"}


def _gen(lib, kind, dims, **kw):
    return tools.generate_fixture_element(lib, kind, dims, SYS, **kw)["component"]


def test_generate_place_and_dock_on_holes():
    lib = WithGenerated(LIB)
    plate = _gen(lib, "base_plate", {"length_mm": 400, "width_mm": 400, "height_mm": 40}, material="cast_iron")
    blk = _gen(lib, "support_block", {"length_mm": 100, "width_mm": 50, "height_mm": 40})
    pin = _gen(lib, "locating_pin_round", {"length_mm": 20, "width_mm": 20, "height_mm": 30},
               options={"pin_diameter_mm": 10})
    s = LayoutSession(lambda: lib, lambda: None)
    s.place("plate", plate["id"])
    s.place("block", blk["id"], [600, 0, 0])
    s.place("pin", pin["id"], [700, 0, 0])
    r = s.connect("plate.grid_top", "block.mount", 90, 0, False, [2, 3])
    assert r["cell"] == [2, 3] and r["roll_deg"] == 90
    r2 = s.connect("block.grid_top", "pin.mount")                       # 叠在支承块顶面的孔网上
    assert r2["kind"] == "grid"
    with pytest.raises(tools.ToolInputError, match="cell"):
        s.connect("plate.grid_top", "pin.mount", 0, 0, False, [1])


@pytest.mark.parametrize(("args", "kw", "why"), [
    (("gear", {}, SYS), {}, "kind 只能是"),
    (("spacer", {"length_mm": 50, "width_mm": 50}, SYS), {}, "缺少 height_mm"),
    (("spacer", {"length_mm": 50, "width_mm": 50, "height_mm": 10}, {"pitch_x_mm": 50}), {}, "程序不猜"),
    (("v_block", {"length_mm": 100, "width_mm": 50, "height_mm": 40}, SYS), {"options": {"v_angle_deg": 90}},
     "开口宽度"),
    (("spacer", {"length_mm": 50, "width_mm": 50, "height_mm": 10}, SYS), {"options": {"colour": "red"}}, "不认识"),
])
def test_bad_requests_say_why(args, kw, why):
    with pytest.raises(tools.ToolInputError, match=why):
        tools.generate_fixture_element(WithGenerated(LIB), *args, **kw)


def test_saved_document_restores_elements_and_hole_positions():
    lib = WithGenerated(LIB)
    plate = _gen(lib, "base_plate", {"length_mm": 400, "width_mm": 400, "height_mm": 40}, material="cast_iron")
    blk = _gen(lib, "support_block", {"length_mm": 100, "width_mm": 50, "height_mm": 40})
    s = LayoutSession(lambda: lib, lambda: None)
    s.place("plate", plate["id"], [5, 5, 0], [0, 0, 1], 30)
    s.place("block", blk["id"])
    s.connect("plate.grid_top", "block.mount", 180, 0, False, [4, 2])
    rec = record(s.state(), None, None, lib.get)
    assert rec["layout"]["connections"][0]["cell"] == [4, 2]

    fresh = WithGenerated(LIB)
    calls, missing = rebuild_calls(rec, LIB.get)
    assert not missing and [n for n, _ in calls].count("restore_generated") == 2
    t = LayoutSession(lambda: fresh, lambda: None)
    for name, a in calls:
        if name == "restore_generated":
            tools.restore_generated(fresh, a["component"])
        elif name == "place_component":
            t.place(a["instance"], a["component_id"], a["position_mm"], a["rotation_axis"], a["rotation_deg"])
        elif name == "connect_ports":
            out = t.connect(a["a"], a["b"], a["roll_deg"], a["offset_mm"], a["keep_pose"], a.get("cell"))
            assert out.get("kept") is True
    assert not diff(s.state(), t.state())["changed"]


def test_restore_refuses_tampered_elements():
    blk = _gen(WithGenerated(LIB), "support_block", {"length_mm": 100, "width_mm": 50, "height_mm": 40})
    bad = copy.deepcopy(blk)
    bad["params"]["height_mm"]["value"] = 60.0
    with pytest.raises(tools.ToolInputError, match="对不上"):
        tools.restore_generated(WithGenerated(LIB), bad)
