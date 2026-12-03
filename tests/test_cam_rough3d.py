"""ADR-0167 三维开粗、残料开粗的三维部分（对标清单 B1、B2）：不过切、少留料、分层、区域多边形、残料。

标准零件用解析曲面：高度处处可以手算，结果对照用“手算基准”（ADR-0166 第 3 条 2）。"""

from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from analysis.cam import rough3d as R3


def mold(x, y):
    """标准零件（100 × 80 mm 模具型腔，顶面 z = 0）：两个凸包、一个凹坑，最深 -30"""
    z = -30.0 + 18.0 * np.exp(-(((x - 30) / 12) ** 2 + ((y - 40) / 12) ** 2))
    z = z + 22.0 * np.exp(-(((x - 70) / 9) ** 2 + ((y - 30) / 14) ** 2))
    z = z - 6.0 * np.exp(-(((x - 65) / 8) ** 2 + ((y - 62) / 6) ** 2))
    return z


def surface_tris(f, lo=(0.0, 0.0), hi=(100.0, 80.0), n=(120, 96)):
    xs = np.linspace(lo[0], hi[0], n[0] + 1)
    ys = np.linspace(lo[1], hi[1], n[1] + 1)
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    Z = f(X, Y)
    P = np.stack([X, Y, Z], -1)
    a, b, c, d = P[:-1, :-1], P[1:, :-1], P[1:, 1:], P[:-1, 1:]
    t1 = np.stack([a, b, c], -2).reshape(-1, 3, 3)
    t2 = np.stack([a, c, d], -2).reshape(-1, 3, 3)
    return np.concatenate([t1, t2])


def tri_max_z_near(tri, p, r):
    """离 p（xy）不超过 r 的三角网格最高点：在三角形上密采样（检查用，慢）"""
    best = -np.inf
    u = np.linspace(0, 1, 7)
    U, V = np.meshgrid(u, u)
    m = (U + V) <= 1
    U, V = U[m], V[m]
    c = tri.mean(1)
    near = np.linalg.norm(c[:, :2] - p, axis=1) <= r + 3.0
    for t in tri[near]:
        q = t[0] + U[:, None] * (t[1] - t[0]) + V[:, None] * (t[2] - t[0])
        d = np.linalg.norm(q[:, :2] - p, axis=1)
        if (d <= r).any():
            best = max(best, q[d <= r, 2].max())
    return best


def test_run_max_matches_brute():
    rng = np.random.default_rng(1)
    a = rng.normal(size=(37, 5))
    for w in (0, 1, 3, 10, 40):
        got = R3._run_max(a, w, axis=0)
        want = np.array([a[max(0, i - w):i + w + 1].max(0) for i in range(len(a))])
        assert np.allclose(got, want)


def test_disc_max_matches_brute():
    rng = np.random.default_rng(2)
    a = rng.normal(size=(23, 19))
    a[3, 4] = -np.inf
    rad = 4.3
    got = R3._disc_max(a, rad)
    ii, jj = np.meshgrid(np.arange(23), np.arange(19), indexing="ij")
    for i in range(23):
        for j in range(19):
            m = (ii - i) ** 2 + (jj - j) ** 2 <= rad * rad
            assert got[i, j] == a[m].max()


def test_top_map_is_upper_bound_and_tight():
    tri = surface_tris(mold)
    g = R3.Grid.cover((0, 0, -30), (100, 80, 0), 0.5)
    top = R3.top_map(tri, g)
    xs, ys = g.centers()
    rng = np.random.default_rng(3)
    for _ in range(300):                               # 格子里任何一点的零件高度都不高于这一格的值
        i, j = rng.integers(1, g.nx - 1), rng.integers(1, g.ny - 1)
        if not (0 < xs[i] < 100 and 0 < ys[j] < 80):
            continue
        px = xs[i] + rng.uniform(-0.25, 0.25)
        py = ys[j] + rng.uniform(-0.25, 0.25)
        assert top[i, j] >= mold(px, py) - 0.02         # 网格（三角网格本身）与解析曲面差约 0.02
    inner = (xs[:, None] > 1) & (xs[:, None] < 99) & (ys[None, :] > 1) & (ys[None, :] < 79)
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    assert np.max((top - mold(X, Y))[inner]) < 2.2 * 0.5 / math.sqrt(2)   # 不至于偏高太多：最大坡度约 2.1 × 半条对角线


@pytest.mark.parametrize("spec", [{"kind": "endmill", "d": 10}, {"kind": "bullnose", "d": 10, "corner_r": 1.0},
                                  {"kind": "ballend", "d": 6}])
def test_cutter_map_never_gouges(spec):
    """一格里任何一点按这一格的刀尖高度放刀，刀都不碰零件（再加余量）"""
    tri = surface_tris(mold)
    radial, axial = 0.3, 0.2
    g = R3.Grid.cover((0, 0, -30), (100, 80, 0), 0.4, pad=8)
    cl = R3.cutter_map(R3.top_map(tri, g), g, spec, radial, axial)
    Rt, prof = R3.tool_profile(spec)
    xs, ys = g.centers()
    rng = np.random.default_rng(4)
    checked = 0
    while checked < 60:
        i, j = rng.integers(0, g.nx), rng.integers(0, g.ny)
        p = np.array([xs[i] + rng.uniform(-0.2, 0.2), ys[j] + rng.uniform(-0.2, 0.2)])
        if not (5 < p[0] < 95 and 5 < p[1] < 75):
            continue
        checked += 1
        # 刀底在离刀轴 r 处的高度：cl + prof(r)；零件点要比它低至少轴向余量（径向按刀具半径 + 径向余量）
        u = np.linspace(0, 1, 7)
        c = tri.mean(1)
        near = tri[np.linalg.norm(c[:, :2] - p, axis=1) <= Rt + radial + 2]
        U, V = np.meshgrid(u, u)
        m = (U + V) <= 1
        q = (near[:, None, 0] + U[m][None, :, None] * (near[:, None, 1] - near[:, None, 0])
             + V[m][None, :, None] * (near[:, None, 2] - near[:, None, 0])).reshape(-1, 3)
        d = np.linalg.norm(q[:, :2] - p, axis=1)
        sel = d <= Rt + radial
        if not sel.any():
            continue
        need = max(q[k, 2] - prof(max(d[k] - radial, 0.0)) for k in np.nonzero(sel)[0]) + axial
        assert cl[i, j] >= need - 1e-6, (p, cl[i, j], need)


def test_cutter_map_leaves_little_extra_on_flat_endmill():
    """平底刀：留料不比“刀具半径 + 径向余量 + 2√2·h”放大的刀多（手算基准：格子带来的多留料有上界）"""
    tri = surface_tris(mold)
    spec = {"kind": "endmill", "d": 10}
    h = 0.4
    g = R3.Grid.cover((0, 0, -30), (100, 80, 0), h, pad=8)
    cl = R3.cutter_map(R3.top_map(tri, g), g, spec, 0.3, 0.0)
    xs, ys = g.centers()
    rng = np.random.default_rng(5)
    for _ in range(25):
        i, j = rng.integers(0, g.nx), rng.integers(0, g.ny)
        p = np.array([xs[i], ys[j]])
        if not (8 < p[0] < 92 and 8 < p[1] < 72):
            continue
        bigger = tri_max_z_near(tri, p, 5 + 0.3 + 2 * math.sqrt(2) * h + h)
        assert cl[i, j] <= bigger + 0.05


def test_levels_stepdown_fine_and_flats():
    zs = R3.levels(0.0, -30.0, 4.0)
    assert len(zs) == 8 and zs[0] < 0 and zs[-1] == -30.0
    assert all(a - b <= 4.0 + 1e-9 for a, b in zip([0.0] + zs, zs, strict=False))
    zf = R3.levels(0.0, -8.0, 4.0, fine=1.0)
    assert zf == [-1.0, -2.0, -3.0, -4.0, -5.0, -6.0, -7.0, -8.0]
    zp = R3.levels(0.0, -30.0, 10.0, flats=[-12.5], axial=0.3)
    assert -12.2 in zp
    with pytest.raises(ValueError):
        R3.levels(0, -1, 0)


def test_flat_heights_finds_upward_planes():
    sq = np.array([[[0, 0, -5], [10, 0, -5], [10, 10, -5]], [[0, 0, -5], [10, 10, -5], [0, 10, -5]],
                   [[0, 0, 0], [0, 10, 0], [0, 10, -5]]], float)
    assert R3.flat_heights(sq) == [-5.0]


def test_polygons_square_with_hole():
    m = np.zeros((20, 20), bool)
    m[2:18, 2:18] = True
    m[8:12, 8:12] = False
    g = R3.Grid(0.0, 0.0, 1.0, 20, 20)
    ps = R3.polygons(m, g)
    areas = sorted(R3.signed_area(p) for p in ps)
    assert areas == pytest.approx([-16.0, 256.0])      # 孔顺时针、外圈逆时针


def test_polygons_corner_touching_cells_split():
    m = np.zeros((4, 4), bool)
    m[0, 0] = m[1, 1] = True
    ps = R3.polygons(m, R3.Grid(0.0, 0.0, 1.0, 4, 4))
    assert sorted(round(R3.signed_area(p), 6) for p in ps) == [1.0, 1.0]


def test_plan_mold_roughing_and_rest():
    """标准零件：φ10 平底刀三维开粗，φ4 残料开粗"""
    tri = surface_tris(mold)
    lo, hi = (0.0, 0.0, -30.0), (100.0, 80.0, 0.0)
    p = R3.plan(tri, lo, hi, {"kind": "endmill", "d": 10}, stepdown=4.0, radial=0.3, tol=0.4)
    zs = [L["z"] for L in p["levels"]]
    assert zs == sorted(zs, reverse=True) and zs[-1] >= -30.0
    reach = [sum(R3.signed_area(q) for q in L["region"]) for L in p["levels"]]
    assert all(a >= b - 1e-6 for a, b in itertools.pairwise(reach))   # 越往下刀能到的越少
    # 第一层：凸包顶（-8）以上整块毛坯都能铣
    assert p["levels"][0]["z"] == pytest.approx(-3.75)
    # 残料：前一把刀（φ10）分层开粗后每格停在“刚好不低于刀位高度的那一层”（台阶），按行走一遍；
    # φ4 层深 1 mm 残料开粗，只铣台阶和 φ10 够不着的角落里厚过余量的料
    g, cl10 = p["grid"], p["cl"]
    xs, ys = g.centers()
    lv = np.array(sorted(zs))
    stair = lv[np.clip(np.searchsorted(lv, cl10 - 1e-9), 0, len(lv) - 1)]
    stair = np.where(cl10 > lv[-1], 0.0, stair)
    prev = []
    for j in range(0, g.ny, 4):                        # 先在两格中较高的高度上平移，再下到这一格（不切进零件）
        prev += [{"t": "rapid", "x": float(xs[0]), "y": float(ys[j]), "z": 5.0}]
        zp = 5.0
        for i in range(g.nx):
            z = float(stair[i, j])
            prev += [{"t": "feed", "x": float(xs[i]), "y": float(ys[j]), "z": max(z, zp), "f": 1000},
                     {"t": "feed", "x": float(xs[i]), "y": float(ys[j]), "z": z, "f": 1000}]
            zp = z
    r = R3.plan(tri, lo, hi, {"kind": "endmill", "d": 4}, stepdown=1.0, radial=0.3, tol=0.4,
                rest_ops=[({"kind": "endmill", "d": 10}, prev)])
    assert r["levels"]
    gr = r["grid"]                                     # 手算基准：φ10 台阶比 φ4 能到的最低处高出多少（两张网格格子一样大，按位置对上）
    xr, yr = gr.centers()
    ii = np.clip(np.floor((xr - g.x0) / g.h).astype(int), 0, g.nx - 1)
    jj = np.clip(np.floor((yr - g.y0) / g.h).astype(int), 0, g.ny - 1)
    excess = stair[np.ix_(ii, jj)] - r["cl"]
    for L in r["levels"]:                              # 只铣真有残料（厚过余量）的格子，φ10 已经铣到位的地方不碰
        assert (excess[L["to_cut"]] > 0.3).all()
    assert sum(int(L["to_cut"].sum()) for L in r["levels"]) > 0


def test_stock_top_after_flat_pass():
    g = R3.Grid(0.0, 0.0, 0.5, 40, 20)
    top0 = np.zeros((40, 20))
    mv = [{"t": "rapid", "x": 2.0, "y": 5.0, "z": 5.0}, {"t": "feed", "x": 2.0, "y": 5.0, "z": -3.0, "f": 100},
          {"t": "feed", "x": 18.0, "y": 5.0, "z": -3.0, "f": 100}]
    st = R3.stock_top_after([({"kind": "endmill", "d": 6}, mv)], g, top0)
    xs, ys = g.centers()
    assert st[np.searchsorted(xs, 10.0), np.searchsorted(ys, 5.0)] == -3.0      # 刀走过的正下方铣到 -3
    assert st[np.searchsorted(xs, 10.0), np.searchsorted(ys, 9.0)] == 0.0       # 刀边以外不动
    assert (st >= -3.0).all()


def test_level_moves_helix_and_links():
    res = [{"HelixCenterPoint": (10.0, 10.0), "StartPoint": (12.0, 10.0),
            "AdaptivePaths": [(R3.CUT, [(12.0, 10.0), (20.0, 10.0)]), (R3.LINK_CLEAR, [(20.0, 14.0)]),
                              (R3.CUT, [(25.0, 14.0)]), (R3.LINK_NOT_CLEAR, [(40.0, 40.0)]), (R3.CUT, [(45.0, 40.0)])]}]
    mv = R3.level_moves(res, -4.0, 0.0, safe=5.0, lift=0.5, helix_deg=2.0, f=1200, f_plunge=400)
    feeds = [m for m in mv if m["t"] == "feed"]
    first_cut = next(i for i, m in enumerate(feeds) if m["f"] == 1200)
    hel = feeds[:first_cut]
    assert hel[0]["z"] < 0.5 and hel[-1]["z"] == -4.0 and (hel[-1]["x"], hel[-1]["y"]) == (12.0, 10.0)
    for a, b in itertools.pairwise(hel):     # 螺旋角不超过 2°
        run = math.hypot(b["x"] - a["x"], b["y"] - a["y"])
        assert (a["z"] - b["z"]) <= run * math.tan(math.radians(2.0)) * 1.01 + 1e-9
    assert {"t": "rapid", "x": 20.0, "y": 14.0, "z": -3.5} in mv                     # 已清区域内只抬 0.5
    assert {"t": "rapid", "x": 40.0, "y": 40.0, "z": 5.0} in mv                      # 跨未清区域回安全高度
    assert mv[-1]["z"] == 5.0 and all(m["z"] == -4.0 for m in feeds if m["f"] == 1200)


def test_check_moves_flags_gouge():
    g = R3.Grid(0.0, 0.0, 1.0, 10, 10)
    cl = np.full((10, 10), -5.0)
    cl[5, 5] = -1.0
    ok = [{"t": "rapid", "x": 0.5, "y": 0.5, "z": -5}, {"t": "feed", "x": 3.5, "y": 0.5, "z": -5, "f": 1}]
    assert R3.check_moves(ok, cl, g) == []
    bad = ok + [{"t": "feed", "x": 5.5, "y": 5.5, "z": -5, "f": 1}]
    assert R3.check_moves(bad, cl, g)


@pytest.mark.freecad
def test_freecad_rough3d_and_rest3d_end_to_end():
    """真 FreeCAD：碗形型腔 + 中间一个锥台凸起，φ10 三维开粗、φ6 残料开粗，走完整套仿真、过切检查、后处理"""
    import FreeCAD
    import Part

    from analysis import cam
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    blk = Part.makeBox(100, 80, 30)
    bowl = blk.cut(Part.makeSphere(45, FreeCAD.Vector(50, 40, 60)))
    shape = bowl.fuse(Part.makeCone(10, 3, 12, FreeCAD.Vector(50, 40, 14))).removeSplitter()
    lib = TL.load()
    em10, em6 = TL.get(lib, "EM10"), TL.get(lib, "EM6")
    ops = [{"type": "rough3d", "tool": em10, "number": 1, "rpm": 4000, "feed_mm_min": 1500, "plunge_mm_min": 500,
            "step_down_mm": 3.0, "step_over_pct": 20, "stock_to_leave": 0.3, "tolerance_mm": 0.2},
           {"type": "rest3d", "tool": em6, "number": 2, "rpm": 6000, "feed_mm_min": 1200, "plunge_mm_min": 400,
            "step_down_mm": 1.0, "step_over_pct": 20, "stock_to_leave": 0.3, "tolerance_mm": 0.2}]
    prog, stock = cam_fc.program(shape, ops)
    rough, rest = prog["ops"]
    cuts = [m for m in rough["moves"] if m["t"] == "feed"]
    assert cuts and min(m["z"] for m in cuts) >= -16.0 - 1e-6       # 碗底在 Z-15（程序坐标），留 0.3 余量
    assert any(m["t"] == "comment" and "Z-" in m["text"] for m in rough["moves"])
    assert [m for m in rest["moves"] if m["t"] == "feed"]             # 残料开粗有刀路
    setup = {"mode": "program", "machine": "EX-VMC", "program": prog, "stock": stock, "post": "fanuc",
             "machine_sim": {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120},
                                                                     "2": {"tool": "EM6", "length_mm": 110}}}}
    r = cam.run(setup)
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][0]
    errs = [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert p["release"] is not None and not errs, errs
