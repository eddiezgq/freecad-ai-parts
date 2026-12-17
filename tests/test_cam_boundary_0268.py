"""ADR-0268 三维精加工边界控制（对标清单 B11）的标准题：端点与解析位置对照"""
from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.cam import boundary as B
from analysis.cam import finish3d as F3

TOL = 0.01


def _rect(x0, y0, x1, y1, z0, z1=None):
    """矩形面两个三角形；z1 给了就是沿 x 从 z0 线性变到 z1 的斜面"""
    z1 = z0 if z1 is None else z1
    a, b, c, d = (x0, y0, z0), (x1, y0, z1), (x1, y1, z1), (x0, y1, z0)
    return [[a, b, c], [a, c, d]]


def _line(mesh, c, floor, x0=-20.0, x1=120.0, y=30.0):
    x = np.arange(x0, x1 + 1e-9, 1.0)
    xy = np.column_stack([x, np.full_like(x, y)])
    z = np.maximum(F3.drop(mesh, c, xy)["z"], floor)
    return np.column_stack([xy, z])


def _ends(pieces):
    """各段 x 范围，按起点排好、摊平成一维（pytest.approx 不认嵌套）"""
    return [v for a in sorted((float(min(p[0, 0], p[-1, 0])), float(max(p[0, 0], p[-1, 0]))) for p in pieces) for v in a]


PLATE = F3.Mesh(np.array(_rect(0, 0, 100, 60, 0.0), float))
FLOOR = -5.0                       # 平板当作零件顶面，零件底面在下面


def test_poly_sd_square_with_hole():
    sq = [np.array([[0, 0], [10, 0], [10, 10], [0, 10]], float), np.array([[4, 4], [6, 4], [6, 6], [4, 6]], float)]
    sd = B.poly_sd(sq, [[2, 5], [5, 5], [-3, 5], [5, 4.5], [12, 12]])
    assert sd == pytest.approx([2.0, -1.0, -3.0, -0.5, -2 * math.sqrt(2)])


@pytest.mark.parametrize("contain,off,want", [
    ("center", 0.0, (20, 80)), ("inside", 0.0, (25, 75)), ("outside", 0.0, (15, 85)),
    ("center", 2.0, (18, 82)), ("inside", 2.0, (27, 73)), ("outside", 2.0, (13, 87)),
    ("inside", -1.0, (24, 76)),
])
def test_curve_boundary_containment(contain, off, want):
    """CAM-439：方形边界 x 20–80，平底 Ø10：刀心 / 刀在里 / 刀在外 × 附加偏置，端点 = 解析位置 ±公差/4"""
    c = F3.Cutter(5.0, 0.0)
    sq = np.array([[20, 10], [80, 10], [80, 50], [20, 50]], float)
    bnd = B.Boundary(R=5.0, mode="curves", polys=[sq], contain=contain, offset=off)
    got = _ends(B.clip(PLATE, c, [_line(PLATE, c, FLOOR)], bnd, tol=TOL, floor=FLOOR))
    assert got == pytest.approx(list(want), abs=TOL / 4 + 1e-9)


def test_box_and_hole_and_avoid():
    c = F3.Cutter(5.0, 0.0)
    P = _line(PLATE, c, FLOOR)
    box = B.from_spec({"mode": "box"}, R=5.0, lo=(0, 0), hi=(100, 60), c=c)
    assert _ends(B.clip(PLATE, c, [P], box, tol=TOL, floor=FLOOR)) == pytest.approx([0, 100], abs=TOL / 4 + 1e-9)
    outer = np.array([[10, 0], [90, 0], [90, 60], [10, 60]], float)
    hole = np.array([[40, 20], [60, 20], [60, 40], [40, 40]], float)
    holed = B.Boundary(R=5.0, mode="curves", polys=[outer, hole])
    assert _ends(B.clip(PLATE, c, [P], holed, tol=TOL, floor=FLOOR)) == pytest.approx([10, 40, 60, 90], abs=TOL / 4 + 1e-9)
    av = B.Boundary(R=5.0, avoid_polys=[hole], avoid_clear=1.0)          # 整把刀 + 间隙 1 不进避让区
    assert _ends(B.clip(PLATE, c, [P], av, tol=TOL, floor=FLOOR)) == pytest.approx([-20, 34, 66, 120], abs=TOL / 4 + 1e-9)


def test_closed_loop_rejoins():
    """闭环被半平面边界断开：首尾两段并成一段"""
    c = F3.Cutter(1.0, 0.0)
    a = np.linspace(0, 2 * math.pi, 361)
    loop = np.column_stack([50 + 20 * np.cos(a), 30 + 20 * np.sin(a), np.zeros_like(a)])
    loop[-1] = loop[0]
    half = np.array([[40, -10], [120, -10], [120, 70], [40, 70]], float)
    got = B.clip(PLATE, c, [loop], B.Boundary(R=1.0, mode="curves", polys=[half]), tol=TOL, floor=FLOOR)
    assert len(got) == 1
    assert (got[0][:, 0] >= 40 - TOL).all()
    assert float(got[0][:, 0].min()) == pytest.approx(40.0, abs=TOL / 4 + 1e-9)


def test_silhouette_containment():
    """CAM-440：零件影子 x 0–100：刀心 0–100、刀在里 R–100−R、刀在外 −R–100+R"""
    c = F3.Cutter(5.0, 0.0)
    P = _line(PLATE, c, FLOOR)
    for contain, want in (("center", (0, 100)), ("inside", (5, 95)), ("outside", (-5, 105))):
        bnd = B.Boundary(R=5.0, mode="silhouette", contain=contain)
        got = _ends(B.clip(PLATE, c, [P], bnd, tol=TOL, floor=FLOOR))
        assert got == pytest.approx(list(want), abs=TOL / 4 + 1e-3), contain


def test_contact_only_plate():
    c = F3.Cutter(5.0, 0.0)
    got = _ends(B.clip(PLATE, c, [_line(PLATE, c, FLOOR)], B.Boundary(R=5.0, contact_only=True), tol=TOL, floor=FLOOR))
    assert got == pytest.approx([-5, 105], abs=TOL / 4 + 1e-9)


def test_touch_and_avoid_faces_on_step():
    """CAM-440：台阶 x = 50（左高 0、右低 −10），平底 Ø10：只铣右面 → 从 x = 55；避开左面 → 55；避让间隙 2 → 57"""
    up = np.array(_rect(0, 0, 50, 60, 0.0), float)
    low = np.array(_rect(50, 0, 100, 60, -10.0), float)
    mesh = F3.Mesh(np.concatenate([up, low]))
    c = F3.Cutter(5.0, 0.0)
    floor = -20.0
    P = _line(mesh, c, floor, 0.0, 100.0)
    touch = B.Boundary(R=5.0, touch=F3.Mesh(low))
    assert _ends(B.clip(mesh, c, [P], touch, tol=TOL, floor=floor)) == pytest.approx([55, 100], abs=TOL / 4 + 1e-9)
    av0 = B.from_spec({}, R=5.0, lo=(0, 0), hi=(100, 60), c=c, avoid=F3.Mesh(up))
    assert _ends(B.clip(mesh, c, [P], av0, tol=TOL, floor=floor)) == pytest.approx([55, 100], abs=TOL / 4 + 1e-9)
    av2 = B.from_spec({"avoid_clear_mm": 2.0}, R=5.0, lo=(0, 0), hi=(100, 60), c=c, avoid=F3.Mesh(up))
    assert _ends(B.clip(mesh, c, [P], av2, tol=TOL, floor=floor)) == pytest.approx([57, 100], abs=TOL / 4 + 1e-9)
    assert not av2.links_ok(mesh, c, [[30, 30]], floor) and av2.links_ok(mesh, c, [[80, 30]], floor)


def test_contact_point_boundary_on_slope():
    """CAM-440：45° 斜面 z = −x 上球头 R5，边界 x 20–60：刀心边界端点 20、60；接触点边界端点各往 +x 挪 R/√2"""
    mesh = F3.Mesh(np.array(_rect(0, 0, 100, 60, 0.0, -100.0), float))
    c = F3.Cutter(5.0, 5.0)
    floor = -200.0
    P = _line(mesh, c, floor, 10.0, 90.0)
    band = np.array([[20, -10], [60, -10], [60, 70], [20, 70]], float)
    ctr = _ends(B.clip(mesh, c, [P], B.Boundary(R=5.0, mode="curves", polys=[band]), tol=TOL, floor=floor))
    cp = _ends(B.clip(mesh, c, [P], B.Boundary(R=5.0, mode="curves", polys=[band], contact_point=True), tol=TOL, floor=floor))
    s = 5.0 / math.sqrt(2)
    assert ctr == pytest.approx([20, 60], abs=TOL / 4 + 1e-9)
    assert cp == pytest.approx([20 + s, 60 + s], abs=TOL / 4 + 1e-6)


def test_inactive_is_identity_and_bad_input():
    c = F3.Cutter(5.0, 0.0)
    P = _line(PLATE, c, FLOOR)
    out = B.clip(PLATE, c, [P], B.Boundary(R=5.0), tol=TOL, floor=FLOOR)
    assert len(out) == 1 and np.array_equal(out[0], P)
    with pytest.raises(ValueError):
        B.Boundary(R=5.0, mode="curves")
    with pytest.raises(ValueError):
        B.Boundary(R=5.0, contain="edge")


@pytest.mark.freecad
def test_freecad_boundary_end_to_end():
    """方块 + 圆柱凸台，球头 Ø6 平行精加工：方形边界刀在里、只铣凸台顶面、避开凸台（间隙 1）；
    整件按面三角化与整件三角化三角形数相同；界面函数用草图做边界、点选面只铣、重算"""
    import json

    import FreeCAD as App
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc, cam_finish3d
    from freecad_addon.fc import cam_objects as CO

    shape = Part.makeBox(100, 60, 10).fuse(Part.makeCylinder(15, 10, App.Vector(50, 30, 10))).removeSplitter()
    bn = TL.get(TL.load(), "BN6")
    base = {"type": "parallel", "tool": bn, "number": 1, "rpm": 8000, "feed_mm_min": 2000, "plunge_mm_min": 600,
            "step_over_mm": 1.0, "tolerance_mm": 0.01}
    top_face = next(f"Face{i}" for i, f in enumerate(shape.Faces, 1)
                    if type(f.Surface).__name__ == "Plane" and abs(f.BoundBox.ZMin - 20) < 1e-6)
    side = next(f"Face{i}" for i, f in enumerate(shape.Faces, 1) if type(f.Surface).__name__ == "Cylinder")
    allt, sel = cam_finish3d.face_triangles(shape, 20.0, 0.005, [top_face])
    pts, facets = shape.tessellate(0.005)
    assert len(allt) == len(facets) and 0 < len(sel) < len(allt)

    def cut_pts(sp):
        prog, _ = cam_fc.program(shape, [{**base, "boundary": sp}])
        mv = prog["ops"][0]["moves"]
        return np.array([[m["x"], m["y"], m["z"]] for m in mv if m["t"] == "feed" and "x" in m and m.get("f") == 2000])

    sq = [[20, 10], [80, 10], [80, 50], [20, 50]]
    P = cut_pts({"mode": "curves", "polys": [sq], "contain": "inside"})
    lead = 1.0 + 0.02                                      # 进退刀圆弧沿刀路方向出去一个行距
    assert P[:, 0].min() >= 23 - lead and P[:, 0].max() <= 77 + lead
    assert P[:, 1].min() >= 13 - 0.02 and P[:, 1].max() <= 47 + 0.02
    T = cut_pts({"surf_mode": "touch", "surf_faces": [top_face]})
    r = np.hypot(T[:, 0] - 50, T[:, 1] - 30)
    assert r.max() <= 15 + 3 + lead and T[:, 2].min() >= -3 - 0.02      # 只在凸台顶面（含顶边）上，不下到方块顶面（−10）
    A = cut_pts({"surf_mode": "avoid", "surf_faces": [top_face, side], "avoid_clear_mm": 1.0})
    ra = np.hypot(A[:, 0] - 50, A[:, 1] - 30)
    assert ra.min() >= 15 + 3 + 1 - 0.02                   # 连刀、进退刀也不进避让间隙

    doc = App.newDocument("bd0268")
    try:
        m = doc.addObject("Part::Feature", "Part")
        m.Shape = shape
        sk = doc.addObject("Part::Feature", "Rect")
        sk.Shape = Part.makePolygon([App.Vector(x, y, 25) for x, y in [*sq, sq[0]]])
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
        op = CO.add_op(CO.setups(job)[0], "parallel")
        op.BoundaryMode, op.BoundarySketches, op.Containment = "curves", [sk], "inside"
        assert CO.boundary_spec(op)["polys"]
        op.SurfMode, op.SurfFaces = "touch", [(m, [top_face])]
        CO.regenerate(op)
        pts = np.array([[x["x"], x["y"]] for x in json.loads(op.Moves) if x["t"] == "feed" and "x" in x])
        assert len(pts) and (np.hypot(pts[:, 0] - 50, pts[:, 1] - 30) <= 15 + 3 + 3).all()
        op.SurfMode = "avoid"
        op.SurfFaces = []
        with pytest.raises(CO.CamObjError):
            CO.boundary_spec(op)
    finally:
        App.closeDocument(doc.Name)
