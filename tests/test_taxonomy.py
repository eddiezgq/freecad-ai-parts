"""零件库分类树（ADR-0142 第 1 步）：树文件合格；公共库每个零件正好落在一个叶节点；核对程序拦得住写错的树；
叶节点下按厂商、系列自动分；企业库里树上没有位置的零件进“未归类”，照样列出。不联网、不调用 LLM。"""

from __future__ import annotations

import copy
import json
from collections import Counter
from pathlib import Path

import pytest

from kb import taxonomy as T
from kb.library import JsonLibrary

ROOT = Path(__file__).resolve().parents[1]
LIB = JsonLibrary(ROOT / "data" / "library")
ROBOT = [c for c in LIB.all() if c["category"] != "fixture_element"]      # 机器人库的零件；夹具元件在另一棵树（ADR-0164）
CATEGORIES = json.loads((ROOT / "schema" / "component.schema.json").read_text(encoding="utf-8"))["properties"]["category"]["enum"]


@pytest.fixture(scope="module")
def tree():
    return T.load()


def test_every_public_part_lands_in_exactly_one_leaf(tree):
    robot = ROBOT
    groups = T.classify(tree, robot)
    assert groups[T.UNCLASSIFIED] == []
    assert sum(len(v) for v in groups.values()) == len(robot) == 85
    # 与按品类、参数直接数的结果相同
    want = Counter()
    for c in robot:
        p = {k: v.get("value") for k, v in c["params"].items()}
        want[{"smart_actuator": "actuator", "gripper": f"ee_{p.get('gripper_type')}",
              "linear_module": f"lm_{p.get('drive_type')}"}.get(c["category"], c["category"])] += 1
    assert {k: len(v) for k, v in groups.items() if v} == dict(want)


def test_every_public_fixture_element_lands_in_the_fixture_tree():
    """厂商目录录入的夹具元件（ADR-0164 第 1b 步）落在夹具元件库的叶节点上，没有未归类的"""
    fixture = [c for c in LIB.all() if c["category"] == "fixture_element"]
    assert len(fixture) >= 12
    groups = T.classify(T.load(ROOT / "data" / "taxonomy" / "fixture.json"), fixture)
    assert groups[T.UNCLASSIFIED] == [] and sum(len(v) for v in groups.values()) == len(fixture)
    # 第 1 批 12 块基础板；第 2 批（A3，ADR-0177）钻套、T 形螺栓、DIN 6321 定位销各落在自己的叶节点
    assert len(groups["fx_base_plate"]) == 12 and len(groups["fx_bushing_press_fit"]) == 54
    assert len(groups["fx_bushing_renewable"]) == 52 and len(groups["fx_t_slot_bolt"]) == 80
    assert len(groups["fx_pin_round"]) == 14 and len(groups["fx_pin_diamond"]) == 14


def test_every_category_and_every_split_value_has_a_leaf(tree):
    """任何合格的零件都有位置：每个品类在某一棵树（机器人库，或 ADR-0164 的夹具元件库）里有叶节点，
    且只在一棵树里；按参数分的品类，参数枚举的每个值都有叶节点"""
    by_cat: dict[str, list[dict]] = {}
    tree_of: dict[str, str] = {}
    for t in [tree] + [T.load(p) for p in sorted((ROOT / "data" / "taxonomy").glob("*.json")) if p.name != "robot.json"]:
        for leaf in T.leaves(t):
            cat = leaf["match"]["category"]
            assert tree_of.setdefault(cat, t["id"]) == t["id"], f"{cat} 出现在两棵树里"
            by_cat.setdefault(cat, []).append(leaf["match"])
    assert set(by_cat) == set(CATEGORIES)
    for cat, matches in by_cat.items():
        names = {n for m in matches for n in (m.get("params") or {})}
        for name in names:
            got = {v for m in matches for v in ([m["params"][name]] if not isinstance(m["params"][name], list) else m["params"][name])}
            assert got == set(T._category_params(cat)[name]), (cat, name)


def test_outline_counts_vendors_and_placeholders(tree):
    out = T.outline(tree, ROBOT)
    assert [n.key for n in out] == ["components", "templates"]                       # 没有未归类
    comps = T.find(out, "components")
    assert len(comps.ids) == 85 and not T.find(out, "templates").ids
    act = T.find(out, "actuator")
    assert act.category == "smart_actuator" and [c.name for c in act.children] == ["ROBOTIS"] and len(act.ids) == 31
    belt = T.find(out, "lm_belt")
    assert belt.children[0].key == "lm_belt/Festo SE & Co. KG" and belt.children[0].auto
    assert set(belt.ids) == {c["id"] for c in LIB.all("linear_module") if c["params"]["drive_type"]["value"] == "belt"}
    sensor = T.find(out, "sensor")
    assert sensor.empty and sensor.note and not sensor.children                       # 空位照样在树上
    assert T.find(out, "humanoid").empty and T.find(out, "templates").note


def test_series_split_only_when_a_vendor_has_several():
    tree = {"nodes": [{"id": "a", "name": "甲", "name_en": "A", "match": {"category": "smart_actuator"}}]}
    comps = [{"id": f"smart_actuator.v.{i}", "category": "smart_actuator", "vendor": "V", "model": f"M{i}", "series": s}
             for i, s in enumerate(["X", "X", "P"])]
    v = T.outline(tree, comps)[0].children[0]
    assert [c.name for c in v.children] == ["P", "X"] and [len(c.ids) for c in v.children] == [1, 2]
    v1 = T.outline(tree, comps[:2])[0].children[0]
    assert v1.children == [] and len(v1.ids) == 2


def test_enterprise_part_without_a_place_is_listed_as_unclassified(tree):
    odd = {"id": "linear_module.acme.x1", "category": "linear_module", "vendor": "ACME", "model": "X1", "params": {}}
    out = T.outline(tree, [*ROBOT, odd])
    assert out[-1].key == T.UNCLASSIFIED and out[-1].ids == [odd["id"]] and out[-1].name_en == "Unclassified"


def test_check_catches_bad_trees(tree):
    bad = copy.deepcopy(tree)
    for node, _ in T.walk(bad["nodes"]):
        if node["id"] == "lm_belt":
            node["match"]["params"] = {"drive_type": "chain"}
        if node["id"] == "ee_needle":
            node["match"]["params"] = {"needle_colour": "red"}
        if node["id"] == "drone":
            node["id"] = "reducer"
    problems = T.check(bad)
    assert any("'chain' 不在品类 linear_module 的枚举里" in p for p in problems)
    assert any("品类 gripper 没有参数 needle_colour" in p for p in problems)
    assert any("节点 id 重复" in p and "reducer" in p for p in problems)
    assert T.check(tree) == []


def test_overlapping_leaves_are_an_error():
    tree = {"nodes": [{"id": "a", "name": "甲", "name_en": "A", "match": {"category": "gripper"}},
                      {"id": "b", "name": "乙", "name_en": "B", "match": {"category": "gripper", "params": {"gripper_type": "needle"}}}]}
    needle = next(c for c in LIB.all("gripper") if c["params"]["gripper_type"]["value"] == "needle")
    with pytest.raises(T.TaxonomyError, match="同时落在 a、b"):
        T.classify(tree, [needle])


def test_load_rejects_schema_errors(tmp_path):
    p = tmp_path / "t.json"
    p.write_text(json.dumps({"format": "taxonomy/1", "id": "x", "name": "x", "name_en": "x",
                             "nodes": [{"id": "a", "name": "甲", "name_en": "A", "match": {"category": "gripper"},
                                        "children": [{"id": "b", "name": "乙", "name_en": "B"}]}]}), encoding="utf-8")
    with pytest.raises(T.TaxonomyError, match="t.json 有问题"):
        T.load(p)
