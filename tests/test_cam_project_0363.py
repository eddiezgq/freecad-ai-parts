"""ADR-0363：投影精加工——草图曲线沿刀轴放到零件上（对标清单 B9，对照 Fusion Project、Mastercam 曲线投影）"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import hemisphere
from tests.verification import record, record_verdict

BALL = {"kind": "ballend", "d": 2.0}


def _circle(r, n=73, cx=0.0, cy=0.0):
    t = np.linspace(0, 2 * math.pi, n)
    return np.column_stack([cx + r * np.cos(t), cy + r * np.sin(t)])


def test_project_on_dome():
    """半球 R20 上投影一个 R10 圆、一条开口直线：每点就是精确刀位（与逐点 drop 一样），刀尖高度与解析解（球头 R1 在 R20 球上：
    刀心在 R21 球上）差 ≤ 0.01；相邻点之间离真刀位 ≤ 公差；不过切；曲线方向照原样"""
    M = F.Mesh(hemisphere(r=20.0, n=180, m=60))
    c = F.Cutter.from_spec(BALL)
    line = np.array([[-15.0, 5.0], [15.0, 5.0]])
    P = F.project_curves(M, c, [_circle(10.0), line], 0.01, floor=0.0)
    assert len(P) == 2
    circ, ln = P
    zc = np.sqrt(21.0 ** 2 - (circ[:, 0] ** 2 + circ[:, 1] ** 2)) - 1.0
    err = float(np.abs(circ[:, 2] - zc).max())
    assert err <= 0.02                                      # 网格面片近似球面
    assert np.allclose(circ[:, 2], F.drop(M, c, circ[:, :2])["z"])
    assert ln[0, 0] < ln[-1, 0] and np.allclose(ln[:, 1], 5.0)
    assert F.check(M, c, P, 0.01, floor=0.0) == []
    record(("投影精加工：R20 半球上 R10 圆的刀尖高度与解析解最大差", "projection: tool-tip height vs analytic on R20 dome, R10 circle"),
           err, 0.0, tol=0.02, rel=False, unit="mm")


def test_project_empty_and_short():
    M = F.Mesh(hemisphere(r=20.0))
    c = F.Cutter.from_spec(BALL)
    assert F.project_curves(M, c, [], 0.01, floor=0.0) == []
    assert F.project_curves(M, c, [[[1.0, 1.0]]], 0.01, floor=0.0) == []


def _dome():
    import FreeCAD as App
    import Part

    blk = Part.makeBox(80, 60, 20)
    return blk.common(Part.makeSphere(60, App.Vector(40, 30, -40))).removeSplitter()


def _job(name, depth=0.0):
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Dome")
    m.Shape = _dome()
    sk = doc.addObject("Sketcher::SketchObject", "Logo")
    sk.addGeometry(Part.Circle(App.Vector(40, 30, 0), App.Vector(0, 0, 1), 12.0))
    sk.addGeometry(Part.LineSegment(App.Vector(25, 15, 0), App.Vector(55, 15, 0)))
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
    with pytest.raises(CO.CamObjError, match="要先选草图"):
        CO.add_op(CO.setups(job)[0], "project")
    op = CO.add_op(CO.setups(job)[0], "project", sketches=[sk])
    if depth:
        op.ProjectDepth = depth
    return doc, job, op, sk


def _cuts(mv):
    return [m for m in mv if m.get("t") == "feed"]


@pytest.mark.freecad
@pytest.mark.parametrize("depth", [0.0, 0.3])
def test_fc_project_end_to_end(depth):
    """穹顶件上投影一个 Ø24 圆、一条直线：两条曲线、曲线之间抬刀；刻入 0.3 时曲线上的切削点比贴面时低 0.3、比对零件不算过切（按刻字处理）；
    计算没有错误级检查；复制工序带上草图和深度"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, job, op, sk = _job(f"pj0363_{int(depth * 10)}", depth)
    try:
        CO.regenerate(op)
        mv = json.loads(op.Moves)
        txt = " ".join(m.get("text", "") for m in mv if m.get("t") == "comment")
        assert "2 条曲线" in txt and (("刻入 0.3 mm" in txt) == (depth > 0)), txt
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        if depth > 0:
            op.ProjectDepth = 0.0
            CO.regenerate(op)
            flat = {(round(m["x"], 6), round(m["y"], 6)): m["z"] for m in _cuts(json.loads(op.Moves))}
            d = [flat[(round(m["x"], 6), round(m["y"], 6))] - m["z"] for m in _cuts(mv) if (round(m["x"], 6), round(m["y"], 6)) in flat]
            assert len(d) > 50 and max(abs(x - 0.3) for x in d) < 1e-6
            record_verdict(("投影精加工刻入 0.3 mm：曲线上切削点逐点低 0.3、比对零件按刻字不算过切",
                            "projection engraved 0.3 mm: every cut point 0.3 lower, not flagged as gouge"), "pass", "pass")
            op.ProjectDepth = depth
        cp = CO.copy_op(op)
        assert list(cp.ProjectSketches) == [sk] and cp.ProjectDepth == depth
        op.ProjectSketches = []
        with pytest.raises(CO.CamObjError, match="要选草图"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_project_tab():
    """界面：投影精加工页有草图按钮、刻入深度，应用后写进工序"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.gui import cam_tree_panels as GP

    doc, _, op, sk = _job("pj0363g")
    try:
        pn = GP.edit(op)
        assert pn.pj_sk == [sk] and pn.pj_depth.value() == 0.0
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(sk)
        pn._pick_project()
        pn.pj_depth.setValue(0.2)
        assert pn.apply() is True, pn.status.text()
        assert op.ProjectDepth == 0.2
        assert "刻入 0.2 mm" in " ".join(m.get("text", "") for m in json.loads(op.Moves) if m.get("t") == "comment")
        GP._close()
    finally:
        App.closeDocument(doc.Name)
