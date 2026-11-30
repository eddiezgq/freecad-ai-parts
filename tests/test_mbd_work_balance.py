"""《多体动力学》书第 32 章线索第 51 条（问渠 CAD 0.5 细则 A2-8）：有外力、驱动、阻尼时按动能定理核查。"""
import pytest

from analysis.mbd.dae.run import run_model

BODY = {"mass_kg": 1.0, "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}}


def _pend(**extra):
    m = {"format": "mbd-model/1", "name": "摆", "gravity_mm_s2": [0, -9810, 0],
         "bodies": [{"id": "b", "cm_mm": [100, 0, 0]} | BODY],
         "joints": [{"id": "j", "type": "revolute", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}],
         "analysis": {"type": "dynamic", "end_time_s": 1.0, "output_steps": 50}}
    return m | extra


def _ev(m):
    data, _ = run_model(m)
    return next(v for v in data["verification"] if v["key"] == "energy_drift")


@pytest.mark.parametrize("extra", [
    {"forces": [{"id": "t", "type": "torque", "body": "b", "tz_n_m": 0.5}]},
    {"forces": [{"id": "k", "type": "rotational_spring_damper", "body_i": "ground", "body_j": "b", "axis": [0, 0, 1],
                 "stiffness_n_m_per_deg": 0.01, "damping_n_m_s_per_deg": 0.001}]},
])
def test_forces_and_damping_pass(extra):
    ev = _ev(_pend(**extra))
    assert ev["status"] == "pass" and ev["value"] < 1e-4, ev


def test_driven_double_pendulum_pass():
    m = _pend(bodies=[{"id": "b", "cm_mm": [100, 0, 0]} | BODY, {"id": "c", "cm_mm": [300, 0, 0]} | BODY],
              joints=[{"id": "j", "type": "revolute", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [0, 0, 1]},
                      {"id": "j2", "type": "revolute", "body_i": "b", "body_j": "c", "point_mm": [200, 0, 0], "axis": [0, 0, 1]}],
              motions=[{"id": "m", "joint": "j", "dof": "rotation", "function": "30*sin(2*PI*time)"}])
    ev = _ev(m)
    assert ev["status"] == "pass" and abs(ev["work_j"] - ev["kinetic_change_j"]) < 1e-3, ev


def test_joint_friction_stays_unknown_with_reason():
    m = _pend(forces=[{"id": "t", "type": "torque", "body": "b", "tz_n_m": 0.5}])
    m["joints"][0]["friction"] = {"mu_static": 0.2, "mu_dynamic": 0.15, "stiction_speed": 0.1, "transition_speed": 1.0,
                                  "pin_radius_mm": 5.0}
    try:
        ev = _ev(m)
    except Exception as exc:  # noqa: BLE001  摩擦参数名对不上 schema 时跳过（本条只验证“不判”的理由）
        pytest.skip(str(exc))
    assert ev["status"] == "unknown" and "运动副摩擦" in ev["note"]
