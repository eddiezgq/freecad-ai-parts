"""能真正静止的摩擦律 stick_slip（ADR-0145；问渠 CAD 0.6 细则第 3 项；《多体动力学》书线索第 30 条）。

- 10° 斜面、μs 0.3（> tan 10° = 0.176）：正则化摩擦 10 s 蠕滑几毫米，stick_slip 10 s 位移 ≤ 1e-3 mm；
- μs 0.1、μd 0.08（< tan 10°）：照常下滑，加速度 = g(sin θ − μd cos θ)；
- 摩擦块（1 kg、1000 N/m、带速 10 mm/s、μs 0.4、μd 0.3）粘滑周期与库仑解析解差 ≤ 0.5 %。
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from scipy.optimize import brentq

from analysis.mbd.dae.model import ModelError
from analysis.mbd.dae.run import run_model

G = 9.81
INERT = {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}


def incline(law, ms=0.3, md=0.25, th_deg=10.0, end=10.0, integrator="DOP853"):
    th = math.radians(th_deg)
    return {"format": "mbd-model/1", "name": "incline", "gravity_mm_s2": [0, 0, -G * 1000],
            "bodies": [{"id": "blk", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": INERT}],
            "joints": [{"id": "P", "type": "translational", "body_i": "ground", "body_j": "blk", "point_mm": [0, 0, 0],
                        "axis": [math.cos(th), 0, -math.sin(th)],
                        "friction": {"mu_static": ms, "mu_dynamic": md, "stiction_speed": 1.0, "transition_speed": 2.0, "law": law}}],
            "measures": [{"id": "x", "type": "joint_displacement", "joint": "P"}],
            "analysis": {"type": "dynamic", "end_time_s": end, "output_steps": 20, "integrator": integrator}}


def x_end(d):
    return d["measures"]["x"]["values"][-1]


def test_block_on_incline_really_stays():
    d, _ = run_model(incline("stick_slip"))
    assert abs(x_end(d)) <= 1e-3
    d0, msgs = run_model(incline("regularized", end=1.0))   # 原来的正则化摩擦（缺省不变）：约 0.56 mm/s 蠕滑
    assert x_end(d0) > 0.3
    assert any("蠕滑" in m and "stick_slip" in m for m in msgs)
    _, msgs = run_model(incline("stick_slip", end=1.0))
    assert not any("蠕滑" in m for m in msgs)


def test_block_slides_when_static_friction_is_too_small():
    th = math.radians(10)
    d, _ = run_model(incline("stick_slip", ms=0.1, md=0.08, end=1.0))
    assert x_end(d) == pytest.approx(0.5 * G * 1000 * (math.sin(th) - 0.08 * math.cos(th)), rel=1e-6)


def belt_block(end=1.6, steps=3200):
    return {"format": "mbd-model/1", "name": "belt block", "gravity_mm_s2": [0, 0, -G * 1000],
            "bodies": [{"id": "belt", "mass_kg": 5.0, "cm_mm": [0, 0, -10], "inertia_kg_m2": INERT},
                       {"id": "blk", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": INERT}],
            "joints": [{"id": "B", "type": "translational", "body_i": "ground", "body_j": "belt", "point_mm": [0, 0, -10], "axis": [1, 0, 0]},
                       {"id": "F", "type": "translational", "body_i": "belt", "body_j": "blk", "point_mm": [0, 0, 0], "axis": [1, 0, 0],
                        "friction": {"mu_static": 0.4, "mu_dynamic": 0.3, "stiction_speed": 0.1, "transition_speed": 0.2,
                                     "law": "stick_slip"}}],
            "motions": [{"id": "mv", "joint": "B", "dof": "translation", "speed": 10.0}],
            "forces": [{"id": "k", "type": "spring_damper", "body_i": "ground", "point_i_mm": [0, 0, 0], "body_j": "blk",
                        "point_j_mm": [0, 0, 0], "stiffness_n_per_mm": 1.0, "free_length_mm": 0}],
            "requests": [{"id": "r", "type": "point", "body": "blk", "point_mm": [0, 0, 0]}],
            "analysis": {"type": "dynamic", "end_time_s": end, "output_steps": steps, "integrator": "DOP853"}}


def coulomb_period(m=1.0, k=1000.0, vb=0.010, ms=0.4, md=0.3):
    """库仑摩擦块的粘滑周期：滑动段是绕 x0 = μd·N/k 的简谐运动，从 x1 = μs·N/k、速度 vb 出发，到速度又等于 vb；再粘着随带走回 x1"""
    w, n = math.sqrt(k / m), m * G
    x1, x0 = ms * n / k, md * n / k
    ts = brentq(lambda t: -(x1 - x0) * w * math.sin(w * t) + vb * math.cos(w * t) - vb, 1e-6, 2 * math.pi / w - 1e-6)
    x2 = x0 + (x1 - x0) * math.cos(w * ts) + vb / w * math.sin(w * ts)
    return ts + (x1 - x2) / vb


def test_belt_block_stick_slip_period():
    d, _ = run_model(belt_block())
    t = np.asarray(d["times_s"])
    v = np.asarray(d["requests"]["r"]["vel_mm_s"])[:, 0]
    starts = t[np.flatnonzero((np.abs(v[:-1] - 10.0) < 0.1) & (v[1:] < 9.9))]       # 每次从粘着转为滑动
    periods = np.diff(starts)
    assert len(periods) >= 2
    assert np.mean(periods) == pytest.approx(coulomb_period(), rel=5e-3)


def test_hht_with_stick_slip_is_refused():
    with pytest.raises(ModelError, match="stick_slip"):
        run_model(incline("stick_slip", integrator="HHT", end=0.1))
