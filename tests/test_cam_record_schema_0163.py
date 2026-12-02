"""ADR-0163：起草回答 cam-process/2 与加工记录 cam-record/1 的 schema 测试（只测 schema，不测实现）。

- 合法例子通过；写错类型、越界、多余字段、缺必填被拒
- 迁移：cam-process/1 的回答（现在 assist/cam_process.py 的 TOOL_SCHEMA 形状）照样通过
"""

import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_DIR = ROOT / "schema"
ID_BASE = "https://github.com/eddiezgq/freecad-ai-parts/schema/"


def _load(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


_REG = Registry().with_resources(
    [(s["$id"], Resource.from_contents(s)) for s in map(_load, sorted(SCHEMA_DIR.rglob("*.schema.json")))]
)


def _v(name: str) -> Draft202012Validator:
    return Draft202012Validator(_REG.contents(ID_BASE + name), registry=_REG)


RESP, REC = _v("cam-process-response.schema.json"), _v("cam-record.schema.json")
H1, H2, H3 = "a" * 64, "b" * 64, "c" * 64


def _set(d: dict, path: str, value) -> dict:
    d = copy.deepcopy(d)
    keys = path.split(".")
    cur = d
    for k in keys[:-1]:
        cur = cur[int(k)] if k.isdigit() else cur[k]
    last = keys[-1]
    if value is _DEL:
        del cur[int(last) if last.isdigit() else last]
    else:
        cur[int(last) if last.isdigit() else last] = value
    return d


_DEL = object()


# ---------------- cam-process/2 ----------------

CERT = {"bound": {"outcome": "Ra", "side": "upper", "value": 1.6, "unit": "um"},
        "alpha": 0.1, "method": "split-conformal",
        "domain": {"material": "C45E", "tool_grade": "EX-GRADE", "machine": "EX-LATHE",
                   "ranges": {"vc_m_min": [180, 240]}},
        "fingerprint": {"calib_sha256": H1, "n": 120, "model_sha256": H2}}
LEARNED = {"source_kind": "learned", "model": {"name": "ex-recommender", "version": "0.1", "sha256": H2},
           "ops": [{"id": "r1", "tool": "T1", "vc": 200, "f": 0.25, "ap": 2, "reason": "示例", "cert": CERT}]}


def test_cam_process_1_answer_still_valid():
    old = {"ops": [{"id": "r1", "tool": "T1", "vc": 200, "f": 0.3, "ap": 2, "reason": "x"},
                   {"id": "p1", "tool": "EM10", "vc": 120, "fz": 0.05, "ap": 6, "stepover": 0.5}],
           "explanation": "说明"}
    assert RESP.is_valid(old)


def test_explanation_now_optional():
    assert RESP.is_valid({"ops": [{"id": "r1", "tool": "T1", "vc": 200}]})


def test_every_tool_schema_field_is_in_the_file_schema():
    """以后代码改为引用文件时不丢字段"""
    from assist.cam_process import TOOL_SCHEMA

    s = _load(SCHEMA_DIR / "cam-process-response.schema.json")
    assert set(TOOL_SCHEMA["properties"]) <= set(s["properties"])
    assert set(TOOL_SCHEMA["properties"]["ops"]["items"]["properties"]) <= set(s["$defs"]["op"]["properties"])
    assert set(TOOL_SCHEMA["properties"]["ops"]["items"]["required"]) == set(s["$defs"]["op"]["required"])


def test_learned_with_cert_valid():
    errs = [e.message for e in RESP.iter_errors(LEARNED)]
    assert not errs, errs


@pytest.mark.parametrize("kind", ["rule", "llm", "learned", "human"])
def test_source_kinds(kind):
    assert RESP.is_valid(_set(LEARNED, "source_kind", kind))


@pytest.mark.parametrize("path,value", [
    ("source_kind", "ai"),
    ("source_kind", "AI（提示词）"),
    ("model.sha256", "ABC"),
    ("model.sha256", "A" * 64),
    ("ops.0.vc", True),
    ("ops.0.vc", "200"),
    ("ops.0.vc", 0),
    ("ops.0.vc", -5),
    ("ops.0.ap", 0),
    ("ops.0.f", 0),
    ("ops.0.stepover", 1.5),
    ("ops.0.stepover", 0),
    ("ops.0.id", ""),
    ("ops.0.extra", 1),
    ("extra", 1),
    ("ops.0.cert.alpha", 1.5),
    ("ops.0.cert.alpha", 0),
    ("ops.0.cert.alpha", 1),
    ("ops.0.cert.bound.unit", "微米"),
    ("ops.0.cert.bound.unit", "in"),
    ("ops.0.cert.bound.side", "both"),
    ("ops.0.cert.fingerprint.calib_sha256", "a" * 63),
    ("ops.0.cert.fingerprint.n", 0),
    ("ops.0.cert.fingerprint.n", 1.5),
    ("ops.0.cert.domain.ranges.vc_m_min", [180]),
    ("ops.0.cert.domain.ranges.vc_m_min", ["a", "b"]),
    ("ops.0.cert.domain.extra", "x"),
])
def test_bad_response_rejected(path, value):
    assert not RESP.is_valid(_set(LEARNED, path, value)), path


@pytest.mark.parametrize("path", ["ops", "ops.0.id", "ops.0.tool", "ops.0.vc", "ops.0.cert.fingerprint",
                                  "ops.0.cert.bound", "ops.0.cert.domain", "ops.0.cert.method", "model.name"])
def test_missing_required_rejected(path):
    assert not RESP.is_valid(_set(LEARNED, path, _DEL)), path


def test_learned_without_model_sha_is_still_a_valid_answer():
    """缺模型哈希：回答照收，只是程序不收认证（ADR-0163 第 1 节）"""
    assert RESP.is_valid(_set(LEARNED, "model.sha256", _DEL))


# ---------------- cam-record/1 ----------------

REC1 = {
    "format": "cam-record/1", "id": "R-0001", "time": "2026-12-01T08:30:00+08:00",
    "program": {"sha256": H1, "name": "EX_O5001_fanuc_aaaaaaaa.nc", "op": "精车外圆", "post": "fanuc"},
    "cam": {"name": "问渠CAM", "commit": "0123abcd"},
    "machine": {"id": "EX-LATHE-1", "comp_state": "v3"},
    "tool": {"id": "T0101", "edge": "1", "parts_on_edge": 12, "measured_diameter_mm": 9.98},
    "material": {"grade": "C45E", "batch": "B-01"},
    "params": {"vc_m_min": 200, "f_mm": 0.15, "f_unit": "mm_rev", "ap_mm": 0.5},
    "offsets": {"register": "1", "value_mm": -0.012},
    "measurement": [{"feature": "Φ30h7", "nominal_mm": 30, "lower_mm": 29.979, "upper_mm": 30,
                     "measured_mm": 29.991, "U_mm": 0.002, "k": 2, "gauge": "EX-MIC-01",
                     "calibration_due": "2027-06-30", "temperature_c": 20.5}],
    "decision": {"rule": "ISO14253-1-conformance", "verdict": "pass", "action": "adjust_offset",
                 "adjust": {"register": "1", "axis": "X", "delta_mm": -0.004, "basis": ["R-0001"], "by": "rule"}},
    "provenance": {"drafted_by": "rule", "approved_by": "测试员"},
    "prev": H2, "hash": H3,
}


def test_record_valid():
    errs = [e.message for e in REC.iter_errors(REC1)]
    assert not errs, errs


def test_first_record_prev_null():
    assert REC.is_valid(_set(REC1, "prev", None))


def test_record_without_uncertainty_is_still_valid_format():
    """没有 U 不是格式错，判定只能是未知——那是程序的第 3 条校验"""
    r = _set(_set(REC1, "measurement.0.U_mm", _DEL), "measurement.0.k", _DEL)
    assert REC.is_valid(r)


@pytest.mark.parametrize("path,value", [
    ("format", "cam-record/2"),
    ("time", "昨天"),
    ("program.sha256", "a" * 40),
    ("tool.parts_on_edge", -1),
    ("tool.measured_diameter_mm", 0),
    ("params.f_unit", "mm_min"),
    ("params.vc_m_min", "200"),
    ("params.ap_mm", 0),
    ("measurement", []),
    ("measurement.0.U_mm", -0.001),
    ("measurement.0.k", 0),
    ("measurement.0.calibration_due", "2027/06/30"),
    ("measurement.0.extra", 1),
    ("decision.verdict", "ok"),
    ("decision.verdict", "通过"),
    ("decision.adjust.axis", "W"),
    ("decision.adjust.basis", []),
    ("decision.adjust.delta_mm", "-0.004"),
    ("provenance.drafted_by", "llm"),
    ("prev", "x"),
    ("hash", None),
    ("extra", 1),
])
def test_bad_record_rejected(path, value):
    assert not REC.is_valid(_set(REC1, path, value)), path


@pytest.mark.parametrize("path", [
    "format", "id", "time", "program", "program.sha256", "cam.commit", "machine.comp_state", "tool.edge",
    "material.grade", "params", "offsets.value_mm", "measurement", "measurement.0.measured_mm",
    "measurement.0.gauge", "decision.rule", "decision.verdict", "decision.action", "provenance.drafted_by",
    "prev", "hash", "decision.adjust.by",
])
def test_record_missing_required_rejected(path):
    assert not REC.is_valid(_set(REC1, path, _DEL)), path


def test_u_without_k_rejected():
    assert not REC.is_valid(_set(REC1, "measurement.0.k", _DEL))
