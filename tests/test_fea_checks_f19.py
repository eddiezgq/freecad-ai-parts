"""可信度核查的补测（细则-F19）：覆盖表查出这几项核查从来没有测试点过名。每项都看“好的放行、坏的判未知”。不真算。"""

from __future__ import annotations

import math

import pytest

from analysis.fea import adaptive, fracture, rotor, solve, study, trust
from analysis.fea import collapse as CO
from tests.test_fea_collapse_f15 import STEP, _fake


def test_crack_tip_plastic_zone():
    """塑性区：r = (K/σs)²/6π，和裂纹深度、剩余壁厚中较小者比，超过 10 % 判未知"""
    small = fracture.yielding_item(20.0, 400.0, 5.0, 10.0)
    r = (20 * math.sqrt(1000) / 400) ** 2 / (6 * math.pi)
    assert small["name"] == "塑性区" and small["verdict"] == trust.PASS and small["plastic_zone_mm"] == pytest.approx(r, abs=1e-5)
    assert fracture.yielding_item(60.0, 400.0, 5.0, 10.0)["verdict"] == trust.UNKNOWN
    assert fracture.yielding_item(20.0, 400.0, 5.0, 0.5)["verdict"] == trust.UNKNOWN      # 剩余壁厚薄，按它比
    assert fracture.yielding_item(20.0, None, 5.0, 10.0)["verdict"] == trust.UNKNOWN


def test_crack_turning():
    """裂纹拐弯：滑开、撕开分量超过张开分量的 20 % 判未知"""
    assert fracture.turning_item(0.2)["verdict"] == trust.PASS
    it = fracture.turning_item(0.21)
    assert it["name"] == "裂纹拐弯" and it["verdict"] == trust.UNKNOWN and it["fix"]


def test_damping_shift():
    """阻尼的影响：只看范围内、会被激起来的"""
    c = {"in_range": True, "excited": True, "damped_shift": rotor.DAMPED_SHIFT * 1.1}
    it = rotor.damping_item([c])
    assert it["name"] == "阻尼的影响" and it["verdict"] == trust.UNKNOWN
    assert rotor.damping_item([{**c, "excited": False}, {**c, "in_range": False}, {**c, "damped_shift": 0.001}, {"in_range": True, "excited": True}]) is None


def test_higher_stress_elsewhere():
    """最大应力的位置：加密区外更高（超出容差）判未知，写出在哪"""
    it = study._other_peak_item(120.0, [1, 2, 3], 100.0, 0.05)
    assert it["name"] == "最大应力的位置" and it["verdict"] == trust.UNKNOWN and "[1, 2, 3]" in it["text"]
    assert study._other_peak_item(104.0, [1, 2, 3], 100.0, 0.05) is None


def test_complex_eigenvalues():
    """频率虚部：摩擦引起的自激振动，点出是哪几阶"""
    res = {"rigid_modes": 0, "prestress": True, "freqs": [{"mode": 1, "hz": 10.0}, {"mode": 2, "hz": 20.0, "imag_hz": 0.5}]}
    it = {i["name"]: i for i in study._modal_items(res, {})}
    assert it["频率虚部"]["verdict"] == trust.UNKNOWN and "第 2 阶" in it["频率虚部"]["text"]
    assert "频率虚部" not in {i["name"] for i in study._modal_items({**res, "freqs": res["freqs"][:1]}, {})}


def test_adaptive_without_error_estimate(monkeypatch):
    """按误差加密：求解器没给误差估计，不假装加密过"""
    monkeypatch.setattr(solve, "solve_bodies", lambda *_a: ({"error_estimate": None}, {}, {"error_parts": [], "body_h_mm": 1.0}))
    _r, _s, _f, items, _n = adaptive.run({"bodies": []}, "ccx", {}, 0.05)
    assert [(i["name"], i["verdict"]) for i in items] == [("按误差加密", trust.UNKNOWN)]


@pytest.mark.parametrize(("fine", "want"), [(4.95, "pass"), (3.5, "unknown"), (-4.0, "unknown")])
def test_collapse_mesh_convergence(fine, want):
    """网格收敛（压溃载荷）：加密后差得小才通过；加密后没算收敛判未知"""
    b, n = _fake([5, 6, 5.5, 4, fine, fine, fine, fine])
    _o, tr = CO.run({**STEP, "required_factor": 3.0}, b, n, convergence=True)
    assert {i["name"]: i["verdict"] for i in tr["items"]}["网格收敛（压溃载荷）"] == want


def test_collapse_without_convergence_is_unknown():
    _o, tr = CO.run(STEP, *_fake([5, 6, 5.5, 4]), convergence=False)
    assert {i["name"]: i["verdict"] for i in tr["items"]}["网格收敛（压溃载荷）"] == "unknown"
