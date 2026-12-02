"""ADR-0162：cam-tool / cam-holder 新增字段的 schema 测试（只测 schema，不测实现）。

- 带新字段的例子能通过，写错类型、越界、多余字段被拒
- 所有已入库的刀具库、刀杆库文件仍然通过（迁移：不升版本号，新字段全部可选）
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
LIB_DIR = ROOT / "analysis" / "cam"


def _load(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


_REG = Registry().with_resources(
    [(s["$id"], Resource.from_contents(s)) for s in map(_load, sorted(SCHEMA_DIR.rglob("*.schema.json")))]
)


def _v(name: str) -> Draft202012Validator:
    return Draft202012Validator(_REG.contents(ID_BASE + name), registry=_REG)


TOOL, HOLDER = _v("cam-tool.schema.json"), _v("cam-holder.schema.json")
SRC = {"kind": "example", "ref": "测试用虚构刀具"}


def _tool_lib(tool: dict) -> dict:
    return {"format": "cam-tool/1", "name": "t", "example": True, "tools": [tool]}


def _endmill(**extra) -> dict:
    t = {"id": "EX-EM10", "kind": "flat_endmill", "diameter_mm": 10, "source": SRC}
    t.update(extra)
    return t


def _bar(**holder_extra) -> dict:
    h = {"id": "H1", "iso6261": "A25R-PCLNR12", "bar_d_mm": 25, "min_bore_mm": 32, "f_mm": 17}
    h.update(holder_extra)
    return {"id": "EX-BAR", "kind": "bore", "insert": {"nose_radius_mm": 0.4}, "holder": h, "source": SRC}


def _groove(**extra) -> dict:
    t = {"id": "EX-G", "kind": "groove", "insert": {"nose_radius_mm": 0.2, "width_mm": 3}, "source": SRC}
    t.update(extra)
    return t


def _cut(**extra) -> dict:
    c = {"iso_group": "P", "vc_m_min": {"min": 60, "max": 100}, "fz_mm": {"min": 0.02, "max": 0.05}}
    c.update(extra)
    return c


MEASURED = {"diameter_mm": 9.98, "date": "2026-12-01", "by": "x", "instrument": "y", "u_mm": 0.005}

VALID_TOOLS = {
    "operation_side": _endmill(cutting=[_cut(operation="side")]),
    "operation_slot": _endmill(cutting=[_cut(operation="slot")]),
    "operation_face": _endmill(cutting=[_cut(operation="face")]),
    "operation_general": _endmill(cutting=[_cut(operation="general")]),
    "ref_ae": _endmill(cutting=[_cut(operation="side", ref_ae_mm=1.0)]),
    "ap_min": _endmill(cutting=[_cut(ap_min_mm=0.5, ap_max_mm=3)]),
    "center_true": _endmill(center_cutting=True),
    "center_false_ball": {"id": "B", "kind": "ball_endmill", "diameter_mm": 6, "center_cutting": False, "source": SRC},
    "center_bull": {"id": "R", "kind": "bull_endmill", "diameter_mm": 10, "corner_radius_mm": 1,
                    "center_cutting": True, "source": SRC},
    "face_groove": _groove(face_groove={"first_cut_d_mm": {"min": 47, "max": 53}, "hand": "R"}),
    "face_groove_no_hand": _groove(face_groove={"first_cut_d_mm": {"min": 47, "max": 53}}),
    "bar_material_each": _bar(bar_material="damped"),
    "bar_stiffness_pair": _bar(bar_stiffness_n_per_mm=1200, at_overhang_mm=100),
    "stickout": _bar(bar_material="steel") | {"stickout_mm": 60},
    "measured_full": _endmill(measured=MEASURED),
    "measured_with_corner": _endmill(measured=MEASURED | {"corner_radius_mm": 0}),
    "wear_tolerance": _endmill(wear_tolerance_mm=0.05),
    "field_sources": _endmill(
        measured=MEASURED,
        field_sources={"measured": {"kind": "measured", "ref": "谁、何时", "date": "2026-12-01"}},
    ),
}


@pytest.mark.parametrize("tool", VALID_TOOLS.values(), ids=VALID_TOOLS.keys())
def test_tool_valid(tool):
    errors = [e.message for e in TOOL.iter_errors(_tool_lib(tool))]
    assert not errors, errors


def _bad(base: dict, mutate):
    t = copy.deepcopy(base)
    mutate(t)
    return t


INVALID_TOOLS = {
    "operation_unknown": _bad(VALID_TOOLS["operation_slot"], lambda t: t["cutting"][0].update(operation="pocket")),
    "operation_not_string": _bad(VALID_TOOLS["operation_slot"], lambda t: t["cutting"][0].update(operation=1)),
    "ref_ae_zero": _bad(VALID_TOOLS["ref_ae"], lambda t: t["cutting"][0].update(ref_ae_mm=0)),
    "ref_ae_string": _bad(VALID_TOOLS["ref_ae"], lambda t: t["cutting"][0].update(ref_ae_mm="1")),
    "ap_min_zero": _bad(VALID_TOOLS["ap_min"], lambda t: t["cutting"][0].update(ap_min_mm=0)),
    "ap_min_negative": _bad(VALID_TOOLS["ap_min"], lambda t: t["cutting"][0].update(ap_min_mm=-1)),
    "center_not_boolean": _bad(VALID_TOOLS["center_true"], lambda t: t.update(center_cutting="yes")),
    "center_on_drill": {"id": "D", "kind": "drill", "diameter_mm": 5, "center_cutting": True, "source": SRC},
    "face_groove_on_endmill": _endmill(face_groove={"first_cut_d_mm": {"min": 1, "max": 2}}),
    "face_groove_no_range": _groove(face_groove={"hand": "R"}),
    "face_groove_range_zero": _groove(face_groove={"first_cut_d_mm": {"min": 0, "max": 5}}),
    "face_groove_range_missing_max": _groove(face_groove={"first_cut_d_mm": {"min": 5}}),
    "face_groove_hand_bad": _groove(face_groove={"first_cut_d_mm": {"min": 1, "max": 2}, "hand": "N"}),
    "face_groove_extra": _groove(face_groove={"first_cut_d_mm": {"min": 1, "max": 2}, "x": 1}),
    "bar_material_unknown": _bar(bar_material="wood"),
    "stiffness_without_overhang": _bar(bar_stiffness_n_per_mm=1200),
    "overhang_without_stiffness": _bar(at_overhang_mm=100),
    "stiffness_zero": _bar(bar_stiffness_n_per_mm=0, at_overhang_mm=100),
    "stiffness_string": _bar(bar_stiffness_n_per_mm="1200", at_overhang_mm=100),
    "stickout_zero": _bar() | {"stickout_mm": 0},
    "measured_without_by": _bad(VALID_TOOLS["measured_full"], lambda t: t["measured"].pop("by")),
    "measured_without_date": _bad(VALID_TOOLS["measured_full"], lambda t: t["measured"].pop("date")),
    "measured_without_instrument": _bad(VALID_TOOLS["measured_full"], lambda t: t["measured"].pop("instrument")),
    "measured_without_u": _bad(VALID_TOOLS["measured_full"], lambda t: t["measured"].pop("u_mm")),
    "measured_without_diameter": _bad(VALID_TOOLS["measured_full"], lambda t: t["measured"].pop("diameter_mm")),
    "measured_diameter_zero": _bad(VALID_TOOLS["measured_full"], lambda t: t["measured"].update(diameter_mm=0)),
    "measured_bad_date": _bad(VALID_TOOLS["measured_full"], lambda t: t["measured"].update(date="今天")),
    "measured_extra": _bad(VALID_TOOLS["measured_full"], lambda t: t["measured"].update(wear_mm=0.01)),
    "wear_zero": _endmill(wear_tolerance_mm=0),
    "wear_string": _endmill(wear_tolerance_mm="0.05"),
    "field_sources_bad_kind": _endmill(field_sources={"measured": {"kind": "guess", "ref": "x"}}),
    "field_sources_no_ref": _endmill(field_sources={"measured": {"kind": "measured"}}),
    "unknown_tool_property": _endmill(safety_factor=1.5),
    "unknown_cutting_property": _endmill(cutting=[_cut(safety_factor=1.5)]),
}


@pytest.mark.parametrize("tool", INVALID_TOOLS.values(), ids=INVALID_TOOLS.keys())
def test_tool_invalid(tool):
    assert not TOOL.is_valid(_tool_lib(tool))


def test_new_fields_have_no_defaults():
    """安全系数、磨损容差、补偿限值等不给缺省值：schema 不得带 default（缺了就是未知）。"""
    text = (SCHEMA_DIR / "cam-tool.schema.json").read_text(encoding="utf-8")
    assert '"default"' not in text
    assert '"default"' not in (SCHEMA_DIR / "cam-holder.schema.json").read_text(encoding="utf-8")


def test_new_fields_all_optional():
    required = set(_load(SCHEMA_DIR / "cam-tool.schema.json")["$defs"]["tool"]["required"])
    assert required == {"id", "kind", "source"}


def test_tool_format_version_not_bumped():
    assert not TOOL.is_valid({**_tool_lib(_endmill(center_cutting=True)), "format": "cam-tool/2"})
    assert not HOLDER.is_valid({**_holder_lib(_internal()), "format": "cam-holder/2"})


# ---------- cam-holder ----------


def _holder_lib(h: dict) -> dict:
    return {"format": "cam-holder/1", "name": "t", "example": True, "holders": [h]}


def _internal(**extra) -> dict:
    h = {"id": "H", "use": "internal", "iso6261": "A25R-PCLNR12", "bar_d_mm": 25, "min_bore_mm": 32,
         "f_mm": 17, "insert": {"codes": ["CN"], "size": "1204"}, "source": SRC}
    h.update(extra)
    return h


def _face_groove(**extra) -> dict:
    h = {"id": "FG", "use": "face_groove", "vendor_code": "EXFG2525M-3", "l1_mm": 150, "h_mm": 25,
         "b_mm": 25, "max_depth_mm": 8, "f_mm": 23, "insert": {"groove_width_mm": {"min": 3, "max": 4}},
         "source": SRC}
    h.update(extra)
    return h


VALID_HOLDERS = {
    "face_groove": _face_groove(),
    "internal_bar_material": _internal(bar_material="carbide"),
    "internal_stiffness_pair": _internal(bar_stiffness_n_per_mm=900, at_overhang_mm=120),
    "internal_field_sources": _internal(
        bar_stiffness_n_per_mm=900,
        at_overhang_mm=120,
        field_sources={"bar_stiffness_n_per_mm": {"kind": "catalog", "ref": "kyocera", "page": "12"}},
    ),
}


@pytest.mark.parametrize("h", VALID_HOLDERS.values(), ids=VALID_HOLDERS.keys())
def test_holder_valid(h):
    errors = [e.message for e in HOLDER.iter_errors(_holder_lib(h))]
    assert not errors, errors


INVALID_HOLDERS = {
    "use_unknown": _face_groove(use="face"),
    "bar_material_unknown": _internal(bar_material="wood"),
    "bar_material_on_external": {"id": "E", "use": "external", "iso5608": "PCLNR2525M12", "f_mm": 25,
                                 "insert": {"codes": ["CN"], "size": "1204"}, "source": SRC,
                                 "bar_material": "steel"},
    "stiffness_without_overhang": _internal(bar_stiffness_n_per_mm=900),
    "overhang_without_stiffness": _internal(at_overhang_mm=120),
    "stiffness_negative": _internal(bar_stiffness_n_per_mm=-1, at_overhang_mm=120),
    "unknown_property": _internal(safety_factor=1.5),
}


@pytest.mark.parametrize("h", INVALID_HOLDERS.values(), ids=INVALID_HOLDERS.keys())
def test_holder_invalid(h):
    assert not HOLDER.is_valid(_holder_lib(h))


# ---------- 迁移：已入库的文件全部仍然有效 ----------

TOOL_FILES = sorted(
    p for p in list(LIB_DIR.glob("*.json")) + list((LIB_DIR / "libraries").glob("*.json"))
    if _load(p).get("format") == "cam-tool/1"
)
HOLDER_FILES = sorted(
    p for p in list(LIB_DIR.glob("*.json")) + list((LIB_DIR / "libraries").glob("*.json"))
    if _load(p).get("format") == "cam-holder/1"
)


def test_library_files_found():
    assert len(TOOL_FILES) >= 4 and len(HOLDER_FILES) >= 2


@pytest.mark.parametrize("path", TOOL_FILES, ids=lambda p: p.name)
def test_existing_tool_libraries_still_valid(path):
    errors = [e.message for e in TOOL.iter_errors(_load(path))]
    assert not errors, errors[:3]


@pytest.mark.parametrize("path", HOLDER_FILES, ids=lambda p: p.name)
def test_existing_holder_libraries_still_valid(path):
    errors = [e.message for e in HOLDER.iter_errors(_load(path))]
    assert not errors, errors[:3]


def test_real_library_field_sources_cannot_be_example():
    """ADR-0161 第 3 节（ADR-0162 第 3 节沿用）：真实库（example 不为 true）不许把字段出处写成 example；示例库可以"""
    fs = {"wear_tolerance_mm": {"kind": "example", "ref": "本书设定"}}
    example_lib = _tool_lib(_endmill(field_sources=fs))
    assert not list(TOOL.iter_errors(example_lib))
    real = {**example_lib, "example": False, "tools": [_endmill(field_sources=fs, source={"kind": "catalog", "ref": "x"})]}
    assert list(TOOL.iter_errors(real))
    no_flag = {k: v for k, v in real.items() if k != "example"}
    assert list(TOOL.iter_errors(no_flag))
    assert not list(TOOL.iter_errors({**real, "tools": [_endmill(source={"kind": "catalog", "ref": "x"})]}))   # 去掉 field_sources 就通过：错的正是这一条
    ok = {**real, "tools": [_endmill(field_sources={"wear_tolerance_mm": {"kind": "measured", "ref": "谁、何时"}},
                                     source={"kind": "catalog", "ref": "x"})]}
    assert not list(TOOL.iter_errors(ok))
    cat = {"kind": "catalog", "ref": "x"}
    h = _internal(field_sources={"bar_stiffness_n_per_mm": {"kind": "example", "ref": "本书设定"}}, source=cat)
    assert not list(HOLDER.iter_errors(_holder_lib(h)))
    errs = list(HOLDER.iter_errors({**_holder_lib(h), "example": False}))
    assert errs and all("example" in str(e.message) or "field_sources" in str(list(e.absolute_path)) or e.validator in ("not", "allOf") for e in errs)
    hm = _internal(field_sources={"bar_stiffness_n_per_mm": {"kind": "measured", "ref": "谁、何时"}}, source=cat)
    assert not list(HOLDER.iter_errors({**_holder_lib(hm), "example": False}))
