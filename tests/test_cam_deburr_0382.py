"""ADR-0382：任意锐边去毛刺（对标清单 A9）——倒角工序点选边就是去毛刺：水平、上平下直的凸边，任意高度、开口或封闭的链；
一键把零件上三轴够得着的锐边全部倒钝。修之前：倒角工序只认顶面的倒角面，点选边不认（deburr_moves / sharp_edges 不存在，红）；修之后绿。"""

from __future__ import annotations

import json
import math

import pytest

W = 0.5


def _step_part():
    """阶梯块：底座 80×60×20（顶面 Z −15）+ 凸台 40×30×15（顶面 Z0），凸台上一个 Ø10 通孔"""
    import FreeCAD as App
    import Part

    base = Part.makeBox(80, 60, 20, App.Vector(-40, -30, -35))
    boss = Part.makeBox(40, 30, 15, App.Vector(-20, -15, -15))
    hole = Part.makeCylinder(5, 60, App.Vector(0, 0, -40))
    return base.fuse(boss).removeSplitter().cut(hole)


def _job(doc, shape):
    from freecad_addon.fc import cam_objects as CO

    m = doc.addObject("Part::Feature", "Step")
    m.Shape = shape
    prev = doc.addObject("Part::Feature", "Prev")             # 毛坯 = 上一道工序做完的零件（去毛刺是最后一道）
    prev.Shape = shape.copy()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
    job.Kienzle = "C45E"                                      # 钢（P 组）：示例倒角刀 CM90 有这一组的切削参数
    job.StockModel = prev
    doc.recompute()
    s = CO.setups(job)[0]
    for o in CO.ops(s):
        doc.removeObject(o.Name)
    return m, job, s


def _edges_at(shape, z, kind="Line"):
    return [f"Edge{i + 1}" for i, e in enumerate(shape.Edges)
            if e.BoundBox.ZLength < 1e-6 and abs(e.BoundBox.ZMin - z) < 1e-6 and type(e.Curve).__name__ == kind]


@pytest.mark.freecad
def test_deburr_picked_edges():
    """凸台上边一圈（封闭）+ 底座 −X 上边（开口、一条直线，在 Z −15）：倒角刀 CM90（90°、刀尖 Ø0.5）倒 0.5 宽——
    刀尖 Z = 边 Z − 0.5 / tan45° − 0.5（刀尖低于倒角底边 0.5）= −1.0、−16.0；刀位离壁 0.25 + 0.5·tan45° = 0.75；出程序没有错误（比对时零件先按去毛刺刀路刻掉）"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camdeburr")
    try:
        m, job, s = _job(doc, _step_part())
        sh = m.Shape
        boss = _edges_at(sh, 0.0)
        side = [n for n in _edges_at(sh, -15.0) if abs(sh.getElement(n).BoundBox.XMax + 40) < 1e-6]
        assert len(boss) == 4 and len(side) == 1
        op = CO.new_op(s, "chamfer", tool_id="CM90", tool_n=1, vc=120.0, feed=0.03, reason="测试")
        op.Geometry = [(m, boss + side)]
        op.DeburrWidth = W
        CO.regenerate(op)
        mv = [x for x in json.loads(op.Moves) if x["t"] == "feed"]
        assert sorted({round(x["z"], 6) for x in mv}) == [-16.0, -1.0]
        up = [x for x in mv if abs(x["z"] + 1.0) < 1e-9]
        assert max(abs(x["y"]) for x in up) == pytest.approx(15.75) and max(abs(x["x"]) for x in up) == pytest.approx(20.75)
        low = [x for x in mv if abs(x["z"] + 16.0) < 1e-9]
        assert all(abs(x["x"] + 40.75) < 1e-9 for x in low) and {round(x["y"], 6) for x in low} >= {-30.0, 30.0}
        r = CO.calculate(job)
        p = r["data"]["programs"][0]
        assert not [c["text"] for c in p["checks"] if c["level"] == "error"]
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_deburr_rejects_concave_and_vertical():
    """凸台根部的边（凹边）、竖直边：报错说明哪条、为什么"""
    import FreeCAD as App

    from freecad_addon.fc import cam_fc

    doc = App.newDocument("camdeburr2")
    try:
        m = _job(doc, _step_part())[0]
        sh = m.Shape

        def at_boss(n):
            bb = sh.getElement(n).BoundBox
            return abs(abs(bb.XMax) - 20) < 1e-6 or abs(abs(bb.YMax) - 15) < 1e-6
        root = next(n for n in _edges_at(sh, -15.0) if at_boss(n))
        with pytest.raises(cam_fc.CamFcError, match="凹边"):
            cam_fc.deburr_edges_info(sh, [root])
        vert = next(f"Edge{i + 1}" for i, e in enumerate(sh.Edges) if e.BoundBox.ZLength > 1)
        with pytest.raises(cam_fc.CamFcError, match="不是水平边"):
            cam_fc.deburr_edges_info(sh, [vert])
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_deburr_sharp_edges_one_click():
    """一键去毛刺：凸台上边 4 + 底座上外边 4 + 孔口 1 = 9 条锐边（孔底在零件底面、朝下，三轴够不着不算）；
    建一道“锐边去毛刺 C0.3（9 条边）”倒角工序，孔口那圈刀位在孔里（离孔壁 0.75），出程序没有错误"""
    import FreeCAD as App

    from freecad_addon.fc import cam_fc
    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camdeburr3")
    try:
        m, job, s = _job(doc, _step_part())
        assert len(cam_fc.sharp_edges(m.Shape)) == 9
        op = CO.deburr_sharp_edges(s)
        assert op.Label == "锐边去毛刺 C0.3（9 条边）" and op.DeburrWidth == pytest.approx(0.3)
        mv = [x for x in json.loads(op.Moves) if x["t"] == "feed"]
        ring = [math.hypot(x["x"], x["y"]) for x in mv if abs(x["z"] + 0.8) < 1e-9 and math.hypot(x["x"], x["y"]) < 6]
        assert ring and max(abs(v - 4.25) for v in ring) < 0.01
        r = CO.calculate(job)
        p = r["data"]["programs"][0]
        assert not [c["text"] for c in p["checks"] if c["level"] == "error"]
    finally:
        App.closeDocument(doc.Name)
