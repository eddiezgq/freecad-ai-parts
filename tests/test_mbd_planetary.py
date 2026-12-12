"""ADR-0208（细则 0.7.6 第十节 ③，对标 Adams 1.6）：行星轮系。传动比约束加第三项（行星架转角），啮合条件相对行星架写。
标准题：太阳轮 20 齿输入、内齿圈 60 齿固定、行星架输出、3 个行星轮（模数 1：r_s = 10、r_r = 30、r_p = 10、中心距 20 mm）。
传动比 1 + Zr/Zs = 4；行星架转矩 = 4 × 太阳轮转矩；每个行星轮的啮合切向力 T_s /（3 r_s），轴承受力 2 T_s /（3 r_s）"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae.run import run_model

RS, RR, RP, A = 10.0, 30.0, 10.0, 20.0


def _body(i, c, m=0.1, izz=1e-5):
    return {"id": i, "mass_kg": m, "cm_mm": list(c), "inertia_kg_m2": {"ixx": 1e-5, "iyy": 1e-5, "izz": izz}}


def _rev(i, bi, bj, p):
    return {"id": i, "type": "revolute", "body_i": bi, "body_j": bj, "point_mm": list(p), "axis": [0, 0, 1]}


def planetary(n=3, load=-4.0, ring=True, carrier_speed=None, end=0.2):
    """太阳轮副 S（机架→太阳轮）、行星架副 C（机架→行星架）、行星轮副 Pk（行星架→行星轮）"""
    bodies = [_body("sun", (0, 0, 0)), _body("car", (0, 0, 10))]
    joints = [_rev("S", "ground", "sun", (0, 0, 0)), _rev("C", "ground", "car", (0, 0, 10))]
    cps = []
    for k in range(n):
        th = 2 * math.pi * k / n
        c = (A * math.cos(th), A * math.sin(th), 0)
        bodies.append(_body(f"p{k}", c, 0.02, 1e-6))
        joints.append(_rev(f"P{k}", "car", f"p{k}", c))
        cps.append({"id": f"gs{k}", "joint_i": "S", "joint_j": f"P{k}", "ratio": -RS / RP, "joint_k": "C", "ratio_k": RS / RP})
        if ring:
            cps.append({"id": f"gr{k}", "joint_i": "C", "joint_j": f"P{k}", "ratio": -RR / RP})
    motions = [{"id": "m", "joint": "S", "dof": "rotation", "speed": 60}]
    if carrier_speed is not None:
        motions.append({"id": "mc", "joint": "C", "dof": "rotation", "speed": carrier_speed})
    m = {"format": "mbd-model/1", "name": "planetary", "gravity_mm_s2": [0, 0, 0], "bodies": bodies, "joints": joints,
         "couplers": cps, "motions": motions, "analysis": {"type": "kinematic", "end_time_s": end, "output_steps": 10}}
    if load:
        m["forces"] = [{"id": "L", "type": "torque", "body": "car", "tz_n_m": load}]
    return m


def _w(d, b, k=5):
    return np.asarray(d["bodies"][b]["w_deg_s"])[k, 2]


def test_willis_with_driven_carrier():
    """太阳轮、行星架都给转速：行星轮相对行星架 = −(r_s/r_p)(ω_s − ω_c)。两项联动会漏掉行星架转角（原来 −600°/s）"""
    d, _ = run_model(planetary(n=1, ring=False, load=0, carrier_speed=20))
    ws, wc = _w(d, "sun"), _w(d, "car")
    assert ws == pytest.approx(360) and wc == pytest.approx(120)
    assert _w(d, "p0") == pytest.approx(wc - RS / RP * (ws - wc), rel=1e-9)       # −360°/s


def test_fixed_ring_ratio_and_torques():
    d, _ = run_model(planetary())
    assert _w(d, "sun") / _w(d, "car") == pytest.approx(1 + RR / RS, rel=1e-9)     # 4
    assert _w(d, "p0") == pytest.approx(_w(d, "car") * (1 - RR / RP), rel=1e-9)    # 行星轮绝对转速 = ω_c(1 − r_r/r_p)
    assert d["motions"]["m"]["effort"][5] == pytest.approx(4.0 / 4, rel=1e-9)        # T_s = 4 N·m / 4


def test_three_planets_share_load_equally():
    """3 个行星轮时约束冗余，刚体模型定不了怎么分；按均载平分，每个行星轮上太阳轮一侧的啮合转矩 = T_s·(r_p/r_s)/3"""
    d, _ = run_model(planetary())
    ts = 1.0
    for k in range(3):
        gs, gr = d["couplers"][f"gs{k}"], d["couplers"][f"gr{k}"]
        assert gs["generalized_j"][5] == pytest.approx(-ts * RP / RS / 3, rel=1e-9)
        assert gr["generalized_j"][5] == pytest.approx(ts * RP / RS / 3, rel=1e-9)
        assert gs["shared"]["rule"] == "equal" and gs["joint_k"] == "C"


def test_single_planet_not_shared():
    d, _ = run_model(planetary(n=1))
    assert d["couplers"]["gs0"]["generalized_j"][5] == pytest.approx(-1.0 * RP / RS, rel=1e-9)
    assert "shared" not in d["couplers"]["gs0"]


def test_third_term_with_efficiency_refused():
    m = planetary(n=1)
    m["couplers"][0]["efficiency"] = 0.97
    with pytest.raises(Exception, match="joint_k|效率"):
        run_model(m)
