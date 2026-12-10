"""多段仿真脚本（wenquest-cad 细则-0.7.6 第十二节 ③，ADR-0217，对标 Adams 2.4）。

① 弹簧挂钢块：第一段静平衡，伸长 m·g/k；第二段把刚度改成 4k 做动力学：绕新平衡位置 −m·g/(4k) 振动，
   振幅 3m·g/(4k)，周期 2π√(m/4k)。
② 转动副 60 rpm 驱动（运动学）到 0.5 s，第二段停用驱动做动力学（无重力、无摩擦）：角速度保持 360°/s。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae.run import run_model
from tests.test_mbd_dae import box, model, rev

M_KG, K_N_MM, G = 1.0, 2.0, 9806.65


def hanging(stages):
    m = model([{"id": "b", "mass_kg": M_KG, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1e-4, "iyy": 1e-4, "izz": 1e-4}}],
              [{"id": "S", "type": "translational", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}],
              analysis_={"type": "stages", "stages": stages, "output_steps": 400})
    m["gravity_mm_s2"] = [0, 0, -G]
    m["forces"] = [{"id": "k", "type": "spring_damper", "body_i": "ground", "point_i_mm": [0, 0, 100], "body_j": "b",
                    "point_j_mm": [0, 0, 0], "stiffness_n_per_mm": K_N_MM, "damping_n_s_per_mm": 0.0, "free_length_mm": 100.0,
                    "preload_n": 0.0}]
    return m


def test_static_then_stiffer_spring_dynamics():
    w2 = math.sqrt(4 * K_N_MM * 1000 / M_KG)
    T2 = 2 * math.pi / w2
    st = [{"type": "static"},
          {"type": "dynamic", "end_time_s": 3 * T2, "output_steps": 600, "set": [{"path": "/forces/0/stiffness_n_per_mm", "value": 4 * K_N_MM}]}]
    d, msgs = run_model(hanging(st))
    z = np.asarray(d["bodies"]["b"]["cm_mm"])[:, 2]
    t = np.asarray(d["times_s"])
    d1 = M_KG * G / 1000 / K_N_MM                       # 静伸长 mm
    assert z[0] == pytest.approx(-d1, rel=1e-9)
    assert d["stages"][0]["type"] == "static" and d["stages"][1]["t_end_s"] == pytest.approx(3 * T2)
    zeq2 = -d1 / 4
    amp = 3 * d1 / 4
    want = zeq2 - amp * np.cos(w2 * t[1:])              # 从 −d1 放手、绕 −d1/4 振动
    assert np.max(np.abs(z[1:] - want)) < 1e-6 * amp
    assert len(t) == 601                                # 静平衡 1 点 + 动力学 601 点，同一时刻的那一点去掉
    assert any("多段仿真脚本" in x for x in msgs)


def test_drive_then_coast():
    m = model([box("disk", 0.5, (0, 0, 0))], [rev("J", "ground", "disk", (0, 0, 0))],
              analysis_={"type": "stages", "output_steps": 100,
                         "stages": [{"type": "kinematic", "end_time_s": 0.5, "output_steps": 50},
                                    {"type": "dynamic", "end_time_s": 1.0, "output_steps": 50, "deactivate": ["m"]}]})
    m["gravity_mm_s2"] = [0, 0, 0]
    m["motions"] = [{"id": "m", "joint": "J", "dof": "rotation", "speed": 60}]
    d, _ = run_model(m)
    w = np.asarray(d["bodies"]["disk"]["w_deg_s"])[:, 2]
    assert len(d["times_s"]) == 101 and d["times_s"][-1] == pytest.approx(1.0)
    assert np.allclose(w, 360.0, rtol=1e-9)
    eff = np.asarray(d["motions"]["m"]["effort"], float)
    assert np.isfinite(eff[:51]).all() and np.isnan(eff[51:]).all()        # 停用后驱动力矩记 NaN


def test_stage_errors():
    from analysis.mbd.dae.model import ModelError

    with pytest.raises(ModelError, match="晚"):
        run_model(hanging([{"type": "dynamic", "end_time_s": 0.2}, {"type": "dynamic", "end_time_s": 0.1}]))
    with pytest.raises(ModelError, match="驱动不存在"):
        run_model(hanging([{"type": "static", "deactivate": ["nope"]}]))
    with pytest.raises(ModelError, match="改不了"):
        run_model(hanging([{"type": "static", "set": [{"path": "/forces/5/stiffness_n_per_mm", "value": 1}]}]))
