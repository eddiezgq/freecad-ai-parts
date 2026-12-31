"""刀路显示（ADR-0325，对标清单 H4）：逐段分类（快移 / 下刀 / 退刀 / 切削 / 孔加工）、起点、按刀上色、快移显隐；攻丝刀路补画。"""

from __future__ import annotations

import json

import pytest

from analysis.cam import path_display as PD
from tests.test_fc_cam_library import gui  # noqa: F401 —— 同一套界面夹具
from tests.verification import record_verdict

MOVES = [
    {"t": "rapid", "x": 0, "y": 0, "z": 5},
    {"t": "rapid", "x": 10, "y": 0, "z": 5},
    {"t": "feed", "x": 10, "y": 0, "z": -2},            # 竖直下刀
    {"t": "feed", "x": 30, "y": 0, "z": -3},            # 缓坡斜线（降 1、走 20）：切削
    {"t": "feed", "x": 30, "y": 20, "z": -3},           # 平切
    {"t": "feed", "x": 31, "y": 20, "z": 3},            # 陡退刀（升 6、走 1）
    {"t": "comment", "text": "x"},
    {"t": "rapid", "x": 50, "y": 20, "z": 5},
    {"t": "drill", "x": 50, "y": 20, "z": -12, "safe": 3},
    {"t": "tap", "x": 60, "y": 20, "z": -10, "r": 2, "safe": 5, "pitch": 1.5},
    {"t": "rapid", "x": 60, "y": 20, "z": 2},           # 与当前位置重合：不出段
]


def test_segments_classified_like_hand():
    s = PD.segments(MOVES)
    assert [x["kind"] for x in s] == ["rapid", "plunge", "cut", "cut", "retract", "rapid", "hole", "hole"]
    assert s[6]["a"] == (50.0, 20.0, 3.0) and s[6]["b"] == (50.0, 20.0, -12.0)
    assert s[7]["a"] == (60.0, 20.0, 2.0) and s[7]["b"] == (60.0, 20.0, -10.0)      # 攻丝从 R 点到孔底
    assert PD.start_point(s) == (10.0, 0.0, 5.0)
    no_rapid = PD.segments(MOVES, rapids=False)
    assert [x["kind"] for x in no_rapid] == ["plunge", "cut", "cut", "retract", "hole", "hole"]
    assert PD.classify_feed((0, 0, 0), (1, 0, -1)) == "cut" and PD.classify_feed((0, 0, 0), (1, 0, -1.001)) == "plunge"
    record_verdict(("刀路显示：逐段分类与手判一致（快移、下刀、缓坡、平切、退刀、钻孔、攻丝）", "toolpath display: segment classes match hand classification"),
                   True, True)


def test_colors():
    kinds = ["rapid", "plunge", "cut", "hole", "axis"]
    assert PD.colors(kinds) == [PD.TYPE_COLORS[k] for k in kinds]
    t3, t4 = PD.colors(kinds, "tool", 3), PD.colors(kinds, "tool", 4)
    assert t3[0] == PD.TYPE_COLORS["rapid"] and t3[4] == PD.TYPE_COLORS["axis"]
    assert t3[1] == t3[2] == t3[3] == PD.TOOL_COLORS[2] and t4[1] == PD.TOOL_COLORS[3] and t3[1] != t4[1]
    assert PD.colors(["cut"], "tool", 13) == [PD.TOOL_COLORS[0]] and PD.colors(["cut"], "tool", 0) == [PD.TOOL_COLORS[0]]


@pytest.mark.freecad
def test_op_wireframe_colors_and_tap():
    """孔板起草 + 攻丝：每道工序线框边数 = 分段数 + 起点小圆，逐边颜色与分类一致；攻丝工序线框不是空的；
    按刀上色时两把刀颜色不同；关快移后线框少了快移段"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_fc_cam_holes import hole_plate

    doc = App.newDocument("campathdisp")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = hole_plate()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        CO.draft(job)
        s = CO.setups(job)[0]
        tap = CO.add_op(s, "tap")
        doc.recompute()
        assert job.PathColoring == "type" and job.PathRapids
        assert any(x["t"] == "tap" for x in json.loads(tap.Moves)) and len(tap.Shape.Edges) > 0
        for op in CO.ops(s):
            geo, st = CO.path_geometry(op)
            cols = CO.path_colors(op)
            assert len(op.Shape.Edges) == len(geo) + (1 if st is not None else 0) == len(cols), op.OpKind
            assert cols[: len(geo)] == [PD.TYPE_COLORS[k] for k, _a, _b in geo]
        ops = CO.ops(s)
        n_all = len(ops[0].Shape.Edges)
        job.PathColoring = "tool"
        a, b = next((o, p) for o in ops for p in ops if o.ToolNumber != p.ToolNumber)
        ca = [c for c, (k, _x, _y) in zip(CO.path_colors(a), CO.path_geometry(a)[0], strict=False) if k == "cut" or k == "hole"]
        cb = [c for c, (k, _x, _y) in zip(CO.path_colors(b), CO.path_geometry(b)[0], strict=False) if k == "cut" or k == "hole"]
        assert ca and cb and ca[0] != cb[0]
        assert CO.rapid_geometry(ops[0])                                   # 快移另画（ADR-0374），不在线框边里
        job.PathRapids = False
        n_rapid = sum(1 for k, _a, _b in CO.path_geometry(ops[0])[0] if k == "rapid")
        assert n_rapid == 0 and not CO.rapid_geometry(ops[0]) and len(ops[0].Shape.Edges) == n_all
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_view_line_color_array(gui):  # noqa: F811
    """界面里：工序显示对象的 LineColorArray 逐边就是分类颜色；换成按刀上色、关快移后跟着变"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_fc_cam_holes import hole_plate

    doc = App.newDocument("campathvo")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = hole_plate()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        CO.draft(job)
        doc.recompute()
        gui.processEvents()
        op = CO.ops(CO.setups(job)[0])[0]
        arr = [tuple(round(v, 3) for v in c[:3]) for c in op.ViewObject.LineColorArray]
        want = [tuple(round(v, 3) for v in c) for c in CO.path_colors(op)]
        assert len(arr) == len(op.Shape.Edges) == len(want) and arr == want
        job.PathColoring = "tool"
        job.PathRapids = False
        gui.processEvents()
        arr = [tuple(round(v, 3) for v in c[:3]) for c in op.ViewObject.LineColorArray]
        assert len(arr) == len(op.Shape.Edges) and arr == [tuple(round(v, 3) for v in c) for c in CO.path_colors(op)]
        assert PD.TYPE_COLORS["rapid"] not in [tuple(c) for c in CO.path_colors(op)]
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_view_rapid_screen_dash(gui):  # noqa: F811
    """界面里（ADR-0374）：快移是挂在每种显示模式下的一层屏幕空间虚线（SoDrawStyle.linePattern），点数 = 快移线 × 2、快移色；
    关快移后这一层没有点。修之前快移切成几何虚线节、没有这一层（红），修之后绿"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_fc_cam_holes import hole_plate

    doc = App.newDocument("campathdash2")
    try:
        m = doc.addObject("Part::Feature", "Plate")
        m.Shape = hole_plate()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        CO.draft(job)
        doc.recompute()
        gui.processEvents()
        op = next(o for o in CO.ops(CO.setups(job)[0]) if CO.rapid_geometry(o))
        vp = op.ViewObject.Proxy
        sep = vp._dash
        sw = op.ViewObject.SwitchNode
        assert sw.getNumChildren() >= 2 and all(sw.getChild(i).findChild(sep) >= 0 for i in range(sw.getNumChildren()))
        assert vp._dash_style.linePattern.getValue() == CO.RAPID_PATTERN != 0xFFFF
        n = len(CO.rapid_geometry(op))
        assert vp._dash_coords.point.getNum() == 2 * n and list(vp._dash_lines.numVertices.getValues()) == [2] * n
        mat = sep.getChild(1)                                              # 次序：基色光照、材质、线型、点、线
        assert tuple(round(v, 3) for v in mat.diffuseColor[0].getValue()) == tuple(round(v, 3) for v in PD.TYPE_COLORS["rapid"])
        job.PathRapids = False
        gui.processEvents()
        assert vp._dash_coords.point.getNum() == 0
    finally:
        App.closeDocument(doc.Name)
