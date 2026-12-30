"""按安全系数找最轻的格式（ADR-0366）：和用料比二选一，必须重新做有限元"""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

V = Draft202012Validator(json.loads((Path(__file__).resolve().parent.parent / "schema/fea-topology.schema.json").read_text(encoding="utf-8")))
BASE = {"format": "fea-topology/1", "name": "a", "study": {}, "min_size_mm": 8}
GOAL = {"type": "lightest", "safety_factor": 2}


@pytest.mark.parametrize("more,ok", [
    ({"goal": GOAL}, True), ({"goal": {**GOAL, "displacement_max_mm": 0.5}}, True), ({"goal": GOAL, "verify": True, "manufacturing": {"uniform_along": "y"}}, True),
    ({"volume_ratios": [0.35]}, True), ({"volume_ratios": [0.35], "verify": False}, True),
    ({}, False), ({"goal": GOAL, "volume_ratios": [0.35]}, False), ({"goal": GOAL, "verify": False}, False),
    ({"goal": {"type": "lightest"}}, False), ({"goal": {**GOAL, "safety_factor": 0.8}}, False), ({"goal": {**GOAL, "displacement_max_mm": 0}}, False),
    ({"goal": {**GOAL, "type": "stiffest"}}, False), ({"goal": GOAL, "edits": [{"at_mm": [1, 2, 3], "amount_mm": 2, "radius_mm": 15}]}, False),
])
def test_goal(more, ok):
    assert V.is_valid({**BASE, **more}) is ok
