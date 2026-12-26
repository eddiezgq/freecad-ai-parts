"""ADR-0260 S1：接触签名表（contact-wrench）和方案族表（scheme-families）内部一致。"""

from __future__ import annotations

import json
from pathlib import Path

RULES = Path(__file__).resolve().parents[1] / "schema" / "rules"
EX = Path(__file__).resolve().parents[1] / "examples" / "fixtures"
CW = json.loads((RULES / "contact-wrench.json").read_text(encoding="utf-8"))
SF = json.loads((RULES / "scheme-families.json").read_text(encoding="utf-8"))
KF = json.loads((RULES / "fixture-kind-functions.json").read_text(encoding="utf-8"))["entries"]
KINDS = {e["kind"] for e in KF}
CC = json.loads((RULES / "clamp-code.json").read_text(encoding="utf-8"))
INDEX = json.loads((Path(__file__).resolve().parents[1] / "examples" / "fixtures" / "parts" / "index.json").read_text(encoding="utf-8"))


def test_contact_dof_equals_point_count_and_ids_unique():
    ids = [e["id"] for e in CW["entries"]]
    assert len(ids) == len(set(ids))
    for e in CW["entries"]:
        assert e["dof"] == len(e["points"]), e["id"]


def test_textbook_dof_values():
    dof = {e["id"]: e["dof"] for e in CW["entries"]}
    assert dof == {"point": 1, "line": 2, "plane": 3, "short_pin": 2, "diamond_pin": 1, "long_pin": 4,
                   "short_bore": 2, "short_v": 2, "clamp_point": 1}


def test_only_clamp_contact_is_active_and_it_stays_out_of_the_rank():
    assert [e["id"] for e in CW["entries"] if e.get("active")] == ["clamp_point"]
    for e in CW["entries"]:
        assert e["in_locating_rank"] is (not e.get("active", False)), e["id"]


def test_pin_contacts_two_sided_seats_one_sided():
    two = {e["id"] for e in CW["entries"] if not e["unilateral"]}
    assert two == {"short_pin", "diamond_pin", "long_pin", "short_bore"}


def test_every_kind_that_touches_the_part_has_a_contact():
    mapped = {m["kind"] for m in CW["kind_contact"]}
    covered = mapped | set(CW["auxiliary_kinds"]) | set(CW["non_contact_kinds"])
    for e in KF:
        can = {r for f in e["faces"] for r in f.get("can", [])}
        if can & {"support", "locate", "clamp"}:
            assert e["kind"] in covered, e["kind"]
        if "aux_support" in can:
            assert e["kind"] in CW["auxiliary_kinds"], e["kind"]


def test_kind_contact_refers_to_known_kinds_and_contacts():
    contacts = {e["id"] for e in CW["entries"]}
    kinds = [m["kind"] for m in CW["kind_contact"]]
    assert len(kinds) == len(set(kinds))
    for m in CW["kind_contact"]:
        assert m["kind"] in KINDS, m["kind"]
        assert m["contact"] in contacts, m
    assert set(CW["auxiliary_kinds"]) <= KINDS
    assert not set(CW["auxiliary_kinds"]) & set(kinds)


def test_sources_declared():
    for tab in (CW, SF):
        srcs = {s["id"] for s in tab["sources"]}
        assert all(e["source"] in srcs for e in tab["entries"])


def test_scheme_families_match_clamp_code():
    classes = {c["id"] for c in CC["shape_classes"]}
    modes = {m["candidate"] for m in CC["locating_modes"]}
    skeletons = {k["mode"] for k in CC["skeletons"]}
    eyeball = {p["id"]: p.get("eyeball_class") for p in INDEX["parts"]}
    for e in SF["entries"]:
        assert set(e["classes"]) <= classes, e["id"]
        assert e["mode"] in modes and e["mode"] in skeletons, e["id"]
        for c in e["classes"]:
            assert e["mode"] in CC["preferred_modes"][c], (e["id"], c)
        if e["case"] in eyeball:
            assert eyeball[e["case"]] in e["classes"], (e["id"], e["case"])


def test_exemptions_only_for_axisymmetric_families():
    for e in SF["entries"]:
        if e.get("exempt_dof"):
            assert set(e["classes"]) <= {"shaft", "disc"}, e["id"]


def test_seven_typical_classes_one_case_each():
    classes = [c for e in SF["entries"] for c in e["classes"]]
    assert sorted(classes) == sorted(["box", "plate", "sheet", "block", "disc", "shaft", "fork"])
    for e in SF["entries"]:
        assert any((EX / d / f"{e['case']}_geometry.json").exists() for d in ("parts", "m1")), e["case"]
    ids = [e["id"] for e in SF["entries"]]
    assert len(ids) == len(set(ids))


def test_draft_until_a_person_checks():
    for tab in (CW, SF):
        assert tab["status"] == "draft"
        assert not any(e["verified"] for e in tab["entries"])


def test_endcyl_table_agrees_with_the_record_format_and_exempts_only_the_revolved_one():
    """S18 端面加圆柱：编号不和七族重，定位方式都在方案记录格式里，只有回转件那种豁免绕轴转动，每个数都有理由"""
    ec = json.loads((RULES / "scheme-endcyl.json").read_text(encoding="utf-8"))
    rec = json.loads((RULES.parent / "fixture-scheme-record.schema.json").read_text(encoding="utf-8"))
    modes = set(rec["properties"]["scheme"]["properties"]["mode"]["enum"])
    assert not {e["id"] for e in ec["entries"]} & {e["id"] for e in SF["entries"]}
    assert all(e["mode"] in modes and e["source"] in {s["id"] for s in ec["sources"]} for e in ec["entries"])
    assert [e["id"] for e in ec["entries"] if e.get("exempt_dof")] == ["endcyl-V"]
    assert ec["params"]["clamp_over_support"]["value"] is True and not any(p["verified"] for p in ec["params"].values())


def test_flat4_table_states_its_condition_and_bans_floating_supports():
    """S19 四点等高支承：编号不和别的模板重，写明底面要先加工平，压板正下方不许靠浮动支承"""
    f4 = json.loads((RULES / "scheme-flat4.json").read_text(encoding="utf-8"))
    ec = json.loads((RULES / "scheme-endcyl.json").read_text(encoding="utf-8"))
    assert not {e["id"] for e in f4["entries"]} & {e["id"] for e in SF["entries"] + ec["entries"]}
    assert all("加工平" in e["condition"] and e["source"] in {s["id"] for s in f4["sources"]} for e in f4["entries"])
    assert f4["params"]["no_floating_support_under_clamp"]["value"] is True and f4["params"]["support_count"]["value"] == 4


def test_pins_table_says_which_ones_need_a_flat_base():
    """S21 一面两销：编号不和别的模板重；三个以上支承的才要求底面先加工平；孔要是精孔都写明"""
    p = json.loads((RULES / "scheme-pins.json").read_text(encoding="utf-8"))
    other = SF["entries"] + [e for n in ("scheme-endcyl", "scheme-flat4") for e in json.loads((RULES / f"{n}.json").read_text(encoding="utf-8"))["entries"]]
    assert not {e["id"] for e in p["entries"]} & {e["id"] for e in other}
    assert [e["supports"] for e in p["entries"]] == [3, 4, 6]
    assert all(e["flat_base"] is (e["supports"] > 3) is ("加工平" in e["condition"]) and "精孔" in e["condition"] for e in p["entries"])


def test_axle_and_bore_tables_say_rotation_is_not_located():
    """S22 横放的轴、一孔一面：编号不和别的模板重；绕轴转动不定位，写明什么时候不能豁免"""
    new = {n: json.loads((RULES / f"scheme-{n}.json").read_text(encoding="utf-8"))["entries"] for n in ("axle", "bore")}
    other = SF["entries"] + [e for n in ("endcyl", "flat4", "pins") for e in json.loads((RULES / f"scheme-{n}.json").read_text(encoding="utf-8"))["entries"]]
    assert not {e["id"] for v in new.values() for e in v} & {e["id"] for e in other}
    for e in [e for v in new.values() for e in v]:
        assert [x["dof"] for x in e["exempt_dof"]] == ["rot_about_axis"] and e["exempt_dof"][0]["unless"] and "不能用这套" in e["condition"]
