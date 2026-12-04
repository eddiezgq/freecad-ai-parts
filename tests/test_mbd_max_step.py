"""求解器设置：最大步长 max_step_s（ADR-0171，对标 Adams HMAX，问渠 CAD 0.7.3 第 2.3 行）。不联网、不调用 LLM。

标准题：单摆小幅摆动（解析周期 T = 2π√(I_O / (m g l))），限步长后结果不变、积分器步数按限值增加。"""

from __future__ import annotations

import math

import pytest

from analysis.mbd.dae import run as R


def pendulum(**an):
    m = {"format": "mbd-model/1", "name": "pendulum", "gravity_mm_s2": [0, 0, -9810],
         "bodies": [{"id": "bob", "mass_kg": 1.0, "cm_mm": [200, 0, 0], "inertia_kg_m2": {"ixx": 1e-4, "iyy": 1e-4, "izz": 1e-4}}],
         "joints": [{"id": "pin", "type": "revolute", "body_i": "ground", "body_j": "bob", "point_mm": [0, 0, 0],
                     "axis": [0, 1, 0]}],
         "analysis": {"type": "dynamic", "end_time_s": 0.5, "output_steps": 10, **an}}
    return m


def _end_z(data):
    return data["bodies"]["bob"]["cm_mm"][-1][2]


@pytest.mark.parametrize("integ", ["DOP853", "Radau", "BDF"])
def test_max_step_limits_the_steps_and_keeps_the_result(integ):
    free, _ = R.run_model(pendulum(integrator=integ))
    lim, _ = R.run_model(pendulum(integrator=integ, max_step_s=1e-3))
    assert lim["solver"]["max_step_s"] == 1e-3 and "max_step_s" not in free["solver"]
    assert lim["solver"]["rhs"] >= 500                     # 0.5 s ÷ 1 ms = 500 步，每步至少一次右端
    assert lim["solver"]["rhs"] > free["solver"]["rhs"]
    assert _end_z(lim) == pytest.approx(_end_z(free), abs=1e-3)


def test_hht_steps_never_exceed_the_max_step():
    free, _ = R.run_model(pendulum(integrator="HHT"))
    lim, _ = R.run_model(pendulum(integrator="HHT", max_step_s=2e-4))
    assert free["solver"]["h_max"] > 2e-4
    assert lim["solver"]["h_max"] <= 2e-4 * (1 + 1e-9)
    assert _end_z(lim) == pytest.approx(_end_z(free), abs=0.5)


def test_auto_integrator_also_honours_the_max_step():
    lim, _ = R.run_model(pendulum(max_step_s=1e-3))
    assert lim["solver"]["integrator"].startswith("DOP853") and lim["solver"]["rhs"] >= 500


def test_pendulum_period_is_the_textbook_value_with_a_max_step():
    m, l, ic = 1.0, 0.2, 1e-4
    T = 2 * math.pi * math.sqrt((ic + m * l * l) / (m * 9.81 * l))
    model = pendulum(integrator="DOP853", max_step_s=1e-3)
    model["bodies"][0]["cm_mm"] = [l * 1000 * math.sin(0.05), 0, -l * 1000 * math.cos(0.05)]   # 偏 0.05 rad 放手
    model["analysis"].update({"end_time_s": T, "output_steps": 200})
    data, _ = R.run_model(model)
    x0, x1 = data["bodies"]["bob"]["cm_mm"][0][0], data["bodies"]["bob"]["cm_mm"][-1][0]
    assert x1 == pytest.approx(x0, rel=2e-3)                # 一个周期回到原处（小幅近似误差约 0.016 %²）
