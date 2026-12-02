"""ADR-0161：cam-machine 加字段的 schema 测试（只测 schema，不测实现）。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "schema" / "cam-machine.schema.json").read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA)
MACHINES = sorted((ROOT / "analysis" / "cam" / "machines").glob("*.json"))
FIXTURES = ROOT / "tests" / "fixtures" / "cam-machine"


def _machine(name: str) -> dict:
    return json.loads((ROOT / "analysis" / "cam" / "machines" / f"{name}.json").read_text(encoding="utf-8"))


def _ok(inst: dict) -> bool:
    return VALIDATOR.is_valid(inst)


def test_schema_is_valid_and_version_unchanged():
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["properties"]["format"]["const"] == "cam-machine/1"


def test_new_fields_are_never_required():
    new = {"motion", "calibration", "tilt_solution", "offsets", "field_sources"}
    assert not new & set(SCHEMA["required"])


@pytest.mark.parametrize("path", MACHINES, ids=lambda p: p.stem)
def test_existing_machine_files_still_valid(path: Path):
    errors = [e.message for e in VALIDATOR.iter_errors(json.loads(path.read_text(encoding="utf-8")))]
    assert not errors, errors


def test_machine_files_found():
    assert len(MACHINES) >= 50


def test_full_and_a1_only_fixtures_valid():
    for name in ("adr0161_full", "adr0161_only_accel"):
        inst = json.loads((FIXTURES / "valid" / f"{name}.json").read_text(encoding="utf-8"))["instance"]
        assert _ok(inst), name


@pytest.mark.parametrize("path", sorted((FIXTURES / "invalid").glob("adr0161_*.json")), ids=lambda p: p.stem)
def test_adr0161_invalid_fixtures_rejected(path: Path):
    assert not _ok(json.loads(path.read_text(encoding="utf-8"))["instance"])


# ---------- 逐字段：类型、范围、多余属性 ----------


def _lathe() -> dict:
    return copy.deepcopy(_machine("EX-LATHE"))


def _ac() -> dict:
    return copy.deepcopy(_machine("EX-5AX-AC"))


def _rot(m: dict) -> dict:
    return next(a for a in m["axes"] if a["type"] == "rotary")


def _lin(m: dict) -> dict:
    return next(a for a in m["axes"] if a["type"] == "linear")


@pytest.mark.parametrize("key", ["accel_mm_s2", "jerk_mm_s3", "max_feed_mm_min", "servo_time_const_s",
                                 "position_loop_gain_per_s"])
@pytest.mark.parametrize("bad", [0, -1, "10", None, True])
def test_axis_positive_number_fields_reject_bad(key: str, bad):
    m = _ac()
    _lin(m)[key] = 5
    assert _ok(m)
    _lin(m)[key] = bad
    assert not _ok(m)


@pytest.mark.parametrize("key", ["accel_deg_s2", "jerk_deg_s3", "max_feed_deg_min"])
def test_rotary_fields_accepted_and_rejected_on_linear(key: str):
    m = _ac()
    _rot(m)[key] = 100
    assert _ok(m)
    m = _ac()
    _lin(m)[key] = 100
    assert not _ok(m)


@pytest.mark.parametrize("key", ["accel_mm_s2", "jerk_mm_s3", "max_feed_mm_min"])
def test_linear_fields_rejected_on_rotary(key: str):
    m = _ac()
    _rot(m)[key] = 100
    assert not _ok(m)


def test_servo_one_of_two_only():
    m = _ac()
    _lin(m)["servo_time_const_s"] = 0.03
    assert _ok(m)
    _lin(m)["position_loop_gain_per_s"] = 30
    assert not _ok(m)


def test_zero_offset_needs_measured_calibration_and_rotary_axis():
    m = _ac()
    _rot(m)["zero_offset_deg"] = -0.01  # 可负
    assert not _ok(m)
    m["calibration"] = {"kind": "nominal"}
    assert not _ok(m)
    m["calibration"] = {"kind": "measured"}
    assert _ok(m)
    m2 = _ac()
    _lin(m2)["zero_offset_deg"] = 0.01
    m2["calibration"] = {"kind": "measured"}
    assert not _ok(m2)


def test_calibration_fields():
    m = _ac()
    m["calibration"] = {"kind": "nominal"}
    assert _ok(m)
    m["calibration"] = {}
    assert not _ok(m)
    m["calibration"] = {"kind": "estimated"}
    assert not _ok(m)
    m["calibration"] = {"kind": "measured", "u_deg": -1}
    assert not _ok(m)
    m["calibration"] = {"kind": "measured", "date": "01/02/2026"}
    assert not _ok(m)
    m["calibration"] = {"kind": "measured", "items": []}
    assert not _ok(m)
    m["calibration"] = {"kind": "measured", "extra": 1}
    assert not _ok(m)


@pytest.mark.parametrize(("value", "ok"), [("linear", True), ("dogleg", True), ("unknown", True),
                                           ("spline", False), (None, False), (1, False)])
def test_rapid_mode(value, ok):
    m = _ac()
    m["motion"] = {"rapid_mode": value}
    assert _ok(m) is ok


@pytest.mark.parametrize(("key", "value", "ok"), [
    ("corner_tol_mm", 0.01, True), ("corner_tol_mm", 0, False), ("corner_tol_mm", "0.01", False),
    ("lookahead_blocks", 1, True), ("lookahead_blocks", 0, False), ("lookahead_blocks", 2.5, False),
    ("lookahead_blocks", "10", False), ("unknown_key", 1, False),
])
def test_motion_fields(key, value, ok):
    m = _ac()
    m["motion"] = {key: value}
    assert _ok(m) is ok


@pytest.mark.parametrize(("key", "value", "ok"), [
    ("max_clamp_force_n", 47000, True), ("max_clamp_force_n", 0, False),
    ("max_rpm", 4500, True), ("max_rpm", -1, False),
    ("jaw_mass_moment_kg_mm", 2000, True), ("jaw_mass_moment_kg_mm", 0, False),
    ("jaw_type", "hard", True), ("jaw_type", "soft", True), ("jaw_type", "medium", False),
    ("friction_coeff", 0.1, False),  # 摩擦系数属于作业，不在机床文件
])
def test_chuck_fields_on_spindle_and_sub_spindle(key, value, ok):
    m = _lathe()
    m["spindle"]["chuck"] = {key: value}
    assert _ok(m) is ok
    ts = copy.deepcopy(_machine("EX-MT-TS"))
    ts["sub_spindle"]["chuck"] = {key: value}
    assert _ok(ts) is ok


@pytest.mark.parametrize("key", ["clamp_s", "sync_s", "bar_feed_s"])
@pytest.mark.parametrize(("value", "ok"), [(0, True), (1.5, True), (-0.1, False), ("1", False)])
def test_sub_spindle_times(key, value, ok):
    ts = copy.deepcopy(_machine("EX-MT-TS"))
    ts["sub_spindle"][key] = value
    assert _ok(ts) is ok
    plain = _lathe()
    plain["spindle"][key] = 1
    assert not _ok(plain)  # 只在副主轴上


def test_tilt_solution():
    m = _ac()
    m["tilt_solution"] = {"rule": "shortest"}
    assert _ok(m)
    m["tilt_solution"] = {"rule": "master_pos", "master_axis": "A", "siemens_ref_axis": "C"}
    assert _ok(m)
    m["tilt_solution"] = {"rule": "master_neg"}  # 少 master_axis
    assert not _ok(m)
    m["tilt_solution"] = {"rule": "longest"}
    assert not _ok(m)
    m["tilt_solution"] = {"rule": "shortest", "master_axis": "q"}
    assert not _ok(m)
    m["tilt_solution"] = {"master_axis": "A"}
    assert not _ok(m)


@pytest.mark.parametrize(("value", "ok"), [("diameter", True), ("radius", True), ("mm", False), (True, False)])
def test_lathe_x_wear(value, ok):
    m = _lathe()
    m["offsets"] = {"lathe_x_wear": value}
    assert _ok(m) is ok
    m["offsets"] = {"lathe_x_wear": "radius", "z_wear": "diameter"}
    assert not _ok(m)


@pytest.mark.parametrize("role", ["spindle_head", "turret", "table", "rotary_table", "chuck", "tailstock",
                                  "column", "bed", "guard", "other"])
def test_component_roles(role: str):
    m = _ac()
    m["components"][0]["role"] = role
    assert _ok(m)


def test_component_role_unknown_rejected():
    m = _ac()
    m["components"][0]["role"] = "door"
    assert not _ok(m)


def test_field_sources():
    m = _ac()  # example: true
    m["field_sources"] = {"axes.X.accel_mm_s2": {"kind": "example", "ref": "虚构示例"}}
    assert _ok(m)
    for kind in ("catalog", "manual", "measured"):
        m["field_sources"] = {"spindle.chuck": {"kind": kind, "ref": "x", "page": 12, "date": "2026-01-02"}}
        assert _ok(m)
    m["field_sources"] = {"spindle.chuck": {"kind": "guess", "ref": "x"}}
    assert not _ok(m)
    m["field_sources"] = {"spindle.chuck": {"kind": "catalog"}}  # 没 ref
    assert not _ok(m)
    m["field_sources"] = {"spindle.chuck": {"kind": "catalog", "ref": ""}}
    assert not _ok(m)
    m["field_sources"] = {"spindle.chuck": {"kind": "catalog", "ref": "x", "note": 1}}
    assert not _ok(m)
    m["field_sources"] = {"bad key!": {"kind": "catalog", "ref": "x"}}
    assert not _ok(m)


@pytest.mark.parametrize("example", [False, None])
def test_real_machine_cannot_cite_example_source(example):
    m = _machine("HAAS-VF-2")
    assert m["example"] is False
    if example is None:
        del m["example"]
    m["field_sources"] = {"axes.X.accel_mm_s2": {"kind": "example", "ref": "书里设定"}}
    assert not _ok(m)
    m["field_sources"] = {"axes.X.accel_mm_s2": {"kind": "catalog", "ref": "Haas spec", "page": 3}}
    assert _ok(m)


def test_unknown_top_level_property_still_rejected():
    m = _ac()
    m["friction_coeff"] = 0.1
    assert not _ok(m)
