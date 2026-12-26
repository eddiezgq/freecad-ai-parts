"""螺栓组手算（ADR-0330 第二节）对教材例题与解析式"""

from __future__ import annotations

import math

import pytest

from engine import bolt_group as B


def ring(n, pcd, off=0.0):
    return [(pcd / 2 * math.cos(math.radians(off + 360 * i / n)), pcd / 2 * math.sin(math.radians(off + 360 * i / n))) for i in range(n)]


def test_eccentric_shear_matches_shigley():
    """Shigley《Mechanical Engineering Design》偏心受剪螺栓组例题：4 颗螺栓 150 × 120 mm，形心处 16 kN 与 6800 N·m → 21.0、14.8 kN"""
    got = sorted(b["shear_n"] for b in B.forces([(75, 60), (75, -60), (-75, 60), (-75, -60)], fy=-16000, mz=-6800))
    assert got[-1] == pytest.approx(21000, rel=0.01) and got[-2] == pytest.approx(21000, rel=0.01)
    assert got[0] == pytest.approx(14800, rel=0.01) and got[1] == pytest.approx(14800, rel=0.01)


def test_moment_on_a_ring_matches_closed_form_and_balances():
    """圆周均布：最大轴向力 = 2M/(n·r)（螺栓正好在弯曲方向上）；合力、合力矩回到外载"""
    p = ring(8, 42)
    f = B.forces(p, mx=100, my=0, fz=800)
    assert max(b["axial_n"] for b in f) == pytest.approx(2 * 100e3 / (8 * 21) + 100)
    assert sum(b["axial_n"] for b in f) == pytest.approx(800)
    assert sum(b["axial_n"] * y for b, (_, y) in zip(f, p, strict=True)) == pytest.approx(100e3)
    g = B.forces(p, my=100)
    assert -sum(b["axial_n"] * x for b, (x, _) in zip(g, p, strict=True)) == pytest.approx(100e3)


def test_unsymmetric_group_balances_both_moments():
    p = [(0, 0), (60, 5), (50, 40), (-10, 30), (20, 70)]
    cx, cy = sum(x for x, _ in p) / 5, sum(y for _, y in p) / 5
    f = [b["axial_n"] for b in B.forces(p, mx=30, my=-45)]
    assert sum(f) == pytest.approx(0, abs=1e-6)
    assert sum(q * (y - cy) for q, (_, y) in zip(f, p, strict=True)) == pytest.approx(30e3)
    assert -sum(q * (x - cx) for q, (x, _) in zip(f, p, strict=True)) == pytest.approx(-45e3)


def test_slip_and_separation_take_the_safe_side():
    r = B.check(ring(8, 42), 27000, 0.15, mz=284)
    assert r["slip_safety"] == pytest.approx(8 * 27000 * 0.15 * 0.021 / 284) and r["separation_safety"] is None
    r = B.check(ring(8, 42), 27000, 0.15, mz=284, fz=8 * 7000)
    assert r["slip_safety"] == pytest.approx(8 * 20000 * 0.15 * 0.021 / 284)       # 夹紧力减去全部外力
    assert r["max_bolt_force_n"] == pytest.approx(34000)                           # 螺栓力加上全部外力


def test_preload_from_friction_is_the_vdi_formula():
    r = B.preload_from_friction(37, 8, 1.25, 0.12, 12.33, 9)
    d2 = 8 - 0.6495 * 1.25
    assert r["preload_n"] == pytest.approx(37000 / (0.159 * 1.25 + 0.577 * d2 * 0.12 + 0.12 * (12.33 + 9) / 4), rel=2e-3)
    assert 0 < r["thread_torque_nm"] < 37


def test_cases_that_cannot_be_computed_say_so():
    with pytest.raises(B.BoltGroupError):
        B.forces([(0, 0)], mz=5)
    with pytest.raises(B.BoltGroupError):
        B.forces([(0, 0), (10, 0), (20, 0)], mx=5)
    with pytest.raises(B.BoltGroupError):
        B.check(ring(4, 40), 0, 0.15, mz=1)
