"""ADR-0218 S15：一面两销加侧推——侧推只由三个销接触平衡时各方向的反力（纯静力学，与手算对照）。"""

import math

import pytest

from engine.fixture.realpins import PUSH_MIN, pin_reactions

C1, C3 = (315.8, 7.0, 4.0), (380.2, 66.0, 4.0)          # 机壳上件：圆柱销、菱形销中心（零件坐标）
L = math.dist(C1[:2], C3[:2])
U = ((C3[0] - C1[0]) / L, (C3[1] - C1[1]) / L)           # 两销连线方向
N3 = (U[1], -U[0])                                        # 菱形销只在垂直连线的方向顶


def _pins():
    return [(C1, (0.0, 1.0, 0.0)), (C1, (-1.0, 0.0, 0.0)), (C3, (N3[0], N3[1], 0.0))]


def test_reactions_balance_and_match_hand_calc():
    """推力 F = 2000 N 沿 −x，作用点 (397.68, −20)。对圆柱销中心取矩：M = (qₓ − c₁ₓ)Pᵧ − (qᵧ − c₁ᵧ)Pₓ = 0 − (−27)(−F) = −27 F；
    菱形销 R₃ 满足 R₃ · ((c₃ − c₁) × n₃) + M = 0，(c₃ − c₁) × n₃ = −L，所以 R₃ = M / L = −27 F / L"""
    F, q = 2000.0, (397.68, -20.0, 15.0)
    r = pin_reactions(_pins(), [(q, (-F, 0.0, 0.0))])
    m = (q[0] - C1[0]) * 0.0 - (q[1] - C1[1]) * (-F)
    assert m == pytest.approx(-27 * F)
    assert r[2] == pytest.approx(m / L, rel=1e-12)
    # 三销反力与推力合起来力、力矩都平衡
    fx = -r[1] + r[2] * N3[0] - F
    fy = r[0] + r[2] * N3[1]
    mz = (C1[0] * r[0] - C1[1] * (-r[1])) + (C3[0] * r[2] * N3[1] - C3[1] * r[2] * N3[0]) + (q[0] * 0.0 - q[1] * (-F))
    assert abs(fx) < 1e-9 and abs(fy) < 1e-9 and abs(mz) < 1e-6
    assert all(abs(x) >= PUSH_MIN * F for x in r)          # 三个方向都靠实


def test_push_through_round_pin_along_pin_line_leaves_diamond_unloaded():
    """推力线沿两销连线、过圆柱销中心：菱形销不受力（要提醒“靠不实”）"""
    F = 1000.0
    q = (C1[0] + 50 * U[0], C1[1] + 50 * U[1], 10.0)
    r = pin_reactions(_pins(), [(q, (-F * U[0], -F * U[1], 0.0))])
    assert abs(r[2]) < 1e-9 and abs(r[2]) < PUSH_MIN * F


def test_parallel_pin_directions_cannot_be_solved():
    pins = [(C1, (1.0, 0.0, 0.0)), (C1, (-1.0, 0.0, 0.0)), (C3, (1.0, 0.0, 0.0))]
    assert pin_reactions(pins, [((0.0, 0.0, 0.0), (1.0, 0.0, 0.0))]) is None
    assert pin_reactions(_pins()[:2], []) is None
