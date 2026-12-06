"""F9 弹性接触分力的标准题（ADR-0184）：对称等刚度、静定与刚度无关、刚度同乘不变、离开、Hertz 对教材、摩擦不够会滑、与 F8 上下界自洽。"""

from __future__ import annotations

import math

import pytest

from engine.workholding.clamping import Clamp, Friction, LoadCase, Support
from engine.workholding.contacts import Contact
from engine.workholding.elastic import Hertz, Spring, solve
from engine.workholding.loadbounds import contact_bounds

UP = (0.0, 0.0, 1.0)
DOWN = (0.0, 0.0, -1.0)


def corners(k=(1e5, 1e5, 1e5, 1e5), kt=None, mu=0.0):
    pts = [(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)]
    return [Spring(n, p, UP, mu, k_t=kt, k_n=ki) for n, p, ki in zip("ABCD", pts, k, strict=True)]


def test_symmetric_equal_stiffness_gives_quarter_each():
    """四角等刚度、中心压 2000 N：各 500 N（F8 刚体只能说在 [0, 1000] N）"""
    r = solve(corners(), [((0, 0, -2000.0), (50, 50, 10))])
    assert r.status == "ok"
    for k in "ABCD":
        assert r.normal[k] == pytest.approx(500.0, rel=1e-9)
    s = [Support(Contact.make(k, p, UP), Friction(0.0, "t")) for k, p in
         zip("ABCD", [(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)], strict=True)]
    b = contact_bounds(s, [Clamp(Contact.make("P", (50, 50, 10), DOWN), 2000.0, Friction(0.0, "t"), "t")], LoadCase("x", ()))
    assert all(b[k].lo - 1e-6 <= r.normal[k] <= b[k].hi + 1e-6 for k in "ABCD")


def test_unequal_stiffness_matches_hand_solution():
    """刚性板放在四角弹簧上：uz、θx、θy 三个未知数的线性方程，手算对照（k_A 大一倍）"""
    k = (2e5, 1e5, 1e5, 1e5)
    r = solve(corners(k), [((0, 0, -2000.0), (50, 50, 10))], center=(50, 50, 0))
    # 板上点 (x, y) 的竖向位移 w = w0 + a·(x−50) + b·(y−50)；Σk w = −F，Σk w (x−50) = 0，Σk w (y−50) = 0
    import numpy as np
    xs = np.array([-50, 50, 50, -50.0])
    ys = np.array([-50, -50, 50, 50.0])
    ka = np.array(k)
    A = np.array([[ka.sum(), (ka * xs).sum(), (ka * ys).sum()],
                  [(ka * xs).sum(), (ka * xs * xs).sum(), (ka * xs * ys).sum()],
                  [(ka * ys).sum(), (ka * xs * ys).sum(), (ka * ys * ys).sum()]])
    w0, a, b = np.linalg.solve(A, [-2000.0, 0, 0])
    expect = -ka * (w0 + a * xs + b * ys)
    for n, e in zip("ABCD", expect, strict=True):
        assert r.normal[n] == pytest.approx(e, rel=1e-8)
    assert sum(r.normal.values()) == pytest.approx(2000.0, rel=1e-10)


def test_determinate_three_points_do_not_depend_on_stiffness():
    pts = [(0, 0, 0), (90, 0, 0), (0, 90, 0)]
    for ks in ((1e5, 1e5, 1e5), (1e4, 3e5, 7e5)):
        s = [Spring(n, p, UP, 0.0, k_n=k) for n, p, k in zip("ABC", pts, ks, strict=True)]
        r = solve(s, [((0, 0, -900.0), (60, 15, 10))])
        assert (r.normal["A"], r.normal["B"], r.normal["C"]) == pytest.approx((150.0, 600.0, 150.0), rel=1e-8)


def test_scaling_all_stiffness_keeps_forces():
    a = solve(corners((1e5, 2e5, 3e5, 4e5)), [((0, 0, -2000.0), (30, 70, 10))])
    b = solve(corners((1e4, 2e4, 3e4, 4e4)), [((0, 0, -2000.0), (30, 70, 10))])
    for k in "ABCD":
        assert a.normal[k] == pytest.approx(b.normal[k], rel=1e-8)


def test_lift_off_drops_the_whole_point():
    """压在角 C 外侧：A 受拉，去掉后剩 B、C、D 三点静定"""
    r = solve(corners(), [((0, 0, -1000.0), (100, 100, 10))])
    assert r.status == "ok" and r.separated == ("A",) and r.normal["A"] == 0.0
    assert r.normal["C"] == pytest.approx(1000.0, rel=1e-8) and r.normal["B"] == pytest.approx(0.0, abs=1e-6)


def test_hertz_sphere_matches_textbook():
    """单个球面支承（Johnson）：δ = (9F²/(16E*²R))^{1/3}；割线刚度 F/δ = (4/3)E*a，切线 2E*a"""
    e, R, F = 1.15e5, 10.0, 500.0
    h = Hertz(e, R)
    d = (9 * F * F / (16 * e * e * R)) ** (1 / 3)
    f, kt = h.force(d)
    a = (3 * F * R / (4 * e)) ** (1 / 3)
    assert f == pytest.approx(F, rel=1e-10) and kt == pytest.approx(2 * e * a, rel=1e-10)
    assert f / d == pytest.approx(4 / 3 * e * a, rel=1e-10)
    assert h.delta_of(F) == pytest.approx(d, rel=1e-12)
    hb = Hertz(e, R, k_body=2e5)
    f2, _ = hb.force(d + F / 2e5)
    assert f2 == pytest.approx(F, rel=1e-9)
    s = [Spring(n, p, UP, 0.0, hertz=h) for n, p in zip("ABC", [(0, 0, 0), (90, 0, 0), (0, 90, 0)], strict=True)]
    r = solve(s, [((0, 0, -1500.0), (30, 30, 10))])
    assert all(r.normal[k] == pytest.approx(500.0, rel=1e-8) for k in "ABC")
    assert -r.u[2] == pytest.approx(d, rel=1e-6)


def test_friction_holds_or_slips():
    """侧向力 250 N，四点 μ 0.1、共压 2000 N：摩擦最多 200 N，会滑；150 N 时不滑"""
    clamp = Spring("P", (50, 50, 20), DOWN, 0.1, k_t=5e4, clamp_force=2000.0)
    s = corners(kt=5e4, mu=0.1) + [clamp]
    ok = solve(s, [((150.0, 0, 0), (50, 50, 0))])
    assert ok.status == "ok" and sum(abs(v[0]) for v in ok.tangential.values()) == pytest.approx(150.0, rel=1e-8)
    bad = solve(s, [((450.0, 0, 0), (50, 50, 0))])
    assert bad.status == "slip"


def test_preloaded_locked_support():
    """锁住件带 300 N 预载（ADR-0184：总反力 = 预载 + 刚度 × 从锁住状态起的增量）：不加外载时保持 300 N，四角各 75 N；
    锁住后再往下压 400 N（压在中心）：零件下沉 δ，四角 4kδ、锁住件松 kδ → 4kδ + kδ = 400 → δ = 400/5k，锁住件 300 − 80 = 220 N"""
    s = corners() + [Spring("W", (50, 50, 20), DOWN, 0.0, k_n=1e5, preload=300.0)]
    r = solve(s, [])
    assert r.normal["W"] == pytest.approx(300.0, rel=1e-9)
    assert all(r.normal[k] == pytest.approx(75.0, rel=1e-9) for k in "ABCD")
    r = solve(s, [((0, 0, -400.0), (50, 50, 20))])
    assert r.normal["W"] == pytest.approx(220.0, rel=1e-9)
    assert sum(r.normal[k] for k in "ABCD") == pytest.approx(620.0, rel=1e-9)
    h = Hertz(1.15e5, 10.0)
    sh = corners() + [Spring("W", (50, 50, 20), DOWN, 0.0, hertz=h, preload=300.0)]
    assert solve(sh, []).normal["W"] == pytest.approx(300.0, rel=1e-9)


def test_partial_slip_still_balances():
    """三点支承 + 一个压紧点，μ 0.15、夹紧 2000 N：摩擦总能力 600 N。侧向 290–580 N 时只有一部分点滑，能平衡；
    700 N 时摩擦不够，会滑（审查反例：原来 290 N 就误报会滑）"""
    bot = [Spring(f"B{i}", p, UP, 0.15, k_t=4e5, k_n=1e6) for i, p in enumerate([(10, 10, 0), (140, 10, 0), (75, 90, 0)])]
    cl = [Spring("P", (75, 50, 80), DOWN, 0.15, k_t=4e5, clamp_force=2000.0)]
    for fx in (290.0, 400.0, 580.0):
        r = solve(bot + cl, [((fx, 0, 0), (75, 50, 0))])
        assert r.status == "ok", (fx, r.status, r.message)
        assert sum(v[0] for v in r.tangential.values()) == pytest.approx(-fx, rel=1e-6)
        for n in r.sliding:
            t = r.tangential[n]
            assert math.hypot(*t) == pytest.approx(0.15 * r.normal[n], rel=1e-6)
    assert solve(bot + cl, [((700.0, 0, 0), (75, 50, 0))]).status == "slip"


def test_bad_input():
    with pytest.raises(ValueError, match="单位向量"):
        solve([Spring("A", (0, 0, 0), (0, 0, 2), 0.0, k_n=1.0)], [])
    with pytest.raises(ValueError, match="k_n 或 hertz"):
        solve([Spring("A", (0, 0, 0), UP, 0.0)], [])
    assert math.isfinite(1.0)


def test_envelope_corners_bound_and_contain_rigid_bounds():
    """四角支承、中心压 2000 N，刚度 ×0.5–×1：与逐个角点手算的最值一致（对角 A、C 取 high 时 A 最大 2000/3 N），
    都落在 F8 刚体界 [0, 1000] N 内"""
    import itertools

    from engine.workholding.elastic import envelope

    env = envelope(corners(), [((0, 0, -2000.0), (50, 50, 10))], 0.5, 1.0)
    assert env.rigorous and env.corners == 16
    vals = [solve(corners(tuple(1e5 * x for x in c)), [((0, 0, -2000.0), (50, 50, 10))]).normal["A"]
            for c in itertools.product((0.5, 1.0), repeat=4)]
    assert env.hi["A"] == pytest.approx(max(vals), rel=1e-9) and env.lo["A"] == pytest.approx(min(vals), rel=1e-9)
    assert env.hi["A"] == pytest.approx(2000 / 3, rel=1e-9)
    assert 0 <= env.lo["A"] < 500 < env.hi["A"] <= 1000
    one = envelope(corners(), [((0, 0, -2000.0), (50, 50, 10))], 1.0, 1.0)
    assert one.lo["A"] == pytest.approx(500.0) and one.hi["A"] == pytest.approx(500.0)


def test_envelope_flags_state_change_and_too_many():
    from engine.workholding import elastic
    from engine.workholding.elastic import envelope

    env = envelope(corners(), [((0, 0, -1000.0), (70, 70, 10))], 0.2, 1.0)        # 标称 A 只受 50 N：有的角点 A 会离开
    assert not env.rigorous and any("接触状态" in x for x in env.notes)
    many = [Spring(f"S{i}", (50 * math.cos(i), 50 * math.sin(i), 0.0), UP, 0.0, k_n=1e5) for i in range(elastic.MAX_CORNERS_EXP + 1)]
    assert envelope(many, [((0, 0, -100.0), (0, 0, 0))], 0.5, 1.0).status == "too_many"


def test_stiffness_formulas():
    """平面接触 Ø10、钢零件（E 210000、ν 0.3）：k_n = D·E/(1−ν²) = 2.3077e6 N/mm；切向 4D·G/(2−ν)；串联"""
    from engine.workholding import stiffness as K

    assert K.flat_normal(10, 210000, 0.3) == pytest.approx(10 * 210000 / 0.91)
    assert K.flat_tangential(10, 210000, 0.3) == pytest.approx(40 * 210000 / 2.6 / 1.7)
    assert K.e_star(210000, 0.3, 210000, 0.3) == pytest.approx(210000 / 1.82)
    assert K.series(1e6, 1e6) == pytest.approx(5e5) and K.series(None, 2e5) == pytest.approx(2e5) and K.series(None) is None
    assert K.bar(210000, 100.0, 50.0) == pytest.approx(420000.0)
    assert K.hertz_radius(500, 10, 1.15e5) == pytest.approx((3 * 500 * 10 / (4 * 1.15e5)) ** (1 / 3))


def test_tangential_springs_are_never_rigorous():
    """审查反例：刚度乘 λ 时法向、切向一起变，是秩三修正，受力对 λ 不一定单调——有切向弹簧就只作估计"""
    from engine.workholding.elastic import envelope

    env = envelope(corners(kt=5e4, mu=5.0), [((0, 0, -2000.0), (50, 50, 10))], 0.5, 1.0)
    assert not env.rigorous and any("切向弹簧" in x for x in env.notes)


def test_no_spread_only_nominal():
    from engine.workholding.elastic import envelope

    env = envelope(corners(), [((0, 0, -2000.0), (50, 50, 10))], 1.0, 1.0)
    assert env.corners == 1 and env.lo == env.hi == env.nominal
