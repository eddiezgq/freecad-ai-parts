"""运动副摩擦出曲线（问渠 CAD 0.7.6 细则第 2 步，对标 Adams 1.7）：结果里每个带摩擦的运动副给出摩擦力矩 / 摩擦力随时间。

标准题：
1. 水平轴上的圆盘（质心在轴上）匀速转：轴承正压力 = mg，摩擦力矩 = μd·R·mg，驱动力矩与它等值反向。
2. 曲柄滑块只在曲柄轴承 O 上加摩擦：O 的反力不变（摩擦力矩与驱动力矩同轴），驱动力矩增加量 = μ·R·|F_O⊥|（手算）。
"""
import math

import pytest

from analysis.mbd.dae.run import run_model
from tests.test_mbd_kinematic_friction import _model as _crank_slider

G = 9810.0


def _disk(mu_s, mu_d, law=None, rpm=60.0):
    fr = {"mu_static": mu_s, "mu_dynamic": mu_d, "stiction_speed": 0.5, "transition_speed": 1.0, "pin_radius_mm": 10.0}
    if law:
        fr["law"] = law
    return {"format": "mbd-model/1", "name": "水平轴圆盘（轴承摩擦）", "gravity_mm_s2": [0, 0, -G],
            "bodies": [{"id": "disk", "mass_kg": 2.0, "cm_mm": [0, 0, 0],
                        "inertia_kg_m2": {"ixx": 0.01, "iyy": 0.005, "izz": 0.005}}],
            "joints": [{"id": "B", "type": "revolute", "body_i": "ground", "body_j": "disk", "point_mm": [0, 0, 0],
                        "axis": [1, 0, 0], "friction": fr}],
            "motions": [{"id": "mo", "joint": "B", "dof": "rotation", "speed": rpm * 6.0}],
            "analysis": {"type": "kinematic", "end_time_s": 0.5, "output_steps": 50}}


def test_revolute_friction_torque_is_mu_r_f():
    d, _ = run_model(_disk(0.3, 0.2))
    fr = d["joints"]["B"]["friction"]
    assert fr["unit"] == "N·m"
    hand = 0.2 * 0.010 * 2.0 * G / 1000          # μd·R·mg = 0.03924 N·m
    for v, e in zip(fr["values"], d["motions"]["mo"]["effort"], strict=True):
        assert abs(v) == pytest.approx(hand, rel=1e-6)
        assert v == pytest.approx(-e, rel=1e-6)      # 匀速、质心在轴上：驱动力矩正好抵消摩擦力矩
    assert all(v < 0 for v in fr["values"])          # 转动为正，摩擦力矩阻止它


def test_no_friction_no_curve():
    m = _disk(0.3, 0.2)
    del m["joints"][0]["friction"]
    d, _ = run_model(m)
    assert "friction" not in d["joints"]["B"]


def test_crank_bearing_friction_adds_mu_r_f_to_drive_torque():
    base = _crank_slider(0.0)
    d0, _ = run_model(base)
    m = _crank_slider(0.0)
    m["joints"][0]["friction"] = {"mu_static": 0.15, "mu_dynamic": 0.15, "stiction_speed": 1e-3,
                                  "transition_speed": 2e-3, "pin_radius_mm": 10.0}
    d1, _ = run_model(m)
    fr = d1["joints"]["O"]["friction"]["values"]
    for k in (30, 45, 60, 120, 210, 240, 300):
        F = d0["joints"]["O"]["force_n"][k]
        hand = 0.15 * 0.010 * math.hypot(F[0], F[1])      # 轴向 z，横向反力 = 平面内的分量
        assert abs(fr[k]) == pytest.approx(hand, rel=1e-6)
        de = d1["motions"]["mo"]["effort"][k] - d0["motions"]["mo"]["effort"][k]
        assert de == pytest.approx(hand, rel=1e-6, abs=1e-9)
