"""变幅载荷、平均应力方法、循环性能出处的格式（ADR-0384）"""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
S = json.loads((ROOT / "schema/fea-study.schema.json").read_text(encoding="utf-8"))
V = Draft202012Validator({"$defs": S["$defs"], **S["properties"]["fatigue"]})
M = Draft202012Validator(json.loads((ROOT / "schema/material.schema.json").read_text(encoding="utf-8"))["properties"]["cyclic_basis"])
K = {"surface_factor": 0.9, "size_factor": 0.9}
CH = {"channels": [{"case": "a", "points": [0, 1, -0.5]}]}
BL = {"case": "a", "blocks": [{"name": "过载", "max": 1.5, "min": 0, "cycles": 2}, {"max": 1, "min": 0, "cycles": 18}]}


@pytest.mark.parametrize("fat,ok", [
    ({"loading": "pulsating", "cycles_required": 1e6}, True), ({"loading": "pulsating"}, False), ({"loading": "pulsating", "cycles_required": 1, "repeats_required": 1}, False),
    ({"loading": "pulsating", "cycles_required": 1, "history": CH}, False),
    ({"loading": "history", "history": CH, "repeats_required": 100}, True), ({"loading": "history", "history": BL, "repeats_required": 3650}, True),
    ({"loading": "history", "history": BL, "cycles_required": 3650}, False), ({"loading": "history", "repeats_required": 1}, False),
    ({"loading": "history", "history": {**CH, **BL}, "repeats_required": 1}, False), ({"loading": "history", "history": {"blocks": BL["blocks"]}, "repeats_required": 1}, False),
    ({"loading": "history", "history": {"channels": [{"case": "a", "points": [0, 1]}]}, "repeats_required": 1}, False),
    ({"loading": "history", "history": {"case": "a", "blocks": [{"max": 1, "min": 0, "cycles": 0}]}, "repeats_required": 1}, False),
    ({"loading": "pulsating", "cycles_required": 1, "method": "strain_life", "mean_stress": "swt", "estimate_cyclic": True}, True),
    ({"loading": "pulsating", "cycles_required": 1, "mean_stress": "swt"}, False), ({"loading": "pulsating", "cycles_required": 1, "method": "stress_life", "estimate_cyclic": True}, False),
])
def test_fatigue_history(fat, ok):
    assert V.is_valid({**K, **fat}) is ok


@pytest.mark.parametrize("b,ok", [
    ({"kind": "fitted", "specimen": "AISI 4130", "points": 9, "max_life_error_ratio": 1.6}, True), ({"kind": "published", "specimen": "6061-T6"}, True),
    ({"kind": "fitted", "specimen": "AISI 4130"}, False), ({"kind": "fitted", "specimen": "x", "points": 5, "max_life_error_ratio": 1.2}, False),
    ({"kind": "fitted", "specimen": "x", "points": 9, "max_life_error_ratio": 4}, False), ({"kind": "guess", "specimen": "x"}, False)])
def test_cyclic_basis(b, ok):
    assert M.is_valid(b) is ok
