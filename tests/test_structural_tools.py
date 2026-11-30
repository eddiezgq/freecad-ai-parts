"""结构件的工具与存取（ADR-0142 第 2 步）：generate_structural 登记到本会话后 place_component 能按 id 放；
存进方案后在新会话里由 restore_generated 恢复；文档里的数被改过的不恢复。纯函数，不联网、不调用 LLM。"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from freecad_addon.core.project import diff, rebuild_calls, record
from kb.library import JsonLibrary, WithGenerated
from mcp_server import tools
from mcp_server.layout import LayoutSession

LIB = JsonLibrary(Path(__file__).resolve().parent.parent / "data" / "library")
XM = "smart_actuator.robotis.xm540-w270"


def _bracket(lib):
    return tools.generate_structural(lib, "u_bracket", {"height_mm": 40, "width_mm": 32, "thickness_mm": 3},
                                     {"base": {"mate": f"{XM}.mount_bottom"}}, for_actuator=XM)["component"]


def test_generate_then_place_by_id():
    lib = WithGenerated(LIB)
    ub = _bracket(lib)
    assert ub["params"]["inner_width_mm"]["value"] == 49.0 and lib.get(ub["id"]) == ub
    assert ub not in lib.all()                                                    # 不进公共库列表
    lk = tools.generate_structural(lib, "link", {"length_mm": 100, "width_mm": 24, "thickness_mm": 3},
                                   {"end_a": {"pcd_mm": 12, "count": 4, "diameter_mm": 2.9},
                                    "end_b": {"pcd_mm": 12, "count": 4, "thread": "M3"}})["component"]
    s = LayoutSession(lambda: lib, lambda: None)
    s.place("j1", XM)
    s.place("bracket", ub["id"], [0, 0, 100])
    s.place("link", lk["id"], [0, 0, 200])
    assert {i["component"] for i in s.state()["instances"]} == {XM, ub["id"], lk["id"]}


@pytest.mark.parametrize(("args", "why"), [
    (("gear", {}, {}), "kind 只能是"),
    (("link", {"length_mm": 100, "width_mm": 24}, {}), "缺少 thickness_mm、holes.end_a、holes.end_b"),
    (("link", {"length_mm": 100, "width_mm": 10, "thickness_mm": 3},
      {"end_a": {"pcd_mm": 22, "count": 8, "diameter_mm": 2.9}, "end_b": {"pcd_mm": 12, "count": 4, "thread": "M3"}}),
     "离板边不到 3 mm"),
    (("flange_plate", {"diameter_mm": 44, "thickness_mm": 5},
      {"face_a": {"mate": "smart_actuator.robotis.nope.output_flange"}, "face_b": {"pcd_mm": 34, "count": 4, "thread": "M3"}}),
     "找不到端口"),
    (("flange_plate", {"diameter_mm": 44, "thickness_mm": 5}, {"face_a": {"count": 4}, "face_b": {"count": 4}}),
     "要给 pcd_mm"),
])
def test_bad_requests_say_why(args, why):
    with pytest.raises(tools.ToolInputError, match=why):
        tools.generate_structural(WithGenerated(LIB), *args)


def test_saved_document_restores_generated_parts_in_a_new_session():
    lib = WithGenerated(LIB)
    ub = _bracket(lib)
    s = LayoutSession(lambda: lib, lambda: None)
    s.place("j1", XM)
    s.place("bracket", ub["id"], [10, 0, 50], [0, 0, 1], 90)
    rec = record(s.state(), None, None, lib.get)
    assert ub["id"] in rec["components"]

    fresh = WithGenerated(LIB)                                                    # 重新打开文档：新会话
    calls, missing = rebuild_calls(rec, LIB.get)
    assert not missing and calls[0][0] in ("place_component", "restore_generated")
    assert [n for n, _ in calls].count("restore_generated") == 1
    t = LayoutSession(lambda: fresh, lambda: None)
    for name, a in calls:
        if name == "restore_generated":
            tools.restore_generated(fresh, a["component"])
        else:
            t.place(a["instance"], a["component_id"], a["position_mm"], a["rotation_axis"], a["rotation_deg"])
    assert not diff(s.state(), t.state())["changed"]


def test_restore_refuses_tampered_or_foreign_parts():
    ub = _bracket(WithGenerated(LIB))
    bad = copy.deepcopy(ub)
    bad["params"]["mass_kg"]["value"] = 0.001
    with pytest.raises(tools.ToolInputError, match="对不上"):
        tools.restore_generated(WithGenerated(LIB), bad)
    with pytest.raises(tools.ToolInputError, match="只能恢复生成件"):
        tools.restore_generated(WithGenerated(LIB), LIB.get(XM))
