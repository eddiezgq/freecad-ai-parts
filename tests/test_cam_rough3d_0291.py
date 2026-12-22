"""ADR-0291：三维开粗墙边余量准到 ±公差；膨胀改用欧氏距离变换，判据与原来逐行滑动最大相同"""
import numpy as np
import pytest

from analysis.cam import rough3d as R3


@pytest.mark.parametrize("r", [0.0, 0.5, 1.3, 4.87, 6.0])
def test_dilate_same_as_disc_max(r):
    rng = np.random.default_rng(1)
    g = R3.Grid(0.0, 0.0, 0.13, 120, 90)
    m = rng.random((120, 90)) > 0.995
    ref = (R3._disc_max(np.where(m, 1.0, -np.inf), r / g.h) > 0) if r > 0 else m
    assert (R3.dilate(m, g, r) == ref).all()
    assert not R3.dilate(np.zeros((5, 4), bool), g, 2.0).any()


def test_grid_error_budget_within_tol():
    """最坏多留：刀位图 √2·h + 刀心离格边 (1/2 + REGION_MARGIN)·h + 化简 REGION_EPS·h，不超过 tol"""
    worst = (2 ** 0.5 + 0.5 + R3.REGION_MARGIN + R3.REGION_EPS) / R3.GRID_DIV
    assert worst <= 1.0 + 1e-9


@pytest.mark.freecad
def test_pocket_wall_stock_within_tol():
    """方腔 60 × 40 深 15，φ10 开粗余量 0.3、tol 0.2：每层刀心离四面墙 R + 0.3 ~ R + 0.5（原来 R + 0.675）"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    lib = TL.load()
    shape = Part.makeBox(100, 80, 30).cut(Part.makeBox(60, 40, 15, FreeCAD.Vector(20, 20, 15)))
    rough = {"type": "rough3d", "tool": TL.get(lib, "EM10"), "number": 1, "rpm": 4000, "feed_mm_min": 1500, "plunge_mm_min": 500,
             "step_down_mm": 3.0, "step_over_pct": 20, "stock_to_leave": 0.3, "tolerance_mm": 0.2}
    prog, _ = cam_fc.program(shape, [rough])
    mv = prog["ops"][0]["moves"]
    for zl in (-3.0, -9.0, -14.7):
        a = np.array([(m["x"], m["y"]) for m in mv if "x" in m and m["t"] != "rapid" and abs(m["z"] - zl) < 1e-3])
        ins = a[(a[:, 0] > 20) & (a[:, 0] < 80) & (a[:, 1] > 20) & (a[:, 1] < 60)]
        left = ins[:, 0].min() - 25.0
        right = 75.0 - ins[:, 0].max()
        front = ins[:, 1].min() - 25.0
        back = 55.0 - ins[:, 1].max()
        for s in (left, right, front, back):
            assert 0.3 - 1e-6 <= s <= 0.5 + 1e-6, (zl, left, right, front, back)
