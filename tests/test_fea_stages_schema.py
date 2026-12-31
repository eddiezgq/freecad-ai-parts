"""分步加载与接触解法的格式（ADR-0375）"""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

S = json.loads((Path(__file__).resolve().parent.parent / "schema/fea-study.schema.json").read_text(encoding="utf-8"))
V = Draft202012Validator({"$ref": "#/$defs/static", "$defs": S["$defs"]})
A, B = {"id": "press", "factors": {"p": 1}}, {"id": "push", "name": "横推", "factors": {"p": 1, "h": 1.5}, "displacement_factor": 0}


@pytest.mark.parametrize("more,ok", [
    ({}, True), ({"stages": [A, B]}, True), ({"stages": [A, B, {"id": "off", "factors": {}}]}, True),
    ({"contact_solver": "fast"}, True), ({"contact_solver": "general", "large_deformation": True}, True), ({"contact_solver": "fast", "large_deformation": False}, True),
    ({"stages": [A]}, False), ({"stages": [A, {"id": "x"}]}, False), ({"stages": [A, {**B, "factors": {"p": "1"}}]}, False), ({"stages": [A, {**B, "increment": 1}]}, False),
    ({"stages": [A, B], "combination": "c1"}, False), ({"contact_solver": "fast", "large_deformation": True}, False), ({"contact_solver": "quick"}, False),
])
def test_static_stages(more, ok):
    assert V.is_valid({"id": "s", "type": "static", **more}) is ok
