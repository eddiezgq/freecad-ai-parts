"""Adams 公开算例（对标表 6.3）：MSC《Adams Tutorial Kit》第二版例 1、2、7——问渠 CAD 算的和 Adams 公布的数、手算比"""

import pytest

from analysis.mbd.benchmarks import adams_tutorial as A
from analysis.mbd.dae.run import run_model


def test_falling_stone():
    d, _ = run_model(A.falling_stone())
    c = A.falling_stone_compare(d)
    assert c["y_mm"] == pytest.approx(-4905.0, abs=1e-6)            # 手算 −½gt²
    assert abs(c["diff_adams_mm"]) <= 2.0 + 1e-6                     # Adams 报 −4903（它自己和手算差 2 mm，0.04%）


@pytest.mark.parametrize("theta", [15, 16.8, 20])
def test_crate_on_incline_with_friction(theta):
    d, _ = run_model(A.incline(theta))
    c = A.incline_compare(d, theta)
    assert c["a_in_s2"] == pytest.approx(c["exact_in_s2"], abs=2e-3)  # 手算 g(sin θ − μd cos θ)
    assert c["a_in_s2"] == pytest.approx(c["adams_in_s2"], rel=2e-3, abs=1e-6)   # Adams：−41.35、−19.19、0
    if theta == 15:
        assert c["max_disp_mm"] < 0.2                                 # 静摩擦拉得住（过渡速度 0.1 mm/s 内只有极慢的蠕动）


def test_spring_static_equilibrium():
    d, _ = run_model(A.spring_static())
    c = A.spring_static_compare(d)
    assert c["force_n"] == pytest.approx(c["exact_n"], rel=1e-9)     # mg
    assert c["force_n"] == pytest.approx(1836.04, abs=0.005)         # Adams 报 1836.04 N
