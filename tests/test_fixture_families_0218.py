"""ADR-0218 S2a：自研元件族表（schema/rules/fixture-families）与格式改动（元件状态 design、参数取值方式 design）。

- 每个族引用的规则号、来源 id 都在表里；参数名是元件品类里的参数；按哪一行认在种类功能表里有
- 能力的输入：出处来的要写来源，给了数的要有来源
- 元件 status 可以是 design，参数 method 可以是 design（设计值要写来源文档：族表）
"""

import json
from pathlib import Path

from tests.test_schema import _validator

ROOT = Path(__file__).resolve().parent.parent
FAM = json.loads((ROOT / "schema" / "rules" / "fixture-families.json").read_text(encoding="utf-8"))
KF = json.loads((ROOT / "schema" / "rules" / "fixture-kind-functions.json").read_text(encoding="utf-8"))
CAT = (ROOT / "schema" / "categories" / "fixture_element.schema.json").read_text(encoding="utf-8")


def _cat_params() -> set[str]:
    names = set()

    def walk(o):
        if isinstance(o, dict):
            if "params" in o and isinstance(o["params"], dict) and "properties" in o["params"]:
                names.update(o["params"]["properties"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(json.loads(CAT))
    return names


def test_every_rule_and_source_is_used():
    used_src = set()
    for f in FAM["families"]:
        used_rules = {p["rule"] for p in f["params"] if p["how"] == "rule"}
        assert used_rules == {r["id"] for r in f["rules"]}
        for r in f["rules"]:
            used_src |= set(r.get("sources", []))
        for c in f["capacities"]:
            used_src |= set(c["sources"]) | {i["source"] for i in c["inputs"] if "source" in i}
    assert used_src == {s["id"] for s in FAM["sources"]}


def test_design_doc_is_registered():
    from kb.sources import SourceRegistry
    reg = SourceRegistry.load()
    assert reg.sources["fap-design"].approved
    assert "src-fap-fixture-families" in {d.id if hasattr(d, "id") else d for d in reg.sources["fap-design"].documents}


def test_references_resolve():
    srcs = {s["id"] for s in FAM["sources"]}
    for f in FAM["families"]:
        rules = {r["id"] for r in f["rules"]}
        assert len(rules) == len(f["rules"])
        params = _cat_params()
        for p in f["params"]:
            assert p["name"] in params, p["name"]
            if p["how"] == "rule":
                assert p.get("rule") in rules, p
        for r in f["rules"]:
            assert set(r.get("sources", [])) <= srcs and r["reason"].strip()
        for c in f["capacities"]:
            assert set(c["sources"]) <= srcs
            for i in c["inputs"]:
                if i["how"] == "source" or "value" in i:
                    assert i.get("source") in srcs, i
        rows = [e for e in KF["entries"] if e["kind"] == f["kind"]]
        if f["function_row"] == "base":
            assert any("when_param" not in e for e in rows)
        else:
            assert any(e.get("when_param") == f["function_row"] for e in rows)


def test_status_and_method_design_are_allowed():
    pv = _validator("common/param-value.schema.json")
    ok = {"value": 36.0, "method": "design", "confidence": 1.0, "reviewed": False,
          "source": {"doc": "src-fap-fixture-families", "note": "side_clamp_screw R1：本体 3d"}}
    assert not list(pv.iter_errors(ok))
    bad = dict(ok, source={"note": "没写来源文档"})
    assert list(pv.iter_errors(bad))
    comp = json.loads(next((ROOT / "data/library/fixture_element").glob("*03083-12050.json")).read_text(encoding="utf-8"))
    cv = _validator("component.schema.json")
    assert not list(cv.iter_errors(dict(comp, status="design")))
    assert list(cv.iter_errors(dict(comp, status="prototype")))
