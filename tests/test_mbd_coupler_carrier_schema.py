"""ADR-0208：传动比约束的第三项 joint_k / ratio_k（行星轮系）——schema 校验。求解见实现 PR 的标准题。"""

from __future__ import annotations

from kb.validation import errors
from tests.test_mbd_screw_coupler import shafts

SCHEMA = "mbd-model.schema.json"


def _model(**extra):
    c = {"id": "g", "joint_i": "R1", "joint_j": "R2", "ratio": -2.0}
    c.update(extra)
    return shafts([c])


def test_two_term_coupler_unchanged():
    assert not errors(SCHEMA, _model())


def test_third_term_accepted():
    assert not errors(SCHEMA, _model(joint_k="R3", ratio_k=2.0))
    assert not errors(SCHEMA, _model(joint_k="R3", dof_k="rotation", ratio_k=-1.5))


def test_third_term_needs_both_fields():
    assert errors(SCHEMA, _model(joint_k="R3"))
    assert errors(SCHEMA, _model(ratio_k=2.0))


def test_third_term_ratio_not_zero():
    assert errors(SCHEMA, _model(joint_k="R3", ratio_k=0))


def test_third_term_with_efficiency_refused():
    assert errors(SCHEMA, _model(joint_k="R3", ratio_k=2.0, efficiency=0.97))
    assert errors(SCHEMA, _model(joint_k="R3", ratio_k=2.0, efficiency=0.97, efficiency_back=0.9))
    assert not errors(SCHEMA, _model(efficiency=0.97))                    # 两项的照旧可以带效率
