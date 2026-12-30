"""ADR-0371：二维刀路投影——把前面工序的刀路投影到曲面上（对标清单 B9，对照 Mastercam Project Toolpath）"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from tests.verification import record

pytestmark = pytest.mark.freecad


def _dome():
    import FreeCAD as App
    import Part

    blk = Part.makeBox(80, 60, 20)
    return blk.common(Part.makeSphere(60, App.Vector(40, 30, -40))).removeSplitter()


def _job(name):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Dome")
    m.Shape = _dome()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
    s = CO.setups(job)[0]
    face = CO.add_op(s, "engrave", engrave={"text": "WQ", "x": 22, "y": 20, "size": 20, "depth": 0.2})   # 二维刀路来源：刻字
    op = CO.add_op(s, "project", sketches=[face])
    return doc, job, s, face, op


def _runs(mv):
    out, run = [], []
    for m in mv:
        if m.get("t") == "feed":
            if not run or abs(m["x"] - run[-1][0]) + abs(m["y"] - run[-1][1]) > 1e-9:
                run.append((m["x"], m["y"]))
        elif m.get("t") == "rapid":
            if len(run) >= 2:
                out.append(np.array(run))
            run = [(m["x"], m["y"])]
    if len(run) >= 2:
        out.append(np.array(run))
    return out


def _on_polyline(p, L):
    a, d = L[:-1], np.diff(L, axis=0)
    t = np.clip(np.einsum("ij,ij->i", p - a, d) / np.maximum(np.einsum("ij,ij->i", d, d), 1e-30), 0, 1)
    return float(np.hypot(*(a + d * t[:, None] - p).T).min())


def test_fc_project_toolpath_end_to_end():
    """穹顶件：先刻字“WQ”（平面上的二维刀路），再“投影精加工”选这道刻字——
    曲线条数 = 刻字的连续切削段数；投影后每个切削点的 XY 都在刻字刀路上（≤ 1e-6）；刀尖高度与解析解差 ≤ 0.02 mm；
    计算没有错误级检查；复制工序带上来源工序"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, job, _s, face, op = _job("pt0371")
    try:
        assert list(op.ProjectOps) == [face] and list(op.ProjectSketches) == []
        CO.regenerate(op)
        src = CO.toolpath_curves(op, [face])
        assert len(src) == len(_runs(json.loads(face.Moves))) >= 3
        mv = json.loads(op.Moves)
        txt = " ".join(x.get("text", "") for x in mv if x.get("t") == "comment")
        assert f"{len(src)} 条曲线" in txt, txt
        t = next(t for t in CO._lib(job)["tools"] if t["id"] == op.ToolId)
        r = float(t["diameter_mm"]) / 2
        cuts = [x for x in mv if x.get("t") == "feed" and not x.get("lead") and not x.get("entry")]
        assert len(cuts) > 100
        S = [np.asarray(L, float) for L in src]
        off = max(min(_on_polyline(np.array([x["x"], x["y"]]), L) for L in S) for x in cuts)
        assert off <= 1e-6, off
        inside = [x for x in cuts if (x["x"] - 40) ** 2 + (x["y"] - 30) ** 2 < 50 ** 2]
        # 动作的 Z 以零件顶（Z20）为 0；球头刀心在 R60 + r 球上 → 刀尖 = −40 + √((60 + r)² − ρ²) − r
        err = max(abs((x["z"] + 20.0) - (-40 + math.sqrt((60 + r) ** 2 - (x["x"] - 40) ** 2 - (x["y"] - 30) ** 2) - r)) for x in inside)
        record(("二维刀路投影：刻字刀路投影到穹顶上刀尖高度与解析解最大差", "toolpath projection: engraving path on dome, tool-tip height vs analytic"),
               err, 0.0, tol=0.02, rel=False, unit="mm")
        assert err <= 0.02
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        cp = CO.copy_op(op)
        assert list(cp.ProjectOps) == [face]
    finally:
        App.closeDocument(doc.Name)


def test_fc_project_toolpath_errors():
    """来源工序排在后面、投影自己、来源还没刀路：报错（不拿旧刀路、不出错程序）"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, _jb, s, face, op = _job("pt0371e")
    try:
        later = CO.add_op(s, "engrave", engrave={"text": "A", "x": 30, "y": 25, "size": 10})
        op.ProjectOps = [later]
        with pytest.raises(CO.CamObjError, match="排在本工序前面"):
            CO.regenerate(op)
        op.ProjectOps = [op]
        with pytest.raises(CO.CamObjError, match="不能投影自己"):
            CO.regenerate(op)
        face.Moves = ""
        op.ProjectOps = [face]
        with pytest.raises(CO.CamObjError, match="还没有刀路"):
            CO.regenerate(op)
        op.ProjectOps = []
        with pytest.raises(CO.CamObjError, match="或前面的工序"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


def test_gui_project_ops_button():
    """界面：投影精加工页有“用选中的前面工序”按钮，选刻字工序后应用写进工序"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.gui import cam_tree_panels as GP

    doc, _j, _s, face, op = _job("pt0371g")
    try:
        pn = GP.edit(op)
        assert pn.pj_ops == [face]
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(face)
        pn._pick_project_ops()
        assert pn.apply() is True, pn.status.text()
        assert list(op.ProjectOps) == [face]
        GP._close()
    finally:
        App.closeDocument(doc.Name)
