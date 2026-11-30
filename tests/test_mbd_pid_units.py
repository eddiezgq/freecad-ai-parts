"""《多体动力学》书第 44 章线索第 45 条（问渠 CAD 0.5 细则 A2-9）：PID 增益按测量量的单位（N·m/°）计，
把 N·m/rad 的增益直接填进去（放大 57.3 倍）原来不报错。验证题：同一个转台，按 °/s 的正确增益不提示，放大 57.3 倍提示；
英文界面不夹中文。"""
import math

from analysis.mbd.dae.run import run_model
from assist.i18n import has_cjk, t_block


def _table(kp, kd):
    return {"format": "mbd-model/1", "name": "table", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "b", "mass_kg": 2, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 0.01, "iyy": 0.01, "izz": 0.05}}],
            "joints": [{"id": "r", "type": "revolute", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}],
            "forces": [{"id": "m", "type": "actuator", "joint": "r"}],
            "measures": [{"id": "th", "type": "joint_angle", "joint": "r"}, {"id": "w", "type": "joint_speed", "joint": "r"}],
            "controllers": [{"id": "pd", "type": "pid", "sensor": "th", "rate_sensor": "w", "setpoint": "10", "actuator": "m",
                             "kp": kp, "kd": kd}],
            "analysis": {"type": "dynamic", "end_time_s": 0.02, "output_steps": 4}}


def test_right_units_silent():
    _, msgs = run_model(_table(0.5, 0.05))
    assert not [m for m in msgs if m.startswith("PID pd 的增益可能过大")]


def test_si_gains_flagged():
    k = 180 / math.pi
    _, msgs = run_model(_table(0.5 * k, 0.05 * k))
    hit = [m for m in msgs if m.startswith("PID pd 的增益可能过大")]
    assert hit and "N·m/°" in hit[0], msgs
    assert not has_cjk(t_block("\n".join(msgs), "en"))
