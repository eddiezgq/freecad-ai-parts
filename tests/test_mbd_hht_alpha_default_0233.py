"""ADR-0233：HHT 没填 α 时用 0。标准题（解析解）：主惯量不等的零件（I_xx = 1e-3、I_yy = I_zz = 5e-3 kg·m²）绕 x 轴转动副，
恒力矩 10 N·m 从静止加速 0.03 s：ω = T·t / I_xx = 300 rad/s。缺省（α = 0）缺省容差下相对差 < 5e-4、rtol 1e-8 时 < 3e-5
（随容差收敛）；α = −0.1 同容差下误差大一个量级以上、收紧容差也只减到 1e-3（一阶，记录，不弱化），
并且结果说明提示负 α 的误差。平缝机整机验证（wenquest-cad 细则-0.7.6 第十五节）查出。不联网、不调用 LLM。"""

from __future__ import annotations

import math

from analysis.mbd.dae import run as R
from tests.verification import record

T, IXX, END = 10.0, 1e-3, 0.03


def _model(alpha=None, rtol=None):
    an = {"type": "dynamic", "end_time_s": END, "output_steps": 30, "integrator": "HHT"}
    if rtol is not None:
        an["rtol"] = rtol
    if alpha is not None:
        an["hht_alpha"] = alpha
    return {"format": "mbd-model/1", "name": "主惯量不等的转子", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "b", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": IXX, "iyy": 5e-3, "izz": 5e-3}}],
            "joints": [{"id": "R", "type": "revolute", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [1, 0, 0]}],
            "forces": [{"id": "T", "type": "torque", "body": "b", "frame": "ground", "tx_n_m": T, "ty_n_m": 0, "tz_n_m": 0}],
            "measures": [{"id": "w", "type": "joint_speed", "joint": "R"}], "analysis": an}


def _w(data):
    return math.radians(data["measures"]["w"]["values"][-1])


def test_default_alpha_zero_is_accurate_on_unequal_inertia_spin():
    want = T * END / IXX
    data, msgs = R.run_model(_model())
    e_def = abs(_w(data) / want - 1)
    e_tight = abs(_w(R.run_model(_model(rtol=1e-8))[0]) / want - 1)
    record(("HHT 缺省 α：主惯量不等的转子 0.03 s 角速度（rtol 1e-8）", "HHT default alpha: unequal-inertia rotor speed at 0.03 s (rtol 1e-8)"),
           want * (1 + e_tight), want, tol=3e-5, unit="rad/s", formula="ω = T·t / I_xx")
    assert e_def < 5e-4 and e_tight < 3e-5
    assert not any("ADR-0233" in m for m in msgs)


def test_negative_alpha_still_first_order_and_warned():
    want = T * END / IXX
    e0 = abs(_w(R.run_model(_model())[0]) / want - 1)
    data, msgs = R.run_model(_model(-0.1))
    e1 = abs(_w(data) / want - 1)
    e1_tight = abs(_w(R.run_model(_model(-0.1, rtol=1e-8))[0]) / want - 1)
    assert e1 > 10 * e0 and e1_tight > 1e-4      # 问题仍在（根治另议）：记下来，别让人以为负 α 也准
    assert any("ADR-0233" in m for m in msgs)
