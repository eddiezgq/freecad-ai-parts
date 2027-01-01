"""ADR-0380：FreeCAD 里一键五轴逐孔钻——零件上所有方向的孔按直径各建一道五轴逐孔钻工序（ADR-0379 的刀路）。
修之前：没有 drill5_holes、“五轴逐孔钻”命令（红）；修之后绿。"""

from __future__ import annotations

import json
import math

import pytest


def _block_with_holes():
    """80×60×40 的块（顶面 Z0）：顶面直孔 Ø6.8 深 10、顶面 30° 斜孔 Ø6.8（朝 +X 倾）、+X 侧面通孔 Ø10.2（穿到 −X）"""
    import FreeCAD as App
    import Part

    blk = Part.makeBox(80, 60, 40, App.Vector(-40, -30, -40))
    h1 = Part.makeCylinder(3.4, 10, App.Vector(-20, 0, -10), App.Vector(0, 0, 1))
    a = math.radians(30)
    d2 = App.Vector(math.sin(a), 0, math.cos(a))
    h2 = Part.makeCylinder(3.4, 30, App.Vector(15, 5, 0) - d2 * 14, d2)
    h3 = Part.makeCylinder(5.1, 100, App.Vector(-50, 10, -25), App.Vector(1, 0, 0))
    return blk.cut(h1).cut(h2).cut(h3)


@pytest.mark.freecad
def test_drill5_holes_freecad():
    """EX-5AX-AC 铣削作业：一键五轴逐孔钻 → Ø6.8×2（直孔、30° 斜孔）、Ø10.2×1（侧面通孔）两道工序（刀具库有 DR6.8，Ø10.2 钻头没有时写进说明）；
    有刀的那道刀路每个孔都钻到“孔口 − 深 × 孔轴”、斜孔刀轴倾 30°；出程序没有错误、仿真程序写回转轴"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camdrill5")
    try:
        m = doc.addObject("Part::Feature", "Block")
        m.Shape = _block_with_holes()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-5AX-AC", post="fanuc")
        for s in CO.setups(job):
            for o in CO.ops(s):
                doc.removeObject(o.Name)
        r = CO.drill5_holes(job)
        ops = {o.Label: o for o in r["ops"]}
        op = ops["五轴逐孔钻 Ø6.8×2"]
        hd = json.loads(op.HoleData)["holes"]
        tilts = sorted(round(math.degrees(math.acos(h["axis"][2])), 3) for h in hd)
        assert tilts == [0.0, 30.0]
        mv = json.loads(op.Moves)
        feeds = [x for x in mv if x["t"] == "feed"]
        for h in hd:
            bot = [h["p"][i] - h["depth"] * h["axis"][i] for i in range(3)]
            assert min(math.dist(bot, (x["x"], x["y"], x["z"])) for x in feeds) < 1e-6
        assert any(abs(math.degrees(math.acos(x["axis"][2])) - 30.0) < 1e-6 for x in feeds)
        assert "Ø10.2" in " ".join(r["notes"]) or any("10.2" in k for k in ops)
        res = CO.calculate(job)
        p = res["data"]["programs"][0]
        assert not [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert any(" A" in f" {ln}" or ln.startswith("A") for ln in p["gcode"].splitlines())
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_drill5_needs_rotary():
    """三轴立加的作业：报“没有回转轴”"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camdrill5b")
    try:
        m = doc.addObject("Part::Feature", "Block")
        m.Shape = _block_with_holes()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
        with pytest.raises(CO.CamObjError, match="没有回转轴"):
            CO.drill5_holes(job)
    finally:
        App.closeDocument(doc.Name)
