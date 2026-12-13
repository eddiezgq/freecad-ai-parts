"""齿轮啮合刚度进界面（wenquest-cad 细则-0.7.6 第十四节 1，对标 Adams Machinery 齿轮啮合刚度）：传动比约束换成弹性啮合力。

标准题（手算）：定轴外啮合直齿轮，模数 2 mm，A 节圆半径 50 mm（50 齿）、B 100 mm（100 齿），压力角 20°，A 锁住，
B 上力矩 20 N·m，常值啮合刚度 k = 4e5 N/mm：沿啮合线法向力 F = T / r_b2，变形 δ = F / k，
B 的转角 Δθ = δ / r_b2 = T / (k·r_b2²)。ISO 6336-1 估算：k₁ = 14 N/(mm·μm) × 齿宽。
"""

from __future__ import annotations

import copy
import math

import pytest

from analysis.mbd import assembly as A
from analysis.mbd.dae import run as R

RA_MM, RB_MM, MOD, T = 50.0, 100.0, 2.0, 20.0
K = 4.0e5


def _model():
    body = {"mass_kg": 1.0, "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-2}}
    return {"format": "mbd-model/1", "name": "gears", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "A", "cm_mm": [0, 0, 0], **body}, {"id": "B", "cm_mm": [150, 0, 0], **body}],
            "joints": [{"id": "RA", "type": "revolute", "body_i": "ground", "body_j": "A", "point_mm": [0, 0, 0], "axis": [0, 0, 1]},
                       {"id": "RB", "type": "revolute", "body_i": "ground", "body_j": "B", "point_mm": [150, 0, 0], "axis": [0, 0, 1]}],
            "couplers": [{"id": "G1", "joint_i": "RA", "joint_j": "RB", "ratio": -0.5}],
            "motions": [{"id": "lock", "joint": "RA", "dof": "rotation", "function": "0"}],
            "forces": [{"id": "load", "type": "torque", "body": "B", "tz_n_m": T}],
            "measures": [{"id": "angle_RB", "type": "joint_angle", "joint": "RB"}],
            "analysis": {"type": "static"}}


def _meshes():
    return [{"coupler": "G1", "name": "G1", "joint_a": "RA", "joint_b": "RB", "sigma_a": 1.0, "sigma_b": 1.0, "ratio": -0.5,
             "r_a_mm": RA_MM, "r_b_mm": RB_MM, "center_a_mm": [0, 0, 0], "center_b_mm": [150, 0, 0], "axis": [0, 0, 1],
             "internal": False, "fixed_axes": True}]


def test_iso6336_estimate():
    est = A.gear_mesh_estimate(2.0, 20.0, 20, 40)
    assert est["single_tooth_n_per_mm"] == pytest.approx(2.8e5)
    assert est["contact_ratio"] == pytest.approx(1.635185963571461, abs=1e-12)       # 与 test_mbd_gear_mesh_tv 同一齿轮
    assert est["mesh_n_per_mm"] == pytest.approx(2.8e5 * (0.75 * 1.635185963571461 + 0.25))
    assert "ISO 6336" in est["source"]


def test_coupler_replaced_and_static_deflection_matches_hand_calc():
    model, meshes = _model(), _meshes()
    probs = A.apply_gear_meshes(model, meshes, {"G1": {"mesh": {"module_mm": MOD, "law": "constant", "stiffness_n_per_mm": K}}})
    assert probs == []
    assert "couplers" not in model and meshes == []
    g = next(f for f in model["forces"] if f["type"] == "gear_mesh")
    assert (g["id"], g["teeth_i"], g["teeth_j"], g["pressure_angle_deg"]) == ("G1", 50, 100, 20.0)
    data, _ = R.run_model(model)
    ang = data["measures"]["angle_RB"]["values"][0]
    rb2 = RB_MM * math.cos(math.radians(20)) / 1000
    want = -math.degrees(T / (K * 1000 * rb2 ** 2))            # 只比大小（方向按右手定则）
    assert abs(ang) == pytest.approx(abs(want), rel=1e-6)
    assert data["contacts"]["G1"]["normal_force_n"][0] == pytest.approx(T / rb2, rel=1e-6)


@pytest.mark.parametrize("settings,frag", [
    ({"G1": {"mesh": {"module_mm": 3.0, "stiffness_n_per_mm": K}}}, "整数倍"),
    ({"G1": {"mesh": {"module_mm": MOD, "stiffness_n_per_mm": K}, "efficiency": 0.98}}, "效率"),
    ({"G1": {"mesh": {"module_mm": 25.0, "stiffness_n_per_mm": K}}}, "太少"),
])
def test_problems_keep_coupler(settings, frag):
    model, meshes = _model(), _meshes()
    probs = A.apply_gear_meshes(model, meshes, settings)
    assert len(probs) == 1 and frag in probs[0]
    assert model["couplers"][0]["id"] == "G1" and len(meshes) == 1


def test_belt_or_internal_rejected():
    model, meshes = _model(), _meshes()
    meshes[0]["internal"] = True
    assert "外啮合" in A.apply_gear_meshes(model, meshes, {"G1": {"mesh": {"module_mm": MOD, "stiffness_n_per_mm": K}}})[0]
    model = _model()
    assert "外啮合" in A.apply_gear_meshes(model, [], {"G1": {"mesh": {"module_mm": MOD, "stiffness_n_per_mm": K}}})[0]


def test_time_varying_damping_backlash_written():
    model = _model()
    A.apply_gear_meshes(model, _meshes(), {"G1": {"mesh": {"module_mm": MOD, "law": "time_varying", "stiffness_n_per_mm": 2.8e5,
                                                           "damping_n_s_per_mm": 0.5, "backlash_mm": 0.02, "source": "ISO"}}},
                        {"G1": 25.0})
    g = model["forces"][-1]
    assert g["single_tooth_stiffness_n_per_mm"] == 2.8e5 and "mesh_stiffness_n_per_mm" not in g
    assert (g["damping_n_s_per_mm"], g["backlash_mm"], g["pressure_angle_deg"]) == (0.5, 0.02, 25.0)
    assert "ISO" in g["source"]
    m2 = copy.deepcopy(model)
    from kb.validation import errors
    assert not errors("mbd-model.schema.json", m2)
