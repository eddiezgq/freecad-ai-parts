"""ADR-0198：恒速副 constant_velocity 进 mbd-model/1：要交点和两根轴（同万向副）"""

from __future__ import annotations

from kb.validation import errors


def _model(joint):
    return {"format": "mbd-model/1", "name": "cv", "gravity_mm_s2": [0, 0, -9810],
            "bodies": [{"id": "shaft", "mass_kg": 1.0, "cm_mm": [0, 0, 0],
                        "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}}],
            "joints": [joint], "analysis": {"type": "kinematic", "end_time_s": 0.1, "output_steps": 10}}


def test_constant_velocity_with_two_axes_is_valid():
    j = {"id": "cv", "type": "constant_velocity", "body_i": "ground", "body_j": "shaft", "point_mm": [0, 0, 0],
         "axis_i": [1, 0, 0], "axis_j": [0.866, 0.5, 0]}
    assert not errors("mbd-model.schema.json", _model(j))


def test_constant_velocity_needs_both_axes():
    j = {"id": "cv", "type": "constant_velocity", "body_i": "ground", "body_j": "shaft", "point_mm": [0, 0, 0],
         "axis_i": [1, 0, 0]}
    assert errors("mbd-model.schema.json", _model(j))


def test_unknown_joint_type_is_still_rejected():
    j = {"id": "cv", "type": "constant_velocity_joint", "body_i": "ground", "body_j": "shaft", "point_mm": [0, 0, 0],
         "axis_i": [1, 0, 0], "axis_j": [1, 0, 0]}
    assert errors("mbd-model.schema.json", _model(j))
