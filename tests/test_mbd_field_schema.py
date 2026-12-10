"""ADR-0221：场力（6×6 刚度、阻尼）的 schema 校验；求解见实现 PR 的标准题。"""

from __future__ import annotations

from kb.validation import errors
from tests.test_mbd_live_series import _pendulum

SCHEMA = "mbd-model.schema.json"
K6 = [[100.0 if r == c else 0.0 for c in range(6)] for r in range(6)]


def _m(f):
    m = _pendulum()
    m["forces"] = [f]
    return m


def test_field_accepted():
    assert not errors(SCHEMA, _m({"id": "f", "type": "field", "body_i": "ground", "body_j": "bar", "point_mm": [0, 0, 0],
                                  "stiffness_matrix": K6}))
    assert not errors(SCHEMA, _m({"id": "f", "type": "field", "body_i": "ground", "body_j": "bar", "point_mm": [0, 0, 0],
                                  "stiffness_matrix": K6, "damping_matrix": K6, "preload": [0] * 6, "reference": [0] * 6}))


def test_field_needs_6x6():
    bad = [row[:5] for row in K6]
    assert errors(SCHEMA, _m({"id": "f", "type": "field", "body_i": "ground", "body_j": "bar", "point_mm": [0, 0, 0],
                              "stiffness_matrix": bad}))
    assert errors(SCHEMA, _m({"id": "f", "type": "field", "body_i": "ground", "body_j": "bar", "point_mm": [0, 0, 0],
                              "stiffness_matrix": K6[:5]}))
    assert errors(SCHEMA, _m({"id": "f", "type": "field", "body_i": "ground", "body_j": "bar", "point_mm": [0, 0, 0]}))


def _beam(**kw):
    return {"id": "b", "type": "beam", "body_i": "ground", "point_i_mm": [0, 0, 0], "body_j": "bar", "point_j_mm": [100, 0, 0],
            "y_axis": [0, 0, 1], "youngs_modulus_mpa": 210000, "shear_modulus_mpa": 80769, "area_mm2": 100, "iyy_mm4": 833.3,
            "izz_mm4": 833.3, "ixx_mm4": 1406, **kw}


def test_beam_section_optional_and_checked():
    assert not errors(SCHEMA, _m(_beam()))
    assert not errors(SCHEMA, _m(_beam(section={"kind": "rect", "b": 10, "h": 10})))
    assert not errors(SCHEMA, _m(_beam(section={"kind": "tube", "d": 10, "t": 1})))
    assert errors(SCHEMA, _m(_beam(section={"kind": "rect", "b": 10})))
    assert errors(SCHEMA, _m(_beam(section={"kind": "tube", "d": 10})))
    assert errors(SCHEMA, _m(_beam(section={"kind": "hex", "d": 10})))
