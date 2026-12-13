"""ADR-0233：HHT α < 0（缺省 −0.1）对转得快、三个主惯量不等的零件只有一阶精度。标准题（解析解）：主惯量 1e-3 / 5e-3 / 5e-3 kg·m²
的零件绕 x 轴转动副，恒力矩 10 N·m 从静止加速 0.03 s：ω = T·t / I_xx = 300 rad/s。DOP853 相对差 < 1e-6；HHT 缺省 α 误差 > 1e-3
（问题钉住，不弱化；根治后改期望由人决定）并给出提示；主惯量相等的零件不提示。平缝机整机验证（wenquest-cad 细则-0.7.6 第十五节）查出。
不联网、不调用 LLM。"""

from __future__ import annotations

import math

from analysis.mbd.dae import run as R
from tests.verification import record

T, IXX, END = 10.0, 1e-3, 0.03


def _model(integ, iyy=5e-3):
    return {"format": "mbd-model/1", "name": "主惯量不等的转子", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "b", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": IXX, "iyy": iyy, "izz": iyy}}],
            "joints": [{"id": "R", "type": "revolute", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [1, 0, 0]}],
            "forces": [{"id": "T", "type": "torque", "body": "b", "frame": "ground", "tx_n_m": T, "ty_n_m": 0, "tz_n_m": 0}],
            "measures": [{"id": "w", "type": "joint_speed", "joint": "R"}],
            "analysis": {"type": "dynamic", "end_time_s": END, "output_steps": 30, "integrator": integ}}


def _err(data):
    return abs(math.radians(data["measures"]["w"]["values"][-1]) / (T * END / IXX) - 1)


def test_dop853_is_accurate_on_unequal_inertia_spin():
    data, msgs = R.run_model(_model("DOP853"))
    want = T * END / IXX
    record(("主惯量不等的转子 0.03 s 角速度（DOP853）", "Unequal-inertia rotor speed at 0.03 s (DOP853)"),
           want * (1 + _err(data)), want, tol=1e-6, unit="rad/s", formula="ω = T·t / I_xx")
    assert _err(data) < 1e-6
    assert not any("ADR-0233" in m for m in msgs)


def test_hht_default_alpha_first_order_error_is_flagged():
    data, msgs = R.run_model(_model("HHT"))
    assert _err(data) > 1e-3                         # 已知误差（ADR-0233），根治前钉住
    assert any("ADR-0233" in m and "DOP853" in m for m in msgs)


def test_equal_inertia_not_flagged():
    data, msgs = R.run_model(_model("HHT", iyy=IXX))
    assert _err(data) < 5e-4                         # 主惯量相等：缺省容差下 2.5e-4（不等时 5e-3，大 20 倍）
    assert not any("ADR-0233" in m for m in msgs)
