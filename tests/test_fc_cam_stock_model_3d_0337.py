"""ADR-0337：三维开粗按毛坯模型的形状（FreeCAD）——铸件（零件各面放大 3 mm）比同样包围盒的方料少走空气里的刀"""

from __future__ import annotations

import math

import pytest

from tests.verification import record

pytestmark = pytest.mark.freecad


def _feed_len(prog) -> float:
    L, pos = 0.0, None
    for op in prog["ops"]:
        for mv in op["moves"]:
            if mv.get("x") is None or mv.get("y") is None or mv.get("z") is None:
                continue
            q = (mv["x"], mv["y"], mv["z"])
            if pos is not None and mv.get("t") not in ("rapid",):
                L += math.dist(pos, q)
            pos = q
    return L


def test_rough3d_follows_casting():
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    part = Part.makeBox(100, 80, 20).fuse(Part.makeBox(60, 40, 10, FreeCAD.Vector(20, 20, 20))).removeSplitter()
    casting = part.makeOffsetShape(3.0, 1e-6, join=2)                   # 铸件：零件各面放大 3 mm（同 ADR-0286 标准题，尖角不倒圆）
    lib = TL.load()
    rough = {"type": "rough3d", "tool": TL.get(lib, "EM10"), "number": 1, "rpm": 4000, "feed_mm_min": 1500, "plunge_mm_min": 500,
             "step_down_mm": 3.0, "step_over_pct": 30, "stock_to_leave": 0.3, "tolerance_mm": 0.2}
    bp, bs = cam_fc.exact_bbox(part), cam_fc.exact_bbox(casting)
    side = (bp.XMin - bs.XMin, bs.XMax - bp.XMax, bp.YMin - bs.YMin, bs.YMax - bp.YMax)
    prog_box, _ = cam_fc.program(part, [rough], stock_top=bs.ZMax - bp.ZMax, stock_side=side, stock_bottom=bp.ZMin - bs.ZMin)
    prog_cast, _ = cam_fc.program(part, [rough], stock_shape=casting)
    lb, lc = _feed_len(prog_box), _feed_len(prog_cast)
    assert lc < 0.8 * lb, (lc, lb)                                     # 铸件外面的空气不再一层层清
    feeds = [mv for mv in prog_cast["ops"][0]["moves"] if mv.get("t") == "feed" and mv.get("z") is not None]
    z_first = max(mv["z"] for mv in feeds)
    first = [mv for mv in feeds if abs(mv["z"] - z_first) < 1e-6]
    assert z_first > 0 and first and all(8 <= mv["x"] <= 92 and 8 <= mv["y"] <= 72 for mv in first)   # 第一层只在铸件凸台上方（加刀具半径）
    z_low = min(mv["z"] for mv in feeds)
    assert z_low >= -30.0 - 1e-6                                       # 最低铣到零件底面（零件底下的料翻面再铣）
    # 铣完的高度图（按铸件顶面起切）：零件外面那圈铸件皮铣到零件底面附近，凸台四周那圈铣到底座顶面附近（只留余量）
    import numpy as np

    from analysis.cam import sim as SM
    from tests.test_cam_rest3d_0266 import _segs_time

    segs = _segs_time(prog_cast["ops"][0]["moves"], 1, 1000.0)[0]
    tris = cam_fc.triangles_of(casting, bp.ZMax)
    r = SM.simulate_mill({"moves": segs}, {"box": [bs.XMin, bs.YMin, bs.XMax, bs.YMax], "top": bs.ZMax - bp.ZMax, "height": bs.ZLength,
                                           "top_triangles": tris}, {1: {"kind": "endmill", "d": 10.0}}, h=0.5)
    H, xs, ys = r["H"], np.asarray(r["x"]), np.asarray(r["y"])
    ring = (xs[:, None] > -2.4) & (xs[:, None] < -0.9) & (ys[None, :] > 5) & (ys[None, :] < 75)
    boss_ring = (xs[:, None] > 17.6) & (xs[:, None] < 19.1) & (ys[None, :] > 25) & (ys[None, :] < 55)
    assert H[ring].max() < -30.0 + 1.0 and H[boss_ring].max() < -10.0 + 1.0, (H[ring].max(), H[boss_ring].max())
    record(("三维开粗按铸件 / 按方料的切削进给长度比", "3D roughing feed length, casting / box stock"), lc / lb, 0.0, tol=0.8, rel=False)
