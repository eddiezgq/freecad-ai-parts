"""ADR-0263 平行精加工（对标清单 B3，对照 Fusion Parallel）：角度、坡度范围、单向 / 往复、交叉行；对照解析解"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import hemisphere
from tests.verification import record

BALL = {"kind": "ballend", "d": 6.0}


def _dirs(paths):
    return np.array([(P[-1, :2] - P[0, :2]) / np.linalg.norm(P[-1, :2] - P[0, :2]) for P in paths])


def test_angle_and_directions():
    M = F.Mesh(hemisphere())
    c = F.Cutter.from_spec(BALL)
    both = F.parallel_finish(M, c, (-23, -23), (23, 23), stepover=2.0, angle_deg=30.0, floor=0.0)
    d = np.array([math.cos(math.radians(30)), math.sin(math.radians(30))])
    D = _dirs(both)
    assert np.allclose(np.abs(D @ d), 1.0, atol=1e-6)                 # 行沿 30°
    assert (D @ d > 0).any() and (D @ d < 0).any()                    # 往复
    one = F.parallel_finish(M, c, (-23, -23), (23, 23), stepover=2.0, angle_deg=30.0, floor=0.0, direction="one_way")
    assert (_dirs(one) @ d > 0.999).all()
    other = F.parallel_finish(M, c, (-23, -23), (23, 23), stepover=2.0, angle_deg=30.0, floor=0.0, direction="other_way")
    assert (_dirs(other) @ d < -0.999).all()
    cross = F.parallel_finish(M, c, (-23, -23), (23, 23), stepover=2.0, angle_deg=30.0, floor=0.0, cross=True)
    dc = _dirs(cross)
    perp = np.array([-d[1], d[0]])
    assert (np.abs(dc @ perp) > 0.999).sum() == len(cross) - len(both)  # 另一组转 90°
    assert F.check(M, c, cross, 0.01, floor=0.0) == []
    with pytest.raises(ValueError):
        F.parallel_finish(M, c, (-23, -23), (23, 23), stepover=2.0, slope_from=50, slope_to=40)
    with pytest.raises(ValueError):
        F.parallel_finish(M, c, (-23, -23), (23, 23), stepover=2.0, direction="zigzag")


def test_slope_range_on_hemisphere_vs_analytic():
    """半径 20 的半球、球头 R3：接触点处面坡度 θ 时，刀心离球心水平距离 (20 + 3)·sin θ。
    只铣 0°~15°：半球上留下的刀位水平半径都不超过 23·sin 15°；只铣 40°~90°：都不小于 23·sin 40°（再外是平底座，坡度 0，不铣）"""
    M = F.Mesh(hemisphere())
    c = F.Cutter.from_spec(BALL)
    lo, hi = (-26, -26), (26, 26)
    low = F.parallel_finish(M, c, lo, hi, stepover=1.0, floor=0.0, slope_to=15.0)
    pts = np.concatenate(low)
    on = pts[:, 2] > 0.01                                            # 在半球上（刀尖高于底座）
    r = np.hypot(pts[on, 0], pts[on, 1])
    got_max = float(r.max())
    expect = 23.0 * math.sin(math.radians(15.0))
    # 半球网格纬向每带 3.6°，带内面坡度是一个值：边界可差半带到一带（23·[sin 18.6° − sin 15°] = 1.38 mm）；
    # 刀位沿行每 0.5 mm 一点，边界落在两点之间再差一个点距
    hi_b = 23.0 * math.sin(math.radians(15.0 + 3.6))
    lo_b = 23.0 * math.sin(math.radians(15.0 - 3.6)) - 0.5
    record(("平行精加工坡度范围 0°~15°：半球上刀心最大水平半径", "parallel finishing slope 0°-15°: max tool radius on hemisphere"),
           got_max, expect, tol=1.4, rel=False, unit="mm", formula="(ρ + R)·sin 15°，网格每带 3.6°、沿行点距 0.5")
    assert lo_b <= got_max <= hi_b
    steep = F.parallel_finish(M, c, lo, hi, stepover=1.0, floor=0.0, slope_from=40.0)
    ps = np.concatenate(steep)
    rs = np.hypot(ps[:, 0], ps[:, 1])
    assert rs.min() >= 23.0 * math.sin(math.radians(40.0 - 3.6))
    assert rs.max() <= 23.0 + 0.15                                    # 平底座（坡度 0）不铣
    assert F.check(M, c, low + steep, 0.01, floor=0.0) == []


def test_flat_plane_scallop_by_formula():
    """平面上行距 s 的球头残留高度 = R − √(R² − s²/4)：行距按目标残留高度 0.005 反算后，行间中点处的理论残留不超过 0.005"""
    c = F.Cutter.from_spec(BALL)
    s = F.cusp_stepover(c, 0.005)
    assert 3.0 - math.sqrt(9.0 - s * s / 4) == pytest.approx(0.005, abs=1e-9)
