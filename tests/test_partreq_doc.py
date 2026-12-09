"""“加工要求”面板的数据与操作、三维标注的版面（ADR-0164 第 13.1 节）：不用 FreeCAD、不用 Qt。"""

from __future__ import annotations

import json

import pytest

from freecad_addon.core import gdt_layout as GL
from freecad_addon.core.partreq_doc import ReqDoc, describe

FACES = [
    {"index": 0, "surface": "cylinder", "center": [10, 0, 50], "area_mm2": 900.0, "axis_point": [0, 0, 50],
     "axis_dir": [1, 0, 0], "radius_mm": 17.5, "inner": True},
    {"index": 1, "surface": "cylinder", "center": [300, 0, 50], "area_mm2": 800.0, "axis_point": [0, 0, 50],
     "axis_dir": [1, 0, 0], "radius_mm": 16.0, "inner": True},
    {"index": 2, "surface": "plane", "center": [150, 0, 0], "area_mm2": 9000.0, "normal": [0, 0, -1], "point": [150, 0, 0]},
]
SRC = {"kind": "design_doc", "ref": "测试"}


def build() -> ReqDoc:
    d = ReqDoc.new("测试件", FACES, "a" * 64)
    d.add_feature("前孔", "hole", [0])
    d.add_feature("后孔", "hole", [1])
    d.add_feature("底面", "plane", [2])
    d.add_datum("A", ["F3"])
    d.add_datum("B", ["F1", "F2"])
    ds = d.add_datum_system(["B"])
    d.add_characteristic("fit", ["F1"], SRC, nominal_mm=35, fit="H7", size_kind="diameter")
    d.add_characteristic("geometric", ["F1", "F2"], SRC, symbol="coaxiality", tolerance_mm=0.02, zone="diameter", datum_system=ds)
    d.add_characteristic("geometric", ["F3"], SRC, symbol="flatness", tolerance_mm=0.1)
    d.add_view("孔系", ["C1", "C2"])
    return d


def test_build_check_and_roundtrip(tmp_path):
    d = build()
    assert d.data["features"][0]["measured"] == {"diameter_mm": 35.0}
    assert d.data["features"][0]["faces"][0]["radius_mm"] == 17.5
    errs, rep = d.check()
    assert errs == [] and rep.by_characteristic == {"C1": "pass", "C2": "pass", "C3": "pass"}
    p = tmp_path / "r.json"
    assert d.save(p) == []
    again = ReqDoc.load(p, FACES, "a" * 64)
    assert again.data == json.loads(p.read_text(encoding="utf-8")) and again.check()[1].status == "pass"


def test_requires_faces_source_and_unique_ids():
    d = build()
    with pytest.raises(ValueError, match="点选"):
        d.add_feature("空", "plane", [])
    with pytest.raises(ValueError, match="出处"):
        d.add_characteristic("note", [], None, text="x", scope="part")
    with pytest.raises(ValueError, match="已有"):
        d.add_feature("重", "plane", [2], fid="F1")
    assert d.add_datum_system(["B"]) == "DS-B"          # 同样的基准体系不重复建
    assert d.next_balloon() == 4


def test_schema_errors_block_check():
    d = build()
    d.add_characteristic("geometric", ["F3"], SRC, symbol="flatness", tolerance_mm=0.1, zone="diameter")
    errs, rep = d.check()
    assert errs and rep is None
    d.remove_characteristic("C4")
    assert d.check()[0] == []


def test_face_colors_by_tightness_and_status():
    d = build()
    _, rep = d.check()
    col = d.face_colors(rep, "tightness")
    assert col[0] == col[1] and col[0] != col[2]       # 孔 0.02（同轴度）比底面 0.1 紧
    assert set(d.face_colors(rep, "tightness", show=["C3"])) == {2}
    d.data["open_questions"] = [{"id": "Q1", "text": "x", "characteristics": ["C3"], "ask": "Eddie"}]
    _, rep = d.check()
    st = d.face_colors(rep, "status")
    assert st[2] != st[0]


def test_describe_and_layout():
    d = build()
    sys_ = {s["id"]: s["refs"] for s in d.data["datum_systems"]}
    assert describe(d.data["characteristics"][0], sys_) == "Ø35 H7"
    assert describe(d.data["characteristics"][1], sys_) == "同轴度 Ø0.02 | B"
    lay = GL.characteristic(d.data["characteristics"][1], sys_)
    assert [t[2] for t in lay.texts] == ["0.02", "B"] and lay.height == GL.H and lay.width > 4
    comp = {"type": "geometric", "symbol": "position", "tolerance_mm": 0.1, "zone": "diameter", "datum_system": "DS-B",
            "refinement": {"tolerance_mm": 0.02}}
    two = GL.characteristic(comp, sys_)
    assert two.height == 2 * GL.H and [t[2] for t in two.texts] == ["0.1", "B", "0.02"]
    for name in ("straightness", "flatness", "circularity", "cylindricity", "profile_line", "profile_surface", "parallelism",
                 "perpendicularity", "angularity", "position", "coaxiality", "concentricity", "symmetry",
                 "circular_runout", "total_runout"):
        segs = GL.symbol(name, 0, 0)
        assert segs and all(-0.2 <= x <= GL.H + 0.2 and -0.2 <= y <= GL.H + 0.2 for s in segs for x, y in s)
    with pytest.raises(ValueError):
        GL.symbol("nope", 0, 0)
    assert GL.datum_symbol("B").texts[0][2] == "B" and GL.balloon(12).texts[0][2] == "12"


def test_describe_width_zone_direction():
    """ADR-0199：宽度带方向写进面板的一行文字；坐标轴方向写成 x、−y，其余写向量"""
    c = {"type": "geometric", "symbol": "position", "tolerance_mm": 0.2, "zone": "width", "datum_system": "DS-E"}
    assert describe(dict(c, zone_direction=[0, 1, 0]), {"DS-E": ["E"]}) == "位置度 0.2 | E（y 向宽度带）"
    assert describe(dict(c, zone_direction=[0, 0, -3])).endswith("（−z 向宽度带）")
    assert describe(dict(c, zone_direction=[1, 1, 0])).endswith("（(1, 1, 0) 向宽度带）")
    assert "宽度带" not in describe(c)


def test_frame_has_direction_box():
    c = {"type": "geometric", "symbol": "position", "tolerance_mm": 0.2, "zone": "width", "zone_direction": [0, 0, -1],
         "datum_system": "DS-E"}
    lay = GL.characteristic(c, {"DS-E": ["E"]})
    plain = GL.characteristic({k: v for k, v in c.items() if k != "zone_direction"}, {"DS-E": ["E"]})
    assert [t[2] for t in lay.texts] == ["0.2", "E", "-z"] and lay.width > plain.width
    assert GL.direction_label([1, 1, 0]) == "(1,1,0)" and GL.direction_label([0, 2, 0]) == "y"
