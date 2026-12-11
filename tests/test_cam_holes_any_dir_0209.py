"""问渠CAM 任意方向的孔（ADR-0209，对标清单 C2、A10）：孔按进刀方向归组、机床回转轴够得着的方向各建一个倾斜面装夹（3+2）钻孔，
同 Fusion 孔识别勾 “Multi-Axis Machining”（所有平面上的孔）。手算基准：去除体积 = 各孔圆柱 − 盲孔钻尖留下的锥。"""

from __future__ import annotations

import json
import math

import pytest

from analysis.cam import machines, tilt
from tests.verification import record, record_verdict

S30, C30 = math.sin(math.radians(30)), math.cos(math.radians(30))


# ---------------------------------------------------------------- 纯函数：归组、够不够得着
def _h(*opens, d=6.0):
    return {"d": d, "open": [list(o) for o in opens]}


def test_groups_blind_first_through_joins():
    """盲孔定方向；通孔并进已有方向（-Y 有盲孔，Y 通孔就从 -Y 钻），没有已有方向时取 z 分量大的一端"""
    g = tilt.hole_groups([_h((0, -1, 0)), _h((0, 1, 0), (0, -1, 0)), _h((1, 0, 0), (-1, 0, 0)), _h((S30, 0, -C30), (-S30, 0, C30))])
    z = {tuple(x["z"]): len(x["holes"]) for x in g}
    assert z == {(0.0, -1.0, 0.0): 2, (1.0, 0.0, 0.0): 1, (-0.5, 0.0, 0.866): 1}


def test_groups_through_prefers_reachable_end():
    """通孔两端：已有的方向（+X 盲孔定的）够不着时换到够得着的一端；两端都够得着时取 z 分量大的"""
    g = tilt.hole_groups([_h((1, 0, 0)), _h((1, 0, 0), (-1, 0, 0))], reachable=lambda k: k != (1.0, 0.0, 0.0))
    assert {tuple(x["z"]): len(x["holes"]) for x in g} == {(1.0, 0.0, 0.0): 1, (-1.0, 0.0, 0.0): 1}
    g = tilt.hole_groups([_h((S30, 0, -C30), (-S30, 0, C30))])
    assert g[0]["z"] == [-0.5, 0.0, 0.866]


@pytest.mark.parametrize(("mid", "z", "ok"), [("EX-5AX-AC", (1, 0, 0), True), ("EX-5AX-AC", (0, 0, -1), False),
                                             ("EX-5AX-AC", (S30, 0, C30), True), ("EX-5AX-BC", (0, -1, 0), True),
                                             ("EX-VMC", (1, 0, 0), False), ("EX-VMC", (0, 0, 1), True)])
def test_reach(mid, z, ok):
    """回转轴行程内有解才算够得着（AC 摇篮 A −120 ~ +30：朝下 A −180 够不着）；三轴机床只有 +Z"""
    assert (tilt.reach(machines.model(mid), z) is not None) is ok


# ---------------------------------------------------------------- FreeCAD：识别、自动建装夹、出程序
R_X, R_Y, R_T = 3.4, 3.3, 3.4        # Ø6.8 侧孔、Ø6.6 通孔、Ø6.8 斜孔
TIP = 118.0


def _part():
    """100 × 60 × 40 的块：+X 面 Ø6.8 深 20 盲孔；Y 向 Ø6.6 通孔两个；顶面 Ø8.5 深 15；底面 Ø6.6 深 10 盲孔；
    顶面上 Ø6.8 斜孔（轴线在 XZ 面内偏离 Z 30°，孔口中心 (20, 40, 40)，沿轴深 20）"""
    import FreeCAD as App
    import Part

    s = Part.makeBox(100, 60, 40)
    for p, d, r, L in [((100, 30, 20), (-1, 0, 0), R_X, 20), ((30, 0, 20), (0, 1, 0), R_Y, 60), ((70, 0, 20), (0, 1, 0), R_Y, 60),
                       ((50, 30, 40), (0, 0, -1), 4.25, 15), ((80, 45, 0), (0, 0, 1), 3.3, 10)]:
        s = s.cut(Part.makeCylinder(r, L, App.Vector(*p), App.Vector(*d)))
    w = App.Vector(S30, 0, C30)
    c = App.Vector(20, 40, 40)
    s = s.cut(Part.makeCylinder(R_T, 30, c + w * 10, w * -1))
    return s.removeSplitter()


def _doc(name):
    import FreeCAD as App

    doc = App.newDocument(name)
    m = doc.addObject("Part::Feature", "Block")
    m.Shape = _part()
    doc.recompute()
    return doc, m


@pytest.mark.freecad
def test_all_holes_directions_and_mouth():
    import FreeCAD as App

    from freecad_addon.fc import cam_doc

    doc, m = _doc("c2rec")
    try:
        hs = cam_doc.all_holes(m.Shape)
        by = {(h["d"], tuple(h["axis"])): h for h in hs}
        assert len(hs) == 6
        x = by[(6.8, (1.0, 0.0, 0.0))]
        assert x["open"] == [[1.0, 0.0, 0.0]] and not x["through"] and x["length"] == pytest.approx(20)
        assert x["mouth"]["1,0,0"] == pytest.approx([100, 30, 20])
        ys = [h for h in hs if h["d"] == 6.6 and h["through"]]
        assert len(ys) == 2 and all(sorted(map(tuple, h["open"])) == [(0, -1, 0), (0, 1, 0)] for h in ys)
        bot = next(h for h in hs if h["d"] == 6.6 and not h["through"])
        assert bot["open"] == [[0.0, 0.0, -1.0]]
        inc = next(h for h in hs if abs(h["axis"][0] - S30) < 1e-4)
        assert inc["mouth"]["0.5,0,0.866"] == pytest.approx([20, 40, 40], abs=0.02)
        assert inc["mouth_tilt_deg"]["0.5,0,0.866"] == pytest.approx(30, abs=0.3)    # 孔口斜 30°（孔口边离散 24 点）
        assert x["mouth_tilt_deg"]["1,0,0"] == 0.0
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_hole_setups_program_ac():
    """EX-5AX-AC：+Y（两个通孔）、+X、斜 30° 三个方向各建一个倾斜面装夹钻孔；朝下的盲孔够不着、报出来；
    出 G68.2 程序，去除体积 = 各孔体积 − 两个盲孔钻尖锥（手算），不过切"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    doc, m = _doc("c2ac")
    try:
        cmd = P.HoleSetupsCommand()
        with pytest.raises(CO.CamObjError, match="先给这个零件建铣削作业"):
            cmd.run(m)
        job = CO.new_job(doc, m, "mill", machine="EX-5AX-AC", post="fanuc")
        r = cmd.run(m)
        zs = sorted(tuple(round(v, 4) for v in json.loads(s.Frame)["z"]) for s in r["setups"])
        assert zs == [(0.0, 1.0, 0.0), (0.5, 0.0, 0.866), (1.0, 0.0, 0.0)]
        assert len(r["ops"]) == 3 and all(o.OpKind == "drill" for o in r["ops"])
        y_op = next(o for o in r["ops"] if o.ToolId == "DR6.6")
        assert sorted(f for _o, fs in y_op.Geometry for f in fs) == sorted(
            f"Face{i + 1}" for i, f in enumerate(m.Shape.Faces) if type(f.Surface).__name__ == "Cylinder"
            and abs(f.Surface.Radius - R_Y) < 1e-9 and abs(f.Surface.Axis.y) > 0.99)
        assert any("孔口在斜面上" in n for n in r["notes"])
        again = CO.hole_setups(job)                                   # 再按一次：同方向的装夹沿用、同样的工序不重复加
        assert again["setups"] == [] and again["ops"] == [] and len(CO.setups(job)) == 4
        for o in r["ops"]:
            CO.confirm(o)
        res = CO.calculate(job)
        p = res["data"]["programs"][0]
        assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
        t = p["release"]["text"]
        assert t.count("G68.2") == 3 and t.count("G69") >= 3 and "J30." in t
        cone = lambda r_: math.pi * r_ ** 2 * (r_ / math.tan(math.radians(TIP / 2))) / 3
        exact = (math.pi * R_X ** 2 * 20 - cone(R_X)) + 2 * math.pi * R_Y ** 2 * 60 + (math.pi * R_T ** 2 * 20 - cone(R_T))
        rem = p["sim"]["removed_mm3"]
        record(("任意方向孔去除体积（3 个方向、4 个孔）", "removed volume, 4 holes in 3 directions"), rem, exact, tol=0.02,
               unit="mm³", formula="Σ πr²L − 盲孔钻尖锥 πr²·(r/tan59°)/3")
        assert rem == pytest.approx(exact, rel=0.02)
        assert not any("过切" in c["text"] for c in p["checks"] if c["level"] == "error")
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_unreachable_direction_reported():
    """AC 摇篮 A −120° ~ +30°：只在底面开口的孔要朝下钻（A −180°），够不着——不建装夹、不编程，写进说明"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, m = _doc("c2down")
    try:
        job = CO.new_job(doc, m, "mill", machine="EX-5AX-AC", post="fanuc")
        r = CO.hole_setups(job)
        miss = [n for n in r["notes"] if "(0, 0, -1)" in n]
        ok = len(miss) == 1 and "回转轴行程够不着" in miss[0] and "没编程" in miss[0] and \
            not any(json.loads(s.Frame)["z"][2] < -0.5 for s in CO.setups(job) if getattr(s, "Frame", ""))
        record_verdict(("任意方向孔：机床回转轴够不着的方向（AC 摇篮朝下）不编程、写进说明",
                        "any-direction holes: a direction out of rotary travel is reported, not programmed"), "pass" if ok else "fail", "pass")
        assert ok, r["notes"]
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_three_axis_reports_and_hole_face_setup():
    """三轴机床：侧孔、斜孔都够不着，说明里写“没有回转轴”，不建装夹；起草说明不再重复“不沿 Z”。
    五轴：点孔的内壁建倾斜面装夹，Z 取孔的进刀方向、原点在孔口"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, m = _doc("c2vmc")
    try:
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
        r = CO.hole_setups(job)
        assert r["setups"] == [] and r["ops"] == []
        assert sum("没有回转轴" in n for n in r["notes"]) == 4            # +Y、+X、斜、朝下四个方向
        d = CO.draft(job)
        assert any("不沿 Z" in n for n in d["notes"]) and len(CO.setups(job)) == 1   # 三轴起草照旧报“不沿 Z”
        job5 = CO.new_job(doc, m, "mill", machine="EX-5AX-BC", post="fanuc")
        inc = next(f"Face{i + 1}" for i, f in enumerate(m.Shape.Faces) if type(f.Surface).__name__ == "Cylinder"
                   and abs(f.Surface.Axis.x) > 0.4)
        s = CO.new_tilt_setup(job5, inc)
        fr = json.loads(s.Frame)
        assert fr["z"] == pytest.approx([S30, 0, C30], abs=1e-9) and fr["origin"] == pytest.approx([20, 40, 0], abs=0.02)
        d5 = CO.draft(job5)
        assert not any("不沿 Z" in n for n in d5["notes"])
        assert any("够不着" in n and "(0, 0, -1)" in n for n in d5["notes"])
        assert any(c["id"].startswith("h") for c in d5["card"])          # 工艺卡里有按孔方向建的工序
        drills = [o for st in CO.setups(job5)[1:] for o in CO.ops(st)]
        assert len(drills) == 3
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_own_drill_spec():
    """FreeCAD 判为不能钻的孔由问渠按孔表直接出钻孔循环：R 平面在孔口最高处上 2 mm，钻到给定深度"""
    from freecad_addon.fc import cam_fc

    mv = cam_fc.own_moves({"type": "drill", "tool": {"kind": "drill", "diameter_mm": 6.8}, "feed_mm_min": 120.0,
                           "holes": [(10.0, 0.0, -1.0, -21.0), (0.0, 0.0, 0.0, -20.0)]})
    dr = [x for x in mv if x["t"] == "drill"]
    assert sorted((x["x"], x["r"], x["z"]) for x in dr) == [(0.0, 2.0, -20.0), (10.0, 1.0, -21.0)]
    assert all(x["f"] == 120.0 and x["q"] == 0.0 for x in dr)
