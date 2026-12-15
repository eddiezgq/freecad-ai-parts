"""ADR-0262 三维开粗对标补全（对标清单 B1）：细分层只铣台阶、刀杆刀柄避让、缩网格的圆盘最大值、料多边形开缝"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.cam import rough3d as R3


def test_level_order_mains_then_fines():
    o = R3.level_order(0.0, -9.0, 3.0, fine=1.0)
    assert [(L["z"], L["main"]) for L in o] == [(-3.0, True), (-1.0, False), (-2.0, False), (-6.0, True), (-4.0, False), (-5.0, False),
                                                (-9.0, True), (-7.0, False), (-8.0, False)]
    assert [L["above"] for L in o[:3]] == [0.0, 0.0, -1.0]              # 细分层从上面那层料顶下刀
    assert all(L["below"] == -3.0 for L in o[1:3])
    assert [L["z"] for L in R3.level_order(0.0, -9.0, 3.0)] == [-3.0, -6.0, -9.0]


def test_open_holes_connects_to_border():
    from scipy import ndimage

    m = np.ones((40, 30), bool)
    m[10:20, 8:15] = False                         # 两个洞
    m[25:30, 20:25] = False
    o = R3.open_holes(m)
    lab, n = ndimage.label(~o)
    edge = set(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]).tolist())
    assert n >= 1 and all(k in edge for k in range(1, n + 1))   # 每个洞都通到网格边上
    assert (o <= m).all() and (m & ~o).sum() < 0.2 * m.sum()        # 缝只占一小部分


def test_disc_max_coarse_is_upper_bound_and_close():
    rng = np.random.default_rng(2)
    top = rng.normal(size=(300, 260)).cumsum(0).cumsum(1) * 0.01
    rad = 75.0
    old = R3.COARSE_CELLS
    try:
        R3.COARSE_CELLS = 10_000
        exact = R3._disc_max(top, rad)
    finally:
        R3.COARSE_CELLS = old
    fast = R3._disc_max(top, rad)
    assert (fast >= exact - 1e-12).all()                               # 只偏高（多留料）
    # 偏高不超过“半径多出 (√2 + 1) 个粗格 ≈ 7 格”处的最大值
    R3.COARSE_CELLS = 10_000
    try:
        loose = R3._disc_max(top, rad + 7 * math.ceil(rad / (old / 2)))
    finally:
        R3.COARSE_CELLS = old
    assert (fast <= loose + 1e-12).all()


def test_holder_map_wall_by_hand():
    """竖直墙：x < 0 顶面 z = 0，x ≥ 0 底面 z = −20。刀柄（离刀尖 10 mm 起、半径 15、间隙 1）：
    离墙 16 mm 以内刀尖最低只能到 0 − 10 = −10；更远不挡（底面 −20 − 10 低于底面）"""
    g = R3.Grid.cover((-30.0, -5.0, 0.0), (40.0, 5.0, 0.0), 0.25)
    xs, _ys = g.centers()
    top = np.where(xs[:, None] < 0, 0.0, -20.0) * np.ones((1, g.ny))
    hm = R3.holder_map(top, g, [(10.0, 15.0, 1.0)])
    j = g.ny // 2
    near = (xs >= 0) & (xs < 16.0 - 2 * g.h)
    far = xs > 19.0                                                     # 大半径先缩网格算，只会多挡约一个粗格
    assert np.allclose(hm[near, j], -10.0) and (hm[far, j] <= -30.0 + 1e-9).all()


def cone_tris(n=96):
    """标准零件：顶面 z = 0 上挖一个倒圆锥坑（口半径 40、深 20，坡度 1:2）"""
    xs = np.linspace(-50, 50, n + 1)
    X, Y = np.meshgrid(xs, xs, indexing="ij")
    Z = np.minimum(0.0, -20.0 + 0.5 * np.hypot(X, Y))
    P = np.stack([X, Y, Z], -1)
    a, b, c, d = P[:-1, :-1], P[1:, :-1], P[1:, 1:], P[:-1, 1:]
    return np.concatenate([np.stack([a, b, c], -2).reshape(-1, 3, 3), np.stack([a, c, d], -2).reshape(-1, 3, 3)])


def test_fine_levels_only_terraces_on_cone():
    """倒圆锥坑，φ10 平底、层深 4、细分 1：细分层要铣的只是斜面上那一圈台阶——
    手算：主层 z 切完后，z 与上一主层之间的斜面带（水平宽 Δz / 坡度 = 2·Δz），细分层的料格子都在这一圈里"""
    tri = cone_tris()
    lo, hi = (-50.0, -50.0, -20.0), (50.0, 50.0, 0.0)
    p = R3.plan(tri, lo, hi, {"kind": "endmill", "d": 10}, stepdown=4.0, radial=0.0, axial=0.0, tol=0.4, fine=1.0, flat_detect=False)
    g = p["grid"]
    xs, ys = g.centers()
    r = np.hypot(xs[:, None], ys[None, :])
    mains = [L for L in p["levels"] if L["main"]]
    fines = [L for L in p["levels"] if not L["main"]]
    assert mains and fines
    for L in fines:
        lower = [m["z"] for m in mains if m["z"] < L["z"]]
        if not lower:                                                   # 最下面的主层刀下不去（坑底比刀窄），细分层照常整层铣
            continue
        below = max(lower)                                              # 这一细分层下面那个主层
        # 主层刀扫过的范围：平底刀刀尖到 z 时刀心离轴最远 2(z + 20) − R，再加 R 就是扫过的半径 2(z + 20)；料只在这以外
        r_sw = 2 * (below + 20.0)
        assert not (L["stock"] & (r < r_sw - 5 * g.h)).any()          # 扣的范围收了 2 格、刀位图偏高约 tol
        ring = (r >= r_sw - 5 * g.h) & (r < 40)
        assert (L["stock"] & (r < 40)).sum() <= ring.sum()               # 坑里只剩斜面上那一圈


@pytest.mark.freecad
def test_rough3d_fine_terraces_time_and_leftover():
    """碗形型腔 + 锥台（同 ADR-0167 端到端零件），φ10、层深 3、细分 0.5：
    对照“每 0.5 mm 一整层”（原来细分层的做法），切削时间至少省一半，剩料任何一处多出不超过 0.5 mm（一个细分层）、不过切"""
    import FreeCAD
    import Part

    from analysis.cam import sim as SM
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from tests.verification import record

    blk = Part.makeBox(100, 80, 30)
    bowl = blk.cut(Part.makeSphere(45, FreeCAD.Vector(50, 40, 60)))
    shape = bowl.fuse(Part.makeCone(10, 3, 12, FreeCAD.Vector(50, 40, 14))).removeSplitter()
    em10 = TL.get(TL.load(), "EM10")
    base = {"type": "rough3d", "tool": em10, "number": 1, "rpm": 4000, "feed_mm_min": 1500, "plunge_mm_min": 500,
            "step_over_pct": 20, "stock_to_leave": 0.3, "tolerance_mm": 0.2}

    def run(**kw):
        prog, _st = cam_fc.program(shape, [{**base, **kw}])
        mv = prog["ops"][0]["moves"]
        segs, p, t = [], None, 0.0
        for m in mv:
            if "x" in m:
                q = [m["x"], m["y"], m["z"]]
                if p is not None and m["t"] != "rapid":
                    segs.append({"t": "feed", "tool": 1, "a": p, "b": q, "line": 1, "f": 1500.0})
                    t += math.dist(p, q) / float(m.get("f") or 1500)
                p = q
        H = SM.simulate_mill({"moves": segs}, {"box": (0, 0, 100, 80), "top": 0.0}, {1: {"kind": "endmill", "d": 10.0}}, h=0.4)["H"]
        return t, H

    t_new, H_new = run(step_down_mm=3.0, fine_step_mm=0.5)
    t_all, H_all = run(step_down_mm=0.5)
    record(("三维开粗细分层只铣台阶：切削时间 / 每 0.5 mm 整层", "3D roughing fine steps on terraces only: cutting time / full 0.5 mm levels"),
           t_new / t_all, 0.5, tol=0.5, rel=False, unit="1", formula="≤ 0.5")
    assert t_new < 0.5 * t_all
    assert float((H_new - H_all).max()) <= 0.5 + 1e-6
