"""滚子链（ADR-0230，wenquest-cad 细则-0.7.6 第十四节 3，对标 Adams Machinery 链传动）。不联网、不调用 LLM。

标准题（多边形效应，教材公式）：链轮当正多边形，节圆半径 R = p / (2 sin(π/z))；主动轮匀速 ω 时链速 v = ωR·cos φ，
φ 在 [−π/z, π/z) 里周期变化，链速波动幅度 (v_max − v_min)/v_max = 1 − cos(π/z)。
- 11 齿、节距 12.7 mm（08A）主动轮 60 rpm：链速最大 ωR、最小 ωR·cos(π/11)；
- 链很硬时从动轮转速 ω₂ = v / (R₂ cos φ₂)（瞬时传动比按多边形效应波动）；
- 静载：主动轮锁住、从动轮负载 T：紧边 − 松边 = T / (R₂ cos φ₂)。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae import machinery as MACH
from analysis.mbd.dae import run as R
from kb.validation import errors

P, Z1, Z2 = 12.7, 11, 22
R1 = P / (2 * math.sin(math.pi / Z1))
R2 = P / (2 * math.sin(math.pi / Z2))


def _model(load=0.0, motion="0", analysis=None, k=2.0e4, damping=2.0, J2=2e-3, preload=0.0):
    a = 300.0
    chain = {"id": "CH", "type": "chain", "joint_i": "RA", "joint_j": "RB", "teeth_i": Z1, "teeth_j": Z2, "pitch_mm": P,
             "span_stiffness_n_per_mm": k, "damping_n_s_per_mm": damping}
    if preload:
        chain["preload_n"] = preload
    m = {"format": "mbd-model/1", "name": "链", "gravity_mm_s2": [0, 0, 0],
         "bodies": [{"id": "A", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}},
                    {"id": "B", "mass_kg": 1.0, "cm_mm": [a, 0, 0], "inertia_kg_m2": {"ixx": J2, "iyy": J2, "izz": J2}}],
         "joints": [{"id": "RA", "type": "revolute", "body_i": "ground", "body_j": "A", "point_mm": [0, 0, 0], "axis": [0, 0, 1]},
                    {"id": "RB", "type": "revolute", "body_i": "ground", "body_j": "B", "point_mm": [a, 0, 0], "axis": [0, 0, 1]}],
         "motions": [{"id": "drv", "joint": "RA", "dof": "rotation", "function": motion}],
         "forces": [chain, {"id": "L", "type": "torque", "body": "B", "tz_n_m": load}],
         "measures": [{"id": "wA", "type": "joint_speed", "joint": "RA"}, {"id": "wB", "type": "joint_speed", "joint": "RB"}],
         "analysis": analysis or {"type": "static"}}
    assert not errors("mbd-model.schema.json", m)
    return m


def test_sprocket_polygon_geometry():
    for th in np.linspace(-3, 9, 97):
        x, g = MACH.sprocket(th, Z1, R1, P)
        xa, _ = MACH.sprocket(th + 1e-7, Z1, R1, P)
        assert (xa - x) / 1e-7 == pytest.approx(g, rel=1e-5)               # dx/dθ = R cos φ
    one_pitch = 2 * math.pi / Z1
    assert MACH.sprocket(one_pitch, Z1, R1, P)[0] == pytest.approx(P, rel=1e-12)   # 转一个齿走一个节距
    assert MACH.sprocket(0.0, Z1, R1, P, phase=0.3)[0] == 0.0


def test_chain_speed_fluctuation_and_driven_speed():
    w = 2 * math.pi                                                       # 60 rpm
    data, _ = R.run_model(_model(load=0.2, motion="360*time",
                                 analysis={"type": "dynamic", "end_time_s": 1.0, "output_steps": 2000}, k=2.0e5, damping=5.0))
    v = np.asarray(data["machinery"]["CH"]["chain_speed_mm_s"])
    assert v.max() == pytest.approx(w * R1, rel=1e-4)
    assert v.min() == pytest.approx(w * R1 * math.cos(math.pi / Z1), rel=1e-4)
    assert data["machinery"]["CH"]["speed_fluctuation"] == pytest.approx(1 - math.cos(math.pi / Z1))
    t = np.asarray(data["times_s"])
    wb = np.radians(data["measures"]["wB"]["values"])
    th2 = np.cumsum(np.r_[0.0, 0.5 * (wb[1:] + wb[:-1]) * np.diff(t)])
    g2 = np.array([MACH.sprocket(x, Z2, R2 / 1000, P / 1000)[1] for x in th2])
    late = t > 0.3
    want = v[late] / 1000 / g2[late]
    assert np.max(np.abs(wb[late] - want)) / np.mean(want) < 2e-3


def test_static_tension_difference():
    T = 10.0
    data, _ = R.run_model(_model(load=T, preload=50.0))
    mc = data["machinery"]["CH"]
    g2 = R2 / 1000                                                         # 装配位置 φ₂ = 0：cos φ₂ ≈ 1（变形很小）
    assert mc["tight_n"][-1] - mc["slack_n"][-1] == pytest.approx(T / g2, rel=1e-3)
    assert mc["slack_n"][-1] >= 0


def test_bad_chain_rejected():
    from analysis.mbd.dae.model import ModelError

    m = _model()
    m["forces"][0]["joint_j"] = "RA"
    with pytest.raises(ModelError):
        R.run_model(m)
