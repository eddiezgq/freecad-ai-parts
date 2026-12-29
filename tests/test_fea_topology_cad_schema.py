"""拓扑优化变成可改模型的格式（ADR-0362）：老算例照旧能用，加厚减薄写得不合规矩就退回"""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

V = Draft202012Validator(json.loads((Path(__file__).resolve().parent.parent / "schema/fea-topology.schema.json").read_text(encoding="utf-8")))
BASE = {"format": "fea-topology/1", "name": "a", "study": {}, "volume_ratios": [0.35], "min_size_mm": 8}
EDIT = {"at_mm": [1, 2, 3], "amount_mm": 2, "radius_mm": 15}


@pytest.mark.parametrize("more,ok", [
    ({}, True), ({"volume_ratios": [0.5, 0.35]}, True), ({"cad": False}, True), ({"cad": True, "edits": [EDIT]}, True), ({"edits": [EDIT, {**EDIT, "amount_mm": -1.5}]}, True),
    ({"edits": []}, False), ({"edits": [{**EDIT, "amount_mm": 0}]}, False), ({"edits": [{**EDIT, "radius_mm": 0}]}, False), ({"edits": [{**EDIT, "at_mm": [1, 2]}]}, False),
    ({"volume_ratios": [0.5, 0.35], "edits": [EDIT]}, False), ({"cad": False, "edits": [EDIT]}, False),
    ({"manufacturing": {"uniform_along": "y"}, "edits": [EDIT]}, False), ({"manufacturing": {"access": ["+z"]}, "edits": [EDIT]}, True),
])
def test_cad_and_edits(more, ok):
    assert V.is_valid({**BASE, **more}) is ok
