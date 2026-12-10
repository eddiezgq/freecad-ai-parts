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
