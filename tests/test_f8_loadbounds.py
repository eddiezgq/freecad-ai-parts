"""F8 接触力上下界（最小—最大载荷法）的标准题：静定时上下界相等且等于解析解；静不定时给出解析区间；
自身平衡的内力环没有上界；平衡不了返回 None。"""

import math

import pytest

from engine.workholding.clamping import Clamp, Friction, Load, LoadCase, Support
from engine.workholding.contacts import Contact
from engine.workholding.loadbounds import Bound, contact_bounds, lateral_upper, worst_bounds

SRC = "测试：标准题"


def sup(name, p, n=(0, 0, 1), mu=0.0):
    return Support(Contact.make(name, p, n), Friction(mu, SRC))


def clamp(name, p, f, n=(0, 0, -1), mu=0.0):
    return Clamp(Contact.make(name, p, n), f, Friction(mu, SRC), SRC)


def case(*loads, name="铣削"):
    return LoadCase(name, tuple(Load(f"F{i}", f, p) for i, (f, p) in enumerate(loads)))


def test_three_supports_are_determinate():
    """三点支承 + 压在形心：三个竖直力、三个方程，静定，每点 F/3（上下界相等）"""
    s = [sup("A", (0, 0, 0)), sup("B", (90, 0, 0)), sup("C", (0, 90, 0))]
    b = contact_bounds(s, [clamp("P", (30, 30, 10), 3000.0)], case())
    for k in "ABC":
        assert b[k].lo == pytest.approx(1000.0, rel=1e-6) and b[k].hi == pytest.approx(1000.0, rel=1e-6)


def test_off_centre_clamp_three_supports():
    """压点偏到 (60, 15)：按杠杆原理 N_B = F·x/90、N_C = F·y/90、N_A = F − N_B − N_C"""
    s = [sup("A", (0, 0, 0)), sup("B", (90, 0, 0)), sup("C", (0, 90, 0))]
    b = contact_bounds(s, [clamp("P", (60, 15, 10), 900.0)], case())
    assert b["B"].lo == pytest.approx(600, rel=1e-6) and b["C"].hi == pytest.approx(150, rel=1e-6)
    assert b["A"].lo == pytest.approx(150, rel=1e-6)


def test_four_supports_give_an_interval():
    """四角支承 + 压在中心：对角两点相等、相邻两点之和为 F/2，每点在 [0, F/2]（静不定，刚体分不准）"""
    s = [sup(n, p) for n, p in zip("ABCD", [(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)], strict=True)]
    b = contact_bounds(s, [clamp("P", (50, 50, 10), 2000.0)], case())
    for k in "ABCD":
        assert b[k].lo == pytest.approx(0.0, abs=1e-6) and b[k].hi == pytest.approx(1000.0, rel=1e-6)


def test_loads_shift_the_bounds_and_worst_case_is_taken():
    s = [sup("A", (0, 0, 0)), sup("B", (90, 0, 0)), sup("C", (0, 90, 0))]
    cl = [clamp("P", (30, 30, 10), 3000.0)]
    down = case(((0, 0, -900.0), (90, 0, 10)), name="压在 B 上方")      # 全部由 B 承担 900
    b, bad = worst_bounds(s, cl, [case(name="空"), down])
    assert not bad and b["B"].hi == pytest.approx(1900, rel=1e-6) and b["A"].lo == pytest.approx(1000, rel=1e-6)


def test_opposed_locators_have_no_upper_bound():
    """x 向两个相对的定位点：可以互相顶出任意大的内力，刚体模型给不出上界"""
    s = [sup("A", (0, 0, 0)), sup("B", (90, 0, 0)), sup("C", (0, 90, 0)),
         sup("X1", (0, 45, 5), n=(1, 0, 0)), sup("X2", (90, 45, 5), n=(-1, 0, 0))]
    b = contact_bounds(s, [clamp("P", (30, 30, 10), 3000.0)], case())
    assert b["X1"].hi is None and b["X2"].hi is None
    assert b["A"].hi == pytest.approx(1000, rel=1e-6)


def test_unbalanced_is_none():
    """向上的力比夹紧力大：零件被掀起，没有一组接触力能平衡，交 F3 判"""
    s = [sup("A", (0, 0, 0)), sup("B", (90, 0, 0)), sup("C", (0, 90, 0))]
    up = case(((0, 0, 5000.0), (30, 30, 10)))
    assert contact_bounds(s, [clamp("P", (30, 30, 10), 3000.0)], up) is None
    b, bad = worst_bounds(s, [clamp("P", (30, 30, 10), 3000.0)], [up])
    assert bad == ["铣削"] and b == {}


def test_friction_cone_is_outer():
    """侧向力全靠底面摩擦顶住：μ = 0.1、夹紧 3000 N 时真摩擦锥最多顶 300 N。外接棱锥可行集更大，
    侧向 300 N 时仍有解（内接棱锥会判无解），界只偏宽不偏窄"""
    s = [sup(n, p, mu=0.1) for n, p in zip("ABC", [(0, 0, 0), (90, 0, 0), (0, 90, 0)], strict=True)]
    cl = [clamp("P", (30, 30, 10), 3000.0)]
    assert contact_bounds(s, cl, case(((300.0, 0, 0), (30, 30, 0)))) is not None
    side = 300.0 / math.cos(math.pi / 8) * 1.05                     # 超过外接棱锥能顶的
    assert contact_bounds(s, cl, case(((side, 0, 0), (30, 30, 0)))) is None


def test_lateral_upper_is_mu_times_clamp_force():
    assert lateral_upper(clamp("P", (0, 0, 0), 2500.0, mu=0.12)) == pytest.approx(300.0)


def test_bound_type():
    assert Bound(1.0, None).hi is None
