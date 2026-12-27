"""ADR-0351：在视图里直接画加工边界 / 避让区（多边形、矩形、圆；吸附零件顶点；也可输入坐标）"""

import json
import math
from pathlib import Path

import pytest

from freecad_addon.fc import cam_draw as DR
from tests.verification import record, record_verdict


def test_ray_snap_and_shapes():
    """纯函数：视线落到平面（俯视、斜 45° 与解析解一致，侧视返回 None）；吸附；多边形清理与检查；矩形、圆、输入坐标"""
    assert DR.ray_plane((1.0, 2.0, 50.0), (0.0, 0.0, -1.0), 21.0) == pytest.approx((1.0, 2.0))
    x, y = DR.ray_plane((0.0, 0.0, 10.0), (1.0, 0.0, -1.0), 0.0)          # 斜 45° 从 Z10 落到 Z0：X 走 10
    assert (x, y) == pytest.approx((10.0, 0.0))
    record(("画边界：斜视线落点", "draw boundary: oblique ray hit"), x, 10.0, tol=1e-12, rel=False, unit="mm")
    assert DR.ray_plane((0.0, 0.0, 10.0), (1.0, 0.0, 0.0), 0.0) is None
    assert DR.snap_xy((40.3, 25.2), [(0, 0), (40, 25)], 0.72) == ((40.0, 25.0), True)
    assert DR.snap_xy((41.0, 25.0), [(0, 0), (40, 25)], 0.72) == ((41.0, 25.0), False)
    pts = DR.clean_polygon([(0, 0), (0, 0), (10, 0), (10, 5), (0, 5), (0, 0)])   # 重复点、回到起点都去掉
    assert pts == [(0, 0), (10, 0), (10, 5), (0, 5)]
    assert DR.area(pts) == pytest.approx(50.0)
    with pytest.raises(DR.DrawError, match="三个"):
        DR.clean_polygon([(0, 0), (1, 1), (0, 0)])
    with pytest.raises(DR.DrawError, match="一条线"):
        DR.clean_polygon([(0, 0), (1, 1), (2, 2)])
    with pytest.raises(DR.DrawError, match="第 1 条边和第 3 条边交叉"):      # 蝴蝶结
        DR.clean_polygon([(0, 0), (10, 10), (10, 0), (0, 10)])
    assert DR.shape_of("rect", [(30, 20), (20, 10)]) == {"kind": "polygon", "pts": [(20, 10), (30, 10), (30, 20), (20, 20)]}
    with pytest.raises(DR.DrawError, match="错开"):
        DR.shape_of("rect", [(0, 0), (0, 5)])
    c = DR.shape_of("circle", [(10, 10), (13, 14)])
    assert c["c"] == (10.0, 10.0) and c["r"] == pytest.approx(5.0)
    assert DR.shape_of("circle", DR.parse_points("30 20 5")) == {"kind": "circle", "c": (30.0, 20.0), "r": 5.0}
    assert DR.parse_points("X10 Y5; 20,5\n20 15；10 15") == [(10.0, 5.0), (20.0, 5.0), (20.0, 15.0), (10.0, 15.0)]
    with pytest.raises(DR.DrawError, match="看不懂"):
        DR.parse_points("10; 20 5")
    with pytest.raises(DR.DrawError, match="半径"):
        DR.shape_of("circle", [(1, 1), (1, 1)])
    with pytest.raises(DR.DrawError, match="不认识"):
        DR.shape_of("spline", [(0, 0)])


def _job(name):
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Step")
    m.Shape = Part.makeBox(60, 40, 20).cut(Part.makeBox(20, 15, 8, App.Vector(40, 25, 12)))
    doc.recompute()
    lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
    job.StockTop = 1.0
    return doc, m, job, CO.setups(job)[0]


def _low(mv):
    safe = max(x["z"] for x in mv if x.get("t") == "rapid")
    return [m for m in mv if "x" in m and m["z"] < safe - 1e-6]


@pytest.mark.freecad
def test_fc_drawn_avoid_and_boundary():
    """面铣：画的矩形避让区与同样形状的现成草图刀路完全一样；草图在毛坯顶面 Z21、封闭、放进作业；
    画的圆形边界（刀心在边界上）把低于安全高度的刀位限制在圆里；边界方式自动改成“选中的草图”"""
    import FreeCAD as App
    import Part

    from analysis.cam.boundary import poly_sd
    from freecad_addon.fc import cam_objects as CO

    doc, _m, job, s = _job("draw0351a")
    try:
        clamp = [[20, 10], [30, 10], [30, 20], [20, 20]]
        ref = CO.add_op(s, "face")
        o = doc.addObject("Part::Feature", "Clamp")
        o.Shape = Part.makePolygon([App.Vector(x, y, 21) for x, y in clamp + clamp[:1]])
        ref.AvoidSketches = [o]
        ref.AvoidClear = 1.0
        CO.regenerate(ref)

        op = CO.add_op(s, "face")
        sk = DR.draw(op, job, "avoid", "rect", [(20, 10), (30, 20)])
        op.AvoidClear = 1.0
        CO.regenerate(op)
        assert sk.TypeId == "Sketcher::SketchObject" and sk in job.Group
        assert sk.Placement.Base.z == pytest.approx(21.0) and sk.Shape.Wires[0].isClosed()
        a, b = json.loads(ref.Moves), json.loads(op.Moves)
        cut = [m for m in b if m.get("t") in ("feed", "rapid")]
        assert len(cut) == len([m for m in a if m.get("t") in ("feed", "rapid")])
        dmax = max(max(abs(p[k] - q[k]) for k in ("x", "y", "z")) for p, q in
                   zip(cut, [m for m in a if m.get("t") in ("feed", "rapid")], strict=True))
        record(("画的避让区与现成草图刀路最大差", "drawn vs ready-made avoid area: max path difference"), dmax, 0.0,
               tol=1e-9, rel=False, unit="mm")
        R = float(CO._mill_spec(job, op)["tool"]["diameter_mm"]) / 2
        sd = poly_sd([clamp], [(x["x"], x["y"]) for x in _low(b)])
        assert float(-sd.max()) >= R + 1.0 - 0.01

        op2 = CO.add_op(s, "face")
        DR.draw(op2, job, "boundary", "circle", DR.parse_points("30 20 12"))
        assert op2.BoundaryMode == "curves" and len(op2.BoundarySketches) == 1
        op2.Containment = "center"
        CO.regenerate(op2)
        low = _low(json.loads(op2.Moves))
        rmax = max(math.hypot(x["x"] - 30, x["y"] - 20) for x in low)
        assert low and rmax <= 12.0 + 0.01
        record(("画的圆形边界：刀心离圆心最远", "drawn circular boundary: farthest tool centre"), rmax, 12.0,
               tol=0.01, rel=False, unit="mm")
        with pytest.raises(DR.DrawError):
            DR.draw(op2, job, "boundary", "polygon", [(0, 0), (10, 10), (10, 0), (0, 10)])
        record_verdict(("画边界：自交多边形拒绝", "draw boundary: self-intersecting polygon rejected"), "fail", "fail")
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_draw_in_view():
    """界面：加工边界页有“直接画”；在视图里点矩形两角（第二点靠近零件顶点 (40, 25) 吸上）→ 避让区草图；应用写进工序；
    多边形点回第一个点结束；Backspace 撤点；Esc 取消；输入坐标画边界；取消面板时没用上的草图删掉、应用过的留下；俯视时视线落点有值"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as GP

    doc, _m, _j, s = _job("draw0351g")
    try:
        op = CO.add_op(s, "pocket")
        pn = GP.edit(op)
        assert pn.bd_draw_kind.findData("circle") >= 0
        pn.bd_draw_kind.setCurrentIndex(pn.bd_draw_kind.findData("rect"))
        pn._draw("avoid")
        dr = pn._drawer
        assert dr is not None
        FreeCADGui.ActiveDocument.ActiveView.viewTop()
        q = dr.ray_point((100, 100))
        assert q is not None and all(math.isfinite(v) for v in q)
        dr.add((20.0, 10.0))
        sk = dr.add((40.3, 25.2))                        # 吸到零件顶点 (40, 25)
        assert sk is not None and pn._drawer is None and pn.bd_av == [sk]
        xs = sorted({round(v.X, 6) for v in sk.Shape.Vertexes})
        assert xs == [20.0, 40.0]
        pn.apply()
        assert list(op.AvoidSketches) == [sk]

        pn.bd_draw_kind.setCurrentIndex(pn.bd_draw_kind.findData("polygon"))
        pn._draw("boundary")
        d2 = pn._drawer
        for p in ((0, 0), (25, 0), (99, 99)):
            d2.add(p)
        d2.undo()
        d2.add((25, 30))
        bsk = d2.add((0.2, 0.1))                          # 点回第一个点：结束
        assert bsk is not None and len(bsk.Shape.Edges) == 3 and pn.bd_mode.currentData() == "curves"

        pn._draw("avoid")
        pn._drawer.cancel()
        assert pn._drawer is None

        pn.bd_draw_pts.setText("50 30 4")
        pn.bd_draw_kind.setCurrentIndex(pn.bd_draw_kind.findData("circle"))
        pn._draw("avoid")
        assert len(pn.bd_av) == 2
        names = (bsk.Name, pn.bd_av[1].Name)
        pn.reject()                                        # 没应用的两个草图删掉，应用过的留下
        assert all(doc.getObject(n) is None for n in names) and doc.getObject(sk.Name) is not None
    finally:
        App.closeDocument(doc.Name)
