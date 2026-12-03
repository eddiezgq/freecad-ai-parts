"""ADR-0168 三维精加工内核：精确刀位、沿线加密、自查、等高、平行（标准题见 ADR 第 7 节 1、2）"""

import itertools
import math

import numpy as np
import pytest

from analysis.cam import finish3d as F

BALL = {"kind": "ballend", "d": 6}
FLAT = {"kind": "endmill", "d": 6}
BULL = {"kind": "bullnose", "d": 6, "corner_r": 1}


def hemisphere(r=20.0, n=100, m=25):
    tris = []
    for i in range(m):
        t0, t1 = math.pi / 2 * i / m, math.pi / 2 * (i + 1) / m
        for j in range(n):
            p0, p1 = 2 * math.pi * j / n, 2 * math.pi * (j + 1) / n

            def P(t, p):
                return (r * math.cos(t) * math.cos(p), r * math.cos(t) * math.sin(p), r * math.sin(t))

            a, b, c, d = P(t0, p0), P(t0, p1), P(t1, p1), P(t1, p0)
            tris += [[a, b, c], [a, c, d]]
    return np.array(tris)


def heightfield(f, lo, hi, n):
    xs = np.linspace(lo[0], hi[0], n + 1)
    ys = np.linspace(lo[1], hi[1], n + 1)
    X, Y = np.meshgrid(xs, ys)
    Z = f(X, Y)
    tris = []
    for i in range(n):
        for j in range(n):
            a = (X[i, j], Y[i, j], Z[i, j])
            b = (X[i, j + 1], Y[i, j + 1], Z[i, j + 1])
            c = (X[i + 1, j + 1], Y[i + 1, j + 1], Z[i + 1, j + 1])
            d = (X[i + 1, j], Y[i + 1, j], Z[i + 1, j])
            tris += [[a, b, c], [a, c, d]]
    return np.array(tris)


def mold(X, Y):
    """两个凸包一个凹坑（ADR-0167 的模具零件同类）"""
    return (8 * np.exp(-((X - 25) ** 2 + (Y - 40) ** 2) / 120) + 6 * np.exp(-((X - 70) ** 2 + (Y - 30) ** 2) / 80)
            - 7 * np.exp(-((X - 55) ** 2 + (Y - 60) ** 2) / 60))


def brute(tri, c, p, n=40):
    """密采样的“下界”：零件上采样点 q 的 q.z − h(d) 最大值（真值 ≥ 它，且只差采样误差）"""
    best = -np.inf
    for t in tri:
        if np.hypot(*(t[:, :2].mean(0) - p)) > c.R + 3:
            continue
        u, v = np.meshgrid(np.linspace(0, 1, n), np.linspace(0, 1, n))
        keep = u + v <= 1
        q = t[0] + u[keep, None] * (t[1] - t[0]) + v[keep, None] * (t[2] - t[0])
        d = np.hypot(q[:, 0] - p[0], q[:, 1] - p[1])
        ok = d <= c.R
        if ok.any():
            best = max(best, float((q[ok, 2] - c.h(d[ok])).max()))
    return best


@pytest.mark.parametrize("spec", [BALL, FLAT, BULL])
def test_drop_tilted_plane_exact(spec):
    """斜面（与水平面夹角 θ）：刀尖 = 斜面在刀轴处的高度 + (R − rc)·tanθ + rc/cosθ − rc"""
    th = math.radians(25)
    big = 200.0
    tri = np.array([[[-big, -big, -big * math.tan(th)], [big, -big, -big * math.tan(th)], [0, big, big * math.tan(th)]]])
    c = F.Cutter.from_spec(spec)
    P = np.random.default_rng(1).uniform(-20, 20, (200, 2))
    d = F.drop(F.Mesh(tri), c, P)
    ex = P[:, 1] * math.tan(th) + (c.R - c.rc) * math.tan(th) + c.rc / math.cos(th) - c.rc
    assert np.abs(d["z"] - ex).max() < 1e-9
    assert np.all(d["kind"] == 1)
    assert np.allclose(F.slope_deg(d["normal"]), 25.0)


@pytest.mark.parametrize("spec", [BALL, FLAT, BULL])
def test_drop_hemisphere_analytic(spec):
    """半球 R20：球头刀位在半径 23 的球面上；平底、牛鼻按接触在靠球心一侧手算；网格在真球面里面，只差小平面误差"""
    T = hemisphere(20, 180, 90)
    c = F.Cutter.from_spec(spec)
    P = np.random.default_rng(0).uniform(-15, 15, (1500, 2))
    z = F.drop(F.Mesh(T), c, P)["z"]
    r = np.hypot(P[:, 0], P[:, 1])
    if spec is BALL:
        ex = np.sqrt(23 ** 2 - r ** 2) - 3
    elif spec is FLAT:
        ex = np.sqrt(400 - np.maximum(r - 3, 0) ** 2)
    else:
        ex = np.where(r <= 2, 20.0, np.sqrt(441 - (r - 2) ** 2) - 1)
    err = z - ex
    assert err.max() <= 1e-9            # 网格在真球面里面：不会比真值高
    assert err.min() > -0.01            # 小平面误差（弦高 20·(1 − cos 1°) ≈ 0.003，加上接触偏移）


@pytest.mark.parametrize("spec", [BALL, FLAT, BULL])
def test_drop_matches_brute_force_on_rough_mesh(spec):
    """起伏的网格（边、顶点接触多）：精确刀位 ≥ 密采样下界，且只高出采样误差"""
    T = heightfield(lambda X, Y: 3 * np.sin(X / 2) * np.cos(Y / 3) + 0.5 * X, (0, 0), (12, 12), 6)
    c = F.Cutter.from_spec(spec)
    P = np.random.default_rng(2).uniform(3, 9, (12, 2))
    z = F.drop(F.Mesh(T), c, P)["z"]
    for p, zz in zip(P, z, strict=True):
        b = brute(T, c, p)
        assert zz >= b - 1e-9
        assert zz - b < 0.05


def test_radial_stock_grows_cutter():
    c = F.Cutter.from_spec(FLAT, radial=0.3)
    assert c.R == pytest.approx(3.3) and c.rc == pytest.approx(0.3)
    with pytest.raises(ValueError):
        F.Cutter.from_spec({"kind": "drill", "d": 6})


def test_waterline_hemisphere_circles_climb():
    """等高：半球上球头刀在 z 层的刀路是半径 √(23² − (z+3)²) 的圆，顺时针（零件在右手边 = 顺铣），自查无过切"""
    T = hemisphere(20, 200, 60)
    M = F.Mesh(T)
    c = F.Cutter.from_spec(BALL)
    tol = 0.01
    lo, hi = M.bounds()
    h = F.waterline_grid_step(c, tol)
    g = F.NodeGrid.cover(lo, hi, h, c.R + h)
    cl = F.cl_grid(M, c, g)
    for z in (0.0, 8.0, 16.5):
        loops = F.waterline(M, c, cl, g, z, tol)
        assert len(loops) == 1
        ring = loops[0]
        assert np.allclose(ring[0], ring[-1])
        r = np.hypot(ring[:, 0], ring[:, 1])
        ex = math.sqrt(23 ** 2 - (z + 3) ** 2)
        assert np.abs(r - ex).max() < 0.006
        area = np.sum(ring[:-1, 0] * ring[1:, 1] - ring[1:, 0] * ring[:-1, 1]) / 2
        assert area < 0
        assert F.check(M, c, ring, tol) == []


def test_waterline_mold_closed_loops_no_gouge():
    """模具（两凸包一凹坑）：每层都是闭环，凸包顺时针、凹坑逆时针（都是顺铣），自查无过切"""
    T = heightfield(mold, (0, 0), (100, 80), 50)
    M = F.Mesh(T)
    c = F.Cutter.from_spec(BALL)
    tol = 0.01
    lo, hi = M.bounds()
    h = F.waterline_grid_step(c, tol)
    g = F.NodeGrid.cover(lo, hi, h, c.R + h)
    cl = F.cl_grid(M, c, g)
    # 凸包：z = 4（凸包 1 的刀位面在此层是一圈，凸包 2 也是）
    loops = F.waterline(M, c, cl, g, 4.0, tol)
    assert len(loops) == 2
    for ring in loops:
        assert np.allclose(ring[0], ring[-1])
        assert np.sum(ring[:-1, 0] * ring[1:, 1] - ring[1:, 0] * ring[:-1, 1]) < 0
    # z = -4：一圈绕零件外缘（顺时针），一圈在凹坑里（外面是料，刀在坑里逆时针）
    pit = F.waterline(M, c, cl, g, -4.0, tol)
    assert len(pit) == 2
    pit.sort(key=lambda r: np.ptp(r[:, 0]))
    outer = pit[1]
    assert np.sum(outer[:-1, 0] * outer[1:, 1] - outer[1:, 0] * outer[:-1, 1]) < 0
    ring = pit[0]
    assert np.sum(ring[:-1, 0] * ring[1:, 1] - ring[1:, 0] * ring[:-1, 1]) > 0
    assert abs(ring[:, 0].mean() - 55) < 1 and abs(ring[:, 1].mean() - 60) < 1
    assert F.check(M, c, loops + pit, tol) == []


@pytest.mark.parametrize("spec", [BALL, FLAT, BULL])
def test_parallel_hemisphere_no_gouge(spec):
    """平行：半球加平底座（floor 0），往复，按公差加密；自查无过切；人为压低一点能查出来"""
    M = F.Mesh(hemisphere())
    c = F.Cutter.from_spec(spec)
    paths = F.parallel(M, c, (-23, -23), (23, 23), stepover=1.0, tol=0.01, floor=0.0)
    assert len(paths) == 47
    assert paths[0][0, 0] < paths[0][-1, 0] and paths[1][0, 0] > paths[1][-1, 0]   # 往复
    assert F.check(M, c, paths, 0.01, floor=0.0) == []
    mid = paths[23]
    assert len(mid) > 92                 # 弯处自动加密（初始间距 0.5 → 47 mm 是 93 点）
    bad = [p.copy() for p in paths]
    bad[23][len(bad[23]) // 2, 2] -= 0.2
    assert F.check(M, c, bad, 0.01, floor=0.0)


def test_parallel_keep_mask_splits_lines():
    M = F.Mesh(hemisphere())
    c = F.Cutter.from_spec(BALL)
    paths = F.parallel(M, c, (-23, -23), (23, 23), stepover=2.0, tol=0.02, floor=0.0,
                       keep=lambda P: np.hypot(P[:, 0], P[:, 1]) > 10)
    # 穿过中间那几条被挖掉一段，变成两段
    assert len(paths) > 24
    for p in paths:
        assert np.all(np.hypot(p[:, 0], p[:, 1]) > 9.9)


T20, T65 = math.tan(math.radians(20)), math.tan(math.radians(65))


def volcano(X, Y):
    """平顶（r < 4）→ 20° 缓坡（4–10）→ 65° 陡坡（10 到落地 r ≈ 15.98）→ 平底 0"""
    r = np.hypot(X, Y)
    z = 15 - T20 * np.clip(r - 4, 0, 6) - T65 * np.clip(r - 10, 0, None)
    return np.maximum(z, 0.0)


R_FOOT = 10 + (15 - 6 * T20) / T65


def test_dilate_mask_disc():
    m = np.zeros((41, 41), bool)
    m[20, 20] = True
    d = F.dilate_mask(m, 5.5)
    ii, jj = np.nonzero(d)
    assert d.sum() == sum(1 for i in range(41) for j in range(41) if (i - 20) ** 2 + (j - 20) ** 2 <= 5.5 ** 2)
    assert np.hypot(ii - 20, jj - 20).max() <= 5.5


def test_cusp_stepover():
    assert F.cusp_stepover(F.Cutter.from_spec(BALL), 0.01) == pytest.approx(2 * math.sqrt(2 * 3 * 0.01 - 1e-4))
    assert F.cusp_stepover(F.Cutter.from_spec(FLAT), 0.01) is None


def test_steep_shallow_volcano():
    """陡缓分区（ADR-0168 第 7 节 3）：65° 陡坡走等高、20° 缓坡和平面走平行；分界在理论分界线 ± 重叠距离；
    层深按残留高度（陡区最缓 45° 处 行距 × sin45° 也满足）；整条刀路自查无过切"""
    M = F.Mesh(heightfield(volcano, (-22, -22), (22, 22), 70))
    c = F.Cutter.from_spec(BALL)
    res = F.steep_shallow(M, c, (-22, -22), (22, 22), tol=0.01, cusp=0.02, floor=0.0)
    so = res["stepover"]
    assert so == pytest.approx(F.cusp_stepover(c, 0.02))
    assert res["steep"] and res["shallow"]
    # 层深：不超过 行距 × sin45°（陡区最缓处），层从上往下
    lv = np.array(res["levels"])
    assert np.all(np.diff(lv) < 0) and -np.diff(lv).max() <= so * math.sin(math.radians(45)) + 1e-9
    # 陡区刀路：接触点都在 65° 坡上或离它不超过重叠距离（刀位在接触点外侧一个 R·sin65° 左右）
    sp = np.vstack(res["steep"])
    d = F.drop(M, c, sp[:, :2])
    rc = np.hypot(d["cc"][:, 0], d["cc"][:, 1])
    assert rc.min() > 10 - so - 0.5 and rc.max() < R_FOOT + so + 0.5
    # 缓区刀路：接触点坡度 < 45°，或者离陡区不超过重叠距离
    sh = np.vstack(res["shallow"])
    ds = F.drop(M, c, sh[:, :2])
    slope = F.slope_deg(ds["normal"])
    rs = np.hypot(ds["cc"][:, 0], ds["cc"][:, 1])
    inner = np.abs(ds["cc"][:, :2]).max(1) < 22 - so - 0.5       # 网格外缘（片的边）上的接触不算
    far = ((rs < 10 - so - 0.5) | (rs > R_FOOT + so + 0.5)) & inner
    assert far.sum() > 1000 and np.all(slope[far] < 45 + 1e-6)
    # 连成动作、自查
    order = F.order_paths(res["steep"]) + res["shallow"]
    mv = F.path_moves(M, c, order, safe=20, f=1000, f_plunge=300, link_max=2 * so, lead_r=so, floor=0.0, comment="陡缓分区")
    assert mv[0]["t"] == "comment" and mv[-1]["t"] == "rapid" and mv[-1]["z"] == 20
    assert F.moves_check(M, c, mv, 0.01, floor=0.0) == []


def test_path_moves_links_and_leads():
    """相邻两刀近且不碰零件：直接走过去；远：抬到安全高度；进刀圆弧最后一点就是刀路起点"""
    tri = heightfield(lambda X, Y: 0 * X, (-30, -30), (30, 30), 4)
    M = F.Mesh(tri)
    c = F.Cutter.from_spec(BALL)
    a = np.array([[0, 0, 0.0], [10, 0, 0.0]])
    b = np.array([[10, 0.5, 0.0], [0, 0.5, 0.0]])
    far = np.array([[0, 20, 0.0], [10, 20, 0.0]])
    mv = F.path_moves(M, c, [a, b, far], safe=10, f=1000, f_plunge=300, link_max=1.0, lead_r=0.5, floor=-1)
    pts = [(m["t"], round(m["x"], 3), round(m["y"], 3), round(m["z"], 3)) for m in mv]
    i_b = pts.index(("feed", 10.0, 0.5, 0.0))
    assert pts[i_b - 1][0] == "feed"                              # a → b 贴着走
    assert any(p[0] == "rapid" and p[3] == 10 for p in pts[i_b:])  # b → far 抬刀
    i_far = pts.index(("feed", 0.0, 20.0, 0.0))
    assert pts[i_far - 1][0] == "feed" and pts[i_far - 1][1] < 0   # 圆弧从刀路后面下来
    assert F.moves_check(M, c, mv, 0.01, floor=-1) == []
    # 前道工序还留着料（零件网格看不见）：快移不低于进给高度，下面按下刀进给走
    mv = F.path_moves(M, c, [a, far], safe=10, f=1000, f_plunge=300, link_max=1.0, lead_r=0.5, floor=-1, feed_plane=4.0)
    assert min(m["z"] for m in mv if m["t"] == "rapid") == pytest.approx(4.0)
    assert sum(1 for m in mv if m["t"] == "feed" and m["f"] == 300 and m["z"] == pytest.approx(0.5)) == 2


def test_path_moves_stay_down_follows_surface():
    """ADR-0169：两段刀路中间隔一道凸棱，直线连会过切；在 stay_down 以内就沿表面走过去，不抬刀，自查无过切"""
    T = heightfield(lambda X, Y: 2 * np.exp(-((X - 5) ** 2) / 2), (-10, -10), (20, 10), 60)
    M = F.Mesh(T)
    c = F.Cutter.from_spec(BALL)

    def z(x, y):
        return float(F.drop(M, c, np.array([[x, y]]))["z"][0])

    a = np.array([[-5, 0, z(-5, 0)], [0, 0, z(0, 0)]])
    b = np.array([[10, 0, z(10, 0)], [15, 0, z(15, 0)]])
    up = F.path_moves(M, c, [a, b], safe=20, f=1000, f_plunge=300, link_max=1.0, floor=-5)
    assert sum(1 for m in up if m["t"] == "rapid" and m["z"] == 20) == 4          # 不开：中间退到安全高度再过去
    mv = F.path_moves(M, c, [a, b], safe=20, f=1000, f_plunge=300, link_max=1.0, floor=-5, stay_down=12.0, tol=0.01)
    assert sum(1 for m in mv if m["t"] == "rapid" and m["z"] == 20) == 2          # 只有开头下刀、结尾退刀
    top = max(m["z"] for m in mv if m["t"] == "feed")
    assert top == pytest.approx(z(5, 0), abs=0.01)                                  # 翻过凸棱
    assert F.moves_check(M, c, mv, 0.01, floor=-5) == []


def box(x0, x1, y0, y1, z0, z1):
    P = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    faces = [(4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return [[P[a], P[b], P[c]] for a, b, c in faces]


def test_pencil_around_block_on_floor():
    """清根（ADR-0168 第 7 节 5）：平板上立一个方块，R3 球头清根线绕方块一圈、离两面各 R（± tol），刀尖贴着平板；凸棱上不出清根线"""
    T = np.array([[(-10, -10, 0), (30, -10, 0), (30, 30, 0)], [(-10, -10, 0), (30, 30, 0), (-10, 30, 0)]] + box(10, 20, 0, 20, 0, 10), float)
    M = F.Mesh(T)
    c = F.Cutter.from_spec(BALL)
    L = F.pencil(M, c, (-10, -10), (30, 30), tol=0.01, floor=0.0)
    assert len(L) == 1 and np.allclose(L[0][0], L[0][-1])          # 一圈闭环
    P = L[0]
    dx = np.maximum(np.maximum(10 - P[:, 0], P[:, 0] - 20), 0)
    dy = np.maximum(np.maximum(-P[:, 1], P[:, 1] - 20), 0)
    d = np.hypot(dx, dy)
    assert np.abs(d - 3).max() <= 0.01 and np.abs(P[:, 2]).max() < 1e-9
    assert np.hypot(*np.diff(P[:, :2], axis=0).T).sum() == pytest.approx(2 * (10 + 20) + 2 * math.pi * 3, rel=0.02)
    assert F.check(M, c, L, 0.01, floor=0.0) == []


def fillet_wall(rf=2.0):
    """平底面 → 半径 rf 的内圆角 → 竖直壁（x = 10）→ 顶面 z = 10，沿 y 拉伸"""
    prof = [(-10, 0), (10 - rf, 0)]
    prof += [(10 - rf + rf * math.sin(a), rf - rf * math.cos(a)) for a in np.linspace(0, math.pi / 2, 25)[1:]]
    prof += [(10, 10), (20, 10)]
    T = []
    for (x0, z0), (x1, z1) in itertools.pairwise(prof):
        T += [[(x0, -10, z0), (x1, -10, z1), (x1, 30, z1)], [(x0, -10, z0), (x1, 30, z1), (x0, 30, z0)]]
    return np.array(T)


def test_pencil_fillet_bigger_and_smaller_ball():
    """R2 内圆角：R3 球头（比圆角大）清根线在 x = 10 − 3、刀尖 z = 0；R1 球头（比圆角小）在圆角里滚得过去，不出清根线"""
    M = F.Mesh(fillet_wall(2.0))
    L = F.pencil(M, F.Cutter.from_spec(BALL), (-10, -10), (20, 30), tol=0.01)
    assert len(L) == 1
    mid = L[0][(L[0][:, 1] > -5) & (L[0][:, 1] < 25)]
    assert np.abs(mid[:, 0] - 7).max() <= 0.01 and np.abs(mid[:, 2]).max() < 1e-9
    assert F.pencil(M, F.Cutter.from_spec({"kind": "ballend", "d": 2}), (-10, -10), (20, 30), tol=0.01) == []


def test_pencil_v_groove_offsets():
    """45° V 形槽：清根线在槽底正上方，刀尖 z = R√2 − R；偏置 1 次在两侧各加一条"""
    T = np.array([[(-20, -20, 20), (0, -20, 0), (0, 20, 0)], [(-20, -20, 20), (0, 20, 0), (-20, 20, 20)],
                  [(0, -20, 0), (20, -20, 20), (20, 20, 20)], [(0, -20, 0), (20, 20, 20), (0, 20, 0)]], float)
    M = F.Mesh(T)
    c = F.Cutter.from_spec(BALL)
    L = F.pencil(M, c, (-20, -20), (20, 20), tol=0.01)
    assert len(L) == 1
    mid = L[0][np.abs(L[0][:, 1]) < 15]
    assert np.abs(mid[:, 0]).max() <= 0.01
    assert np.abs(mid[:, 2] - (3 * math.sqrt(2) - 3)).max() <= 0.011
    L3 = F.pencil(M, c, (-20, -20), (20, 20), tol=0.01, n_offsets=1, stepover=0.5)
    xs = sorted(float(np.median(p[np.abs(p[:, 1]) < 15][:, 0])) for p in L3)
    assert len(L3) == 3 and xs[0] == pytest.approx(-0.5, abs=0.02) and xs[2] == pytest.approx(0.5, abs=0.02)
    assert F.check(M, c, L3, 0.01) == []


def _disc_region(r):
    def reg(g):
        X, Y = np.meshgrid(g.x0 + np.arange(g.nx) * g.h, g.y0 + np.arange(g.ny) * g.h)
        return np.hypot(X, Y) < r
    return reg


@pytest.mark.parametrize("surface", ["flat", "hemisphere"])
def test_scallop_constant_3d_spacing(surface):
    """等残高（ADR-0168 第 7 节 4）：圆形区域里一圈圈往里偏置；相邻两圈（里圈上每点到外圈）沿面距离 = 行距 ± 公差；
    半球上是刀位面（R23 球面）上的距离。反过来外圈每点到里圈的最大距离受区域边界（网格布尔图）的起伏影响，
    实测不超过行距的 6%（记入验收）。自查无过切"""
    T = (np.array([[(-30, -30, 0), (30, -30, 0), (30, 30, 0)], [(-30, -30, 0), (30, 30, 0), (-30, 30, 0)]], float)
         if surface == "flat" else hemisphere(20, 200, 50))
    M = F.Mesh(T)
    c = F.Cutter.from_spec(BALL)
    res = F.scallop(M, c, (-20, -20), (20, 20), tol=0.01, stepover=1.0, region=_disc_region(18), floor=0.0)
    paths = sorted(res["paths"], key=lambda P: -np.hypot(P[:, 0], P[:, 1]).mean())
    assert len(paths) >= 16
    for A, B in itertools.pairwise(paths):
        d = F._dist3(B, A[:-1], A[1:], 3.0)
        assert np.abs(d - 1.0).max() <= 0.01
        assert F._dist3(A, B[:-1], B[1:], 3.0).max() <= 1.06
    assert F.check(M, c, paths, 0.01, floor=0.0) == []


def test_surface_after_flat_and_ball():
    """刀走完留下的表面：平面上刀位处处 0 → 表面 0；单点刀位 → 球头的形状"""
    g = F.NodeGrid(0.0, 0.0, 0.25, 41, 41)
    c = F.Cutter.from_spec(BALL)
    z = np.full((41, 41), np.inf)
    z[20, 20] = 0.0
    env = F.surface_after(z, g, c)
    assert env[20, 20] == 0.0
    assert env[20, 28] == pytest.approx(3 - math.sqrt(9 - 2.0 ** 2))
    assert np.isinf(env[20, 40])


def test_scallop_and_rest_stay_inside_box():
    """ADR-0169：刀心范围整个在零件上时，等残高以范围的边为第一圈（原来一圈不出）；三维残料精加工不把零件外缘当残料"""
    T = heightfield(mold, (0, 0), (60, 50), 30)
    M = F.Mesh(T)
    c = F.Cutter.from_spec(BALL)
    big = F.Cutter.from_spec({"kind": "ballend", "d": 12})
    lo, hi = (5, 5), (55, 45)
    sc = F.scallop(M, c, lo, hi, tol=0.02, cusp=0.05, floor=float(M.zmin))
    assert sc["paths"]
    for p in sc["paths"]:
        assert p[:, 0].min() >= 5 - 0.3 and p[:, 0].max() <= 55 + 0.3 and p[:, 1].min() >= 5 - 0.3 and p[:, 1].max() <= 45 + 0.3
    mask, g, _left = F.rest_region(M, big, c, lo, hi, tol=0.01, floor=float(M.zmin))
    N = g.nodes()[mask.ravel()]
    m = 0.5 * c.R + 2 * g.h                                   # 残料区只在刀心范围里（外扩半个刀径），不绕到零件外缘
    assert len(N) and (N[:, 0] >= 5 - m).all() and (N[:, 0] <= 55 + m).all()
    assert (N[:, 1] >= 5 - m).all() and (N[:, 1] <= 45 + m).all()


def test_rest_finish_block_corner():
    """三维残料精加工（ADR-0168 第 7 节 6）：平板上的方块，φ10 球头精过后 φ4 球头补：
    残料只在方块根部一圈（离墙不超过 R参考 + 半个本刀径），墙根处剩余厚度 = R参考 − R本刀 = 3 mm；刀路只在残料区里，无过切"""
    T = np.array([[(-10, -10, 0), (30, -10, 0), (30, 30, 0)], [(-10, -10, 0), (30, 30, 0), (-10, 30, 0)]] + box(10, 20, 0, 20, 0, 10), float)
    M = F.Mesh(T)
    ref = F.Cutter.from_spec({"kind": "ballend", "d": 10})
    cur = F.Cutter.from_spec({"kind": "ballend", "d": 4})
    res = F.rest_finish(M, ref, cur, (-10, -10), (30, 30), tol=0.01, cusp=0.01, floor=0.0)
    assert res["left"].max() == pytest.approx(3.0, abs=0.05)
    g, m = res["rest_grid"], res["rest_mask"]
    N = g.nodes()[m.ravel()]
    d = np.hypot(np.maximum(np.maximum(10 - N[:, 0], N[:, 0] - 20), 0), np.maximum(np.maximum(-N[:, 1], N[:, 1] - 20), 0))
    inside = (N[:, 0] > 10) & (N[:, 0] < 20) & (N[:, 1] > 0) & (N[:, 1] < 20)
    assert d.max() <= 5 + 1 + 2 * g.h                 # 离墙 ≤ R参考 + 半个本刀径
    assert np.all(np.minimum.reduce([N[inside, 0] - 10, 20 - N[inside, 0], N[inside, 1], 20 - N[inside, 1]]) <= 1 + 2 * g.h)
    paths = res["steep"] + res["shallow"]
    assert paths
    for p in paths:
        assert F.lookup(F.dilate_mask(m, 4), g, p[:, :2]).all()
    assert F.check(M, cur, paths, 0.01, floor=0.0) == []
    # 参考刀与本刀一样：没有残料
    same = F.rest_finish(M, cur, cur, (-10, -10), (30, 30), tol=0.01, cusp=0.01, floor=0.0)
    assert not same["rest_mask"].any() and not same["steep"] and not same["shallow"]


@pytest.mark.freecad
def test_freecad_finish3d_end_to_end():
    """真 FreeCAD：球面碗 + 中间锥台凸起。φ10 三维开粗 → 牛鼻 φ8R1 陡缓分区精加工 → 球头 φ6 三维残料精加工（参考刀按 φ12 球头填）
    → 球头 φ6 清根 → 球头 φ6 等残高；走完整套仿真、过切检查、后处理（仿真的过切检查是独立于刀路自查的第二道关）"""
    import FreeCAD
    import Part

    from analysis import cam
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    blk = Part.makeBox(60, 50, 20)
    bowl = blk.cut(Part.makeSphere(30, FreeCAD.Vector(30, 25, 40)))
    shape = bowl.fuse(Part.makeCone(8, 3, 8, FreeCAD.Vector(30, 25, 9))).removeSplitter()
    lib = TL.load()
    bull, ball = TL.get(lib, "BL8R1"), TL.get(lib, "BN6")
    common = {"tolerance_mm": 0.02, "cusp_mm": 0.02, "plunge_mm_min": 400}
    ops = [{"type": "rough3d", "tool": TL.get(lib, "EM10"), "number": 3, "rpm": 4000, "feed_mm_min": 1500, "plunge_mm_min": 500,
            "step_down_mm": 3.0, "step_over_pct": 20, "stock_to_leave": 0.3, "tolerance_mm": 0.2},
           {"type": "steep_shallow", "tool": bull, "number": 1, "rpm": 6000, "feed_mm_min": 1500, **common},
           {"type": "rest_finish", "tool": ball, "number": 2, "rpm": 8000, "feed_mm_min": 1200, **common,
            "ref_tool": {"id": "REF12", "kind": "ball_endmill", "diameter_mm": 12.0}},
           {"type": "pencil", "tool": ball, "number": 2, "rpm": 8000, "feed_mm_min": 1000, **common},
           {"type": "scallop", "tool": ball, "number": 2, "rpm": 8000, "feed_mm_min": 1200, **common}]
    prog, stock = cam_fc.program(shape, ops)
    assert [o["title"] for o in prog["ops"]] == ["三维开粗", "陡缓分区精加工", "三维残料精加工", "清根", "等残高精加工"]
    for o in prog["ops"][1:]:
        cuts = [m for m in o["moves"] if m["t"] == "feed"]
        assert cuts, o["title"]
        assert min(m["z"] for m in cuts) >= -20.0 - 1e-6                # 零件底在 Z-20（程序坐标）
        assert o["moves"][0]["t"] == "comment" and "行距" in o["moves"][0]["text"]
    setup = {"mode": "program", "machine": "EX-VMC", "program": prog, "stock": stock, "post": "fanuc",
             "machine_sim": {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "BL8R1", "length_mm": 110},
                                                                     "2": {"tool": "BN6", "length_mm": 100},
                                                                     "3": {"tool": "EM10", "length_mm": 120}}}}
    r = cam.run(setup)
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][0]
    errs = [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert p["release"] is not None and not errs, errs
