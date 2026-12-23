"""三维开粗对标补全（二）的标准题（ADR-0273，对标清单 B1）：加工边界、按区域排序、下刀与连接、拐角降速、缺省不变"""
from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from analysis.cam import rough3d as R3
from tests.test_cam_rough3d import surface_tris


def two_pits(x, y):
    """100 × 80 平板（顶面 0），两个 20 × 20 深 10 的方坑：左坑 x 15–35、右坑 x 65–85，y 30–50"""
    z = np.zeros_like(x)
    inside_y = (y > 30) & (y < 50)
    z = np.where(inside_y & (x > 15) & (x < 35), -10.0, z)
    z = np.where(inside_y & (x > 65) & (x < 85), -10.0, z)
    return z


@pytest.fixture(scope="module")
def pits():
    return surface_tris(two_pits, n=(400, 320))


def flat_grid():
    g = R3.Grid(0.0, 0.0, 0.25, 400, 320)
    return g, np.zeros((g.nx, g.ny))


LEFT = [[0.0, 0.0], [50.0, 0.0], [50.0, 80.0], [0.0, 80.0]]


def test_boundary_allow_containment():
    g, top = flat_grid()
    xs, ys = g.centers()
    j = int(np.searchsorted(ys, 40.0))
    R = 3.0
    for contain, limit in (("center", 50.0), ("inside", 47.0), ("outside", 53.0)):
        ok = R3.boundary_allow(top, g, {"mode": "curves", "polys": [LEFT], "contain": contain}, R)
        xmax = xs[ok[:, j]].max()
        assert limit - g.h <= xmax <= limit + 1e-9, (contain, xmax)
    ok = R3.boundary_allow(top, g, {"mode": "curves", "polys": [LEFT], "contain": "center", "offset_mm": 2.0}, R)
    assert xs[ok[:, j]].max() == pytest.approx(52.0, abs=g.h)          # 正偏置往外推
    ok = R3.boundary_allow(top, g, {"mode": "curves", "polys": [LEFT], "contain": "inside", "offset_mm": 2.0}, R)
    assert xs[ok[:, j]].max() == pytest.approx(45.0, abs=g.h)          # 刀在里时正偏置往里推


def test_boundary_allow_silhouette_box_avoid():
    g, _ = flat_grid()
    xs, ys = g.centers()
    top = np.full((g.nx, g.ny), R3.NO_PART)
    part = (xs[:, None] > 20) & (xs[:, None] < 80) & (ys[None, :] > 10) & (ys[None, :] < 70)
    top[part] = 0.0
    j = int(np.searchsorted(ys, 40.0))
    sil = R3.boundary_allow(top, g, {"mode": "silhouette", "contain": "center"}, 3.0)
    assert xs[sil[:, j]].min() == pytest.approx(20.0, abs=g.h) and xs[sil[:, j]].max() == pytest.approx(80.0, abs=g.h)
    sil_in = R3.boundary_allow(top, g, {"mode": "silhouette", "contain": "inside"}, 3.0)
    assert xs[sil_in[:, j]].min() == pytest.approx(23.0, abs=1.5 * g.h)
    box = R3.boundary_allow(top, g, {"mode": "box", "contain": "outside"}, 3.0)
    assert xs[box[:, j]].min() == pytest.approx(17.0, abs=g.h)
    av = [[60.0, 0.0], [100.0, 0.0], [100.0, 80.0], [60.0, 80.0]]
    ok = R3.boundary_allow(top, g, {"avoid_polys": [av], "avoid_clear_mm": 1.0}, 3.0)
    assert xs[ok[:, j]].max() == pytest.approx(56.0, abs=g.h)           # 整把刀离避让区域 ≥ R + 间隙
    with pytest.raises(ValueError):
        R3.boundary_allow(top, g, {"mode": "curves"}, 3.0)


def test_plan_boundary_and_area_order(pits):
    lo, hi = (0.0, 0.0, -10.0), (100.0, 80.0, 0.0)
    tool = {"kind": "endmill", "d": 6}
    base = {"stepdown": 2.0, "radial": 0.3, "tol": 0.2, "flat_detect": False}
    p = R3.plan(pits, lo, hi, tool, **base, boundary={"mode": "curves", "polys": [LEFT], "contain": "center"})
    g = p["grid"]
    xs, _ys = g.centers()
    for L in p["levels"]:
        assert xs[L["reach"].any(axis=1)].max() <= 50.0 + 1e-9
    deep = [L for L in p["levels"] if L["z"] < -1]
    assert deep and all(xs[L["reach"].any(axis=1)].min() > 10 for L in deep)   # 下面几层只在左坑里
    # 按区域：两个坑各铣到底再换；两种排序要铣的格子相同
    pd = R3.plan(pits, lo, hi, tool, **base)
    pa = R3.plan(pits, lo, hi, tool, **base, order="area")
    # 零件外圈（网格留边、没有料）连成一圈也是一块，只看坑里的块（跨度 < 50）
    pits_a = [L for L in pa["levels"] if np.ptp(xs[L["reach"].any(axis=1)]) < 50]
    side = ["L" if xs[L["reach"].any(axis=1)].mean() < 50 else "R" for L in pits_a]
    assert len(side) == 8 and side in (["L"] * 4 + ["R"] * 4, ["R"] * 4 + ["L"] * 4)   # 不来回：先一个坑全部，再另一个
    for half in (pits_a[:4], pits_a[4:]):
        zz = [L["z"] for L in half]
        assert zz == sorted(zz, reverse=True)                                     # 一个坑里 Z 递减到底
    assert all(np.ptp(xs[L["reach"].any(axis=1)]) > 50 for L in pd["levels"])     # 按层：一层一块，两个坑在同一层里

    def cut_union(pl):
        m = np.zeros_like(pl["cl"], bool)
        for L in pl["levels"]:
            m |= L["to_cut"]
        return int(m.sum())

    assert cut_union(pa) == cut_union(pd)
    with pytest.raises(ValueError):
        R3.plan(pits, lo, hi, tool, **base, order="spiral")


def test_area_order_tree():
    g = R3.Grid(0.0, 0.0, 1.0, 60, 20)
    xs, _ = g.centers()
    full = np.ones((60, 20), bool)
    left = np.zeros((60, 20), bool)
    left[5:20, 5:15] = True
    right = np.zeros((60, 20), bool)
    right[40:55, 5:15] = True
    mk = lambda z, m: {"z": z, "reach": m, "to_cut": m, "stock": m, "main": True, "above": z + 1, "stock_poly": []}
    lv = [mk(-1, full), mk(-2, left | right), mk(-3, left | right)]
    out = R3.area_order(lv, g, 1.0)
    names = ["F" if L["reach"].sum() == full.sum() else ("L" if xs[L["reach"].any(1)].mean() < 30 else "R") for L in out]
    assert names == ["F", "L", "L", "R", "R"]
    assert [L["z"] for L in out] == [-1, -2, -3, -2, -3]


def test_level_moves_plunge_and_ramp_clear():
    res = [{"HelixCenterPoint": (10.0, 10.0), "StartPoint": (12.0, 10.0), "AdaptivePaths": [(R3.CUT, [(12.0, 10.0), (20.0, 10.0)])]}]
    mv = R3.level_moves(res, -4.0, 0.0, safe=5.0, f=1200, f_plunge=400, ramp="plunge", ramp_clear=1.5)
    assert {"t": "rapid", "x": 12.0, "y": 10.0, "z": 1.5} in mv
    first = next(m for m in mv if m["t"] == "feed")
    assert (first["x"], first["y"], first["z"], first["f"]) == (12.0, 10.0, -4.0, 400)   # 竖直直插
    hel = R3.level_moves(res, -4.0, 0.0, safe=5.0, f=1200, f_plunge=400, ramp_clear=1.5)
    assert max(m["z"] for m in hel if m["t"] == "feed") < 1.5 and any(m["t"] == "rapid" and m["z"] == 1.5 for m in hel)
    with pytest.raises(ValueError):                 # ADR-0298 起 predrill 是正式的下刀方式（见 test_cam_rough3d_predrill_0298），改用没有的名字
        R3.level_moves(res, -4.0, 0.0, safe=5.0, f=1200, f_plunge=400, ramp="ramp")


def _square(n_per_side=40, a=20.0):
    pts = []
    corners = [(0, 0), (a, 0), (a, a), (0, a), (0, 0)]
    for (x0, y0), (x1, y1) in itertools.pairwise(corners):
        for k in range(n_per_side):
            s = k / n_per_side
            pts.append((x0 + s * (x1 - x0), y0 + s * (y1 - y0)))
    pts.append((0.0, 0.0))
    return pts


def test_corner_feed_square_and_arc():
    pts = _square()
    mv = [{"t": "rapid", "x": 0.0, "y": 0.0, "z": -2.0}] + [{"t": "feed", "x": x, "y": y, "z": -2.0, "f": 1000.0} for x, y in pts[1:]]
    out = R3.corner_feed(mv, 1000.0, max_deg=10.0, dist=2.0, f_red=500.0, chord=1.0)
    s, prev = 0.0, (0.0, 0.0)
    corner_s = [20.0, 40.0, 60.0]
    for m in out[1:]:
        s += math.dist(prev, (m["x"], m["y"]))
        prev = (m["x"], m["y"])
        near = any(0 <= c - s <= 2.0 + 1e-9 for c in corner_s)
        assert m["f"] == (500.0 if near else 1000.0), (s, m["f"])
    assert mv[5]["f"] == 1000.0                                                   # 原表不动
    arc = [{"t": "rapid", "x": 50.0, "y": 0.0, "z": -2.0}] + [
        {"t": "feed", "x": 50 * math.cos(a), "y": 50 * math.sin(a), "z": -2.0, "f": 1000.0} for a in np.linspace(0, 1.5, 300)[1:]]
    assert all(m["f"] == 1000.0 for m in R3.corner_feed(arc, 1000.0, f_red=500.0, chord=1.5)[1:])
    plunge = [{"t": "rapid", "x": 0.0, "y": 0.0, "z": 0.0}, {"t": "feed", "x": 0.0, "y": 0.0, "z": -2.0, "f": 300.0},
              {"t": "feed", "x": 5.0, "y": 0.0, "z": -2.0, "f": 1000.0}]
    assert R3.corner_feed(plunge, 1000.0, f_red=500.0)[1]["f"] == 300.0         # 下刀进给不动


def test_rough3d_spec_defaults_and_values():
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    op = SimpleNamespace(Label="开粗", RoughOrder="depth", RampType="helix", RampAngle=2.0, RampDia=0.0, RampClear=0.5,
                         StayDown=0.0, LiftHeight=0.5, FeedOpt=False, FeedOptAngle=10.0, FeedOptDist=2.0, FeedOptPct=50.0)
    assert CO.rough3d_spec(op) == {}
    assert CO.rough3d_spec(SimpleNamespace(Label="旧")) == {}
    op2 = SimpleNamespace(**{**op.__dict__, "RoughOrder": "area", "RampType": "plunge", "RampAngle": 3.0, "RampDia": 12.0,
                             "RampClear": 1.0, "StayDown": 40.0, "LiftHeight": 1.0, "FeedOpt": True, "FeedOptPct": 60.0})
    assert CO.rough3d_spec(op2) == {"rough_order": "area", "ramp_type": "plunge", "helix_deg": 3.0, "helix_d_mm": 12.0,
                                    "ramp_clear_mm": 1.0, "stay_down_mm": 40.0, "lift_mm": 1.0,
                                    "feed_opt": {"max_deg": 10.0, "dist_mm": 2.0, "feed_pct": 60.0}}
    with pytest.raises(CO.CamObjError):
        CO.rough3d_spec(SimpleNamespace(**{**op.__dict__, "RoughOrder": "spiral"}))
    with pytest.raises(CO.CamObjError):
        CO.rough3d_spec(SimpleNamespace(**{**op.__dict__, "FeedOpt": True, "FeedOptPct": 0.0}))


# ---------------------------------------------------------------- FreeCAD 端到端
def _pit_part():
    import FreeCAD
    import Part

    blk = Part.makeBox(100, 80, 20)
    for x0 in (15, 65):
        blk = blk.cut(Part.makeBox(20, 20, 10, FreeCAD.Vector(x0, 30, 10)))
    return blk.removeSplitter()


def _cuts(prog):
    return [m for m in prog["ops"][0]["moves"] if m["t"] == "feed"]


@pytest.mark.freecad
def test_freecad_rough3d_bench_end_to_end():
    """两个方坑：边界框左半边只铣左坑；按区域一个坑铣到底再换；直插；拐角降速；缺省不变"""
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from freecad_addon.fc.cam_rough3d import Rough3dError

    shape = _pit_part()
    em6 = TL.get(TL.load(), "EM6")
    base = {"type": "rough3d", "tool": em6, "number": 1, "rpm": 6000, "feed_mm_min": 1200, "plunge_mm_min": 400,
            "step_over_pct": 25, "step_down_mm": 3.0, "stock_to_leave": 0.3, "tolerance_mm": 0.2}

    def run(**kw):
        prog, _st = cam_fc.program(shape, [{**base, **kw}])
        return prog

    ref = run()
    same = run(rough_order="depth", ramp_type="helix", helix_deg=2.0, ramp_clear_mm=0.5, lift_mm=0.5)
    assert ref["ops"][0]["moves"] == same["ops"][0]["moves"]                     # 缺省不变

    left = run(boundary={"mode": "curves", "polys": [LEFT], "contain": "center"})
    deep = [m for m in _cuts(left) if m["z"] < -1]
    assert deep and max(m["x"] for m in _cuts(left)) <= 50.0 + 0.2
    assert all(m["x"] < 50 for m in deep)                                        # 右坑不铣

    area = run(rough_order="area")
    deep_a = [m for m in _cuts(area) if m["z"] < -1 and m["f"] == 1200]
    sides = [m["x"] < 50 for m in deep_a]
    switches = sum(1 for a, b in itertools.pairwise(sides) if a != b)
    assert switches == 1                                                          # 坑底下只换一次坑
    deep_d = [m for m in _cuts(ref) if m["z"] < -1 and m["f"] == 1200]
    sides_d = [m["x"] < 50 for m in deep_d]
    assert sum(1 for a, b in itertools.pairwise(sides_d) if a != b) > 1             # 按层：每层两个坑来回

    pl = run(ramp_type="plunge")
    mv = pl["ops"][0]["moves"]
    k = next(i for i, m in enumerate(mv) if m["t"] == "feed")
    assert (mv[k]["x"], mv[k]["y"]) == (mv[k - 1]["x"], mv[k - 1]["y"]) and mv[k]["f"] == 400

    fo = run(feed_opt={"max_deg": 10.0, "dist_mm": 2.0, "feed_pct": 50.0})
    fs = {m["f"] for m in _cuts(fo)}
    assert 600.0 in fs and 1200 in fs

    with pytest.raises((Rough3dError, cam_fc.CamFcError)):
        run(boundary={"mode": "box", "contact_only": True})
