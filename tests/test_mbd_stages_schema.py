"""ADR-0220：多段仿真脚本 analysis.stages 的 schema 校验（求解见实现 PR 的标准题）。"""

from __future__ import annotations

from kb.validation import errors
from tests.test_mbd_live_series import _pendulum

SCHEMA = "mbd-model.schema.json"


def _m(an):
    m = _pendulum()
    m["analysis"] = an
    return m


def test_stages_accepted():
    st = [{"type": "static"}, {"type": "dynamic", "end_time_s": 1.0, "output_steps": 100,
                                "set": [{"path": "/bodies/0/mass_kg", "value": 0.4}], "deactivate": []}]
    assert not errors(SCHEMA, _m({"type": "stages", "stages": st}))


def test_stages_type_needs_stages():
    assert errors(SCHEMA, _m({"type": "stages"}))


def test_timed_stage_needs_end_time():
    assert errors(SCHEMA, _m({"type": "stages", "stages": [{"type": "dynamic"}]}))
    assert not errors(SCHEMA, _m({"type": "stages", "stages": [{"type": "static"}]}))


def test_set_needs_pointer_and_number():
    bad = [{"type": "static", "set": [{"path": "forces/0/k", "value": 1}]}]
    assert errors(SCHEMA, _m({"type": "stages", "stages": bad}))
    bad = [{"type": "static", "set": [{"path": "/forces/0/k", "value": "x"}]}]
    assert errors(SCHEMA, _m({"type": "stages", "stages": bad}))


def test_old_types_unchanged():
    assert not errors(SCHEMA, _m({"type": "dynamic", "end_time_s": 1.0, "output_steps": 10}))
