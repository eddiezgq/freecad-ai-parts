"""切深量法不算“刀沿擦边”的格、等高层深不超过样本切深（ADR-0184）。"""

from __future__ import annotations

import numpy as np
import pytest

from analysis import cam
from analysis.cam import finish3d as F
from analysis.cam import sim

TOOLS = {1: {"kind": "endmill", "d": 10.0}, 2: {"kind": "ballend", "d": 5.0}}


def _ap(y_ball: float) -> float:
    """φ10 平底刀刀心 Y4.5 铣到 Z−5（盖到 Y9.5，Y9.75 那一排格不碰，留一道 5 高的“墙”）；
    再用 R2.5 球头刀刀心 Y = y_ball、刀尖 Z−5 沿 X 走一刀，返回这一刀量出的切深"""
    g = ("%\nO1\nG21 G17 G90 G94\nT1 M06\nG54\nS3000 M03\nG00 X-5. Y4.5 Z5.\nG01 Z-5. F300.\nG01 X25.\nG00 Z5.\n"
         f"T2 M06\nS6000 M03\nG00 X-5. Y{y_ball:.4f} Z5.\nG01 Z-5. F300.\nG01 X25.\nG00 Z5.\nM30\n%\n")
    ps = sim.parse(g, cam.machines.get("EX-VMC"))
    sim.simulate_mill(ps, {"box": (0, 0, 20, 20), "top": 0.0}, TOOLS, h=0.5)
    return max((m.get("ap") or 0.0) for m in ps["moves"] if m["tool"] == 2 and m["t"] == "feed" and abs(m["a"][2] + 5) < 1e-9)


def test_rim_graze_not_counted_as_depth():
    """球头刀刀沿离 Y9.75 那排格心只差 0.004（< tol 0.01）：只算擦边，切深按实切（≈ 0），不按整格高 2.6 mm"""
    assert _ap(9.75 - 2.5 + 0.004) < 0.05


def test_cells_inside_rim_still_measured():
    """刀沿离格心 0.2（> tol）：照旧量出这一格的整格深（> 2.5 mm，刀沿第一次碰到这排格时的深度）"""
    assert _ap(9.75 - 2.5 + 0.2) > 2.5


def _wall():
    """竖墙（x = 10，高 14）+ 底面 z = 0"""
    T = []
    for (x0, z0), (x1, z1) in (((-20, 0), (10, 0)), ((10, 0), (10, 14)), ((10, 14), (30, 14))):
        T += [[(x0, -10, z0), (x1, -10, z1), (x1, 30, z1)], [(x0, -10, z0), (x1, 30, z1), (x0, 30, z0)]]
    return np.array(T, float)


@pytest.mark.parametrize("cap", [None, 0.25])
def test_waterline_stepdown_capped(cap):
    """R2.5 球头刀：竖墙上层深原按行距（0.316）；给了 stepdown_max = 0.25 就不超过 0.25"""
    M = F.Mesh(_wall())
    c = F.Cutter.from_spec({"kind": "ballend", "d": 5.0})
    res = F.steep_shallow(M, c, (-20, -5), (30, 5), tol=0.01, cusp=0.005, floor=0.0, stepdown_max=cap)
    gap = -np.diff(np.array(res["levels"])).max()
    assert gap <= (res["stepover"] if cap is None else cap) + 1e-9
    if cap is not None:
        assert res["stepover"] > cap
