"""整机仿真再提速（ADR-0175）：只平移时不做矩阵乘、包围盒偏移带着走、轴方向只算一次——结果与原来的算法逐位相同。"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.cam import collide as CL
from analysis.cam import kinematics as K


def _rot(rng):
    q = rng.normal(size=4)
    q /= np.linalg.norm(q)
    w, x, y, z = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def _support_aabb(s):
    """按定义：往 ±eᵢ 最远的点（support）"""
    e = np.eye(3)
    return np.array([s.support(-e[i])[i] for i in range(3)]), np.array([s.support(e[i])[i] for i in range(3)])


def _moved_by_matmul(s, T):
    """原来的 moved：矩阵乘"""
    if isinstance(s, CL.Box):
        return CL.Box(T[:3, :3] @ s.c + T[:3, 3], T[:3, :3] @ s.R, s.h)
    return CL.Cylinder(T[:3, :3] @ s.p0 + T[:3, 3], T[:3, :3] @ s.p1 + T[:3, 3], s.r)


@pytest.mark.parametrize("pure_shift", [True, False])
def test_moved_aabb_bound_bitwise(pure_shift):
    """长方体（正放、斜放）、圆柱（竖直、斜）平移或转动后：包围盒、包围球、两体粗筛间隔与按矩阵乘 + support 算的逐位相同；
    连着平移两次（偏移带着走）也一样"""
    rng = np.random.default_rng(5)
    for it in range(3000):
        R0 = np.eye(3) if it % 2 else _rot(rng)
        c = rng.normal(size=3) * 100
        shapes = [CL.Box(c, R0, np.abs(rng.normal(size=3)) * 50),
                  CL.Cylinder(c, c + (np.array([0.0, 0.0, 1.0]) if it % 3 else R0[:, 2]) * rng.uniform(1e-3, 80), float(rng.uniform(0.5, 20)))]
        for _ in range(2):
            T = np.eye(4)
            T[:3, 3] = rng.normal(size=3) * rng.choice([1e-3, 1.0, 300.0])
            if not pure_shift:
                T[:3, :3] = _rot(rng)
            new = [s.moved(T) for s in shapes]
            ref = [_moved_by_matmul(s, T) for s in shapes]
            for a, b in zip(new, ref, strict=True):
                la, ha = CL.aabb(a)
                lb, hb = _support_aabb(b)
                assert np.array_equal(la, lb) and np.array_equal(ha, hb)
                ca, ra = a.bound()
                cb, rb = b.bound()
                assert np.array_equal(ca, cb) and ra == rb
            assert CL.bound_gap(*new) == CL.bound_gap(*ref)
            shapes = new


def test_pure_shift_detects_rotation():
    T = np.eye(4)
    T[:3, 3] = [1.0, 2.0, 3.0]
    assert CL._pure_shift(T)
    T[:3, :3] = K.rot([0, 0, 1], 1e-9)
    assert not CL._pure_shift(T)


def test_axis_dir_cache_same_as_unit_and_read_only():
    for v in ([0, 0, 1], [1.0, 2.0, -2.0], (0.3, -0.4, 0.0)):
        a = K._axis_dir(v)
        assert np.array_equal(a, K._unit(v)) and K._axis_dir(v) is a
        with pytest.raises(ValueError):
            a[0] = 5.0
    with pytest.raises(K.KinematicsError):
        K._axis_dir([0, 0, 0])
