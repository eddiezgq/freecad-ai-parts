"""ADR-0289：cam-machine 的 spindle 加主轴定向角、精镗让刀方向（只测 schema，不测实现）。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "schema" / "cam-machine.schema.json").read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA)


def _ex() -> dict:
    return json.loads((ROOT / "analysis" / "cam" / "machines" / "BROTHER-S300XD2.json").read_text(encoding="utf-8"))


def _with(**spindle) -> dict:
    m = copy.deepcopy(_ex())
    m["spindle"].update(spindle)
    return m


def test_schema_valid_version_unchanged_fields_optional():
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["properties"]["format"]["const"] == "cam-machine/1"
    sp = SCHEMA["properties"]["spindle"]
    assert {"orient_angle_deg", "bore_lift_dir"} <= set(sp["properties"])
    assert sp["required"] == ["max_rpm"]
    assert VALIDATOR.is_valid(_ex())


@pytest.mark.parametrize("d", ["+X", "-X", "+Y", "-Y"])
def test_orient_and_lift_dir_accepted(d):
    assert VALIDATOR.is_valid(_with(orient_angle_deg=0, bore_lift_dir=d))
    assert VALIDATOR.is_valid(_with(orient_angle_deg=359.5, bore_lift_dir=d))


@pytest.mark.parametrize("bad", [
    {"orient_angle_deg": 360}, {"orient_angle_deg": -1}, {"orient_angle_deg": "90"},
    {"bore_lift_dir": "Z"}, {"bore_lift_dir": "X"}, {"bore_lift_dir": "+Z"},
])
def test_bad_values_rejected(bad):
    assert not VALIDATOR.is_valid(_with(**bad))
