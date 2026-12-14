"""ADR-0230：Machinery 五种力元（皮带、链、轴承、电机、绳索）进 mbd-model/1"""

from __future__ import annotations

import pytest

from kb.validation import errors

_B = {"mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}}


def _model(force):
    return {"format": "mbd-model/1", "name": "machinery", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "a", **_B}, {"id": "b", **_B}],
            "joints": [], "forces": [force], "analysis": {"type": "dynamic", "end_time_s": 0.1, "output_steps": 10}}


_OK = [
    {"id": "B1", "type": "belt", "joint_i": "Ja", "joint_j": "Jb", "radius_i_mm": 40, "radius_j_mm": 80,
     "span_stiffness_n_per_mm": 500, "preload_n": 200, "friction_coefficient": 0.3},
    {"id": "B2", "type": "belt", "joint_i": "Ja", "joint_j": "Jb", "radius_i_mm": 40, "radius_j_mm": 40,
     "span_stiffness_n_per_mm": 500, "preload_n": 0, "friction_coefficient": 0.5, "crossed": True, "damping_n_s_per_mm": 0.1},
    {"id": "C1", "type": "chain", "joint_i": "Ja", "joint_j": "Jb", "teeth_i": 11, "teeth_j": 33, "pitch_mm": 12.7,
     "span_stiffness_n_per_mm": 2e4},
    {"id": "R1", "type": "bearing", "joint": "Ja", "bearing_kind": "deep_groove", "dynamic_load_rating_n": 5050,
     "static_load_rating_n": 1970, "part": "bearing.nsk-ltd.6000"},
    {"id": "R2", "type": "bearing", "body_i": "ground", "body_j": "a", "point_mm": [0, 0, 0], "axis": [0, 0, 1],
     "bearing_kind": "deep_groove", "dynamic_load_rating_n": 5050, "radial_stiffness_n_per_mm": 3e4,
     "radial_exponent": 1.5, "axial_stiffness_n_per_mm": 1e4},
    {"id": "M1", "type": "motor", "joint": "Ja", "law": "dc", "stall_torque_n_m": 0.5, "no_load_speed_rpm": 3000},
    {"id": "M2", "type": "motor", "joint": "Ja", "law": "envelope", "peak_torque_n_m": 1.11, "max_speed_rpm": 6000,
     "ratio": 50, "efficiency": 0.8, "part": "servo_motor.yaskawa-electric-corporation.sgm7j-01a-6"},
    {"id": "M3", "type": "motor", "joint": "Ja", "law": "curve", "curve_points": [[0, 1.0], [3000, 1.0], [6000, 0.3]],
     "throttle": -0.5},
    {"id": "W1", "type": "cable", "axial_stiffness_n": 1e5,
     "points": [{"body": "ground", "point_mm": [0, 0, 1000]}, {"body": "a", "point_mm": [0, 0, 0]},
                {"body": "ground", "point_mm": [100, 0, 1000]}]},
]


@pytest.mark.parametrize("f", _OK, ids=[f["id"] for f in _OK])
def test_machinery_valid(f):
    assert not errors("mbd-model.schema.json", _model(f))


_BAD = [
    ("belt_no_mu", {**_OK[0], "friction_coefficient": None}),
    ("belt_neg_preload", {**_OK[0], "preload_n": -1}),
    ("chain_few_teeth", {**_OK[2], "teeth_i": 5}),
    ("chain_phase_1", {**_OK[2], "phase_i": 1.0}),
    ("bearing_both_modes", {**_OK[3], "body_i": "ground"}),
    ("bearing_elastic_missing_axial", {k: v for k, v in _OK[4].items() if k != "axial_stiffness_n_per_mm"}),
    ("bearing_no_C", {k: v for k, v in _OK[3].items() if k != "dynamic_load_rating_n"}),
    ("bearing_bad_kind", {**_OK[3], "bearing_kind": "magnetic"}),
    ("motor_dc_missing_stall", {k: v for k, v in _OK[5].items() if k != "stall_torque_n_m"}),
    ("motor_envelope_missing_speed", {k: v for k, v in _OK[6].items() if k != "max_speed_rpm"}),
    ("motor_curve_missing_points", {k: v for k, v in _OK[7].items() if k != "curve_points"}),
    ("motor_throttle_2", {**_OK[5], "throttle": 2}),
    ("motor_eff_0", {**_OK[6], "efficiency": 0}),
    ("cable_one_point", {**_OK[8], "points": _OK[8]["points"][:1]}),
    ("cable_no_ea", {k: v for k, v in _OK[8].items() if k != "axial_stiffness_n"}),
    ("unknown_field", {**_OK[0], "slip_mm": 1}),
]


@pytest.mark.parametrize("name,f", _BAD, ids=[n for n, _ in _BAD])
def test_machinery_rejected(name, f):
    f = {k: v for k, v in f.items() if v is not None}
    assert errors("mbd-model.schema.json", _model(f)), name
