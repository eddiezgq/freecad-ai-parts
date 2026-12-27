"""问渠CAM：开在台阶面上的通孔要钻穿（关节模组全流程第 8 步，输出法兰 6×Ø5 底孔没钻穿查出来的）。

原来只有孔底等于零件最低面的孔才多钻一个钻尖长；法兰外圈底面比凸台端面高 3 mm，那里的通孔就少钻一截，孔底留着钻尖形的料。"""

from __future__ import annotations

import json
import math

import pytest

pytestmark = pytest.mark.freecad


def TIP(d, angle=140.0):                                     # 示例库 DR8.5 顶角 140°
    return d / 2 / math.tan(math.radians(angle / 2))


def _drill(shape, blank, tool):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camstep")
    try:
        m = doc.addObject("Part::Feature", "P")
        m.Shape = shape
        b = doc.addObject("Part::Feature", "Blank")               # 毛坯 = 还没打孔的台阶板
        b.Shape = blank
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        job.StockModel = b
        op = CO.add_op(CO.setups(job)[0], "drill")
        assert op.ToolId == tool, op.ToolId
        CO.confirm(op)
        r = CO.calculate(job)["data"]["programs"][0]
        return [x["z"] for x in json.loads(op.Moves) if x["t"] == "drill"], [c["text"] for c in r["checks"]]
    finally:
        App.closeDocument(doc.Name)


def _step(d=None):
    import FreeCAD as App
    import Part

    V = App.Vector
    b = Part.makeBox(80, 40, 20).cut(Part.makeBox(40, 40, 8, V(40, 0, 0)))
    return (b.cut(Part.makeCylinder(d / 2, 20, V(60, 20, 0))) if d else b).removeSplitter()


def test_through_hole_on_a_step_is_drilled_through():
    z, checks = _drill(_step(8.5), _step(), "DR8.5")
    assert z == [pytest.approx(-(12 + TIP(8.5)), abs=1e-3)], z                 # 顶面 20、孔底 8：全径钻到 −12，钻尖再下去一个钻尖长
    assert not [t for t in checks if "多留最多" in t or "切进零件" in t], checks


def test_tip_is_not_pushed_into_a_floor_below():
    """孔下面 1 mm 就有料（孔开在窄槽里）：钻尖伸不下去，不多钻"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_fc

    V = App.Vector

    def face(s):
        return next(f"Face{i + 1}" for i, f in enumerate(s.Faces) if type(f.Surface).__name__ == "Cylinder")

    b = Part.makeBox(80, 40, 20)
    hole = Part.makeCylinder(4.25, 12, V(60, 20, 8))
    for gap, ok in ((1.0, False), (TIP(8.5, 118.0) + 0.1, True)):
        s = b.cut(Part.makeBox(30, 40, gap, V(45, 0, 8 - gap))).cut(hole).removeSplitter()
        assert cam_fc.tip_fits(s, face(s)) is ok, gap
    s = _step(8.5)
    assert cam_fc.tip_fits(s, face(s))
    s = b.cut(hole).removeSplitter()                                           # 平底盲孔
    assert not cam_fc.tip_fits(s, face(s))
