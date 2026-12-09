"""ADR-0204：力、力矩的参考零件 ref_body 进 mbd-model/1；写了 ref_body 就不能再写 frame: body"""

from __future__ import annotations

import pytest

from kb.validation import errors


def _model(force):
    return {"format": "mbd-model/1", "name": "ref", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "disk", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}},
                       {"id": "slider", "mass_kg": 0.1, "cm_mm": [50, 0, 0], "inertia_kg_m2": {"ixx": 1e-5, "iyy": 1e-5, "izz": 1e-5}}],
            "joints": [], "forces": [force], "analysis": {"type": "dynamic", "end_time_s": 0.1, "output_steps": 10}}


@pytest.mark.parametrize("f", [
    {"id": "F", "type": "force", "body": "slider", "point_mm": [50, 0, 0], "ref_body": "disk", "fx_n": 1.0},
    {"id": "F", "type": "force", "body": "slider", "point_mm": [50, 0, 0], "ref_body": "ground", "frame": "ground", "fx_n": 1.0},
    {"id": "T", "type": "torque", "body": "slider", "ref_body": "disk", "tz_n_m": "0.1*time"},
])
def test_ref_body_is_valid(f):
    assert not errors("mbd-model.schema.json", _model(f))


@pytest.mark.parametrize("f", [
    {"id": "F", "type": "force", "body": "slider", "point_mm": [50, 0, 0], "ref_body": "disk", "frame": "body", "fx_n": 1.0},
    {"id": "T", "type": "torque", "body": "slider", "ref_body": "disk", "frame": "body", "tz_n_m": 1.0},
    {"id": "F", "type": "force", "body": "slider", "point_mm": [50, 0, 0], "ref_body": "1disk", "fx_n": 1.0},
    {"id": "S", "type": "spring_damper", "body_i": "disk", "point_i_mm": [0, 0, 0], "body_j": "slider",
     "point_j_mm": [50, 0, 0], "stiffness_n_per_mm": 1.0, "ref_body": "disk"},
])
def test_ref_body_rejected_with_frame_body_or_bad_id_or_other_types(f):
    assert errors("mbd-model.schema.json", _model(f))
