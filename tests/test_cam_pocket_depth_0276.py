"""ADR-0276：型腔底面深浅不一时按深度分组，每组一个 FreeCAD 型腔工序（对标清单 A2）"""
import numpy as np
import pytest


def _sim(mv, d):
    from analysis.cam import sim as SM

    segs, p = [], None
    for m in mv:
        if "x" in m:
            q = [m["x"], m["y"], m["z"]]
            if p is not None and m["t"] != "rapid":
                segs.append({"t": "feed", "tool": 1, "a": p, "b": q, "line": 1, "f": 1000.0})
            p = q
    return SM.simulate_mill({"moves": segs}, {"box": (0, 0, 120, 80), "top": 0.0}, {1: {"kind": "endmill", "d": d}}, h=0.2)


def _pocket(em10):
    return {"type": "pocket", "tool": em10, "number": 1, "rpm": 4000, "feed_mm_min": 1500, "plunge_mm_min": 500,
            "step_down_mm": 3.0, "step_over_pct": 40}


@pytest.mark.freecad
def test_pocket_two_depths():
    """双腔件（左 40 × 40 深 12、右 30 × 20 深 8）φ10 铣型腔，层深 3：
    底面分两组、浅的在前；左腔中间铣到 −12（原来两腔挪到同一深度，只到 −8），右腔不低于 −8；
    切削层 −2、−5、−8（两腔）和 −11、−12（左腔）；仿真后与零件比无过切"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from tests.verification import record

    em10 = TL.get(TL.load(), "EM10")
    shape = (Part.makeBox(120, 80, 30).cut(Part.makeBox(40, 40, 12, FreeCAD.Vector(15, 20, 18)))
             .cut(Part.makeBox(30, 20, 8, FreeCAD.Vector(75, 30, 22))).removeSplitter())
    top = cam_fc.exact_bbox(shape).ZMax
    floors = cam_fc.pocket_floors(shape, top)
    groups = cam_fc.floor_groups(shape, floors)
    assert [[round(shape.getElement(n).BoundBox.ZMax, 6) for n in g] for g in groups] == [[22.0], [18.0]]
    p, _ = cam_fc.program(shape, [_pocket(em10)])
    mv = p["ops"][0]["moves"]
    cut = [m for m in mv if "x" in m and m["t"] != "rapid"]
    assert sorted({round(m["z"], 6) for m in cut}) == [-12.0, -11.0, -8.0, -5.0, -2.0]
    assert all(15 - 1e-6 <= m["x"] <= 55 + 1e-6 and 20 - 1e-6 <= m["y"] <= 60 + 1e-6 for m in cut if m["z"] < -8.5)   # 比右腔深的层只在左腔里
    s = _sim(mv, 10.0)
    X, Y = np.meshgrid(np.asarray(s["x"]), np.asarray(s["y"]), indexing="ij")
    part = np.zeros(X.shape)
    for x0, x1, y0, y1, z in [(15, 55, 20, 60, -12.0), (75, 105, 30, 50, -8.0)]:
        part[(X > x0) & (X < x1) & (Y > y0) & (Y < y1)] = z
    inside = part < 0
    e = s["H"] - part
    deep = float(s["H"][(X > 30) & (X < 40) & (Y > 35) & (Y < 45)].max())
    print(f"pocket depth: left centre {deep:.3f}, gouge {float(e[inside].min()):.4f}")
    record(("型腔深浅不一：深腔中间铣到的深度 / 图纸深度", "Pockets of different depths: depth reached at the deep pocket centre / drawing depth"),
           -deep / 12.0, 1.0, tol=1e-6, rel=False, unit="1", formula="= 1")
    assert abs(deep + 12.0) < 1e-6
    assert float(s["H"][(X > 85) & (X < 95) & (Y > 38) & (Y < 42)].max()) == pytest.approx(-8.0, abs=1e-6)
    assert float(e[inside].min()) >= -0.02


@pytest.mark.freecad
def test_pocket_stepped_and_same_depth():
    """台阶腔（外 60 × 60 深 5，中间 20 × 20 再深到 12）：中间铣到 −12、台阶面在 −5、无过切；
    两个同深的腔（都深 6）仍是一组（一个 FreeCAD 工序，刀路同原来）"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    em10 = TL.get(TL.load(), "EM10")
    shape = (Part.makeBox(120, 80, 30).cut(Part.makeBox(60, 60, 5, FreeCAD.Vector(30, 10, 25)))
             .cut(Part.makeBox(20, 20, 12, FreeCAD.Vector(50, 30, 18))).removeSplitter())
    top = cam_fc.exact_bbox(shape).ZMax
    assert len(cam_fc.floor_groups(shape, cam_fc.pocket_floors(shape, top))) == 2
    p, _ = cam_fc.program(shape, [_pocket(em10)])
    s = _sim(p["ops"][0]["moves"], 10.0)
    X, Y = np.meshgrid(np.asarray(s["x"]), np.asarray(s["y"]), indexing="ij")
    part = np.zeros(X.shape)
    part[(X > 30) & (X < 90) & (Y > 10) & (Y < 70)] = -5.0
    part[(X > 50) & (X < 70) & (Y > 30) & (Y < 50)] = -12.0
    inside = part < 0
    e = s["H"] - part
    assert float(s["H"][(X > 57) & (X < 63) & (Y > 37) & (Y < 43)].max()) == pytest.approx(-12.0, abs=1e-6)
    assert float(s["H"][(X > 38) & (X < 42) & (Y > 38) & (Y < 42)].max()) == pytest.approx(-5.0, abs=1e-6)
    assert float(e[inside].min()) >= -0.02
    same = (Part.makeBox(120, 80, 30).cut(Part.makeBox(30, 30, 6, FreeCAD.Vector(10, 20, 24)))
            .cut(Part.makeBox(30, 30, 6, FreeCAD.Vector(70, 20, 24))).removeSplitter())
    g = cam_fc.floor_groups(same, cam_fc.pocket_floors(same, cam_fc.exact_bbox(same).ZMax))
    assert len(g) == 1 and len(g[0]) == 2
