"""外层来回试（细则-F23）：给定“用料 → 安全系数”的规律，几次之内找到最轻的，找不到就老实说"""

import numpy as np
import pytest

from analysis.fea.topology import lightest as L
from analysis.fea.topology import solid


def hunt(law, goal=2.0, floor=0.15):
    """law(用料) → 安全系数；None 是做不成形状"""
    tries, m0 = [], law(1.0) / goal
    while (s := L.state(tries, floor)) is None:
        r = L.ask(tries, m0, floor)
        assert floor - 1e-9 <= r <= 0.95 and all(abs(r - t["ratio"]) > 0.005 for t in tries), (r, tries)
        v = law(r)
        tries.append({"ratio": r, "margin": None if v is None else v / goal})
    return s, L.best(tries), tries


@pytest.mark.parametrize("k", [0.7, 1.0, 1.5, 2.5])
@pytest.mark.parametrize("full", [2.4, 3.5, 5.0, 8.0])
def test_finds_the_lightest_within_three_points(k, full):
    s, b, tries = hunt(lambda r: full * r ** k)
    true = (2 / full) ** (1 / k)
    assert len(tries) <= L.MOST
    if true < 0.15:
        assert s == "floor" and b["ratio"] == 0.15
    else:
        assert s == "found" and 0 <= b["ratio"] - true <= 0.031, (true, tries)


def test_noise_does_not_fool_it():
    """真零件的安全系数会跳 ±4 %：给出的一定是试过、真达标的"""
    rng = np.random.default_rng(3)
    for _ in range(50):
        s, b, tries = hunt(lambda r: 4.3 * r * (1 + rng.uniform(-0.04, 0.04)))
        assert s in ("found", "rough") and b["margin"] >= 1 and b in tries and b["ratio"] < 0.62


def test_shapes_that_break_are_a_lower_limit():
    s, b, _t = hunt(lambda r: 9 * r if r > 0.33 else None)
    assert s in ("found", "rough") and 0.33 < b["ratio"] < 0.45


def test_strength_is_not_the_limit():
    s, b, tries = hunt(lambda r: 60 * r)
    assert s == "floor" and len(tries) == 1 and b["ratio"] == 0.15


def test_nothing_passes():
    s, b, _t = hunt(lambda r: 2.1 if r == 1 else 1.2 * r)
    assert s == "none" and b is None


def test_margin_takes_the_worse_of_strength_and_movement():
    g = {"safety_factor": 2.0, "displacement_max_mm": 0.5}
    assert L.margin(g, 3.0, 0.4) == pytest.approx(1.25) and L.margin(g, 2.2, 0.2) == pytest.approx(1.1) and L.margin(g, 3.0, 1.0) == 0.5
    assert L.margin(g, None, 0.1) is None and L.margin({"safety_factor": 2.0}, 3.0, 9.0) == 1.5


def test_thin_bar_between_two_blocks_is_thickened_whisker_is_removed():
    """两头都连着的细杆在受力，去掉就断：补厚。只有一头连着的毛刺照旧去掉"""
    v = np.zeros((40, 20, 20))
    v[:10], v[30:] = 1, 1
    v[10:30, 9:11, 9:11] = 1                                       # 2 mm 粗的杆，要求 6 mm
    v[10:20, 2:4, 2:4] = 1                                         # 毛刺
    M = {"active": np.ones(v.shape, bool), "keep": np.zeros(v.shape, bool), "size": (1.0, 1.0, 1.0)}
    r, gone = solid.drop_thin(M, v, 6.0, mend=True)
    assert (r[10:30, 9:11, 9:11] > 0.5).all() and 5 <= (r[20, 5:16, 10] > 0.5).sum() <= 8
    assert (r[13:20, 2:4, 2:4] == 0).all() and gone > 0
    r, _gone = solid.drop_thin(M, v, 6.0)
    assert (r[13:27, 9:11, 9:11] == 0).all()                       # 按用料比优化时照旧去掉


def test_thin_wall_tells_how_much_to_add():
    """壁太薄的那次知道差多少：按差的比例加料，不一次只加 10 %（修之前四次都不够厚，第五次才碰上，没夹准）"""
    tries = [{"ratio": 0.29, "margin": None, "wall": 0.544}]
    assert L.ask(tries, 4.5, 0.05) == pytest.approx(0.544, abs=0.002)
    assert L.ask([{"ratio": 0.29, "margin": None}], 4.5, 0.05) == pytest.approx(0.39)
