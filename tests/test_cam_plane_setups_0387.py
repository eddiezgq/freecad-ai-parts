"""ADR-0387：按斜面 / 侧面自动定向（3+2，对标清单 C1）。
修之前：plane_setups 不存在；起草只在顶面装夹起草、斜面不面铣、斜面和侧面上的型腔不编，
顶面装夹还会把侧面型腔朝上的那面壁当型腔底（头顶被挡住）——三项都红；修之后绿。"""

from __future__ import annotations

import math

import pytest

pytestmark = pytest.mark.freecad


def _part():
    """80×60×30 块（顶面 Z0）：+Y 上边削 30° 斜面（到 +Y 壁 Z−20）、斜面中间垂直斜面铣 20×12 深 4 的型腔；
    顶面 30×24 深 5 的型腔；+X 壁上 24×14 深 6 的盲型腔"""
    import FreeCAD as App
    import Part

    blk = Part.makeBox(80, 60, 30, App.Vector(-40, -30, -30))
    y0 = 30 - 20 / math.tan(math.radians(30))
    d = App.Vector(0, 30 - y0, -20)
    d.normalize()
    a, b = App.Vector(-41, y0, 0) - d, App.Vector(-41, 30, -20) + d
    sh = blk.cut(Part.Face(Part.makePolygon([a, b, App.Vector(-41, b.y, a.z), a])).extrude(App.Vector(82, 0, 0)))
    n = App.Vector(0, 0.5, math.cos(math.radians(30)))
    pk = Part.makeBox(20, 12, 10, App.Vector(-10, -6, -4))
    pk.Placement = App.Placement(App.Vector(0, (y0 + 30) / 2, -10), App.Rotation(App.Vector(0, 0, 1), n))
    sh = sh.cut(pk).cut(Part.makeBox(30, 24, 5, App.Vector(-35, -25, -5))).cut(Part.makeBox(6, 24, 14, App.Vector(34, -20, -24)))
    return sh.removeSplitter()


def _job(doc, machine):
    from freecad_addon.fc import cam_objects as CO

    m = doc.addObject("Part::Feature", "Blk")
    m.Shape = _part()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine=machine, post="fanuc")
    job.Kienzle = "C45E"
    doc.recompute()
    return m, job


def _z(s):
    import json

    return json.loads(s.Frame)["z"] if getattr(s, "Frame", "") else [0, 0, 1]


def test_draft_plane_setups_5ax():
    """EX-5AX-AC 起草：装夹 1 只铣顶面型腔（侧面型腔朝上的壁不当型腔底）；斜面方向一个装夹：面铣 + 斜面型腔；
    +X 方向一个装夹：侧面型腔。别的方向不建装夹。整份程序算出来没有错误、出程序"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camplane")
    try:
        m, job = _job(doc, "EX-5AX-AC")
        d = CO.draft(job)
        ss = CO.setups(job)
        assert len(ss) == 3
        kinds = {tuple(round(v, 3) for v in _z(s)): sorted(o.OpKind for o in CO.ops(s)) for s in ss}
        assert kinds == {(0, 0, 1): ["pocket"], (0, 0.5, 0.866): ["face", "pocket"], (1, 0, 0): ["pocket"]}
        top_pk = CO.ops(ss[0])[0]
        floors = [n for _o, subs in top_pk.Geometry for n in subs]
        assert all(abs(m.Shape.getElement(f).BoundBox.ZMin + 5) < 1e-6 for f in floors)   # 只有顶面型腔底（Z−5）
        assert not any("底面窄边 6" in n for n in d["notes"])
        res = CO.calculate(job)
        p = res["data"]["programs"][0]
        assert not [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert p["gcode"]
        again = CO.plane_setups(job)                 # 再按一次：不重复建
        assert not again["setups"] and not again["ops"]
    finally:
        App.closeDocument(doc.Name)


def test_plane_setups_3ax_notes():
    """三轴立加：斜面、侧面的活写进说明（没有回转轴），不建装夹"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camplane3")
    try:
        _m, job = _job(doc, "EX-VMC")
        for s in CO.setups(job):
            for o in CO.ops(s):
                doc.removeObject(o.Name)
        r = CO.plane_setups(job)
        assert not r["setups"] and not r["ops"]
        assert sum(1 for n in r["notes"] if "没有回转轴" in n) == 2
    finally:
        App.closeDocument(doc.Name)
