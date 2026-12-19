"""ADR-0275：残料清角（2.5 轴残料）按在制毛坯 / 参考刀算残料（对标清单 A5）"""
import math

import numpy as np
import pytest

from analysis.cam import rough3d as R3


def _pockets_tris():
    """俯视 120 × 80 的块，左腔 15..55 × 20..60 深 12，右腔 75..105 × 30..50 深 8（只要朝上的面：腔底、块顶面）"""
    def quad(x0, x1, y0, y1, z):
        return [[(x0, y0, z), (x1, y0, z), (x1, y1, z)], [(x0, y0, z), (x1, y1, z), (x0, y1, z)]]

    t = quad(15, 55, 20, 60, -12.0) + quad(75, 105, 30, 50, -8.0)
    for x0, x1, y0, y1 in [(0, 120, 0, 20), (0, 120, 60, 80), (0, 15, 20, 60), (55, 75, 20, 60), (105, 120, 20, 60),
                           (75, 105, 20, 30), (75, 105, 50, 60)]:
        t += quad(x0, x1, y0, y1, 0.0)
    return np.array(t, float)


def test_corner_rest_inside_boundary_standard():
    """标准题：方腔竖角里 φ10 参考刀留下的料在角平分线上离角 R(√2 − 1)、沿墙离角 R 以内（R = 5）；φ6 碰得到这块料的刀心
    离角不超过 5 + 3 = 8 mm（再加两格网格）。加工边界 = 左腔底外圈（刀心在里面）：要铣的格子全在左腔四个角上，四个角都有，右腔没有"""
    tri = _pockets_tris()
    ref = {"kind": "endmill", "d": 10.0}
    em6 = {"kind": "endmill", "d": 6.0}
    left = [(15.0, 20.0), (55.0, 20.0), (55.0, 60.0), (15.0, 60.0)]
    pl = R3.plan(tri, (0.0, 0.0, -12.0), (120.0, 80.0, 0.0), em6, stepdown=2.0, radial=0.0, axial=0.0, tol=0.2,
                 ref_tool=ref, boundary={"mode": "curves", "polys": [left], "contain": "center"}, ignore=0.0)
    g = pl["grid"]
    xs, ys = g.centers()
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    assert pl["levels"]
    lim = 5.0 + 3.0 + 2 * g.h
    hit = np.zeros(4, bool)
    for L in pl["levels"]:
        m = L["to_cut"]
        if not m.any():
            continue
        px, py = X[m], Y[m]
        assert (px > 15 - 1e-9).all() and (px < 55 + 1e-9).all() and (py > 20 - 1e-9).all() and (py < 60 + 1e-9).all()
        d = np.min([np.hypot(px - cx, py - cy) for cx, cy in left], axis=0)
        assert d.max() <= lim, (L["z"], float(d.max()))
        for k, (cx, cy) in enumerate(left):
            hit[k] |= bool((np.hypot(px - cx, py - cy) <= lim).any())
    assert hit.all()
    # 参考刀在竖角里留的料：角平分线上离角 R(√2 − 1) = 2.071 处料顶仍在毛坯顶（没铣到），R(√2 − 1) + 一格之外的平分线已到底
    st = np.maximum(R3.cutter_map(R3.top_map(tri, g), g, ref, 0.0, 0.0, tol=0.2), -12.0)
    st = R3.ref_stock_top(st, g, ref, tol=0.2)
    for s, z in ((5 * (math.sqrt(2) - 1) - 3 * g.h, 0.0), (5 * (math.sqrt(2) - 1) + 0.6, -12.0)):
        i = int(np.argmin(np.abs(xs - (15 + s / math.sqrt(2)))))
        j = int(np.argmin(np.abs(ys - (20 + s / math.sqrt(2)))))
        assert (st[i, j] >= z - 1e-9) if z == 0.0 else (st[i, j] <= z + 0.2 + 1e-9), (s, float(st[i, j]))


def _t_cut(mv, f0):
    p, t = None, 0.0
    for m in mv:
        if "x" in m:
            q = [m["x"], m["y"], m["z"]]
            if p is not None and m["t"] != "rapid":
                t += math.dist(p, q) / float(m.get("f") or f0)
            p = q
    return t * 60


def _sim(ops):
    from analysis.cam import sim as SM

    segs = []
    for n, mv in ops:
        p = None
        for m in mv:
            if "x" in m:
                q = [m["x"], m["y"], m["z"]]
                if p is not None and m["t"] != "rapid":
                    segs.append({"t": "feed", "tool": n, "a": p, "b": q, "line": 1, "f": 1000.0})
                p = q
    return SM.simulate_mill({"moves": segs}, {"box": (0, 0, 120, 80), "top": 0.0},
                            {1: {"kind": "endmill", "d": 10.0}, 2: {"kind": "endmill", "d": 6.0}}, h=0.1)


@pytest.mark.freecad
def test_freecad_rest2d_in_process_stock():
    """双腔件（左 40 × 40 深 12、右 30 × 20 深 8，竖壁直角），φ10 三维开粗（余量 0，ADR-0167，问渠自己出刀路）之后 φ6 残料清角（层深 2）：
    1 残料来源 = 前面的工序（FreeCAD 原来的做法）：FreeCAD 看不到三维开粗，整个型腔再铣一遍；
    2 在制毛坯：只铣三维开粗剩下的料，切削时间不到 1 的 75 %；
    3 参考刀 φ10：不到 1 的 35 %。
    2 仿真后与零件比，过切不超过 0.02；比 φ6 整件开粗多留 0.05 以上的格子不到型腔面积的 0.3 %；
    只选左腔底面时刀心不出左腔；不写残料来源与写 ops 出的刀路一样"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from tests.verification import record

    lib = TL.load()
    em10, em6 = TL.get(lib, "EM10"), TL.get(lib, "EM6")
    shape = (Part.makeBox(120, 80, 30).cut(Part.makeBox(40, 40, 12, FreeCAD.Vector(15, 20, 18)))
             .cut(Part.makeBox(30, 20, 8, FreeCAD.Vector(75, 30, 22))).removeSplitter())
    r3 = {"type": "rough3d", "tool": em10, "number": 1, "rpm": 4000, "feed_mm_min": 1500, "plunge_mm_min": 500,
          "step_down_mm": 3.0, "step_over_pct": 20, "stock_to_leave": 0.0, "tolerance_mm": 0.1}
    rest = {"type": "rest", "tool": em6, "number": 2, "rpm": 8000, "feed_mm_min": 800, "plunge_mm_min": 300,
            "step_down_mm": 2.0, "step_over_pct": 30}
    p_fc, _ = cam_fc.program(shape, [r3, rest])
    p_ops, _ = cam_fc.program(shape, [r3, {**rest, "rest_source": "ops"}])
    assert p_ops["ops"][1]["moves"] == p_fc["ops"][1]["moves"]
    p_st, _ = cam_fc.program(shape, [r3, {**rest, "rest_source": "stock"}])
    p_ref, _ = cam_fc.program(shape, [{**rest, "rest_source": "ref", "rest_ref": {"d": 10.0, "corner_r": 0.0}}])
    p_full, _ = cam_fc.program(shape, [r3, {**rest, "type": "rough3d", "stock_to_leave": 0.0, "tolerance_mm": 0.1}])
    r_mv = p_fc["ops"][0]["moves"]
    t_fc, t_st, t_ref = (_t_cut(p["ops"][-1]["moves"], 800.0) for p in (p_fc, p_st, p_ref))
    s = _sim([(1, r_mv), (2, p_st["ops"][1]["moves"])])
    H_full = _sim([(1, r_mv), (2, p_full["ops"][1]["moves"])])["H"]
    X, Y = np.meshgrid(np.asarray(s["x"]), np.asarray(s["y"]), indexing="ij")
    part = np.zeros(X.shape)
    for x0, x1, y0, y1, z in [(15, 55, 20, 60, -12.0), (75, 105, 30, 50, -8.0)]:
        part[(X > x0) & (X < x1) & (Y > y0) & (Y < y1)] = z
    inside = part < 0
    e = s["H"] - part
    left_over = float(((s["H"] - H_full > 0.05) & inside).sum()) / float(inside.sum())   # 比 φ6 整件开粗多留的
    print(f"rest2d: t_fc={t_fc:.1f}s t_stock={t_st:.1f}s t_ref={t_ref:.1f}s; gouge={float(e[inside].min()):.3f} left_over={left_over:.4f}")
    record(("残料清角（在制毛坯）：切削时间 / FreeCAD 前面工序", "Corner rest (in-process stock): cutting time / FreeCAD previous operations"),
           t_st / t_fc, 0.75, tol=0.75, rel=False, unit="1", formula="≤ 0.75")
    assert t_st < 0.75 * t_fc and t_ref < 0.35 * t_fc
    assert float(e[inside].min()) >= -0.02
    assert left_over < 0.003
    top = cam_fc.exact_bbox(shape).ZMax
    left = [n for n in cam_fc.pocket_floors(shape, top) if abs(shape.getElement(n).BoundBox.ZMax - 18.0) < 1e-6]
    assert len(left) == 1
    p_l, _ = cam_fc.program(shape, [{**rest, "rest_source": "ref", "rest_ref": {"d": 10.0, "corner_r": 0.0}, "faces": left}])
    pts = [(m["x"], m["y"]) for m in p_l["ops"][0]["moves"] if "x" in m and m["t"] != "rapid" and m["z"] < -0.5]
    assert pts and all(15 - 1e-6 <= x <= 55 + 1e-6 and 20 - 1e-6 <= y <= 60 + 1e-6 for x, y in pts)


def test_rest2d_source_spec():
    """残料来源属性 → spec：ops 与旧文件（没有这个属性）不写；stock 只写来源；ref 带直径、圆角；写错的报错"""
    from types import SimpleNamespace as N

    from freecad_addon.fc import cam_objects as CO

    assert CO.rest2d_source(N(Label="o", RestSource="ops")) == {} and CO.rest2d_source(N(Label="o")) == {}
    assert CO.rest2d_source(N(Label="o", RestSource="stock")) == {"rest_source": "stock"}
    assert CO.rest2d_source(N(Label="o", RestSource="ref", RefDiameter=10.0, RefCornerR=1.0)) == {
        "rest_source": "ref", "rest_ref": {"d": 10.0, "corner_r": 1.0}}
    for bad in (N(Label="o", RestSource="x"), N(Label="o", RestSource="ref", RefDiameter=0.0),
                N(Label="o", RestSource="ref", RefDiameter=4.0, RefCornerR=3.0)):
        with pytest.raises(CO.CamObjError):
            CO.rest2d_source(bad)
