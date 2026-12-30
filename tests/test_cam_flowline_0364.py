"""ADR-0364：流线精加工——沿选中面的参数线走（对标清单 B9，对照 Fusion Flow、Mastercam Flowline）"""

from __future__ import annotations

import json

import numpy as np
import pytest

from tests.verification import record

pytestmark = pytest.mark.freecad


def _part():
    """80 × 60 × 30 的块，顶上是轴沿 Y、R50 的凸圆柱面（中间最高 Z30）"""
    import FreeCAD as App
    import Part

    blk = Part.makeBox(80, 60, 40)
    cyl = Part.makeCylinder(50, 60, App.Vector(40, 0, -20), App.Vector(0, 1, 0))
    return blk.common(cyl).removeSplitter()


def _top(shape):
    return next(f"Face{i + 1}" for i, f in enumerate(shape.Faces) if type(f.Surface).__name__ == "Cylinder")


def test_flow_curves_cylinder():
    """沿 u（绕圆弧）走、沿 Y 排行：条数 = ceil(60 / 行距) + 1，相邻两条在 Y 上相差一个行距，往复（隔一条反向）；
    沿 v 走就是沿 Y 的直线、在弧长方向排行"""
    import math

    from freecad_addon.fc import cam_finish3d as C

    sh = _part()
    so = 2.0
    cu = C.flow_curves(sh, [_top(sh)], so, "u")
    assert len(cu) == math.ceil(60 / so) + 1
    ys = [float(np.mean(np.array(c)[:, 1])) for c in cu]
    assert max(abs(d - so) for d in np.diff(sorted(ys))) < 1e-6
    a, b = np.array(cu[0]), np.array(cu[1])
    assert (a[-1, 0] - a[0, 0]) * (b[-1, 0] - b[0, 0]) < 0             # 往复
    cv = C.flow_curves(sh, [_top(sh)], so, "v")
    arc = 2 * 50 * math.asin(40 / 50)                                    # 顶面弧长
    assert len(cv) == math.ceil(arc / so) + 1
    assert all(np.ptp(np.array(c)[:, 0]) < 1e-6 for c in cv)             # 沿 Y 的直线
    record(("流线精加工：圆柱顶面沿 u 走的行距误差", "flowline: stepover error on a cylindrical top"),
           max(abs(d - so) for d in np.diff(sorted(ys))), 0.0, tol=1e-6, rel=False, unit="mm")
    assert C.flow_curves(sh, ["Face999", "Edge1"], so, "u") == []


def _job(name):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Arch")
    m.Shape = _part()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
    s = CO.setups(job)[0]
    with pytest.raises(CO.CamObjError, match="点选零件面"):
        CO.add_op(s, "flowline")
    op = CO.add_op(s, "flowline", edges=[_top(m.Shape)])
    return doc, job, op, m


def test_fc_flowline_end_to_end():
    """整步：圆柱顶面流线（沿 u）→ 每条刀路都落在零件上、刀尖高度与解析解（球头刀心在 R50+r 圆柱上）一致，计算没有错误级检查，
    注释写了面数和方向；沿 v 也能算；复制工序带上方向；清掉面报错"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, job, op, _m = _job("fl0364")
    try:
        op.StepOver = 2.0
        CO.regenerate(op)
        mv = json.loads(op.Moves)
        txt = " ".join(x.get("text", "") for x in mv if x.get("t") == "comment")
        assert "1 个面、沿 u 向" in txt, txt
        t = next(t for t in CO._lib(job)["tools"] if t["id"] == op.ToolId)
        assert t["kind"] == "ball_endmill"
        r = float(t["diameter_mm"]) / 2
        cuts = [x for x in mv if x.get("t") == "feed" and 5 < x["x"] < 75 and 5 < x["y"] < 55]
        assert len(cuts) > 100
        # 动作的 Z 以零件顶（Z30）为 0；球头刀心在 R50 + r 圆柱上 → 刀尖 = −20 + √((50 + r)² − (x − 40)²) − r
        err = max(abs((x["z"] + 30.0) - (-20 + np.sqrt((50 + r) ** 2 - (x["x"] - 40) ** 2) - r)) for x in cuts)
        record(("流线精加工：圆柱顶面刀尖高度与解析解最大差", "flowline: tool-tip height vs analytic on cylindrical top"),
               err, 0.0, tol=0.02, rel=False, unit="mm")
        assert err <= 0.02
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        op.FlowDir = "v"
        CO.regenerate(op)
        assert "沿 v 向" in " ".join(x.get("text", "") for x in json.loads(op.Moves) if x.get("t") == "comment")
        cp = CO.copy_op(op)
        assert cp.FlowDir == "v"
        op.Geometry = []
        with pytest.raises(CO.CamObjError, match="要选零件面"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


def test_gui_flow_tab():
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.gui import cam_tree_panels as GP

    doc, _, op, _m = _job("fl0364g")
    try:
        pn = GP.edit(op)
        assert pn.fl_dir.currentData() == "u"
        pn.fl_dir.setCurrentIndex(pn.fl_dir.findData("v"))
        assert pn.apply() is True, pn.status.text()
        assert op.FlowDir == "v"
        GP._close()
    finally:
        App.closeDocument(doc.Name)
