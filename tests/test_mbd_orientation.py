"""ADR-0195 基本副“方向一致”（orientation，对标 Adams 1.5；wenquest-cad 细则-0.7.6 第六节）的标准题：
① 挂在机架上的零件结构自由度 3；② 质心外 r 处加恒力 F：零件不转、加速度 F/m、反力只有力矩、大小 |r × F|；
③ 方向一致 + 点在线上 = 移动副：斜面滑块加速度 g·sin θ，与移动副结果差 < 1e-9。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae.model import ModelError
from analysis.mbd.dae.run import run_model
from analysis.mbd.mates import DOF_OF

INERT = {"ixx": 2e-3, "iyy": 3e-3, "izz": 4e-3}
ORI = {"id": "o", "type": "orientation", "body_i": "ground", "body_j": "block", "point_mm": [0, 0, 0]}


def model(joints, *, gravity=(0, 0, 0), forces=(), end=0.1, motions=()):
    return {"format": "mbd-model/1", "name": "orientation", "gravity_mm_s2": list(gravity),
            "bodies": [{"id": "block", "mass_kg": 2.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": INERT}],
            "joints": joints, "forces": list(forces), "motions": list(motions),
            "requests": [{"id": "c", "type": "point", "body": "block", "point_mm": [0, 0, 0]},
                         {"id": "e", "type": "point", "body": "block", "point_mm": [100, 80, 0]}],
            "analysis": {"type": "dynamic", "end_time_s": end, "output_steps": 10}}


def dof(d):
    return next(v for v in d["verification"] if v["key"] == "dof")


def test_orientation_leaves_three_translations():
    d, _ = run_model(model([ORI]))
    v = dof(d)
    assert v["value"] == 3 and v["redundant"] == 0 and v["status"] == "pass"
    assert DOF_OF["orientation"] == 3


def test_off_centre_force_translates_without_turning():
    F, r = np.array([10.0, 0.0, 4.0]), np.array([0.0, 0.05, 0.0])          # N；作用点在质心外 50 mm（y 向）
    force = {"id": "F", "type": "force", "body": "block", "point_mm": (r * 1000).tolist(),
             "fx_n": F[0], "fy_n": F[1], "fz_n": F[2]}
    d, _ = run_model(model([ORI], forces=[force], end=0.1))
    t = 0.1
    c0, c1 = np.array(d["requests"]["c"]["pos_mm"][0]), np.array(d["requests"]["c"]["pos_mm"][-1])
    e0, e1 = np.array(d["requests"]["e"]["pos_mm"][0]), np.array(d["requests"]["e"]["pos_mm"][-1])
    hand = 0.5 * F / 2.0 * t * t * 1000                                      # mm：a = F / m
    assert c1 - c0 == pytest.approx(hand, rel=1e-7, abs=1e-9)
    assert e1 - e0 == pytest.approx(c1 - c0, rel=1e-9, abs=1e-9)           # 不转：零件上各点位移相同
    T = np.array(d["joints"]["o"]["torque_n_m"][-1])
    Fo = np.array(d["joints"]["o"]["force_n"][-1])
    assert np.linalg.norm(Fo) == pytest.approx(0.0, abs=1e-9)
    assert np.abs(T) == pytest.approx(np.abs(np.cross(r, F)), rel=1e-7, abs=1e-12)   # |r × F| = (0.2, 0, 0.5) N·m


def test_orientation_plus_point_on_line_equals_translational():
    th = math.radians(25)
    ax = [math.cos(th), 0.0, -math.sin(th)]                                   # 沿斜面向下
    pol = {"id": "l", "type": "point_on_line", "body_i": "ground", "body_j": "block", "point_mm": [0, 0, 0], "axis": ax}
    tr = {"id": "t", "type": "translational", "body_i": "ground", "body_j": "block", "point_mm": [0, 0, 0], "axis": ax}
    g = (0, 0, -9810)
    d1, _ = run_model(model([ORI, pol], gravity=g, end=0.5))
    d2, _ = run_model(model([tr], gravity=g, end=0.5))
    assert dof(d1)["value"] == 1 and dof(d1)["redundant"] == 0
    p1 = np.array(d1["requests"]["e"]["pos_mm"])
    p2 = np.array(d2["requests"]["e"]["pos_mm"])
    assert np.max(np.abs(p1 - p2)) < 1e-9 * 1000                              # 差 < 1e-9 m
    s = np.linalg.norm(p1[-1] - p1[0])
    assert s == pytest.approx(0.5 * 9810 * math.sin(th) * 0.25, rel=1e-7)


def test_orientation_cannot_be_driven():
    with pytest.raises(ModelError, match="不能加"):
        run_model(model([ORI], motions=[{"id": "m", "joint": "o", "dof": "rotation", "speed": 10}]))


def test_orientation_cannot_take_friction_or_initial_speed():
    with pytest.raises(ModelError, match="摩擦只能"):
        run_model(model([dict(ORI, friction={"mu_static": 0.1, "mu_dynamic": 0.1, "stiction_speed": 0.1,
                                             "transition_speed": 1.0})]))
    with pytest.raises(ModelError, match="初速度"):
        run_model(model([dict(ORI, initial_speed=1.0)]))
