"""用料固定、压低最大应力（细则-F23，ADR-0366）：应力算得对、导数对、L 形支架内角的应力真的降了"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.fea.topology import core, stress


def bracket(n=20, nz=4, radius=2.5, two=False):
    """L 形支架：竖臂顶端固定，横臂末端受力。返回（Problem, 看应力的格子）"""
    c = int(0.4 * n)
    active = np.ones((n, n, nz), bool)
    active[c:, c:] = False
    fixed = np.zeros((n + 1, n + 1, nz + 1, 3), bool)
    fixed[:, n] = True
    used = np.zeros((n + 1, n + 1, nz + 1), bool)
    for o in core.CORNERS:
        used[o[0]:n + o[0], o[1]:n + o[1], o[2]:nz + o[2]] |= active
    fixed[~used] = True
    cases = []
    for way in ((1, -1.0), (2, 0.3))[:2 if two else 1]:
        f = np.zeros((n + 1, n + 1, nz + 1, 3))
        f[n - 2:, c, :, way[0]] = way[1]
        cases.append((1.0, (f / abs(f.sum())).ravel()))
    keep = np.zeros_like(active)
    keep[n - 2:, c - 2:c] = True
    return core.Problem((n, n, nz), (1.0,) * 3, active, keep, fixed.ravel(), cases, radius), ~keep


def test_center_stress_is_exact_for_a_linear_field():
    size, nu = (2.0, 3.0, 4.0), 0.3
    S, V = stress._matrices(size, nu)
    g = np.random.default_rng(0).normal(size=(3, 3))
    e = (g + g.T) / 2
    s = nu / ((1 + nu) * (1 - 2 * nu)) * np.trace(e) * np.eye(3) + e / (1 + nu)
    got = S @ ((core.CORNERS * np.array(size)) @ g.T).ravel()
    assert got == pytest.approx([s[0, 0], s[1, 1], s[2, 2], s[0, 1], s[1, 2], s[2, 0]])
    dev = s - np.trace(s) / 3 * np.eye(3)
    assert got @ V @ got == pytest.approx(1.5 * (dev ** 2).sum())


def test_slope_matches_small_changes():
    """标准题 1：导数和逐个微扰的差不超过 0.1 %，两个工况一起"""
    P, look = bracket(12, 4, 1.5, two=True)
    S = stress.Stress(P, (1.0,) * 3, look)
    rng = np.random.default_rng(1)
    rho = np.where(P.active, rng.uniform(0.3, 0.9, P.n), 0.0)
    _n, _t, d, _c, dc = S.solve(rho, 1e-11)
    pick = rng.permutation(np.argwhere(P.design))[:8]
    for i in map(tuple, pick):
        h, two = 1e-4, []
        for sign in (1, -1):
            r = rho.copy()
            r[i] += sign * h
            two.append(S.solve(r, 1e-11, slope=False))
        for got, k in ((d, 0), (dc, 3)):
            want = (two[0][k] - two[1][k]) / (2 * h)
            assert got[i] == pytest.approx(want, rel=1e-3, abs=1e-6 * abs(got).max())


def test_mma_finds_the_known_minimum():
    """min Σ(x−a)²，Σx ≤ 1.5：投影有解析解"""
    a = np.array([0.9, 0.8, 0.1, 0.6])
    x, m = np.full(4, 0.3), stress.Mma()
    for _ in range(60):
        x = m.step(x, 2 * (x - a), [x.sum() - 1.5], [np.ones(4)], 0.2)
    assert x == pytest.approx([0.9 - 0.8 / 3, 0.8 - 0.8 / 3, 0, 0.6 - 0.8 / 3], abs=0.01)      # 第三个压到 0，超出的由其余三个平摊
    assert x.sum() <= 1.5 + 1e-3


def test_rim_is_half_at_an_outer_face_and_one_inside():
    a = np.ones((20, 20, 20), bool)
    c = stress.rim(a, (1.0,) * 3, 4.0, 5.0)
    assert c[10, 10, 10] == pytest.approx(1) and 0.5 < c[0, 10, 10] < 0.7 and c[0, 0, 0] < 0.35 and c[1, 10, 10] > c[0, 10, 10]
    u = stress.rim(a, (1.0,) * 3, 4.0, 5.0, along=2)
    assert u[10, 10, 0] == pytest.approx(1) and u[0, 10, 0] == pytest.approx(u[0, 10, 10])      # 等截面：端面不削
    thin = np.ones((20, 20, 3), bool)
    assert (stress.rim(thin, (1.0,) * 3, 4.0, 5.0) == 1).all()                                   # 原零件自己就薄：不削，不然整块没了
    assert stress.rim(thin, (1.0,) * 3, 4.0, 5.0, along=2)[10, 10] == pytest.approx([1, 1, 1]) and stress.rim(thin, (1.0,) * 3, 4.0, 5.0, along=2)[0, 10, 1] < 0.7


def test_thin_skin_vanishes_when_slimmed_and_thick_wall_stays():
    """贴着外表面的 2 格薄皮削一圈就没了，8 格厚的墙还在；导数仍对"""
    n = (24, 16, 16)
    a = np.ones(n, bool)
    f = np.zeros((25, 17, 17, 3))
    f[-1, :, :, 0] = 1
    fixed = np.zeros((25, 17, 17, 3), bool)
    fixed[0] = True
    P = core.Problem(n, (1.0,) * 3, a, np.zeros(n, bool), fixed.ravel(), [(1.0, f.ravel())], 4.0)
    x = np.zeros(n)
    x[:, :2] = 1                                                   # 外表面上的薄皮
    x[:, 8:] = 1                                                   # 厚墙
    P.rim = None
    assert P.density(x, 11, 0.7)[12, 0, 8] > 0.6                   # 不算外表面时蒙混得过去
    P.rim = stress.rim(a, (1.0,) * 3, 4.0, 5.0)
    slim = P.density(x, 11, 0.7)
    assert slim[12, :3].max() < 0.35 and slim[12, 12, 8] > 0.95
    assert P.density(x, 11)[12, 12, 8] == pytest.approx(P.density(x, 11, 0.5)[12, 12, 8])
    g = np.random.default_rng(2).normal(size=n)
    y = np.random.default_rng(3).uniform(0.2, 0.8, n)
    d, = P.to_variable(y, 5.0, g, eta=0.7)
    for i in ((0, 0, 0), (3, 1, 8), (12, 9, 5)):
        two = []
        for s in (1, -1):
            z = y.copy()
            z[i] += s * 1e-5
            two.append((g * P.density(z, 5.0, 0.7)).sum())
        assert d[i] == pytest.approx((two[0] - two[1]) / 2e-5, rel=1e-4)
