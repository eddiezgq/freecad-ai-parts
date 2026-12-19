"""ADR-0277：型腔开放边（外侧没有高出底面的料）往外扩一个刀半径，铣出零件；岛屿照常绕开（对标清单 A2）"""
import numpy as np
import pytest


def _sim(mv, box):
    from analysis.cam import sim as SM

    segs, p = [], None
    for m in mv:
        if "x" in m:
            q = [m["x"], m["y"], m["z"]]
            if p is not None and m["t"] != "rapid":
                segs.append({"t": "feed", "tool": 1, "a": p, "b": q, "line": 1, "f": 1000.0})
            p = q
    s = SM.simulate_mill({"moves": segs}, {"box": box, "top": 0.0}, {1: {"kind": "endmill", "d": 10.0}}, h=0.2)
    X, Y = np.meshgrid(np.asarray(s["x"]), np.asarray(s["y"]), indexing="ij")
    return s["H"], X, Y


def _pocket(em10, **kw):
    return {"type": "pocket", "tool": em10, "number": 1, "rpm": 4000, "feed_mm_min": 1500, "plunge_mm_min": 500,
            "step_down_mm": 3.0, "step_over_pct": 40, **kw}


def _run(shape, spec, box, regions):
    """出刀路、仿真；返回 (高度图, X, Y, 区域里没铣到底的格子比例, 零件范围里最大过切)"""
    from freecad_addon.fc import cam_fc

    p, _ = cam_fc.program(shape, [spec])
    H, X, Y = _sim(p["ops"][0]["moves"], box)
    part = np.zeros(X.shape)
    reg = np.zeros(X.shape, bool)
    for x0, x1, y0, y1, z in regions:
        m = (X > x0) & (X < x1) & (Y > y0) & (Y < y1)
        part[m] = z
        reg |= m
    inb = (X >= box[0]) & (X <= box[2]) & (Y >= box[1]) & (Y <= box[3])
    return H, X, Y, float((H[reg] > part[reg] + 0.01).mean()), float((H - part)[inb].min())


@pytest.mark.freecad
def test_open_edges_found():
    """开放边判定：侧面缺口只有朝外那条边开放；通槽两头开放；台阶（rabbet）三条边开放；封闭型腔一条也没有"""
    import FreeCAD
    import Part

    from freecad_addon.fc import cam_fc

    def edges(shape):
        shape = shape.removeSplitter()
        fl = cam_fc.pocket_floors(shape, shape.BoundBox.ZMax)
        assert len(fl) == 1
        out = []
        for e in cam_fc.open_edges(shape, fl[0], 5.0):
            b = shape.getElement(e).BoundBox
            out.append((round(b.XMin, 6), round(b.YMin, 6), round(b.XMax, 6), round(b.YMax, 6)))
        return sorted(out)

    blk = Part.makeBox(100, 60, 20)
    assert edges(blk.cut(Part.makeBox(40, 20, 8, FreeCAD.Vector(60, 20, 12)))) == [(100, 20, 100, 40)]
    assert edges(blk.cut(Part.makeBox(100, 16, 6, FreeCAD.Vector(0, 22, 14)))) == [(0, 22, 0, 38), (100, 22, 100, 38)]
    assert edges(blk.cut(Part.makeBox(100, 15, 5, FreeCAD.Vector(0, 45, 15)))) == [(0, 45, 0, 60), (0, 60, 100, 60), (100, 45, 100, 60)]
    assert edges(blk.cut(Part.makeBox(40, 20, 8, FreeCAD.Vector(30, 20, 12)))) == []


@pytest.mark.freecad
def test_open_pocket_machined_out():
    """φ10 铣型腔，层深 3：
    侧面缺口（40 × 20 深 8，x = 100 一边开放）：开放端两个角铣成直角（原来留两个 R5 圆角的料），没铣到的只剩里面两个 R5 内角；
    通槽（宽 16 深 6，两头开放）、台阶（宽 15 深 5，三边开放）一个格子都不剩（原来两头各留圆角）；零件范围里无过切；
    关掉开放边 = 原来的刀路"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from tests.verification import record

    em10 = TL.get(TL.load(), "EM10")
    box = (0, 0, 100, 60)
    blk = Part.makeBox(100, 60, 20)
    notch = blk.cut(Part.makeBox(40, 20, 8, FreeCAD.Vector(60, 20, 12))).removeSplitter()
    H, X, Y, left, gouge = _run(notch, _pocket(em10), box, [(60, 100, 20, 40, -8.0)])
    H0, _, _, left0, _ = _run(notch, _pocket(em10, open_edges=False), box, [(60, 100, 20, 40, -8.0)])
    end = (X > 95) & (X < 100) & (Y > 20) & (Y < 40)
    print(f"notch: left {left0:.4f} -> {left:.4f}, gouge {gouge:.4f}")
    assert float(H[end].max()) == pytest.approx(-8.0, abs=1e-6)
    assert float(H0[end].max()) > -7.0                     # 原来开放端的角上有料
    assert left == pytest.approx(left0 / 2, rel=0.05)      # 四个圆角剩两个（里面的）
    assert gouge >= -0.02
    for shape, reg in ((blk.cut(Part.makeBox(100, 16, 6, FreeCAD.Vector(0, 22, 14))), (0, 100, 22, 38, -6.0)),
                       (blk.cut(Part.makeBox(100, 15, 5, FreeCAD.Vector(0, 45, 15))), (0, 100, 45, 60, -5.0))):
        shape = shape.removeSplitter()
        _, _, _, left0, _ = _run(shape, _pocket(em10, open_edges=False), box, [reg])
        _, _, _, left, gouge = _run(shape, _pocket(em10), box, [reg])
        print(f"open pocket {reg}: left {left0:.4f} -> {left:.4f}, gouge {gouge:.4f}")
        assert left0 > 0.005 and left == 0.0
        assert gouge >= -0.02
    record(("开放边型腔：台阶（三边开放）铣完剩料格子比例", "Open-edge pocket: fraction of cells left on a three-side-open rabbet"),
           left, 0.0, tol=1e-9, rel=False, unit="1", formula="= 0")


@pytest.mark.freecad
def test_pocket_island():
    """带岛屿的型腔（80 × 60 深 10，中间 20 × 20 凸台到顶面）：岛屿顶面一点没铣，四周底面铣到 −10，
    没铣到的只有内角（< 1 %），无过切；岛屿四边不算开放边"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    em10 = TL.get(TL.load(), "EM10")
    shape = (Part.makeBox(120, 80, 30).cut(Part.makeBox(80, 60, 10, FreeCAD.Vector(20, 10, 20)))
             .fuse(Part.makeBox(20, 20, 10, FreeCAD.Vector(50, 30, 20))).removeSplitter())
    fl = cam_fc.pocket_floors(shape, shape.BoundBox.ZMax)
    assert len(fl) == 1 and cam_fc.open_edges(shape, fl[0], 5.0) == []
    p, _ = cam_fc.program(shape, [_pocket(em10)])
    H, X, Y = _sim(p["ops"][0]["moves"], (0, 0, 120, 80))
    part = np.zeros(X.shape)
    part[(X > 20) & (X < 100) & (Y > 10) & (Y < 70)] = -10.0
    part[(X >= 50) & (X <= 70) & (Y >= 30) & (Y <= 50)] = 0.0
    inb = (X >= 0) & (X <= 120) & (Y >= 0) & (Y <= 80)
    floor = part < 0
    assert float((H - part)[inb].min()) >= -0.02
    assert float(H[(X > 50) & (X < 70) & (Y > 30) & (Y < 50)].min()) >= -0.02
    assert float((H[floor] > -9.99).mean()) < 0.01
    assert float(H[(X > 22) & (X < 48) & (Y > 12) & (Y < 68)].max()) == pytest.approx(-10.0, abs=1e-6)
