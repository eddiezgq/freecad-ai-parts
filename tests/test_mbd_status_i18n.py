"""装配体多体动力学面板状态区：几条消息换行拼起来后，英文界面逐行翻、不夹中文
（2026-11-29 Eddie 本机 0.4.1-beta：“Controller pd 没计计算延迟（…）”——整段对不上表退成逐词替换）。不联网、不调用 LLM。"""

from __future__ import annotations

from analysis.mbd.dae.run import run_model
from assist.i18n import has_cjk, t_block


def test_status_block_with_controller_message_translates_line_by_line():
    J = 0.05
    model = {"format": "mbd-model/1", "name": "table", "gravity_mm_s2": [0, 0, 0],
             "bodies": [{"id": "b", "mass_kg": 2, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 0.01, "iyy": 0.01, "izz": J}}],
             "joints": [{"id": "r", "type": "revolute", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}],
             "forces": [{"id": "m", "type": "actuator", "joint": "r"}],
             "measures": [{"id": "th", "type": "joint_angle", "joint": "r"}, {"id": "w", "type": "joint_speed", "joint": "r"}],
             "controllers": [{"id": "pd", "type": "pid", "sensor": "th", "rate_sensor": "w", "setpoint": "10", "actuator": "m",
                              "kp": 0.5, "kd": 0.05}],
             "analysis": {"type": "dynamic", "end_time_s": 0.02, "output_steps": 4}}
    _data, msgs = run_model(model)
    assert any("没计计算延迟" in m for m in msgs)
    status = "\n".join(["算完。", *msgs, "可以播放动画、换曲线看。"])       # 与面板 _done 的拼法一致
    en = t_block(status, "en")
    assert not has_cjk(en), en
