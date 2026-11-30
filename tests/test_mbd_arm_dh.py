"""按 DH / POE 描述的串联臂（问渠 CAD 0.6 细则第 6 项；《多体动力学》书第 40 章线索第 42 条）。

书里的 UR 类 6R（标准 DH）：d = 0.15、0、0、0.13、0.10、0.10 m，a₂ = −0.425、a₃ = −0.39 m，α = 90°、0、0、90°、−90°、0；
构件 3.7 / 8.4 / 2.3 / 1.2 / 1.2 / 0.25 kg + 3 kg 负载。零位工具点 (−0.815, −0.230, 0.050) m。
重力矩与独立写的静力递推（各杆质心的重力对关节轴取矩，不经过 MuJoCo）一致；改进 DH、POE 写同一台臂，结果相同。
"""

from __future__ import annotations

import math

import mujoco
import numpy as np
import pytest

import analysis
from analysis.mbd import arm_dh as A

D = [150, 0, 0, 130, 100, 100]
AA = [0, -425, -390, 0, 0, 0]
AL = [90, 0, 0, 90, -90, 0]
M = [3.7, 8.4, 2.3, 1.2, 1.2, 0.25]
COM = [[0, -20, 0], [212.5, 0, 50], [195, 0, 10], [0, -10, 0], [0, 10, 0], [0, 0, -20]]    # 各杆系里（设定值，测试用）
INERT = {"ixx": 0.01, "iyy": 0.02, "izz": 0.015, "ixy": 0.001}


def ur(**kw):
    return {"kind": "arm",
            "dh": {"convention": "standard", "rows": [{"a_mm": a, "alpha_deg": al, "d_mm": d} for a, al, d in zip(AA, AL, D, strict=True)]},
            "links": [{"mass_kg": m, "com_mm": c, "inertia_kg_m2": INERT} for m, c in zip(M, COM, strict=True)],
            "payload": {"mass_kg": 3.0, "com_mm": [0, 0, 40]}, **kw}


def test_zero_pose_tool_point_matches_the_book():
    assert A.fk_tool(ur(), np.zeros(6)) == pytest.approx([-0.815, -0.230, 0.050], abs=1e-12)
    model = mujoco.MjModel.from_xml_string(A.mjcf(ur()))
    data = mujoco.MjData(model)
    mujoco.mj_kinematics(model, data)
    assert data.site_xpos[0] == pytest.approx([-0.815, -0.230, 0.050], abs=1e-12)


def _frames_standard(q):
    """独立的标准 DH：各系的位姿"""
    T, out = np.eye(4), []
    for a, al, d, qi in zip(AA, AL, D, q, strict=True):
        ct, st, ca, sa = math.cos(qi), math.sin(qi), math.cos(math.radians(al)), math.sin(math.radians(al))
        T = T @ np.array([[ct, -st * ca, st * sa, a / 1000 * ct], [st, ct * ca, -ct * sa, a / 1000 * st],
                          [0, sa, ca, d / 1000], [0, 0, 0, 1]])
        out.append(T.copy())
    return out


def gravity_torque(q):
    """τ_i = Σ_{杆 k ≥ i} (z_{i−1} × (c_k − o_{i−1})) · m_k g（静止时关节 i 要出的力矩，正向绕 z_{i−1}）"""
    fr = _frames_standard(q)
    prev = [np.eye(4), *fr[:-1]]
    pts = [(m, (fr[k] @ np.append(np.asarray(COM[k]) / 1000, 1))[:3]) for k, m in enumerate(M)]
    pts.append((3.0, (fr[-1] @ np.array([0, 0, 0.040, 1]))[:3]))
    g = np.array([0, 0, -9.81])
    tau = []
    for i in range(6):
        z, o = prev[i][:3, 2], prev[i][:3, 3]
        owned = pts[i:6] + [pts[6]]
        tau.append(-sum(np.cross(z, c - o) @ (m * g) for m, c in owned))
    return np.array(tau)


@pytest.mark.parametrize("q_deg", [[0, 0, 0, 0, 0, 0], [0, -60, 80, -110, 90, 0], [30, -90, 45, 20, -60, 15]])
def test_gravity_torque_matches_independent_statics(q_deg):
    q = np.radians(q_deg)
    model = mujoco.MjModel.from_xml_string(A.mjcf(ur()))
    data = mujoco.MjData(model)
    data.qpos[:] = q
    mujoco.mj_forward(model, data)
    assert data.qfrc_bias[:6] == pytest.approx(gravity_torque(q), abs=1e-9)


def test_modified_dh_and_poe_describe_the_same_arm():
    q = np.radians([30, -90, 45, 20, -60, 15])
    p_std = A.fk_tool(ur(), q)
    # POE：零位时各关节轴（基座系）由标准 DH 的零位求出
    fr0 = [np.eye(4), *_frames_standard(np.zeros(6))[:-1]]
    poe = {"kind": "arm", "poe": {"joints": [{"axis": T[:3, 2].tolist(), "point_mm": (T[:3, 3] * 1000).tolist()} for T in fr0]},
           "links": [{"mass_kg": m} for m in M], "tool_mm": [-815, -230, 50]}
    assert A.fk_tool(poe, q) == pytest.approx(p_std, abs=1e-12)
    A.mjcf(poe)                                                    # 生成时自带互核
    # 改进 DH（Craig）：行 i 用前一行的 a、α
    mod = {"kind": "arm", "dh": {"convention": "modified", "rows": [
        {"a_mm": ([0] + AA)[k], "alpha_deg": ([0] + AL)[k], "d_mm": D[k]} for k in range(6)]},
        "links": [{"mass_kg": m} for m in M], "tool_mm": [0, 0, 0]}
    last = _frames_standard(q)[-1]
    p_mod = A.fk_tool(mod, q)
    # 改进 DH 的系 6 在关节 6 轴上、不含最后一行的 a、α（这台臂 a₆ = 0、α₆ = 0），工具点同样是系 6 原点
    assert p_mod == pytest.approx(last[:3, 3], abs=1e-12)


def test_runs_through_analysis_and_holds_against_gravity():
    q0 = {"j1": 30, "j2": -90, "j3": 45, "j4": 20, "j5": -60, "j6": 15}
    r = analysis.run("mbd", {"model": ur(), "duration_s": 0.2, "sample_hz": 100, "initial": q0,
                             "drives": [{"joint": f"j{k}", "kind": "hold"} for k in range(1, 7)]})
    assert r["status"] == "ok", r.get("messages")
    tau = {d["joint"]: d["peak"] for d in r["data"]["drives"]}
    ref = np.abs(gravity_torque(np.radians(list(q0.values()))))
    for k in range(6):
        assert tau[f"j{k + 1}"] == pytest.approx(ref[k], rel=1e-3, abs=1e-6)


def test_bad_descriptions_are_reported():
    with pytest.raises(A.ArmDHError, match="一一对应"):
        A.mjcf(dict(ur(), links=[{"mass_kg": 1.0}]))
    with pytest.raises(A.ArmDHError, match="convention"):
        A.mjcf(dict(ur(), dh={"convention": "craig", "rows": [{"a_mm": 0}]}))
    r = analysis.run("mbd", {"model": dict(ur(), links=[{"mass_kg": 1.0}]), "duration_s": 0.1,
                             "drives": [{"joint": "j1", "kind": "hold"}]})
    assert r["status"] == "failed"
