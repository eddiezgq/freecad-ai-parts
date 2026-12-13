"""ADR-0241：刻线、刻字与 V 刻（对标清单 A11）"""

import json
import math

import numpy as np
import pytest

from analysis.cam import dexel as DX
from analysis.cam import paths as P
from analysis.cam import section as SC
from analysis.cam import vcarve as VC
from tests.verification import record

VBIT = {"kind": "chamfer", "d": 3.0, "angle": 90.0, "tip_d": 0.2}


def _feeds(mv):
    return [m for m in mv if m["t"] == "feed"]


def _cut(dx, tool, mv):
    """刀路（中间格式）按刀尖逐段切在 dexel 上（快移不切）"""
    prev = None
    for m in mv:
        if m["t"] not in ("rapid", "feed"):
            continue
        p = (m["x"], m["y"], m["z"])
        if m["t"] == "feed" and prev is not None and p != prev:
            dx.cut(tool, prev, p)
        prev = p


def test_trace_open_line_layers_back_and_forth():
    """开口直线刻 1 深、ap 0.3：分 4 层、每层 0.25，来回走，层间不抬刀，最深 = 刻深"""
    mv = P.engrave([[(0, 0, 0, -1.0), (10, 0, 0, -1.0)]], 0.3, 300, 100)
    f = _feeds(mv)
    assert [round(m["z"], 9) for m in f] == [-0.25, -0.25, -0.5, -0.5, -0.75, -0.75, -1.0, -1.0]
    assert [m["x"] for m in f] == [0, 10, 10, 0, 0, 10, 10, 0]
    assert [m["t"] for m in mv[1:]] == ["rapid", "rapid", *["feed"] * 8, "rapid"]
    assert f[0]["f"] == 100 and f[1]["f"] == 300 and f[2]["f"] == 100      # 每层第一点是竖直下刀，按下刀进给


def test_trace_closed_loop_no_lift_between_layers():
    """封闭正方形两层：每层整圈，下一层在起点直接下"""
    sq = [(0, 0, 0, -0.4), (5, 0, 0, -0.4), (5, 5, 0, -0.4), (0, 5, 0, -0.4), (0, 0, 0, -0.4)]
    mv = P.engrave([sq], 0.2, 300, 100)
    f = _feeds(mv)
    assert len(f) == 10 and {m["z"] for m in f[:5]} == {-0.2} and {m["z"] for m in f[5:]} == {-0.4}
    assert (f[4]["x"], f[4]["y"]) == (f[5]["x"], f[5]["y"]) == (0, 0)
    assert sum(m["t"] == "rapid" for m in mv) == 3


def test_order_curves_nearest_and_reverse():
    """三条线按最近端点排：第二条倒着走；封闭圈从离上一条终点最近的点开始"""
    a = [(0, 0, 0, -1), (10, 0, 0, -1)]
    b = [(30, 0, 0, -1), (11, 0, 0, -1)]
    loop = [(31, 5, 0, -1), (40, 5, 0, -1), (40, 10, 0, -1), (31, 10, 0, -1), (31, 5, 0, -1)]
    o = P.order_curves([loop, b, a])
    assert o[0] == a and o[1] == b[::-1]
    assert o[2][0][:2] == (31, 5) and o[2][-1][:2] == (31, 5)


def test_vbit_line_width_measured():
    """V 形刀（90°、刀尖 Ø0.2）刻 0.5 深的直线，仿真后剖切实测线宽 = 0.2 + 2·0.5·tan45° = 1.2"""
    h = 0.04
    dx = DX.Dexel.box((0, 0, -1), (4, 4, 0), h, pad=1.6)
    mv = P.engrave([[(-1, 2, 0, -0.5), (5, 2, 0, -0.5)]], 1.0, 300, 100)
    _cut(dx, DX.Tool.from_spec(VBIT), mv)
    ys = np.arange(0.5, 3.5, h / 4)
    cut = [y for y in ys if SC.probe(dx, 2.0, float(y))[-1][1] < -1e-6]
    w = max(cut) - min(cut)
    ref = P.vbit_width(0.5, 45.0, 0.2)
    assert ref == pytest.approx(1.2)
    assert w == pytest.approx(ref, abs=2 * h)
    deepest = min(SC.probe(dx, 2.0, 2.0)[-1][1], SC.probe(dx, 2.0, 2.0 + h / 2)[-1][1])
    assert deepest == pytest.approx(-0.5, abs=1e-6)
    record(("V 形刀刻线：实测线宽", "V-bit engraving: measured line width"), w, ref, tol=2 * h, rel=False, unit="mm",
           formula="w = d_tip + 2·h·tan(θ/2) = 0.2 + 2·0.5·tan45°")


def test_vcarve_strip_depth_and_centerline():
    """宽 2 的长条（90° V 形刀、刀尖 0）：中轴线在 y = 1、刻深 = 1；两端各分成两条斜线到角上，角上刻深 → 0"""
    polys, note = VC.vcarve([[(0, 0), (10, 0), (10, 2), (0, 2)]], 5.0, 45.0, 0.0)
    pts = [p for c in polys for p in c]
    mid = [p for p in pts if abs(p[1] - 1.0) < 1e-6 and abs(p[3] + 1.0) < 1e-6]          # 中间那段（化简后只剩两头）
    assert min(p[0] for p in mid) == pytest.approx(1.0, abs=1e-6) and max(p[0] for p in mid) == pytest.approx(9.0, abs=1e-6)
    assert all(p[3] >= -1.0 - 1e-6 for p in pts)
    for cx, cy in [(0, 0), (10, 0), (10, 2), (0, 2)]:
        near = min(pts, key=lambda p: math.dist(p[:2], (cx, cy)))
        assert math.dist(near[:2], (cx, cy)) < 0.02 and near[3] > -0.02
    assert "刻不满" not in note
    deepest = min(p[3] for p in pts)
    record(("V 刻：宽 2 长条的刻深", "V-carve: depth along a 2 mm wide strip"), -deepest, 1.0, tol=1e-6, rel=False, unit="mm",
           formula="h = (w/2 − r_tip)/tan(θ/2) = 1/tan45°")
    p2, n2 = VC.vcarve([[(0, 0), (10, 0), (10, 2), (0, 2)]], 0.5, 45.0, 0.0)       # 最大刻深 0.5：中间截平、说明刻不满
    assert min(p[3] for c in p2 for p in c) == pytest.approx(-0.5) and "刻不满" in n2


def test_vcarve_tip_radius_and_square_diagonals():
    """正方形 10×10：中轴线是两条对角线，中心刻深 = (5 − 刀尖半径)/tan30°（60° 刀）"""
    polys, _ = VC.vcarve([[(0, 0), (10, 0), (10, 10), (0, 10)]], 20.0, 30.0, 0.4)
    pts = [p for c in polys for p in c]
    assert all(abs(abs(p[0] - 5) - abs(p[1] - 5)) < 1e-6 for p in pts)
    c = min(pts, key=lambda p: math.dist(p[:2], (5, 5)))
    assert c[3] == pytest.approx(-(5 - 0.2) / math.tan(math.radians(30)), abs=1e-6)


def test_vcarve_ring_uses_middle_circle():
    """外 R10、内 R6 的环：中轴线是 R8 那圈，刻深 = 2（90° 刀）"""
    out = [(10 * math.cos(a), 10 * math.sin(a)) for a in np.linspace(0, 2 * math.pi, 181)[:-1]]
    hole = [(6 * math.cos(a), 6 * math.sin(a)) for a in np.linspace(0, 2 * math.pi, 121)[:-1]]
    polys, _ = VC.vcarve([out, hole], 5.0, 45.0, 0.0)
    pts = np.asarray([p for c in polys for p in c])
    r = np.hypot(pts[:, 0], pts[:, 1])
    assert np.all(np.abs(r - 8.0) < 0.06) and np.all(np.abs(pts[:, 3] + 2.0) < 0.06)


def test_vcarve_does_not_cut_outside_outline():
    """L 形轮廓 V 刻后仿真：轮廓外面的料一点不动（差不超过网格），轮廓里最深处等于中轴线刻深"""
    L = [(0, 0), (8, 0), (8, 2), (2, 2), (2, 6), (0, 6)]
    polys, _ = VC.vcarve([L], 3.0, 45.0, 0.0)
    mv = P.engrave(polys, 3.0, 300, 100)
    h = 0.08
    dx = DX.Dexel.box((-1, -1, -1.5), (9, 7, 0), h, pad=2.2)
    _cut(dx, DX.Tool.from_spec({"kind": "chamfer", "d": 4.0, "angle": 90.0, "tip_d": 0.0}), mv)
    bad = 0
    for x in np.arange(-0.8, 8.8, 0.1):
        for y in np.arange(-0.8, 6.8, 0.1):
            z = SC.probe(dx, float(x), float(y))[-1][1]
            if not VC.inside(np.array([[x, y]]), [np.asarray(L, float)])[0]:
                d = VC.boundary_dist(np.array([[x, y]]), [np.asarray(L, float)])[0]
                if z < -1e-6 and d > 1.5 * h:
                    bad += 1
    assert bad == 0
    assert min(SC.probe(dx, 5.0, 1.0)[-1][1], SC.probe(dx, 5.0, 1.0 + h / 2)[-1][1]) == pytest.approx(-1.0, abs=h)


def test_vcarve_errors():
    from analysis.cam.paths import CamError

    with pytest.raises(CamError, match="刻深"):
        VC.vcarve([[(0, 0), (1, 0), (1, 1)]], 0.0, 45.0)
    with pytest.raises(CamError, match="3 个点"):
        VC.vcarve([[(0, 0), (1, 0)]], 1.0, 45.0)
    with pytest.raises(CamError, match="每层切深"):
        P.engrave([[(0, 0, 0, -1), (1, 0, 0, -1)]], 0.0, 100, 50)


# ---------------------------------------------------------------- FreeCAD
def _job(name):
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1                                     # 出错时整步撤回要靠撤销事务（ADR-0234）
    m = doc.addObject("Part::Feature", "Blk")
    m.Shape = Part.makeBox(60, 40, 10)
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
    return doc, m, job, CO.setups(job)[0]


@pytest.mark.freecad
def test_fc_engrave_edge_text_vcarve():
    """点选顶面一条边：沿边刻 0.2 深；文字“A8”：点都在字的范围里；V 刻文字：刻深在 0 到最大刻深之间；工序能出程序"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, m, job, s = _job("eng0241")
    try:
        e = next(n for n in (f"Edge{i}" for i in range(1, 13))
                 if abs(m.Shape.getElement(n).BoundBox.ZMin - 10) < 1e-6 and m.Shape.getElement(n).BoundBox.XLength > 50)
        op = CO.add_op(s, "engrave", edges=[e])
        assert op.ToolId == "CM90" and op.Label
        f = _feeds(json.loads(op.Moves))
        assert f and all(m_["z"] == pytest.approx(-0.2) for m_ in f)
        assert {round(m_["x"], 6) for m_ in f} == {0.0, 60.0}
        t = CO.add_op(s, "engrave", engrave={"text": "A8", "x": 5, "y": 5, "size": 10, "depth": 0.3})
        mv = json.loads(t.Moves)
        f = _feeds(mv)
        assert "线宽 1.100" in mv[0]["text"]                                    # CM90：刀尖 Ø0.5 + 2·0.3·tan45°
        assert all(4.9 < m_["x"] < 16 and 4.9 < m_["y"] < 15.5 and m_["z"] == pytest.approx(-0.3) for m_ in f)
        v = CO.add_op(s, "engrave", engrave={"text": "A8", "x": 5, "y": 5, "size": 10, "mode": "vcarve", "depth": 2.0})
        zs = [m_["z"] for m_ in _feeds(json.loads(v.Moves))]
        assert zs and min(zs) < -0.05 and max(zs) <= 1e-9 and min(zs) >= -2.0
        doc.removeObject(op.Name)                          # 留文字刻线、V 刻两道，算程序：刻进零件不算过切、不报多留
        r = CO.calculate(job)
        cks = [c for p in r["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        assert any("刻进零件模型的部分按刻字处理" in c["text"] for c in cks)
        assert not any("多留" in c["text"] for c in cks)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_fc_engrave_errors():
    """没选边也没文字、V 刻开口边、刻深超过 V 形刀锥面：都报错"""
    import FreeCAD as App

    from freecad_addon.fc import cam_fc
    from freecad_addon.fc import cam_objects as CO

    doc, m, _j, s = _job("eng0241e")
    try:
        with pytest.raises((CO.CamObjError, cam_fc.CamFcError), match="点选"):
            CO.add_op(s, "engrave")
        e = next(n for n in (f"Edge{i}" for i in range(1, 13)) if abs(m.Shape.getElement(n).BoundBox.ZMin - 10) < 1e-6)
        with pytest.raises((CO.CamObjError, cam_fc.CamFcError), match="封闭"):
            CO.add_op(s, "engrave", edges=[e], engrave={"mode": "vcarve", "depth": 1.0})
        with pytest.raises((CO.CamObjError, cam_fc.CamFcError), match="锥面"):
            CO.add_op(s, "engrave", edges=[e], engrave={"depth": 9.0})
        assert not [o for o in CO.ops(s) if o.OpKind == "engrave"]          # 出错的那一步整个撤回
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_engrave_command_and_panel(monkeypatch):
    """界面：选中零件顶面一条边点“刻字 / 刻线”→ 沿边刻；工序面板“刻字”页填文字、改 V 刻、应用 → 刀路变成 V 刻；
    没选边时弹框填文字"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from PySide import QtWidgets

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    doc, m, _j, s = _job("eng0241g")
    try:
        e = next(n for n in (f"Edge{i}" for i in range(1, 13)) if abs(m.Shape.getElement(n).BoundBox.ZMin - 10) < 1e-6)
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(m, e)
        assert P.engrave_input(s) == {"edges": [e]}
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(s)
        monkeypatch.setattr(QtWidgets.QInputDialog, "getText", staticmethod(lambda *a, **k: ("WQ", True)))
        P.AddOpCommand("engrave", False).Activated()
        op = [o for o in CO.ops(s) if o.OpKind == "engrave"][-1]
        assert CO._js(op, "Engrave", {})["text"] == "WQ"
        pn = P._LAST if isinstance(P._LAST, P.OpPanel) else P.edit(op)
        assert pn.tabs.tabText(pn.tabs.count() - 1) == "刻字" or pn.tabs.tabText(pn.tabs.count() - 1) == "Engrave"
        pn.eng_text.setText("A8")
        pn.eng_size.setValue(10)
        pn.eng_mode.setCurrentIndex(pn.eng_mode.findData("vcarve"))
        pn.eng_depth.setValue(2.0)
        assert pn.apply() is True, pn.status.text()
        mv = json.loads(op.Moves)
        assert mv[0]["text"].startswith("V 刻") and CO._js(op, "Engrave", {})["mode"] == "vcarve"
        P._close()
    finally:
        App.closeDocument(doc.Name)
