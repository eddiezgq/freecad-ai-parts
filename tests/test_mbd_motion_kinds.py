"""ADR-0186（问渠 CAD 0.7.6 第 6 步，对标 Adams 1.9）：驱动给速度函数、加速度函数，积分成位移。

标准题：曲柄滑块同一运动按位移、速度、加速度三种写法给，滑块位移、速度、驱动力矩一致（差 < 1e-6）。
  - θ = 30·sin(2πt) °：ω = 60π·cos(2πt) °/s，α = −120π²·sin(2πt) °/s²，初速度 60π °/s；
  - θ = 180·t² °：ω = 360·t，α = 360，初速度 0。
"""
import math

import numpy as np
import pytest

from analysis.mbd.dae.run import run_model
from tests.test_mbd_kinematic_friction import _model as _crank_slider

CASES = {
    "sine": ("30*sin(2*pi*time)", "60*pi*cos(2*pi*time)", "-120*pi*pi*sin(2*pi*time)", 60 * math.pi),
    "quad": ("180*time*time", "360*time", "360", 0.0),
}


def _run(motion):
    m = _crank_slider(0.0)
    m["motions"] = [{"id": "mo", "joint": "O", "dof": "rotation", **motion}]
    m["analysis"] = {"type": "kinematic", "end_time_s": 1.0, "output_steps": 50}
    d, _ = run_model(m)
    sl = np.array(d["bodies"]["sl"]["cm_mm"])[:, 0]
    v = np.array(d["bodies"]["sl"]["v_mm_s"])[:, 0]
    return sl, v, np.array(d["motions"]["mo"]["effort"])


@pytest.mark.parametrize("case", CASES)
def test_velocity_and_acceleration_drives_match_displacement(case):
    disp, vel, acc, v0 = CASES[case]
    ref = _run({"function": disp})
    for motion in ({"kind": "velocity", "function": vel},
                   {"kind": "acceleration", "function": acc, "initial_velocity": v0}):
        got = _run(motion)
        for a, b in zip(got, ref, strict=True):
            assert np.max(np.abs(a - b)) <= 1e-6 * (1 + np.max(np.abs(b))), (case, motion["kind"])


def test_explicit_displacement_kind_is_unchanged():
    a = _run({"function": "180*time*time"})
    b = _run({"kind": "displacement", "function": "180*time*time"})
    for x, y in zip(a, b, strict=True):
        assert np.array_equal(x, y)
