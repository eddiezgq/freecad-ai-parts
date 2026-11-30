"""《多体动力学》书线索第 59、62 条（问渠 CAD 0.5 细则 A1-3）：初速度被修正、被补全时要说出来。

验证题：平面双摆 b2 给与运动副不相容的 v0（垂直于运动平面），消息写出被修正的构件和改动量、不带数值噪声；
只给 j1 initial_speed −30°/s 时，结果输出各运动副 t = 0 的初速度，j2 是补出来的（不为 0），消息里写出来。"""
import re

from analysis.mbd.dae.run import run_model
from assist.i18n import t_block


def _model(b2extra=None, j1extra=None):
    def body(b, c, **k):
        return {"id": b, "mass_kg": 1.0, "cm_mm": c, "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}} | k

    j1 = {"id": "j1", "type": "revolute", "body_i": "ground", "body_j": "b1", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}
    return {"format": "mbd-model/1", "name": "双摆", "gravity_mm_s2": [0, -9810, 0],
            "bodies": [body("b1", [100, 0, 0]), body("b2", [300, 0, 0], **(b2extra or {}))],
            "joints": [j1 | (j1extra or {}),
                       {"id": "j2", "type": "revolute", "body_i": "b1", "body_j": "b2", "point_mm": [200, 0, 0], "axis": [0, 0, 1]}],
            "analysis": {"type": "dynamic", "end_time_s": 0.01, "output_steps": 2}}


def test_incompatible_v0_reported_without_noise():
    _, msgs = run_model(_model(b2extra={"v0_mm_s": [0, 0, 1000]}))
    note = [m for m in msgs if m.startswith("构件“b2”给的初速度与运动副不相容")]
    assert note, msgs
    assert "质心速度 (0, 0, 0) mm/s" in note[0]
    assert "e-1" not in note[0]


def test_filled_joint_speed_reported():
    data, msgs = run_model(_model(j1extra={"initial_speed": -30.0}))
    s1, s2 = data["joints"]["j1"]["initial_speed"], data["joints"]["j2"]["initial_speed"]
    assert s1["given"] and abs(s1["value"] + 30.0) < 1e-9 and s1["unit"] == "°/s"
    assert not s2["given"] and abs(s2["value"]) > 1.0
    note = [m for m in msgs if m.startswith("没写初速度的运动副")]
    assert note and "j2 " in note[0], msgs
    assert not re.search(r"[一-鿿]", t_block("\n".join(msgs), "en"))


def test_no_note_without_given_speeds():
    data, msgs = run_model(_model())
    assert not [m for m in msgs if m.startswith("没写初速度的运动副")]
    assert data["joints"]["j2"]["initial_speed"]["value"] == 0.0
