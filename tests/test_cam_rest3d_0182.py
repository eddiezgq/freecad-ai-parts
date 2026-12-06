"""三维残料开粗在型腔零件上跑通（ADR-0182）：抬刀连接不碰零件、残料刀取开粗刀一半以下、型腔大零件算残料不爆内存。"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.cam import rough3d as R3


def _bump():
    """40×40 格（1 mm），中间 10×10 的凸台：刀尖最低到 Z0，凸台上方到 Z5；层 Z-1"""
    g = R3.Grid(0.0, 0.0, 1.0, 40, 40)
    cl = np.full((40, 40), -2.0)
    cl[15:25, 15:25] = 5.0
    return g, cl


def _res(kind):
    return [{"HelixCenterPoint": (5.0, 5.0), "StartPoint": (5.0, 5.0),
             "AdaptivePaths": [(R3.CUT, [(5.0, 20.0)]), (kind, [(35.0, 20.0)]), (R3.CUT, [(35.0, 30.0)])]}]


def test_lift_link_over_bump_goes_to_safe():
    """已清区连接（LINK_CLEAR）横穿凸台：不给 cl 时抬 0.5 照走，自查报过切；给了 cl 就回安全高度，自查通过"""
    g, cl = _bump()
    old = R3.level_moves(_res(R3.LINK_CLEAR), -1.0, 0.0, safe=20.0, f=1000, f_plunge=300)
    assert R3.check_moves(old, cl, g)
    new = R3.level_moves(_res(R3.LINK_CLEAR), -1.0, 0.0, safe=20.0, f=1000, f_plunge=300, cl=cl, grid=g)
    assert R3.check_moves(new, cl, g) == []
    assert any(m["t"] == "rapid" and m["z"] == 20.0 and m["x"] == 35.0 for m in new)


def test_lift_link_clear_of_bump_stays_low():
    """连接不经过凸台：照旧只抬 lift，不回安全高度（不多走空程）"""
    g, cl = _bump()
    res = [{"HelixCenterPoint": (5.0, 5.0), "StartPoint": (5.0, 5.0),
            "AdaptivePaths": [(R3.CUT, [(5.0, 35.0)]), (R3.LINK_CLEAR, [(35.0, 35.0)]), (R3.CUT, [(35.0, 30.0)])]}]
    a = R3.level_moves(res, -1.0, 0.0, safe=20.0, f=1000, f_plunge=300)
    b = R3.level_moves(res, -1.0, 0.0, safe=20.0, f=1000, f_plunge=300, cl=cl, grid=g)
    assert a == b


def _brute(ops, g, top0):
    """旧算法：每个取样点 × 脚印格一次铺开（结果作对照）"""
    top = top0.copy()
    h = g.h
    for spec, moves in ops:
        R, prof = R3.tool_profile(spec)
        Rs = R - h
        nr = int(np.ceil(Rs / h))
        di, dj = np.meshgrid(np.arange(-nr, nr + 1), np.arange(-nr, nr + 1), indexing="ij")
        rr = np.hypot(di, dj) * h
        ok = rr <= Rs
        di, dj = di[ok], dj[ok]
        drop = np.array([prof(min(r + h, R)) for r in rr[ok]])
        pos, pts = None, []
        for mv in moves:
            q = np.array([mv["x"], mv["y"], mv["z"]], float)
            if pos is not None:
                n = max(1, int(np.ceil(np.linalg.norm(q[:2] - pos[:2]) / h)))
                s = np.linspace(0, 1, n + 1)[1:]
                pts.append(pos + s[:, None] * (q - pos))
            pos = q
        P = np.concatenate(pts)
        ci = np.floor((P[:, 0] - g.x0) / h).astype(int)
        cj = np.floor((P[:, 1] - g.y0) / h).astype(int)
        I, J, Z = ci[:, None] + di[None], cj[:, None] + dj[None], P[:, 2:3] + drop[None]
        m = (I >= 0) & (I < g.nx) & (J >= 0) & (J < g.ny)
        np.minimum.at(top, (I[m], J[m]), Z[m])
    return top


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("spec", [{"d": 4.0, "kind": "endmill"}, {"d": 6.0, "kind": "ballend"}])
def test_stock_top_after_same_as_brute(seed, spec):
    """残料高度图：每格只留最低取样点、分块算，与逐点铺开的旧算法逐格相同（型腔零件旧算法要 229 GB 内存）"""
    rng = np.random.default_rng(seed)
    g = R3.Grid(0.0, 0.0, 0.5, 60, 50)
    mv = [{"t": "rapid", "x": 1.0, "y": 1.0, "z": 5.0}]
    for _ in range(60):
        mv.append({"t": "feed", "x": float(rng.uniform(0, 30)), "y": float(rng.uniform(0, 25)), "z": float(rng.uniform(-3, 1)), "f": 1.0})
    init = np.full((g.nx, g.ny), 2.0)
    got = R3.stock_top_after([(spec, mv)], g, init)
    assert np.array_equal(got, _brute([(spec, mv)], g, init))


@pytest.mark.freecad
def test_rest_tool_at_most_half_rough_tool():
    """起草：开粗取最大平底刀 Ø20，残料取 ≤ Ø10 的最大平底刀（不再取 Ø18，进不了凸台与侧壁之间的窄处）"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_doc

    lib = {"tools": [{"id": f"E{d}", "kind": "flat_endmill", "diameter_mm": float(d), "flutes": 4, "material": "carbide"}
                     for d in (20, 18, 12, 10, 6)]}
    shape = Part.makeBox(100, 80, 30).cut(Part.makeBox(60, 40, 15, App.Vector(20, 20, 15)))
    p = cam_doc.mill_plan(shape, lib, "P", pocket=False, profile=False, drill=False, holes=False, chamfer=False,
                          rough3d=True, rest3d=True)
    d = {o["type"]: o["tool"]["diameter_mm"] for o in p["ops"]}
    assert d["rough3d"] == 20.0 and d["rest3d"] == 10.0
