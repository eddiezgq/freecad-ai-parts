"""控制器的采样、输出延迟与执行器滞后（ADR-0137，《多体动力学》书第 31 章线索第 44 条）。不联网、不调用 LLM。

参考：单关节转台 J θ̈ = f，数字 PD u_k = kp(r − θ_k) − kd ω_k，延迟 n 拍后零阶保持，f 是 u 经一阶滞后 τ_a；
每拍内精确积分（矩阵指数），与书 mini-mbd/ch31_control 的 step_single / sampled_pd_radius 同一写法。
书第 31 章：ωₙ = 600 rad/s、ζ = 1、T_s = 1 ms（ωₙT_s = 0.6），阶跃 10°——不延迟稳定、延迟一拍发散；
ζ = 1 时临界 ωₙT_s：无延迟 1.0、一拍 0.426、两拍 0.258（τ_a = 2T_s 时 0.475、0.246、0.170）。
"""

from __future__ import annotations

import math
from collections import deque
from pathlib import Path

import numpy as np
import pytest
from scipy.linalg import expm

from analysis.mbd.dae import control as C
from analysis.mbd.dae import model as M
from analysis.mbd.dae import run as R
from analysis.mbd.dae import solve as S
from tests.verification import record

J, WN, TS = 0.05, 600.0, 1e-3
KP, KD = J * WN ** 2, 2 * J * WN
DEG = math.pi / 180
REF = 10.0
FMU_DIR = Path(__file__).resolve().parent / "fixtures" / "fmu"


def table(ctrl, end=0.1, steps=100):
    return {"format": "mbd-model/1", "name": "转台", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "b", "mass_kg": 2, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 0.01, "iyy": 0.01, "izz": J}}],
            "joints": [{"id": "r", "type": "revolute", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}],
            "forces": [{"id": "m", "type": "actuator", "joint": "r"}],
            "measures": [{"id": "th", "type": "joint_angle", "joint": "r"}, {"id": "w", "type": "joint_speed", "joint": "r"}],
            "controllers": ctrl,
            "analysis": {"type": "dynamic", "end_time_s": end, "output_steps": steps, "rtol": 1e-10, "atol": 1e-12}}


def dpd(kp=KP, kd=KD, **kw):
    return {"id": "pd", "type": "pid", "sensor": "th", "rate_sensor": "w", "setpoint": str(REF), "actuator": "m",
            "kp": kp * DEG, "kd": kd * DEG, "sample_time_s": TS, **kw}


def step_ref(kp, kd, delay, T, tau_a=0.0):
    """逐拍精确推进（书 mini-mbd step_single），θ 单位 °"""
    if tau_a > 0:
        A = np.array([[0, 1, 0], [0, 0, 1 / J], [0, 0, -1 / tau_a]])
        B = np.array([0, 0, 1 / tau_a])
    else:
        A = np.array([[0, 1], [0, 0]])
        B = np.array([0, 1 / J])
    nx = len(B)
    E = expm(np.block([[A, B[:, None]], [np.zeros((1, nx + 1))]]) * TS)
    x = np.zeros(nx)
    buf = deque([0.0] * (delay + 1), maxlen=delay + 1)
    ts, ys = [], []
    for k in range(round(T / TS) + 1):
        ts.append(k * TS)
        ys.append(math.degrees(x[0]))
        buf.append(kp * (math.radians(REF) - x[0]) - kd * x[1])
        u = buf[0] if delay > 0 else buf[-1]
        x = E[:nx, :nx] @ x + E[:nx, nx] * u
    return np.array(ts), np.array(ys)


def test_digital_pd_without_delay_matches_exact_sampled_response():
    data, msgs = R.run_model(table([dpd()]))
    th = np.array(data["measures"]["th"]["values"])
    t, y = step_ref(KP, KD, 0, 0.1)
    err = float(np.max(np.abs(np.interp(np.array(data["times_s"]), t, y) - th)))
    record(("数字 PD（1 ms、不延迟）与逐拍精确解的最大差", "digital PD (1 ms, no delay) vs exact sampled response"),
           err, 0.0, tol=1e-6, rel=False, unit="°", formula="二阶对象 + 零阶保持，逐拍矩阵指数")
    assert err < 1e-6
    assert th[-1] == pytest.approx(REF, abs=1e-3)
    assert any("没计计算延迟" in m for m in msgs)
    cs = data["control_sampling"][0]
    assert cs["wn_ts"] == pytest.approx(0.6, rel=1e-6) and cs["zeta"] == pytest.approx(1.0, rel=1e-6)
    assert cs["spectral_radius"] < 1


def test_one_step_delay_diverges_and_is_flagged():
    try:
        data, msgs = R.run_model(table([dpd(delay_steps=1)], end=0.05, steps=50))
    except S.SolveError as exc:                     # 发散到积分失败：错误信息里带上估算结论
        assert "会发散" in str(exc)
        return
    th = np.array(data["measures"]["th"]["values"])
    _t, y = step_ref(KP, KD, 1, 0.05)
    assert np.max(np.abs(th)) > 10 * REF and np.max(np.abs(y)) > 10 * REF
    assert any("会发散" in m for m in msgs)
    assert data["control_sampling"][0]["spectral_radius"] > 1


def critical(delay, tau_a=0.0):
    lo, hi = 1.0, 20.0 / TS
    for _ in range(80):
        mid = math.sqrt(lo * hi)
        if C.sampled_pd_radius(J, J * mid ** 2, 2 * J * mid, TS, delay, tau_a) < 1:
            lo = mid
        else:
            hi = mid
    return lo * TS


def test_critical_wn_ts_with_delay():
    c1 = critical(1)
    record(("ζ = 1、一拍延迟的临界 ωₙT_s", "critical wn*Ts at zeta 1 with one-step delay"), c1, 0.426, tol=2e-3, rel=False,
           formula="离散闭环谱半径 = 1（书第 31 章）")
    assert critical(0) == pytest.approx(1.0, abs=1e-6)
    assert c1 == pytest.approx(0.426, abs=1e-3)
    assert critical(2) == pytest.approx(0.258, abs=1e-3)
    assert critical(1, 2 * TS) == pytest.approx(0.246, abs=1e-3)


def test_actuator_lag_matches_exact_sampled_response():
    wn = 300.0
    kp, kd = J * wn ** 2, 2 * J * wn
    data, _ = R.run_model(table([dpd(kp=kp, kd=kd, actuator_lag_s=2 * TS)]))
    th = np.array(data["measures"]["th"]["values"])
    t, y = step_ref(kp, kd, 0, 0.1, tau_a=2 * TS)
    err = float(np.max(np.abs(np.interp(np.array(data["times_s"]), t, y) - th)))
    record(("数字 PD + 执行器滞后 2T_s 与逐拍精确解的最大差", "digital PD with actuator lag 2Ts vs exact sampled response"),
           err, 0.0, tol=1e-5, rel=False, unit="°", formula="二阶对象 + 一阶滞后 + 零阶保持")
    assert err < 1e-5


def test_fmu_delay_steps():
    pytest.importorskip("fmpy")
    wn = 300.0
    kp, kd = J * wn ** 2, 2 * J * wn
    fmu = {"id": "f", "type": "fmu", "path": "StateSpace.fmu", "sample_time_s": TS, "delay_steps": 1,
           "structural_parameters": {"m": 3, "n": 1, "r": 1},
           "parameters": {"A": [0.0], "B": [0.0, 0.0, 0.0], "C": [0.0], "D": [kp * DEG, -kp * DEG, -kd * DEG], "x0": [0.0]},
           "inputs": [{"variable": "u", "index": 0, "expression": str(REF)}, {"variable": "u", "index": 1, "measure": "th"},
                      {"variable": "u", "index": 2, "measure": "w"}],
           "outputs": [{"variable": "y", "index": 0, "actuator": "m"}]}
    data, msgs = R.run_model(table([fmu]), base_dir=FMU_DIR)
    th = np.array(data["measures"]["th"]["values"])
    t, y = step_ref(kp, kd, 1, 0.1)
    assert np.max(np.abs(np.interp(np.array(data["times_s"]), t, y) - th)) < 1e-6
    assert data["actuators"]["m"][0] == 0.0                # 第一拍的输出晚一拍才到
    assert not any("没计计算延迟" in m for m in msgs)


def test_mixed_sample_times_are_rejected():
    m = table([dpd(), dict(dpd(), id="pd2", sample_time_s=2e-3)])
    with pytest.raises(M.ModelError, match="采样周期要相同"):
        R.run_model(m)
