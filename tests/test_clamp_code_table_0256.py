"""ADR-0256 T2：装夹码规则表（schema/rules/clamp-code）内部一致：引用的数、出处、元件种类都存在。"""

from __future__ import annotations

import json
from pathlib import Path

RULES = Path(__file__).resolve().parents[1] / "schema" / "rules"
TAB = json.loads((RULES / "clamp-code.json").read_text(encoding="utf-8"))
KINDS = {e["kind"] for e in json.loads((RULES / "fixture-kind-functions.json").read_text(encoding="utf-8"))["entries"]}


def test_shape_classes_reference_declared_params_and_sources():
    srcs = {s["id"] for s in TAB["sources"]}
    for c in TAB["shape_classes"]:
        assert set(c["uses"]) <= set(TAB["params"]), c["id"]
        assert c["source"] in srcs
    for p in TAB["params"].values():
        assert p["source"] in srcs
    for s in TAB["skeletons"]:
        assert s["source"] in srcs
    assert TAB["size_bins_source"].split("：")[0] in srcs


def test_class_order_ends_with_otherwise_and_ids_unique():
    ids = [c["id"] for c in TAB["shape_classes"]]
    assert len(ids) == len(set(ids))
    assert TAB["shape_classes"][-1]["rule"] == "otherwise"
    assert all(c["rule"] != "otherwise" for c in TAB["shape_classes"][:-1])
    assert set(TAB["preferred_modes"]) == set(ids)


def test_skeleton_for_every_mode_and_kinds_exist():
    modes = {m["candidate"] for m in TAB["locating_modes"]}
    assert {s["mode"] for s in TAB["skeletons"]} == modes
    assert len({m["code"] for m in TAB["locating_modes"]}) == len(modes)
    for s in TAB["skeletons"]:
        for e in s["elements"]:
            assert set(e["kinds"]) <= KINDS, (s["mode"], e["kinds"])
    for v in TAB["preferred_modes"].values():
        assert set(v) <= modes


def test_size_bins_increase():
    b = TAB["size_bins_mm"]
    assert b == sorted(b) and len(set(b)) == len(b)


def test_draft_until_a_person_checks():
    assert TAB["status"] == "draft"
    assert not any(p["verified"] for p in TAB["params"].values())
