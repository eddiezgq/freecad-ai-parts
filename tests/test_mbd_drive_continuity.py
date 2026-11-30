"""《多体动力学》书第 31 章线索第 53 条（问渠 CAD 0.5 细则 A1-4）：驱动规律查连续性和量级。

验证题：−30·min(max((t − 0.5)/0.0001, 0), 1) 度（0.1 ms 内转 30°）提示“速度不连续”和速度超出量级；
STEP 过渡提示加速度不连续；正弦、STEP5、匀速不提示。"""
import pytest

from analysis.mbd.dae.run import run_model


def _model(fn):
    return {"format": "mbd-model/1", "name": "摆", "gravity_mm_s2": [0, -9810, 0],
            "bodies": [{"id": "b", "mass_kg": 1.0, "cm_mm": [100, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}}],
            "joints": [{"id": "j", "type": "revolute", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}],
            "motions": [{"id": "m1", "joint": "j", "dof": "rotation", "function": fn}],
            "analysis": {"type": "kinematic", "end_time_s": 1.0, "output_steps": 100}}


def _drive_msgs(fn):
    return [m for m in run_model(_model(fn))[1] if m.startswith("驱动 m1")]


def test_ramp_in_0_1_ms():
    ms = _drive_msgs("-30*min(max((time-0.5)/0.0001,0),1)")
    assert any("速度不连续 2 处" in m and "t ≈ 0.5 s" in m for m in ms), ms
    assert any("超出一般机械的量级" in m for m in ms), ms


def test_step_acceleration_jump():
    ms = _drive_msgs("STEP(time,0.2,0,0.6,90)")
    assert len(ms) == 1 and "加速度不连续 2 处" in ms[0], ms


def test_kink_in_position():
    ms = _drive_msgs("90*min(time,0.5)")
    assert len(ms) == 1 and "速度不连续 1 处" in ms[0], ms


@pytest.mark.parametrize("fn", ["30*sin(2*PI*time)", "STEP5(time,0.2,0,0.6,90)", "360*time"])
def test_smooth_drives_silent(fn):
    assert _drive_msgs(fn) == []
