"""电机（ADR-0230，wenquest-cad 细则-0.7.6 第十四节 5，对标 Adams Machinery 电机）。不联网、不调用 LLM。

标准题（解析解）：
- 直流电机带飞轮起动：J·ω̇ = N·η·Ts(1 − N·ω/ω0) → ω(t) = (ω0/N)(1 − e^{−t/τ})，τ = J·ω0 / (N²·η·Ts)；
- 伺服电机（零件库安川 SGM7J-01A：峰值 1.11 N·m、最高 6000 rpm）经 50:1、效率 0.8 带飞轮：恒加速度 N·η·T_peak / J，
  转速升到最高转速附近停住；
- 控制器命令超过特性时削顶（运动副上最多 N·η·T_peak）。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae import machinery as MACH
from analysis.mbd.dae import run as R
from kb.validation import errors
from tests.verification import record

RPM = 2 * math.pi / 60


def _model(motor, J, end, steps=100, controllers=None, method=None):
    m = {"format": "mbd-model/1", "name": "电机", "gravity_mm_s2": [0, 0, 0],
         "bodies": [{"id": "fly", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": J, "iyy": J, "izz": J}}],
         "joints": [{"id": "r", "type": "revolute", "body_i": "ground", "body_j": "fly", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}],
         "forces": [{"id": "M", "type": "motor", "joint": "r", **motor}],
         "measures": [{"id": "th", "type": "joint_angle", "joint": "r"}, {"id": "w", "type": "joint_speed", "joint": "r"}],
         "analysis": {"type": "dynamic", "end_time_s": end, "output_steps": steps, "rtol": 1e-10, "atol": 1e-12}}
    if controllers:
        m["controllers"] = controllers
    if method:
        m["analysis"]["integrator"] = method
    assert not errors("mbd-model.schema.json", m)
    return m


@pytest.mark.parametrize("N,eta,J", [(1.0, 1.0, 1e-3), (10.0, 0.8, 0.1)])
def test_dc_motor_startup_matches_exponential(N, eta, J):
    Ts, n0 = 0.5, 3000.0
    w0 = n0 * RPM
    tau = J * w0 / (N * N * eta * Ts)
    data, _ = R.run_model(_model({"law": "dc", "stall_torque_n_m": Ts, "no_load_speed_rpm": n0, "ratio": N, "efficiency": eta},
                                 J, 3 * tau, 60))
    t = np.asarray(data["times_s"])
    w = np.radians(data["measures"]["w"]["values"])
    ref = (w0 / N) * (1 - np.exp(-t / tau))
    err = float(np.max(np.abs(w - ref)) / (w0 / N))
    record((f"直流电机起动转速（减速比 {N:g}）", f"DC motor start-up speed (ratio {N:g})"), err, 0.0, tol=1e-6, rel=False,
           formula="ω(t) = (ω0/N)(1 − e^{−t/τ})，τ = Jω0/(N²ηTs)")
    assert err < 1e-6
    mc = data["machinery"]["M"]
    assert mc["motor_torque_n_m"][0] == pytest.approx(Ts, rel=1e-9)
    assert mc["motor_speed_rpm"][-1] == pytest.approx(n0 * (1 - math.exp(-3)), rel=1e-6)


def test_servo_envelope_constant_acceleration_then_speed_limit():
    peak, nmax, N, eta, J = 1.11, 6000.0, 50.0, 0.8, 1.0
    data, _ = R.run_model(_model({"law": "envelope", "peak_torque_n_m": peak, "max_speed_rpm": nmax, "ratio": N, "efficiency": eta,
                                  "part": "servo_motor.yaskawa-electric-corporation.sgm7j-01a-6"}, J, 1.0, 100))
    t = np.asarray(data["times_s"])
    w = np.radians(data["measures"]["w"]["values"])
    a = N * eta * peak / J
    t_lim = (1 - MACH.ENVELOPE_RAMP) * nmax * RPM / N / a
    early = t < t_lim
    assert np.max(np.abs(w[early] - a * t[early])) < 1e-6 * a * t_lim
    n_end = data["measures"]["w"]["values"][-1] / 6.0                  # °/s → rpm
    assert (1 - MACH.ENVELOPE_RAMP) * nmax / N < n_end < nmax / N * (1 + 1e-6)          # 停在最高转速（转矩降到零）
    assert data["machinery"]["M"]["joint_torque_n_m"][1] == pytest.approx(N * eta * peak, rel=1e-9)


def test_curve_interpolation_and_tail():
    m = MACH._motor({"id": "M", "joint": "r", "law": "curve", "curve_points": [[0, 1.0], [3000, 1.0], [6000, 0.3]]},
                    type("S", (), {"joints": {"r": {"type": "revolute", "i": -1, "j": 0}}})())
    assert MACH.motor_torque(m, 4500 * RPM)[1] == pytest.approx(0.65)
    assert MACH.motor_torque(m, -4500 * RPM)[1] == pytest.approx(0.65)          # 反转同样的特性
    assert MACH.motor_torque(m, 6000 * RPM * 1.03)[1] == 0.0                   # 最后一点以后不出力
    tj, tm, _wm, sat = MACH.motor_torque(m, 0.0, cmd=5.0)
    assert (tj, tm, sat) == (1.0, 1.0, True)


def test_controller_command_clipped_by_envelope():
    peak, N, eta = 1.11, 50.0, 0.8
    ctrl = [{"id": "pd", "type": "pid", "sensor": "th", "rate_sensor": "w", "setpoint": "90", "actuator": "M", "kp": 100.0, "kd": 1.0}]
    data, _ = R.run_model(_model({"law": "envelope", "peak_torque_n_m": peak, "max_speed_rpm": 6000, "ratio": N, "efficiency": eta},
                                 1.0, 0.05, 10, ctrl))
    mc = data["machinery"]["M"]
    assert mc["saturated"][0] is True
    assert mc["joint_torque_n_m"][0] == pytest.approx(N * eta * peak, rel=1e-9)


def test_bad_joint_and_curve_rejected():
    from analysis.mbd.dae.model import ModelError

    m = _model({"law": "dc", "stall_torque_n_m": 1, "no_load_speed_rpm": 100}, 1e-3, 0.1)
    m["forces"][0]["joint"] = "nope"
    with pytest.raises(ModelError):
        R.run_model(m)
    m = _model({"law": "curve", "curve_points": [[10, 1.0], [20, 0.5]]}, 1e-3, 0.1)
    with pytest.raises(ModelError, match="0 rpm"):
        R.run_model(m)
