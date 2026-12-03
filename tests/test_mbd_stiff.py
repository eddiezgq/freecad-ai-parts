"""刚性系统自动换隐式积分器（问渠 CAD 0.7.3 性能，对标 Adams 缺省用隐式积分器）与约束预测（结果不变）。不联网、不调用 LLM。

标准题：圆盘（转动惯量 I）由电机带动，电机力矩随转速线性下降 T = T₀(1 − ω/ω_s)：
I·ω′ = T₀(1 − ω/ω_s) → ω(t) = ω_s(1 − e^(−t/τ))，τ = I·ω_s / T₀。I 小时 τ 远小于输出间隔，显式积分器被稳定性卡成极小步长。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae import run as R


def disk(izz, integ=None, end=0.2, steps=100):
    m = {"format": "mbd-model/1", "name": "motor disk", "gravity_mm_s2": [0, 0, 0],
         "bodies": [{"id": "disk", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": izz}}],
         "joints": [{"id": "rev", "type": "revolute", "body_i": "ground", "body_j": "disk", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}],
         "motions": [],
         "measures": [{"id": "w", "type": "joint_speed", "joint": "rev"}],
         "forces": [{"id": "motor", "type": "torque", "body": "disk", "frame": "body", "tx_n_m": 0.0, "ty_n_m": 0.0,
                     "tz_n_m": "2*(1 - w/3600)"}],                 # T0 = 2 N·m，ω_s = 3600°/s
         "analysis": {"type": "dynamic", "end_time_s": end, "output_steps": steps}}
    if integ:
        m["analysis"]["integrator"] = integ
    return m


def test_stiff_motor_switches_to_radau_and_matches_the_exact_solution():
    izz, T0, ws = 1e-5, 2.0, math.radians(3600)
    tau = izz * ws / T0                                             # 3.1e-4 s，输出间隔 2e-3 s
    data, msgs = R.run_model(disk(izz))
    assert any("Radau" in x for x in msgs) and "Radau" in data["solver"]["integrator"]
    t = np.array(data["times_s"])
    w = np.radians([v[2] for v in data["bodies"]["disk"]["w_deg_s"]])
    assert w == pytest.approx(ws * (1 - np.exp(-t / tau)), rel=1e-6, abs=1e-6)
    forced, _ = R.run_model(disk(izz, "DOP853"))                    # 指定 DOP853 就不换（用户说了算），右端次数多得多
    assert forced["solver"]["integrator"] == "DOP853"
    assert data["solver"]["rhs"] < 0.5 * forced["solver"]["rhs"]


def test_non_stiff_motor_stays_explicit():
    izz = 1e-1                                                      # τ = 3.1 s：不刚性
    data, msgs = R.run_model(disk(izz))
    assert not any("Radau" in x for x in msgs) and data["solver"]["integrator"] == "DOP853"
