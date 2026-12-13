"""ADR-0238：HHT 改成广义 α 的加速度平均形式（Chung–Hulbert，α_m = 0、α_f = −α；Arnold–Brüls 2007 证明约束系统二阶），
动力学方程在每步终点精确成立，不再把 α 加权的力历史带到下一步——原来的力平均形式（Negrut）在欧拉参数坐标里对转得快、主惯量不等的零件
只有一阶（ADR-0233：平缝机起动动能多 12 %）。标准题（解析解）：主惯量 1e-3 / 5e-3 / 5e-3 kg·m² 的零件绕 x 轴转动副，恒力矩 10 N·m
从静止加速 0.03 s：ω = T·t / I_xx = 300 rad/s。不联网、不调用 LLM。"""

from __future__ import annotations

import math

from analysis.mbd.dae import run as R
from tests.verification import record

T, IXX, END = 10.0, 1e-3, 0.03


def _model(integ, iyy=5e-3, **an):
    a = {"type": "dynamic", "end_time_s": END, "output_steps": 30, "integrator": integ}
    a.update(an)
    return {"format": "mbd-model/1", "name": "主惯量不等的转子", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "b", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": IXX, "iyy": iyy, "izz": iyy}}],
            "joints": [{"id": "R", "type": "revolute", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [1, 0, 0]}],
            "forces": [{"id": "T", "type": "torque", "body": "b", "frame": "ground", "tx_n_m": T, "ty_n_m": 0, "tz_n_m": 0}],
            "measures": [{"id": "w", "type": "joint_speed", "joint": "R"}], "analysis": a}


def _err(m):
    data, msgs = R.run_model(m)
    return abs(math.radians(data["measures"]["w"]["values"][-1]) / (T * END / IXX) - 1), msgs


def test_dop853_is_accurate_on_unequal_inertia_spin():
    e, _ = _err(_model("DOP853"))
    assert e < 1e-6


def test_hht_default_alpha_accurate_on_unequal_inertia_spin():
    e_def, msgs = _err(_model("HHT"))
    e_tight, _ = _err(_model("HHT", rtol=1e-8))
    e_iso, _ = _err(_model("HHT", iyy=IXX))
    want = T * END / IXX
    record(("主惯量不等的转子 0.03 s 角速度（HHT 缺省 α，rtol 1e-8）", "Unequal-inertia rotor speed at 0.03 s (HHT default alpha, rtol 1e-8)"),
           want * (1 + e_tight), want, tol=3e-5, unit="rad/s", formula="ω = T·t / I_xx")
    assert e_def < 5e-4 and e_tight < 3e-5          # 原力平均形式：5e-3、1.2e-3
    assert e_def < 3 * max(e_iso, 1e-6)             # 与主惯量相等时同一量级（原来大 20 倍）
    assert not any("一阶精度" in m for m in msgs)


def test_negative_alpha_matches_trapezoid_at_fixed_small_steps():
    e_hht, _ = _err(_model("HHT", max_step_s=2e-5, rtol=1e-9, atol=1e-12))
    e_trap, _ = _err(_model("HHT", max_step_s=2e-5, rtol=1e-9, atol=1e-12, hht_alpha=0.0))
    assert e_hht < 1e-5 and e_hht < 2 * e_trap + 1e-6


def test_default_alpha_is_second_order_on_unequal_inertia_spin():
    """固定步长（容差放松，步长由 max_step 定）：步长减半误差降到约 1/4。"""
    e1, _ = _err(_model("HHT", max_step_s=5e-4, rtol=1e-3, atol=1e-3))
    e2, _ = _err(_model("HHT", max_step_s=2.5e-4, rtol=1e-3, atol=1e-3))
    assert e1 / e2 > 3.0                            # 实测 3.9（原力平均形式约 2，一阶）
