"""ADR-0215 G1：组合夹具的种类功能表、组合规则表。

- 种类名都是元件品类 schema 里的 element_kind，品类里的每个种类都有一行不带 when_param 的基本行
- 带 when_param 的行，同一种类必须也有基本行；同一种类同一 when_param 只有一行
- 引用的组合规则都在规则表里；能往上叠或有功能面的种类至少有一条规则
- 功能面法向是单位轴向量；功能面 id 在一行内不重复
- 规则 id 不重复；规则里的端口类型都在 schema/port-types 里
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULES = ROOT / "schema" / "rules"


def _load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def _kinds_in_category() -> list[str]:
    def find(o):
        if isinstance(o, dict):
            if "enum" in o and "base_plate" in o["enum"]:
                return o["enum"]
            o = list(o.values())
        if isinstance(o, list):
            for v in o:
                r = find(v)
                if r:
                    return r
        return None
    return find(_load(ROOT / "schema" / "categories" / "fixture_element.schema.json"))


KF = _load(RULES / "fixture-kind-functions.json")
CR = _load(RULES / "fixture-compose-rules.json")


def test_every_category_kind_has_one_base_row():
    cat = _kinds_in_category()
    base = [e["kind"] for e in KF["entries"] if "when_param" not in e]
    assert sorted(base) == sorted(cat)
    assert {e["kind"] for e in KF["entries"]} <= set(cat)


def test_when_param_rows_unique_and_backed_by_base_row():
    seen = set()
    base = {e["kind"] for e in KF["entries"] if "when_param" not in e}
    for e in KF["entries"]:
        key = (e["kind"], e.get("when_param"))
        assert key not in seen, key
        seen.add(key)
        if "when_param" in e:
            assert e["kind"] in base, e["kind"]


def test_referenced_rules_exist():
    ids = [r["id"] for r in CR["entries"]]
    assert len(ids) == len(set(ids))
    for e in KF["entries"]:
        assert set(e["rules"]) <= set(ids), e["kind"]
        if e["faces"] or e["stack"]:
            assert e["rules"], e["kind"]


def test_face_normals_are_unit_axes():
    for e in KF["entries"]:
        fids = [f["id"] for f in e["faces"]]
        assert len(fids) == len(set(fids)), e["kind"]
        for f in e["faces"]:
            for n in f["normals"]:
                assert sum(abs(v) for v in n) == 1, (e["kind"], f["id"], n)


def test_rule_port_types_exist():
    types = {p.name.removesuffix(".schema.json") for p in (ROOT / "schema" / "port-types").glob("*.schema.json")}
    for r in CR["entries"]:
        assert r["lower"]["port_type"] in types and r["upper"]["port_type"] in types, r["id"]


def test_limits_match_current_search():
    # G1 的表照现有搜索改写：垫底件数上限与 engine/fixture/assemble.py 的 MAX_BASE 相同
    from engine.fixture import assemble
    assert CR["limits"]["max_base"] == assemble.MAX_BASE


def test_max_chain_is_base_plus_one():
    assert CR["limits"]["max_chain"] == CR["limits"]["max_base"] + 1


def test_used_kinds_match_current_search_groups():
    # G1 照现有搜索改写：有功能面的种类集合、各自能做什么，与 assemble 的分组一一对应
    from engine.fixture import assemble as A
    can = {}
    for e in KF["entries"]:
        if e.get("when_param") == "stop_screw_thread":
            continue                                   # 可调挡块的覆盖行下面另查
        for f in e["faces"]:
            can.setdefault(e["kind"], set()).update(f["can"])
    role = {**dict.fromkeys(A.RIGID, "support"), **dict.fromkeys(A.PAD, "support"),
            "adjustable_support": "support", **dict.fromkeys(A.SIDE, "locate"),
            **dict.fromkeys(A.CLAMPS, "clamp"), **dict.fromkeys(A.WORK, "aux_support"),
            **dict.fromkeys(A.SIDE_CLAMPS, "clamp")}                   # 侧压器（ADR-0222 C2b）
    groups = {k: {v} for k, v in role.items()}
    assert can == groups
    # 可调挡块：顶丝端头能定位，也能侧压（ADR-0215 G3），推力水平
    adj = next(e for e in KF["entries"] if e.get("when_param") == "stop_screw_thread")
    assert [set(f["can"]) for f in adj["faces"]] == [{"locate", "clamp"}]
    down = [0, 0, -1]
    for e in KF["entries"]:
        for f in e["faces"]:
            if "clamp" in f["can"] and f["at"] in ("screw_tip", "push_face"):   # 顶丝端头、侧压器推压面：推力水平
                assert f["normals"] and all(n[2] == 0 for n in f["normals"]), e["kind"]
            elif "clamp" in f["can"]:
                assert f["normals"] == [down], e["kind"]
    stack = {e["kind"] for e in KF["entries"] if e["stack"]}
    assert stack == set(A.RIGID)


def test_needs_are_real_param_names():
    lib = ROOT / "data" / "library" / "fixture_element"
    names = set()
    for p in lib.glob("*.json"):
        names |= set(_load(p)["params"])
    names |= set(json.dumps(_load(ROOT / "schema" / "categories" / "fixture_element.schema.json")).split('"'))
    for e in KF["entries"]:
        for f in e["faces"]:
            for n in f.get("needs", []) + [f.get("adjust_param"), f.get("force_param")]:
                if n:
                    assert n in names, (e["kind"], n)
