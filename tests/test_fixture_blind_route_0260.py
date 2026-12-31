"""ADR-0260 S37：第六次盲测的成绩单要和名单对得上，没成的逐件有原因，MyCNC 的几何不进仓库。"""
import json
from collections import Counter
from pathlib import Path

from engine.fixture import route as RT

ROOT = Path(__file__).resolve().parents[1]
S37 = ROOT / "examples/fixtures/blind-s37"


def load(name):
    return json.loads((S37 / name).read_text(encoding="utf-8"))


def test_every_listed_part_is_scored_once_in_order():
    parts, d = load("list.json")["parts"], load("first.json")
    assert [(r["id"], r["source"], r["kind"]) for r in d["rows"]] == [(p["id"], p["source"], p["kind"]) for p in parts]


def test_totals_come_from_the_rows_and_the_goal_is_not_called_met():
    d = load("first.json")
    rows, t = d["rows"], d["totals"]
    ok = [r for r in rows if r["route"]]
    assert t["of"] == len(rows) == 20 and t["with_fixture"] == len(ok) and t["met"] == (len(ok) >= t["goal"])
    assert t["by_route"] == dict(Counter(r["route"] for r in ok)) and set(t["by_route"]) <= set(RT.ROUTES)
    assert t["by_source"] == {s: [sum(r["source"] == s for r in ok), sum(r["source"] == s for r in rows)] for s in ("nist", "mycnc")}
    assert t["guess_right"] == sum(r["guess"] == r["route"] for r in ok)
    assert t["gaps"] == dict(Counter(r["gap"] for r in rows if not r["route"]))


def test_a_pass_holds_and_a_miss_says_why():
    for r in load("first.json")["rows"]:
        if r["route"]:
            assert r["s_star"] >= 3.931 and "why" not in r, r["id"]
        else:
            assert r["gap"] and r["why"] and "s_star" not in r, r["id"]
        if r.get("error"):
            assert r["route"] is None, r["id"]


def test_no_copyleft_geometry_in_the_repo():
    names = {p["id"] for p in load("list.json")["parts"] if p["source"] == "mycnc"}
    assert len(names) == 10
    assert not [f for f in (ROOT / "examples/fixtures").rglob("*") if any(n in f.name for n in names)]
    assert not [p["id"] for p in load("list.json")["parts"] if p["source"] == "mycnc" and {"size_mm", "faces"} & set(p)]
