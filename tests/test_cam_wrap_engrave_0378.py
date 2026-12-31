"""ADR-0378：FreeCAD 里的缠绕刻字——刻字工序“缠绕到圆柱面”（WrapRadius），文字按展开面摆，出程序走 ADR-0376 的四轴联动。
修之前：刻字工序没有缠绕（WrapRadius、wrap_from_face 不存在，红）；修之后绿。"""

from __future__ import annotations

import math

import pytest

R, DEPTH = 20.0, 0.3


@pytest.mark.freecad
def test_wrap_engrave_on_cylinder():
    """轴线平行 X 的 Ø40 圆柱（轴线在模型 Y0 Z0），EX-VMC4A 作业：
    - 刻字“WQ”，点选圆柱面 → 半径 20、作业 A 轴线位置 (0, 0, −20)（程序 Z0 在零件顶面）；
    - 程序里这道工序是 wrap（半径 20），Z 是离圆柱面的径向距离（刻深 0.3 → −0.3）；
    - 仿真程序写 A，没有错误；刀尖到模型轴线距离在 [19.7, 20]（刻深 0.3）；
    - 线框缠在圆柱上：切削边（下刀、抬刀之外）端点到轴线距离同样在 [19.7, 20]"""
    import FreeCAD as App
    import Part

    from analysis.cam import machines, sim
    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camwrapeng")
    try:
        m = doc.addObject("Part::Feature", "Shaft")
        m.Shape = Part.makeCylinder(R, 60, App.Vector(-30, 0, 0), App.Vector(1, 0, 0))
        doc.recompute()
        face = next(f"Face{i + 1}" for i, f in enumerate(m.Shape.Faces) if isinstance(f.Surface, Part.Cylinder))
        job = CO.new_job(doc, m, "mill", machine="EX-VMC4A", post="fanuc")
        s = CO.setups(job)[0]
        for o in CO.ops(s):
            doc.removeObject(o.Name)
        op = CO.add_op(s, "engrave", engrave={"text": "WQ", "size": 8.0, "x": -10.0, "y": -4.0, "depth": DEPTH})
        CO.wrap_from_face(op, face)
        doc.recompute()
        assert op.WrapRadius == pytest.approx(R)
        assert (job.IndexCenter.y, job.IndexCenter.z) == pytest.approx((0.0, -R))
        po = CO.build_setup(job)["program"]["ops"][-1]
        assert po["wrap"] == {"radius_mm": pytest.approx(R)}
        assert min(x["z"] for x in po["moves"] if "z" in x) == pytest.approx(-DEPTH, abs=1e-9)
        r = CO.calculate(job)
        p = r["data"]["programs"][0]
        assert not [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert any(ln.startswith(("G01", "X", "A")) and " A" in f" {ln}" for ln in p["gcode"].splitlines())
        mach = {**machines.get("EX-VMC4A"), "index_center_mm": [0.0, 0.0, -R]}
        fd = [x for x in sim.parse(p["gcode"], mach)["moves"] if x["t"] == "feed"]
        rad = [math.hypot(x["b"][1], x["b"][2] + R) for x in fd]
        assert fd and min(rad) == pytest.approx(R - DEPTH, abs=1e-3) and max(rad) <= R + 1e-6
        geo, _st = CO.path_geometry(op)
        gr = [math.hypot(pt.y, pt.z) for _k, a, b in geo if _k == "cut" for pt in (a, b)]
        assert geo and min(gr) == pytest.approx(R - DEPTH, abs=1e-3) and max(gr) <= R + 1e-6
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_wrap_from_face_errors():
    """不是圆柱面、轴线不平行 X：报错；缠绕刻字带点选的边：出程序时报错"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camwrapeng2")
    try:
        m = doc.addObject("Part::Feature", "Pin")
        m.Shape = Part.makeCylinder(10, 40, App.Vector(0, 0, -40), App.Vector(0, 0, 1))      # 轴线竖直
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC4A", post="fanuc")
        s = CO.setups(job)[0]
        op = CO.add_op(s, "engrave", engrave={"text": "A", "size": 5.0, "depth": 0.2})
        cyl = next(f"Face{i + 1}" for i, f in enumerate(m.Shape.Faces) if isinstance(f.Surface, Part.Cylinder))
        flat = next(f"Face{i + 1}" for i, f in enumerate(m.Shape.Faces) if isinstance(f.Surface, Part.Plane))
        with pytest.raises(CO.CamObjError, match="不是圆柱面"):
            CO.wrap_from_face(op, flat)
        with pytest.raises(CO.CamObjError, match="轴线不平行 X"):
            CO.wrap_from_face(op, cyl)
        op.WrapRadius = 10.0
        op.Geometry = [(m, ["Edge1"])]
        with pytest.raises(CO.CamObjError, match="缠绕刻字只收文字"):
            CO.build_setup(job)
    finally:
        App.closeDocument(doc.Name)


def test_replay_keeps_rotary_center():
    """回放（FreeCAD 里的回放、三维比对用它）按出程序时的 A 轴线读：A 轴线不过工件零点的缠绕程序，回放的刀尖到 A 轴线距离仍是 19。
    修之前回放没带 index_center_mm，按工件零点转，刀尖偏到别处（FreeCAD 三维比对报“切进零件模型 0.314 mm”，红）；修之后绿"""
    from analysis import cam
    from analysis.cam import machines
    from analysis.cam import replay as RP
    from tests.test_cam_wrap4_0376 import _setup

    c = [0.0, 0.0, -15.0]
    p = cam.run(_setup(center=c))["data"]["programs"][0]
    assert p["replay_in"]["index_center_mm"] == c
    rp = RP.Replay(p["gcode"], machines.get("EX-VMC4A"), p["replay_in"])
    fd = [x for x in rp.parsed["moves"] if x["t"] == "feed"][1:]
    assert fd and max(abs(math.hypot(x["b"][1] - c[1], x["b"][2] - c[2]) - 19.0) for x in fd) < 1e-9
