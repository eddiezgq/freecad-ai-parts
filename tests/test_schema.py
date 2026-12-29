"""schema 测试。

- schema/ 下每个 *.schema.json 必须是合法的 JSON Schema（Draft 2020-12），$id 唯一
- tests/fixtures/ 下的合法样例必须通过校验，非法样例必须被拒绝
- 每种端口类型至少 1 个合法样例和 1 个非法样例（实施细则第九节）
- 端口类型的 x-connects-to 必须指向已定义的类型且互相对称
"""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_DIR = ROOT / "schema"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SCHEMA_FILES = sorted(SCHEMA_DIR.rglob("*.schema.json"))
ID_BASE = "https://github.com/eddiezgq/freecad-ai-parts/schema/"


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _registry() -> Registry:
    resources = [(s["$id"], Resource.from_contents(s)) for s in map(_load, SCHEMA_FILES)]
    return Registry().with_resources(resources)


REGISTRY = _registry()


def _validator(relative_id: str) -> Draft202012Validator:
    schema = REGISTRY.contents(ID_BASE + relative_id)
    return Draft202012Validator(schema, registry=REGISTRY)


def _fixtures(group: str, kind: str) -> list[Path]:
    return sorted((FIXTURES / group / kind).glob("*.json"))


# ---------- schema 本身 ----------


@pytest.mark.parametrize("path", SCHEMA_FILES, ids=lambda p: str(p.relative_to(SCHEMA_DIR)))
def test_schema_is_valid(path: Path):
    Draft202012Validator.check_schema(_load(path))


def test_schema_ids_unique_and_match_paths():
    for path in SCHEMA_FILES:
        expected = ID_BASE + path.relative_to(SCHEMA_DIR).as_posix()
        assert _load(path)["$id"] == expected, path


# ---------- 参数值 ----------

PV = "common/param-value.schema.json"


@pytest.mark.parametrize("path", _fixtures("param-value", "valid"), ids=lambda p: p.stem)
def test_param_value_valid(path: Path):
    errors = list(_validator(PV).iter_errors(_load(path)["instance"]))
    assert not errors, [e.message for e in errors]


@pytest.mark.parametrize("path", _fixtures("param-value", "invalid"), ids=lambda p: p.stem)
def test_param_value_invalid(path: Path):
    assert not _validator(PV).is_valid(_load(path)["instance"]), _load(path)["why"]


# ---------- 端口 ----------

PORT = "port.schema.json"
PORT_TYPE_FILES = sorted((SCHEMA_DIR / "port-types").glob("*.schema.json"))
PORT_TYPES = [p.name.removesuffix(".schema.json") for p in PORT_TYPE_FILES]


@pytest.mark.parametrize("path", _fixtures("ports", "valid"), ids=lambda p: p.stem)
def test_port_valid(path: Path):
    errors = list(_validator(PORT).iter_errors(_load(path)["instance"]))
    assert not errors, [e.message for e in errors]


@pytest.mark.parametrize("path", _fixtures("ports", "invalid"), ids=lambda p: p.stem)
def test_port_invalid(path: Path):
    assert not _validator(PORT).is_valid(_load(path)["instance"]), _load(path)["why"]


def test_port_type_count():
    """V1 的 8 种，加 ADR-0164 的孔系连接 mechanical.grid_hole，ADR-0177 的零点 mechanical.zero_point、T 形槽 mechanical.t_slot"""
    assert len(PORT_TYPES) == 11


@pytest.mark.parametrize("port_type", PORT_TYPES)
def test_each_port_type_has_valid_and_invalid_samples(port_type: str):
    def types(kind: str) -> set[str]:
        return {_load(p)["instance"].get("type") for p in _fixtures("ports", kind)}

    assert port_type in types("valid")
    assert port_type in types("invalid")


def test_connects_to_is_known_and_symmetric():
    connects = {t: _load(f)["x-connects-to"] for t, f in zip(PORT_TYPES, PORT_TYPE_FILES)}
    for t, targets in connects.items():
        for target in targets:
            assert target in connects, f"{t} -> 未定义的 {target}"
            assert t in connects[target], f"{t} -> {target} 不对称"


# ---------- 组件、需求、系统 ----------

TOP_LEVEL = {
    "component": "component.schema.json",
    "requirement": "requirement.schema.json",
    "system": "system.schema.json",
    "extraction": "extraction.schema.json",
    "fea-study": "fea-study.schema.json",          # ADR-0093
    "ortho-material": "ortho-material.schema.json",  # ADR-0313
    "crack-growth": "crack-growth.schema.json",    # ADR-0326
    "fea-design": "fea-design.schema.json",        # ADR-0338
    "fea-topology": "fea-topology.schema.json",    # ADR-0355
    "mbd-model": "mbd-model.schema.json",          # ADR-0097
    "mbd-study": "mbd-study.schema.json",          # ADR-0097 D7b
    "cam-machine": "cam-machine.schema.json",      # ADR-0105
    "cam-tool": "cam-tool.schema.json",            # ADR-0105
    "cam-post": "cam-post.schema.json",            # ADR-0109
    "cam-holder": "cam-holder.schema.json",        # ADR-0112
    "robot-concept": "robot-concept.schema.json",  # ADR-0116
    "taxonomy": "taxonomy.schema.json",            # ADR-0142
    "robot-templates": "robot-template.schema.json",  # ADR-0142 第 8 节
    "fixture-record": "fixture-record.schema.json",    # ADR-0164 第 11 节
    "fixture-ledger": "fixture-ledger.schema.json",    # ADR-0164 第 11 节
    "fixture-scheme-record": "fixture-scheme-record.schema.json",  # ADR-0260 S15
    "fixture-intake-record": "fixture-intake-record.schema.json",  # ADR-0260 S17
    "part-requirements": "part-requirements.schema.json",  # ADR-0164 第 13.1 节
    "process-plan": "process-plan.schema.json",            # ADR-0191
    "catalog-index": "catalog-index.schema.json",          # ADR-0260 S7
}


def _cases(kind: str) -> list[tuple[str, Path]]:
    return [(g, p) for g in TOP_LEVEL for p in _fixtures(g, kind)]


@pytest.mark.parametrize("group,path", _cases("valid"), ids=lambda x: getattr(x, "stem", x))
def test_top_level_valid(group: str, path: Path):
    errors = list(_validator(TOP_LEVEL[group]).iter_errors(_load(path)["instance"]))
    assert not errors, [e.message for e in errors]


@pytest.mark.parametrize("group,path", _cases("invalid"), ids=lambda x: getattr(x, "stem", x))
def test_top_level_invalid(group: str, path: Path):
    assert not _validator(TOP_LEVEL[group]).is_valid(_load(path)["instance"]), _load(path)["why"]


def test_requirement_bus_enum_matches_port_type():
    req = _load(SCHEMA_DIR / "requirement.schema.json")["properties"]["fieldbus_protocol"]["enum"]
    port = _load(SCHEMA_DIR / "port-types" / "signal.fieldbus.schema.json")
    port_enum = port["properties"]["spec"]["properties"]["protocol"]["allOf"][1]["properties"]["value"]["anyOf"][0]["enum"]
    assert req == port_enum


def test_catalog_index_kinds_match_fixture_element():
    """总表的元件种类 = fixture_element 的 element_kind 词表 + other，词表加了种类这里要跟着加。"""
    def enum(o):
        if isinstance(o, dict):
            if "hydraulic_swing_clamp" in (o.get("enum") or []):
                return o["enum"]
            o = list(o.values())
        return next((r for v in o if isinstance(v, (dict, list)) and (r := enum(v))), None)

    kinds = enum(_load(SCHEMA_DIR / "categories" / "fixture_element.schema.json"))
    entry = _load(SCHEMA_DIR / "catalog-index.schema.json")["$defs"]["entry"]
    assert entry["properties"]["element_kind"]["enum"] == [*kinds, "other"]


def test_component_and_system_id_patterns_match():
    comp = _load(SCHEMA_DIR / "component.schema.json")["properties"]["id"]["pattern"]
    system = _load(SCHEMA_DIR / "system.schema.json")
    ref = system["properties"]["components"]["items"]["properties"]["component"]["pattern"]
    assert comp == ref


CATEGORY_FILES = sorted((SCHEMA_DIR / "categories").glob("*.schema.json"))


@pytest.mark.parametrize("path", CATEGORY_FILES, ids=lambda p: p.stem)
def test_each_category_has_valid_and_invalid_samples(path: Path):
    category = path.name.removesuffix(".schema.json")

    def categories(kind: str) -> set[str]:
        return {_load(p)["instance"].get("category") for p in _fixtures("component", kind)}

    assert category in categories("valid")
    assert category in categories("invalid")


@pytest.mark.parametrize("path", CATEGORY_FILES, ids=lambda p: p.stem)
def test_key_fields_are_declared_params(path: Path):
    schema = _load(path)
    declared = set(schema["properties"]["params"]["properties"])
    assert set(schema["x-key-fields"]) <= declared


# ---------- 分析结果与材料（ADR-0056） ----------


@pytest.mark.parametrize(("group", "schema"), [("analysis-result", "analysis-result.schema.json"),
                                                ("material", "material.schema.json")])
def test_analysis_fixtures(group: str, schema: str):
    valid, invalid = _fixtures(group, "valid"), _fixtures(group, "invalid")
    assert valid and invalid
    for path in valid:
        errors = list(_validator(schema).iter_errors(_load(path)["instance"]))
        assert not errors, (path.name, [e.message for e in errors])
    for path in invalid:
        assert not _validator(schema).is_valid(_load(path)["instance"]), (path.name, _load(path)["why"])


def test_process_plan_aux_feature_faces_match_part_requirements():
    """工序数据的辅助特征指面写法与零件要求的特征完全相同（ADR-0191 第 3 条），B1c 用同一套指面核对"""
    pr = _load(SCHEMA_DIR / "part-requirements.schema.json")["properties"]["features"]["items"]["properties"]
    pp = _load(SCHEMA_DIR / "process-plan.schema.json")["$defs"]["aux_feature"]["properties"]
    assert pp["faces"]["items"] == pr["faces"]["items"]
    assert pp["kind"] == pr["kind"]
