"""ADR-0195：基本副 orientation（方向一致）进 mbd-model/1：不要轴，只要两个构件和一个点"""

from __future__ import annotations

from kb.validation import errors


def _model(joint):
    return {"format": "mbd-model/1", "name": "orientation", "gravity_mm_s2": [0, 0, -9810],
            "bodies": [{"id": "block", "mass_kg": 1.0, "cm_mm": [0, 0, 0],
                        "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}}],
            "joints": [joint], "analysis": {"type": "kinematic", "end_time_s": 0.1, "output_steps": 10}}


def test_orientation_needs_no_axis():
    j = {"id": "o", "type": "orientation", "body_i": "ground", "body_j": "block", "point_mm": [0, 0, 0]}
    assert not errors("mbd-model.schema.json", _model(j))


def test_orientation_still_needs_a_point():
    j = {"id": "o", "type": "orientation", "body_i": "ground", "body_j": "block"}
    assert errors("mbd-model.schema.json", _model(j))


def test_unknown_joint_type_is_still_rejected():
    j = {"id": "o", "type": "orientations", "body_i": "ground", "body_j": "block", "point_mm": [0, 0, 0]}
    assert errors("mbd-model.schema.json", _model(j))
