"""ADR-0358：平行精加工多层、只下坡 / 只上坡（对标清单 B3）；复制工序带上平行精加工参数"""

from __future__ import annotations

import json

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import hemisphere
from tests.verification import record, record_verdict

BALL = {"kind": "ballend", "d": 6.0}
LO, HI = (-23, -23), (23, 23)


def _run(**kw):
    M = F.Mesh(hemisphere())
    c = F.Cutter.from_spec(BALL)
    return M, c, F.parallel_finish(M, c, LO, HI, stepover=2.0, angle_deg=0.0, floor=0.0, **kw)


def _xy(paths):
    return {(round(float(p[0]), 6), round(float(p[1]), 6)) for P in paths for p in P}


def test_updown_split():
    """只下坡：每段 Z 单调不升；只上坡：单调不降；拆开不丢点（XY 点集与都切一样）；不过切"""
    M, c, both = _run()
    _, _, down = _run(updown="down")
    _, _, up = _run(updown="up")
    worst_down = max(float(np.diff(P[:, 2]).max()) for P in down)
    worst_up = min(float(np.diff(P[:, 2]).min()) for P in up)
    assert worst_down <= 1e-9 and worst_up >= -1e-9
    assert len(down) > len(both) and len(up) == len(down)
    assert _xy(down) == _xy(both) == _xy(up)
    assert F.check(M, c, down, 0.01, floor=0.0) == []
    record(("平行精加工只下坡：各段最大上升量", "parallel finishing descend only: largest rise in any segment"),
           max(worst_down, 0.0), 0.0, tol=1e-9, rel=False, unit="mm")
    with pytest.raises(ValueError, match="上下坡"):
        _run(updown="sideways")


def test_depth_layers():
    """多层 3 层、层深 0.5：三层逐点相差 1.0 / 0.5 / 0，从上往下；最终层与一层时逐点相同；层深 0、超过 50 层报错；多层 + 只下坡不过切"""
    M, c, one = _run()
    lay = F.depth_layers(one, 3, 0.5)
    n = len(one)
    assert len(lay) == 3 * n
    for k, dz in enumerate((1.0, 0.5, 0.0)):
        for P, Q in zip(lay[k * n:(k + 1) * n], one, strict=True):
            assert np.allclose(P[:, :2], Q[:, :2]) and np.allclose(P[:, 2] - Q[:, 2], dz)
    err = max(float(np.abs(P - Q).max()) for P, Q in zip(lay[2 * n:], one, strict=True))
    record(("平行精加工多层：最后一层与一层时刀路的最大差", "parallel finishing multiple depths: final layer vs single pass, max difference"),
           err, 0.0, tol=1e-12, rel=False, unit="mm")
    assert F.depth_layers(one, 1, 0.0) == one
    with pytest.raises(ValueError, match="层深"):
        F.depth_layers(one, 3, 0.0)
    with pytest.raises(ValueError, match="50"):
        F.depth_layers(one, 51, 0.1)
    _, _, down = _run(updown="down")
    assert F.check(M, c, F.depth_layers(down, 2, 0.3), 0.01, floor=0.0) == []


def _bowl():
    import FreeCAD as App
    import Part

    blk = Part.makeBox(100, 80, 30)
    return blk.cut(Part.makeSphere(45, App.Vector(50, 40, 60))).removeSplitter()


def _job(name):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Bowl")
    m.Shape = _bowl()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
    return doc, job, CO.setups(job)[0]


@pytest.mark.freecad
def test_fc_parallel_depths_calculate_and_copy():
    """整步：平行精加工 3 层（层深 0.4）、只下坡 → 计算没有错误级检查，注释写“分 3 层”“只下坡”，切削最高点比一层时高 0.8；
    层深 0 报错；复制工序带上平行精加工参数（修之前副本的角度、上下坡、多层都回到缺省）"""
    import FreeCAD as App

    from freecad_addon.fc import cam_fc
    from freecad_addon.fc import cam_objects as CO

    doc, job, s = _job("par0358")
    try:
        op = CO.add_op(s, "parallel")
        op.PassAngle, op.StepOver = 0.0, 0.5
        CO.regenerate(op)
        z1 = max(m["z"] for m in json.loads(op.Moves) if m.get("t") == "feed")
        op.PassUpDown, op.DepthPasses, op.DepthStep = "down", 3, 0.4
        CO.regenerate(op)
        mv = json.loads(op.Moves)
        txt = " ".join(m.get("text", "") for m in mv if m.get("t") == "comment")
        assert "分 3 层（层深 0.4 mm）" in txt and "只下坡" in txt, txt
        z3 = max(m["z"] for m in mv if m.get("t") == "feed")
        assert abs((z3 - z1) - 0.8) < 0.02
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        cp = CO.copy_op(op)
        same = all(getattr(cp, k) == getattr(op, k) for k in CO.PARALLEL_PROPS)
        record_verdict(("复制平行精加工工序带上角度、上下坡、多层", "copying a parallel finishing op keeps angle, up/down and depth settings"), same, True)
        assert same, {k: (getattr(cp, k), getattr(op, k)) for k in CO.PARALLEL_PROPS}
        op.DepthStep = 0.0
        with pytest.raises(cam_fc.CamFcError, match="层深 > 0"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_parallel_depths():
    """界面：平行精加工页有上下坡、多层、层深三行，应用后写进工序；多层不写层深报错"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as GP

    doc, _, s = _job("par0358g")
    try:
        op = CO.add_op(s, "parallel")
        op.StepOver = 0.5
        pn = GP.edit(op)
        assert pn.par_ud.currentData() == "both" and pn.par_layers.value() == 1
        pn.par_ud.setCurrentIndex(pn.par_ud.findData("up"))
        pn.par_layers.setValue(2)
        assert pn.apply() is False                     # 多层没写层深
        pn.par_lstep.setValue(0.3)
        assert pn.apply() is True, pn.status.text()
        assert (op.PassUpDown, op.DepthPasses, op.DepthStep) == ("up", 2, 0.3)
        txt = " ".join(m.get("text", "") for m in json.loads(op.Moves) if m.get("t") == "comment")
        assert "只上坡" in txt and "分 2 层" in txt
        GP._close()
    finally:
        App.closeDocument(doc.Name)
