"""程序自己选路（ADR-0260 S34）"""

import json
from pathlib import Path

import pytest

from engine.fixture import route as RT
from tests.test_fixture_design_0260 import _block
from tools.fixture_m1 import route as TR

ROOT = Path(__file__).resolve().parents[1]
O = RT.Option
PIN = (("pin-c10.16", 1, "专用件"),)
JAW = (("软钳口（一副）", 2, RT.JAWS),)


def test_kind_of_a_way():
    assert RT.kind("vise", ()) == "ready" and RT.kind("chuck", ()) == "ready"
    assert RT.kind("site", ()) == RT.kind("soft", JAW) == RT.kind("chuck", JAW) == "adapt"
    assert RT.kind("pins", PIN) == RT.kind("soft", JAW + PIN) == "special"


def test_cheaper_route_wins_whatever_it_holds():
    a, b, c = O("adapt", "site", 9.0, holes=8), O("plate", "site", 4.0), O("special", "pins", 20.0, make=PIN)
    assert RT.pick([a, c, b]) == b and RT.pick([c, a]) == a and RT.pick([]) is None
    assert RT.pick([a, O("adapt", "flat4", 5.0, holes=6)]).family == "flat4"          # 同一条路：打孔少的先
    assert RT.pick([O("adapt", "soft", 9.0, make=JAW), a]) == a                        # 再先看要做的东西


def test_skipped_routes_are_explained_and_unknown_is_not_failed():
    got = RT.explain(O("adapt", "site", 5.0), {"ready": "没有平行的侧面"})
    assert got == [{"route": "ready", "why": "没有平行的侧面"}, {"route": "plate", "why": "没有算过"}]
    assert [x["route"] for x in RT.explain(None, {})] == list(RT.ROUTES)


def test_guess_follows_the_near_ones():
    routes = {"a": "plate", "b": "adapt", "c": "adapt", "d": "adapt"}
    assert RT.guess([("a", 0.0), ("b", 0.5)], routes, list(RT.ROUTES))[0] == "plate"
    g = RT.guess([], routes, list(RT.ROUTES))
    assert g[0] == "adapt" and sorted(g) == sorted(RT.ROUTES)


def _data():
    return json.loads((ROOT / "examples/fixtures/route/route.json").read_text(encoding="utf-8"))


def test_every_part_has_a_route_or_a_reason():
    d = _data()
    assert d["parts"] == len(d["rows"]) == 131 and sum(d["routes"].values()) == 131
    for r in d["rows"]:
        stop = list(RT.ROUTES).index(r["route"]) if r["route"] else 5
        assert [x["route"] for x in r["skipped"]] == list(RT.ROUTES)[:stop], r["id"]
        assert all(x["why"] and x["why"] != "没有算过" for x in r["skipped"]), r["id"]
        if r["route"]:
            assert r["s_star"] >= 3.93, r["id"]
        if r["route"] in ("ready", "plate") or r.get("family") == "工艺耳":
            assert not r["make"] and not r["holes"], r["id"]
        if r["route"] == "special":
            assert r["make"], r["id"]


def test_no_part_is_lost():
    """案例库里夹得住的 86 件，一件都不许变成没有路。S39 卡盘重算以后：掉 2 件（叶轮壳、倒档齿轮会压坏），多 4 件"""
    ok = {i for i, c in TR.cards().items() if any(m["outcome"] == "passed" for m in c["methods"])}
    assert len(ok) == 86 and not ok & {"edm_impeller_hsg", "edm_rev_gear_c"} and not ok - {r["id"] for r in _data()["rows"] if r["route"]}


def test_table_is_what_the_records_say():
    now = TR.build()
    assert json.loads(json.dumps(now, ensure_ascii=False)) == _data()


@pytest.mark.parametrize(("vise", "route"), [(True, "ready"), (False, "plate")])
def test_new_part_tries_the_guess_then_only_cheaper_routes(tmp_path, monkeypatch, vise, route):
    """像的案例走标准底板：先试它；走通了只回头试更便宜的平口钳、卡盘，更贵的路一条不试"""
    tried = []

    def row(gp, step, f, g):
        tried.append(f)
        return {"family": f, "outcome": "passed", "s_star": 5.0, "bom": {}} if vise and f == "vise" else {"family": f, "outcome": "failed", "why": ["夹不住"]}
    m = {"family": "site", "s_star": 4.5, "bom": {}, "plate": {"thread": "M16", "size_mm": [400, 400, 50], "holes": [[0, 0, None, "支承1"]], "box": [-50, -50, 50, 50], "feet": []}, "access": {"status": "pass"}}
    q = _block(tmp_path)
    monkeypatch.setattr(TR, "HOME", tmp_path)
    monkeypatch.setattr(TR.I, "_rel", lambda p: str(p))
    monkeypatch.setattr(TR.TK, "row", row)
    monkeypatch.setattr(TR, "std", lambda *a: tried.append("std") or {"verdict": "passed", "method": m})
    monkeypatch.setattr(TR, "lug", lambda *a: tried.append("lug"))
    monkeypatch.setattr(TR.RT, "guess", lambda *a: ["plate", "adapt", "ready", "part", "special"])
    r = TR.one("block", str(tmp_path / "b.step"), say=lambda s: None)
    assert q and tried == ["std", "vise", "chuck"] and r["route"] == route
    assert [x["route"] for x in r["skipped"]] == ([] if vise else ["ready"])
