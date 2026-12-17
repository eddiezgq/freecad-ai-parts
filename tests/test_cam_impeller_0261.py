"""ADR-0261 叶轮流道五轴加工（对标清单 C10）：几何（柱坐标插值、子午对齐、叶片数、可放刀区间的二分）对照解析解，FreeCAD 端到端"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.cam import impeller as IMP
from tests.verification import record

FR = IMP.Frame.make([0.0, 0.0, 0.0], [0.0, 0.0, 1.0])


def _plate_walls(th_l, th_r, r1=10.0, r2=30.0, H=10.0, nf=21, ns=6):
    """过轴的两块平板叶片（转角 th_l、th_r）：网格与朝流道的法向"""
    rs = np.linspace(r1, r2, nf)
    zs = np.linspace(0.0, H, ns)

    def grid(th, sgn):
        P = np.array([[[r * math.cos(th), r * math.sin(th), z] for z in zs] for r in rs])
        n = sgn * np.array([-math.sin(th), math.cos(th), 0.0])
        return P, np.broadcast_to(n, P.shape).copy()
    return grid(th_l, 1.0), grid(th_r, -1.0)


def test_cyl_roundtrip_and_rotation():
    rng = np.random.default_rng(1)
    fr = IMP.Frame.make([1.0, -2.0, 3.0], [0.3, 0.2, 1.0])
    P = rng.normal(size=(20, 3)) * 10
    assert np.allclose(IMP.from_cyl(*IMP.to_cyl(P, fr), fr), P)
    Q = P
    for _ in range(7):
        Q = IMP.rotate(Q, fr, 2 * math.pi / 7)
    assert np.allclose(Q, P, atol=1e-9)                          # 转 360°/N 共 N 次回到原处
    r0, t0, z0 = IMP.to_cyl(P, fr)
    r1, t1, z1 = IMP.to_cyl(IMP.rotate(P, fr, 0.4), fr)
    assert np.allclose(r0, r1) and np.allclose(z0, z1) and np.allclose((t1 - t0 + math.pi) % (2 * math.pi) - math.pi, 0.4)


def test_lerp_cyl_stays_on_cylinder():
    A = np.array([[20.0, 0.0, 1.0]])
    B = IMP.from_cyl(np.array([20.0]), np.array([math.radians(170)]), np.array([5.0]), FR)
    ts = np.linspace(0, 1, 11)
    Q = IMP.lerp_cyl(np.repeat(A, 11, 0), np.repeat(B, 11, 0), ts, FR)
    r, th, z = IMP.to_cyl(Q, FR)
    assert np.allclose(r, 20.0) and np.allclose(z, 1 + 4 * ts) and np.allclose(th, math.radians(170) * ts)
    # 转角跨过 ±180° 时走较短的一边
    C = IMP.from_cyl(np.array([20.0]), np.array([math.radians(-170)]), np.array([0.0]), FR)
    D = IMP.from_cyl(np.array([20.0]), np.array([math.radians(170)]), np.array([0.0]), FR)
    m = IMP.lerp_cyl(C, D, 0.5, FR)
    assert np.allclose(m, [[-20.0, 0.0, 0.0]], atol=1e-9)


def test_match_walls_reversed_and_offset():
    (PL, NL), (PR, NR) = _plate_walls(0.0, 0.8)
    PR2 = PR[::-1][3:]                                           # 右侧网格流向反了、且少了靠外的几站
    NR2 = NR[::-1][3:]
    L, _nl, Rr, _nr, m = IMP.match_walls(PL, NL, PR2, NR2, FR, 9)
    rL = IMP.to_cyl(L[:, 0], FR)[0]
    rR = IMP.to_cyl(Rr[:, 0], FR)[0]
    assert np.allclose(rL, rR) and rL[0] == pytest.approx(10.0) and rL[-1] == pytest.approx(30.0 - 3 * 1.0)
    assert np.allclose(m, np.linspace(0, 17, 9))


def test_feasible_range_plate_passage_vs_arcsin():
    """径向平板叶片（夹角 0.8 rad）、平盘轮毂：半径 r 处球心（离轮毂 R）能放的转角区间 = [arcsin(R/r), 0.8 − arcsin(R/r)]"""
    R, alpha = 3.0, 0.8

    def dist_to_plates(P):
        r, th, _z = IMP.to_cyl(P, FR)
        return np.minimum(r * np.sin(th), r * np.sin(alpha - th))
    worst = 0.0
    for r in (8.0, 15.0, 25.0):
        def ok(ts, r=r):
            P = IMP.from_cyl(np.full(len(ts), r), alpha * np.asarray(ts), np.full(len(ts), R), FR)
            return dist_to_plates(P) >= R
        a, b = IMP.feasible_range(ok)
        expect = math.asin(R / r) / alpha
        worst = max(worst, abs(a - expect), abs(b - (1 - expect)))
    record(("叶轮流道：平板叶片间球头能放的转角边界（二分 vs arcsin(R/r)）", "impeller passage: ball fit boundary between flat blades vs arcsin(R/r)"),
           worst, 0.0, tol=1e-4, rel=False, unit="1", formula="Δθ = arcsin(R / r)")
    assert worst < 1e-4
    assert IMP.feasible_range(lambda ts: np.zeros(len(ts), bool)) is None


def test_blade_count():
    rng = np.random.default_rng(3)
    for n in (5, 6, 9, 13):
        faces = []
        for k in range(n):
            th = (0.3 + 2 * math.pi * k / n + math.pi) % (2 * math.pi) - math.pi
            faces.append((21.0, th, 5.0, 300.0))                    # 每片叶片的压力面
            faces.append((21.0, th + 0.12, 5.0, 300.0))             # 吸力面（转角差一个叶片厚度）
        faces.append((32.0, 0.0, -4.0, 3000.0))                    # 轮毂
        faces += [tuple(x) for x in rng.uniform(1, 50, size=(5, 4))]
        assert IMP.blade_count(faces[0], faces) == n
    assert IMP.blade_count((21.0, 0.0, 5.0, 300.0), [(21.0, 0.0, 5.0, 300.0)]) is None


def test_span_point_and_axes():
    (PL, NL), (PR, _NR) = _plate_walls(0.0, 0.8)
    P, n = IMP.span_point(PL, NL, 4.0)
    assert np.allclose(P[:, 2], 4.0) and np.allclose(n, NL[:, 0])
    P2, _n = IMP.span_point(PL, NL, 11.0)
    assert np.isnan(P2).all()                                   # 超过展长
    sL, sR = IMP.span_dirs(PL), IMP.span_dirs(PR)
    assert np.allclose(IMP.axis_between(sL, sR, 0.5), [0, 0, 1])
    a = IMP.lean(sL, NL[:, 0], 3.0)
    assert np.allclose(np.degrees(np.arccos(a[:, 2])), 3.0) and np.all((a * NL[:, 0]).sum(1) > 0)


def test_scallop_ball():
    assert IMP.scallop(3.0, 0.6) == pytest.approx(3.0 - math.sqrt(9.0 - 0.09))
    assert IMP.scallop(3.0, 7.0) == 3.0


def test_cutter_gap_ball_and_torus():
    dist = lambda P: np.asarray(P)[:, 2]                         # 离平面 z = 0 的距离
    tips = np.array([[0.0, 0.0, 0.5]])
    assert IMP.cutter_gap(tips, [[0, 0, 1.0]], 3.0, 3.0, dist)[0] == pytest.approx(0.5)
    ax = np.array([[math.sin(0.3), 0.0, math.cos(0.3)]])
    g = IMP.cutter_gap(tips, ax, 3.0, 1.0, dist)[0]             # 倾 0.3 rad 的圆鼻刀：最低点 = 刀尖 + rc − (R − rc) sin 0.3 − rc
    assert g == pytest.approx(0.5 + 1.0 * math.cos(0.3) - 2.0 * math.sin(0.3) - 1.0, abs=0.02)


def test_mesh_dist_matches_brute_force():
    from analysis.cam import dexel as DX

    rng = np.random.default_rng(5)
    # 一个细分的球面网格 + 两个大三角形
    u, v = np.meshgrid(np.linspace(0, math.pi, 25), np.linspace(0, 2 * math.pi, 49), indexing="ij")
    S = np.stack([10 * np.sin(u) * np.cos(v), 10 * np.sin(u) * np.sin(v), 10 * np.cos(u)], -1)
    tris = []
    for i in range(24):
        for j in range(48):
            tris.append([S[i, j], S[i + 1, j], S[i + 1, j + 1]])
            tris.append([S[i, j], S[i + 1, j + 1], S[i, j + 1]])
    tris += [[[-50, -50, -20], [50, -50, -20], [0, 60, -20]], [[-50, -50, 30], [0, 60, 30], [50, -50, 30]]]
    tris = np.array(tris)
    P = rng.uniform(-25, 25, size=(300, 3))
    assert np.allclose(IMP.MeshDist(tris)(P), DX.point_triangle_distance(P, tris), atol=1e-9)


# ---------------------------------------------------------------- FreeCAD
def _impeller(App, Part, n=6, r1=12.0, r2=30.0, H=12.0, half=1.2, c=0.02, g=0.01):
    """Ø64 平盘轮毂（厚 8，顶面 z = 0）+ n 片后弯、扭曲的直纹叶片（高 12）：叶片中线 θ = θ0 + c (r − r1) + g z，半厚 half（弧长）"""
    hub = Part.makeCylinder(32.0, 8.0, App.Vector(0, 0, -8.0))
    rs = np.linspace(r1, r2, 13)
    sh = hub
    for k in range(n):
        th0 = 2 * math.pi * k / n
        wires = []
        for z in (-1.0, H):
            def side(sgn, th0=th0, z=z):
                return [App.Vector(r * math.cos(th0 + c * (r - r1) + g * z + sgn * half / r),
                                   r * math.sin(th0 + c * (r - r1) + g * z + sgn * half / r), z) for r in rs]
            a, b = side(-1), side(+1)
            ea, eb = Part.BSplineCurve(), Part.BSplineCurve()
            ea.interpolate(a)
            eb.interpolate(b[::-1])
            wires.append(Part.Wire([ea.toShape(), Part.LineSegment(a[-1], b[-1]).toShape(), eb.toShape(),
                                    Part.LineSegment(b[0], a[0]).toShape()]))
        sh = sh.fuse(Part.makeLoft(wires, True, True))
    sh = sh.removeSplitter()
    hub_f = next(f"Face{i + 1}" for i, f in enumerate(sh.Faces) if abs(f.CenterOfMass.z) < 1e-6 and f.Area > 100)
    walls = [(i, math.atan2(f.CenterOfMass.y, f.CenterOfMass.x)) for i, f in enumerate(sh.Faces)
             if f.CenterOfMass.z > 1 and f.Area > 50 and math.hypot(f.CenterOfMass.x, f.CenterOfMass.y) > r1]
    mid = c * (r2 - r1) / 2 + g * H / 2

    def near(th):
        return sorted((i for i, a in walls if abs((a - th - mid + math.pi) % (2 * math.pi) - math.pi) < 0.3), key=lambda i: dict(walls)[i])
    left = f"Face{near(0.0)[-1] + 1}"                       # 第 0 片朝 +θ 的面
    right = f"Face{near(2 * math.pi / n)[0] + 1}"           # 第 1 片朝 −θ 的面
    return sh, hub_f, left, right


@pytest.mark.freecad
def test_impeller_passage_end_to_end():
    """6 片后弯扭曲叶片的平盘叶轮，球头 Ø6：轮毂精加工——球心离轮毂顶面正好 R、离零件处处不少于 R（不过切）、6 个流道都走到、
    叶片数自动找到 6；出程序不过切（一个流道）；叶片精加工——球心离叶片 R、只加工点的流道；流道开粗——离零件不少于 R + 余量；只点 2 个面报错"""
    import json

    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    doc = App.newDocument("c10imp")
    try:
        sh, hub, left, right = _impeller(App, Part)
        m = doc.addObject("Part::Feature", "Part")
        m.Shape = sh
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-5AX-AC", post="fanuc")
        with pytest.raises(CO.CamObjError, match="一共 3 个面"):
            P.FiveOpCommand("impeller5").run(m, [hub, left])
        op = P.FiveOpCommand("impeller5").run(m, [hub, left, right])
        assert op.ToolId == "BN6" and op.ImpMode == "hub"
        op.Vc, op.Feed = 150.0, 0.04
        CO.regenerate(op)
        v, f = sh.tessellate(0.05)
        V = np.array([[p.x, p.y, p.z - 12.0] for p in v])                  # 工件坐标：Z0 在零件顶面（叶尖 z = 12）
        dist = IMP.MeshDist(V[np.array(f)])

        def centers(o):
            fd = [x for x in json.loads(o.Moves) if x["t"] == "feed"]
            T = np.array([[x["x"], x["y"], x["z"]] for x in fd])
            A = np.array([x["axis"] for x in fd])
            return T + 3.0 * A, A
        C, A = centers(op)
        assert len(C) > 1000
        cut = np.abs(C[:, 2] - (-12.0 + 3.0)) < 1e-3                       # 贴着轮毂的刀位（其余是进退刀）
        assert cut.mean() > 0.9
        assert float(dist(C[cut]).min()) > 3.0 - 0.06                       # 不过切（网格弦高 0.05）
        sectors = {int(((math.atan2(y, x) - 0.12) % (2 * math.pi)) // (math.pi / 3)) for x, y, _z in C[cut]}
        assert sectors == set(range(6))
        assert np.all(A[cut][:, 2] > 0.95)
        assert "自动找到 6 片" in op.Reason and "理论残留高度" in op.Reason
        op.ImpAll = False                                                   # 出程序查过切只用一个流道（其余是绕轴转的同一刀路，省时间）
        CO.regenerate(op)
        CO.confirm(op)
        r = CO.calculate(job)
        p = r["data"]["programs"][0]
        assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert not any("过切" in c["text"] for c in p["checks"] if c["level"] == "error")

        op.ImpMode = "blade"
        CO.regenerate(op)
        C, A = centers(op)
        dc = dist(C)
        near_ = dc < 3.5
        assert near_.mean() > 0.8 and float(dc[near_].min()) > 3.0 - 0.06
        th = np.arctan2(C[near_][:, 1], C[near_][:, 0])
        assert th.min() > -0.3 and th.max() < math.pi / 3 + 0.7              # 只加工点的这一个流道（第 0、1 片叶片之间）
        assert "往外倒 3°" in op.Reason

        op.ImpMode, op.Allowance5, op.StepOver = "rough", 0.3, 0.4
        CO.regenerate(op)
        C, A = centers(op)
        assert float(dist(C).min()) > 3.3 - 0.06                            # 留余量 0.3
        assert "流道开粗" in op.Reason and "4 层" in op.Reason
    finally:
        App.closeDocument(doc.Name)
