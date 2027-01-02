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


# ---------------------------------------------------------------- S38：第七次盲测，和 S37 没成的 7 件重跑
S38 = ROOT / "examples/fixtures/blind-s38"


def test_s38_blind_and_rerun_are_scored_apart():
    parts = json.loads((S38 / "list.json").read_text(encoding="utf-8"))["parts"]
    first, again = (json.loads((S38 / f"{n}.json").read_text(encoding="utf-8")) for n in ("first", "again"))
    assert [(r["id"], r["kind"]) for r in first["rows"]] == [(p["id"], p["kind"]) for p in parts]
    assert {r["id"] for r in again["rows"]} == {r["id"] for r in load("first.json")["rows"] if not r["route"]}      # 重跑的正是 S37 没成的
    assert not {r["id"] for r in again["rows"]} & {p["id"] for p in parts} and "goal" not in again["totals"]
    assert not {p["id"] for p in parts} & {p["id"] for p in load("list.json")["parts"]}
    for d in (first, again):
        ok = [r for r in d["rows"] if r["route"]]
        assert d["totals"]["of"] == len(d["rows"]) and d["totals"]["with_fixture"] == len(ok)
        assert d["totals"]["gaps"] == dict(Counter(r["gap"] for r in d["rows"] if not r["route"]))
        assert all(r["s_star"] >= 3.931 for r in ok) and all(r["why"] for r in d["rows"] if not r["route"])
    t = first["totals"]
    assert t["of"] == 10 and t["goal"] == 6 and t["met"] == (t["with_fixture"] >= 6)


# ---------------------------------------------------------------- S39：第八次盲测（新来源），和 S38 没成的 3 件圆件重跑
S39 = ROOT / "examples/fixtures/blind-s39"


def test_s39_blind_and_rerun_are_scored_apart():
    lst, first, again = (json.loads((S39 / f"{n}.json").read_text(encoding="utf-8")) for n in ("list", "first", "again"))
    parts = lst["parts"]
    assert [(r["id"], r["kind"]) for r in first["rows"]] == [(p["id"], p["kind"]) for p in parts] and first["program"] == lst["program"]
    assert {r["id"] for r in again["rows"]} <= {r["id"] for r in json.loads((S38 / "first.json").read_text(encoding="utf-8"))["rows"] if not r["route"]}
    assert not {r["id"] for r in again["rows"]} & {p["id"] for p in parts} and "goal" not in again["totals"]
    for d in (first, again):
        ok = [r for r in d["rows"] if r["route"]]
        assert d["totals"]["of"] == len(d["rows"]) and d["totals"]["with_fixture"] == len(ok)
        assert d["totals"]["gaps"] == dict(Counter(r["gap"] for r in d["rows"] if not r["route"]))
        assert all(r["s_star"] >= 3.931 for r in ok) and all(r["why"] for r in d["rows"] if not r["route"])
    t = first["totals"]
    assert t["of"] == 10 and t["goal"] == 6 and t["met"] == (t["with_fixture"] >= 6)
    assert all(40 <= max(p["size_mm"]) <= 400 for p in parts)


# ---------------------------------------------------------------- S40：第九次盲测（同 S39 的来源），和没成的 5 件重跑
S40 = ROOT / "examples/fixtures/blind-s40"


def test_s40_blind_uses_new_parts_and_keeps_old_scores():
    lst, first, again = (json.loads((S40 / f"{n}.json").read_text(encoding="utf-8")) for n in ("list", "first", "again"))
    old = json.loads((S39 / "first.json").read_text(encoding="utf-8"))
    parts = lst["parts"]
    assert [(r["id"], r["kind"]) for r in first["rows"]] == [(p["id"], p["kind"]) for p in parts] and first["program"] == lst["program"]
    assert not {p["id"] for p in parts} & {r["id"] for r in old["rows"]}
    failed = {r["id"] for d in (old, first) for r in d["rows"] if not r["route"]}
    assert {r["id"] for r in again["rows"]} <= failed and "goal" not in again["totals"]
    for d in (first, again):
        ok = [r for r in d["rows"] if r["route"]]
        assert d["totals"]["of"] == len(d["rows"]) and d["totals"]["with_fixture"] == len(ok)
        assert d["totals"]["gaps"] == dict(Counter(r["gap"] for r in d["rows"] if not r["route"]))
        assert all(r["s_star"] >= 3.931 for r in ok) and all(r["why"] for r in d["rows"] if not r["route"])
    t = first["totals"]
    assert t["of"] == 10 and t["goal"] == 6 and t["met"] == (t["with_fixture"] >= 6)
    assert not any("error" in r for r in first["rows"])                   # 一件都不超时


# ---------------------------------------------------------------- S41：第十次盲测（同一来源），和照着改程序的 9 件试做
S41 = ROOT / "examples/fixtures/blind-s41"


def test_s41_blind_uses_new_parts_and_tryout_is_apart():
    lst, first, tryout = (json.loads((S41 / f"{n}.json").read_text(encoding="utf-8")) for n in ("list", "first", "tryout"))
    parts, used = lst["parts"], {p["id"] for d in (S39, S40) for p in json.loads((d / "list.json").read_text(encoding="utf-8"))["parts"]}
    assert [(r["id"], r["kind"]) for r in first["rows"]] == [(p["id"], p["kind"]) for p in parts] and first["program"] == lst["program"]
    assert not {p["id"] for p in parts} & used and {r["id"] for r in tryout["rows"]} <= used
    ok, t = [r for r in first["rows"] if r["route"]], first["totals"]
    assert t["of"] == 10 and t["with_fixture"] == len(ok) and t["goal"] == 6 and t["met"] == (len(ok) >= 6)
    assert t["gaps"] == dict(Counter(r["gap"] for r in first["rows"] if not r["route"]))
    assert all(r["s_star"] >= 3.931 for r in ok) and all(r["why"] for r in first["rows"] if not r["route"])
    assert all((r["outcome"] == "passed") == (r["s_star"] is not None and r["s_star"] >= tryout["required"]) for r in tryout["rows"])
    assert tryout["passed"] == sum(r["outcome"] == "passed" for r in tryout["rows"])


# ---------------------------------------------------------------- S42：第十一次盲测（同一来源），和 6 件高轮毂试做
S42 = ROOT / "examples/fixtures/blind-s42"


def test_s42_blind_uses_new_parts_and_tryout_is_apart():
    lst, first, tryout = (json.loads((S42 / f"{n}.json").read_text(encoding="utf-8")) for n in ("list", "first", "tryout"))
    parts, used = lst["parts"], {p["id"] for d in (S39, S40, S41) for p in json.loads((d / "list.json").read_text(encoding="utf-8"))["parts"]}
    assert [(r["id"], r["kind"]) for r in first["rows"]] == [(p["id"], p["kind"]) for p in parts] and first["program"] == lst["program"]
    assert not {p["id"] for p in parts} & used and {r["id"] for r in tryout["rows"]} <= used
    ok, t = [r for r in first["rows"] if r["route"]], first["totals"]
    assert t["of"] == 10 and t["with_fixture"] == len(ok) and t["goal"] == 7 and t["met"] == (len(ok) >= 7)
    assert t["gaps"] == dict(Counter(r["gap"] for r in first["rows"] if not r["route"]))
    assert all(r["s_star"] >= 3.931 for r in ok) and all(r["why"] for r in first["rows"] if not r["route"])
    assert all(r["gap"] == "超时" and not r["route"] for r in first["rows"] if r.get("error") == "timeout")   # 到点没交出答案就是没成
    assert all((r["outcome"] == "passed") == (r["s_star"] is not None and r["s_star"] >= tryout["required"]) for r in tryout["rows"])
    assert tryout["passed"] == sum(r["outcome"] == "passed" for r in tryout["rows"])
