"""齿轮啮合的时变刚度（单 / 双齿交替）与传动误差（ADR-0138，《多体动力学》书第 23 章线索第 34 条）。不联网、不调用 LLM。

参考（书 mini-mbd/ch23_cam_gear 的 GearPair）：直齿 m 2 mm、z 20 / 40、α 20°、齿宽 20 mm、钢；单齿刚度
k₁ = 14 N/(mm·μm) × 20 mm = 2.8e5 N/mm；标准齿高时重合度 ε = 1.635186。
- 静态：一个基节内 ξ < ε − 1 两对齿（2k₁），其余一对齿（k₁），传动误差峰峰 = F/k₁ − F/(2k₁) = F/(2k₁)。
- 动态：小齿轮给定匀速，大齿轮自由带负载；沿啮合线是单自由度 m_e ẍ + c ẋ + k(ξ(t)) x = F，m_e = I₂ / r_b2²，
  同参数用 scipy 积分作对照。
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from scipy.integrate import solve_ivp

from analysis.mbd.dae import model as M
from analysis.mbd.dae import run as R
from tests.verification import record

MOD, Z1, Z2, ALPHA = 2.0, 20, 40, math.radians(20.0)
B, RHO = 0.020, 7850.0
K1 = 14e9 * B                                         # N/m
R1, R2 = MOD * Z1 / 2000, MOD * Z2 / 2000             # m
RB1, RB2, PB = R1 * math.cos(ALPHA), R2 * math.cos(ALPHA), math.pi * MOD / 1000 * math.cos(ALPHA)
I1 = 0.5 * RHO * math.pi * R1 ** 2 * B * R1 ** 2
I2 = 0.5 * RHO * math.pi * R2 ** 2 * B * R2 ** 2
EPS = (math.sqrt((R1 + MOD / 1000) ** 2 - RB1 ** 2) + math.sqrt((R2 + MOD / 1000) ** 2 - RB2 ** 2)
       - (R1 + R2) * math.sin(ALPHA)) / PB
ME = I2 / RB2 ** 2
KM = EPS * K1
C = 2 * 0.05 * math.sqrt(KM * ME)
FN = math.sqrt(KM / ME) / (2 * math.pi)
T2 = 100.0
F = T2 / RB2


def gears(fm=None, end=None, steps=10, stiffness="tv", **mesh_kw):
    w1 = 360 * fm / Z1 if fm else 0.0
    mesh = {"id": "mesh", "type": "gear_mesh", "joint_i": "j1", "joint_j": "j2", "module_mm": MOD, "teeth_i": Z1, "teeth_j": Z2,
            "pressure_angle_deg": 20.0, "damping_n_s_per_mm": C / 1000, **mesh_kw}
    if stiffness in ("tv", "both"):
        mesh["single_tooth_stiffness_n_per_mm"] = K1 / 1000
    if stiffness in ("const", "both"):
        mesh["mesh_stiffness_n_per_mm"] = KM / 1000
    g2 = {"id": "g2", "mass_kg": 1.0, "cm_mm": [(R1 + R2) * 1000, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": I2}}
    if fm:
        g2["w0_deg_s"] = [0, 0, -w1 * Z1 / Z2]
    return {"format": "mbd-model/1", "name": "直齿啮合", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "g1", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": I1}}, g2],
            "joints": [{"id": "j1", "type": "revolute", "body_i": "ground", "body_j": "g1", "point_mm": [0, 0, 0], "axis": [0, 0, 1]},
                       {"id": "j2", "type": "revolute", "body_i": "ground", "body_j": "g2", "point_mm": [(R1 + R2) * 1000, 0, 0],
                        "axis": [0, 0, 1]}],
            "motions": [{"id": "m1", "joint": "j1", "dof": "rotation", "function": f"{w1!r}*time" if fm else "0"}],
            "forces": [mesh, {"id": "load", "type": "torque", "body": "g2", "tz_n_m": T2}],
            "analysis": {"type": "dynamic", "end_time_s": end, "output_steps": steps, "rtol": 1e-9, "atol": 1e-12} if fm
            else {"type": "static"}}


def test_static_transmission_error_steps_by_f_over_2k1():
    out = {}
    for xi in (0.3, 0.8):                             # 0.3 在双齿区（ε − 1 = 0.635），0.8 在单齿区
        data, _ = R.run_model(gears(mesh_phase=xi))
        c = data["contacts"]["mesh"]
        out[xi] = (c["transmission_error_um"][0], c["teeth_in_contact"][0])
        assert c["contact_ratio"] == pytest.approx(1.635185963571461, abs=1e-12)
        assert c["contact_ratio_source"] == "standard_addendum"
    pp = out[0.8][0] - out[0.3][0]
    record(("直齿静态传动误差峰峰", "spur-gear static transmission error peak-to-peak"), pp, F / (2 * K1) * 1e6, tol=1e-9,
           unit="μm", formula="F/k₁ − F/(2k₁) = F/(2k₁)")
    assert pp == pytest.approx(F / (2 * K1) * 1e6, rel=1e-9)
    assert (out[0.3][1], out[0.8][1]) == (2, 1)


def ref(fm, T, n):
    def kf(t):
        return 2 * K1 if (fm * t) % 1 < EPS - 1 else K1

    sol = solve_ivp(lambda t, y: [y[1], (F - kf(t) * y[0] - C * y[1]) / ME], (0, T), [0, 0], t_eval=np.linspace(0, T, n + 1),
                    method="LSODA", rtol=1e-9, atol=1e-15, max_step=1 / fm / 200)
    assert sol.status == 0
    return sol.y[0] * 1e6


def test_dynamic_transmission_error_matches_single_dof_mesh_model():
    fm = 0.5 * FN
    T = 3 / fm
    data, msgs = R.run_model(gears(fm, T, 60))
    c = data["contacts"]["mesh"]
    te = np.asarray(c["transmission_error_um"])          # 符号与单自由度模型一致（负值是背面齿接触）
    rx = ref(fm, T, 60)
    err = float(np.max(np.abs(te - rx)) / np.ptp(rx))
    record(("0.5 f_n 下动态传动误差与单自由度啮合模型的最大差（相对峰峰）", "dynamic TE at 0.5 f_n vs single-DOF mesh model"),
           err, 0.0, tol=0.01, rel=False, formula="m_e ẍ + c ẋ + k(ξ)x = F，k₁ / 2k₁ 矩形波")
    assert err < 0.01
    assert c["mesh_frequency_hz"] == pytest.approx(fm, rel=1e-9)
    assert set(c["teeth_in_contact"]) <= {0, 1, 2} and 2 in c["teeth_in_contact"]   # 0：阻尼力抵掉弹性力的瞬间齿面分开
    assert not any("用常值刚度" in m for m in msgs)
    # 常值刚度（平均 εk₁）对照：没有啮合激励，同一时段的波动只剩初始瞬态，并提示
    d0, m0 = R.run_model(gears(fm, T, 60, stiffness="const"))
    assert any("齿轮啮合 mesh 用常值刚度" in m for m in m0)
    assert "teeth_in_contact" not in d0["contacts"]["mesh"]


def test_given_contact_ratio_is_used():
    data, _ = R.run_model(gears(mesh_phase=0.5, contact_ratio=1.4))
    c = data["contacts"]["mesh"]
    assert c["contact_ratio"] == 1.4 and c["contact_ratio_source"] == "given"
    assert c["teeth_in_contact"][0] == 1                 # 0.5 > ε − 1 = 0.4：单齿


def test_both_stiffnesses_is_an_error():
    with pytest.raises(M.ModelError, match="schema"):          # schema 的 oneOf 先拦下（模型代码另有同样的检查）
        R.run_model(gears(stiffness="both"))
