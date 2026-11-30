"""螺旋副与传动比约束（ADR-0144；问渠 CAD 0.6 细则第 2 项；《多体动力学》书线索第 41 条）。

无损部分（这个 PR）：
- 螺旋副举升：驱动力矩 = m·g·导程 / 2π，转多圈时位移 = 导程 × 圈数；
- 螺母在自重下沿丝杠下滑（反驱，无摩擦）：z̈ = −g·m p² / (m p² + I)，p = 导程 / 2π；
- 传动比约束：两级齿轮 q₃ = r₁ r₂ q₁；自由的一对齿轮受力矩 T：(I₁ + r² I₂) α₁ = T。
螺纹摩擦、效率与自锁要第 3 项的 stick_slip 摩擦律，另一个 PR 接上（书第 24 章断电滑行）。
"""

from __future__ import annotations

import math

import pytest

from analysis.mbd.dae.model import ModelError
from analysis.mbd.dae.run import run_model

G = 9.81


def nut_model(*, lead=4.0, mass=10.0, izz=1e-4, kind="kinematic", motion=True, end=2.5, steps=100):
    m = {"format": "mbd-model/1", "name": "screw", "gravity_mm_s2": [0, 0, -G * 1000],
         "bodies": [{"id": "nut", "mass_kg": mass, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1e-4, "iyy": 1e-4, "izz": izz}}],
         "joints": [{"id": "S", "type": "screw", "body_i": "ground", "body_j": "nut", "point_mm": [0, 0, 0], "axis": [0, 0, 1],
                     "lead_mm": lead}],
         "requests": [{"id": "r", "type": "point", "body": "nut", "point_mm": [0, 0, 0]}],
         "analysis": {"type": kind, "end_time_s": end, "output_steps": steps}}
    if motion:
        m["motions"] = [{"id": "m", "joint": "S", "dof": "rotation", "speed": 60}]
    return m


def test_screw_lift_torque_and_multi_turn_travel():
    d, msgs = run_model(nut_model())
    z = [p[2] for p in d["requests"]["r"]["pos_mm"]]
    assert z[-1] == pytest.approx(4.0 * 2.5, abs=1e-9)                     # 60 rpm × 2.5 s = 2.5 圈
    assert z[50] == pytest.approx(4.0 * 1.25, abs=1e-9)
    eff = d["motions"]["m"]["effort"]
    assert min(eff) == pytest.approx(10 * G * 0.004 / (2 * math.pi), rel=1e-9)
    assert max(eff) == pytest.approx(10 * G * 0.004 / (2 * math.pi), rel=1e-9)
    v = next(x for x in d["verification"] if x["key"] == "dof")
    assert v["value"] == 1 and v["redundant"] == 0 and not msgs


def test_left_hand_screw_goes_down():
    d, _ = run_model(nut_model(lead=-4.0, end=1.0))
    assert d["requests"]["r"]["pos_mm"][-1][2] == pytest.approx(-4.0, abs=1e-9)


def test_nut_back_drives_under_its_own_weight():
    p = 0.004 / (2 * math.pi)
    m, izz = 10.0, 1e-4
    acc = -G * m * p * p / (m * p * p + izz)
    d, _ = run_model(nut_model(kind="dynamic", motion=False, end=0.5, steps=10, mass=m, izz=izz))
    z = d["requests"]["r"]["pos_mm"][-1][2] / 1000
    assert z == pytest.approx(0.5 * acc * 0.25, rel=1e-6)


def shafts(couplers, *, torque=None, motion=True, inertias=(1e-3, 2e-3, 3e-3), kind="kinematic"):
    bodies, joints = [], []
    for k, izz in enumerate(inertias, 1):
        bodies.append({"id": f"s{k}", "mass_kg": 1.0, "cm_mm": [100 * k, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": izz}})
        joints.append({"id": f"R{k}", "type": "revolute", "body_i": "ground", "body_j": f"s{k}", "point_mm": [100 * k, 0, 0],
                       "axis": [0, 0, 1]})
    m = {"format": "mbd-model/1", "name": "gears", "gravity_mm_s2": [0, 0, 0], "bodies": bodies, "joints": joints,
         "couplers": couplers, "measures": [{"id": f"a{k}", "type": "joint_angle", "joint": f"R{k}"} for k in range(1, len(inertias) + 1)],
         "analysis": {"type": kind, "end_time_s": 1.0, "output_steps": 50}}
    if motion:
        m["motions"] = [{"id": "m", "joint": "R1", "dof": "rotation", "speed": 30}]
    if torque is not None:
        m["forces"] = [{"id": "T", "type": "torque", "body": "s1", "tz_n_m": torque}]
    return m


def _angles(d, k):
    return d["measures"][f"a{k}"]["values"] if isinstance(d["measures"][f"a{k}"], dict) else d["measures"][f"a{k}"]


def _same_angle(a_deg, b_deg, tol=1e-9):
    """测量量 joint_angle 按 ±180° 给出：比较时去掉整圈"""
    return abs((a_deg - b_deg + 180.0) % 360.0 - 180.0) < tol


def test_two_stage_gear_train_ratio_is_exact():
    cp = [{"id": "g12", "joint_i": "R1", "joint_j": "R2", "ratio": -2.5}, {"id": "g23", "joint_i": "R2", "joint_j": "R3", "ratio": -0.4}]
    d, _ = run_model(shafts(cp))
    a1, a3 = _angles(d, 1), _angles(d, 3)
    for x, y in zip(a1, a3, strict=True):
        assert y == pytest.approx(x * 1.0, abs=1e-9)                       # (−2.5)(−0.4) = 1
    a2 = _angles(d, 2)
    assert a1[-1] == pytest.approx(180.0, abs=1e-9) or _same_angle(a1[-1], 180.0)
    assert _same_angle(a2[-1], -2.5 * 180.0)
    v = next(x for x in d["verification"] if x["key"] == "dof")
    assert v["value"] == 1 and v["redundant"] == 0


def test_free_gear_pair_reflected_inertia():
    r, T = 3.0, 0.5
    i1, i2 = 1e-3, 2e-3
    d, _ = run_model(shafts([{"id": "g", "joint_i": "R1", "joint_j": "R2", "ratio": r}], torque=T, motion=False,
                            inertias=(i1, i2), kind="dynamic"))
    expect = math.degrees(0.5 * T / (i1 + r * r * i2) * 1.0 ** 2)          # 753.9°：转了两圈多
    assert _same_angle(_angles(d, 1)[-1], expect, tol=1e-4)
    assert _same_angle(_angles(d, 2)[-1], r * expect, tol=1e-3)


def test_coupler_errors():
    with pytest.raises(ModelError, match="没有运动副"):
        run_model(shafts([{"id": "g", "joint_i": "R1", "joint_j": "R9", "ratio": 2}]))
