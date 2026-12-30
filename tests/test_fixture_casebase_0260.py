"""案例库（ADR-0260 S28）：按“怎么夹”找像的案例，投票排先后；只改先后，不改过没过关"""

import copy
import json
import math
from pathlib import Path

import pytest

from engine.fixture import casebase as B
from tools.fixture_m1 import casebase as TB
from tools.fixture_m1 import intake as I

ROOT = Path(__file__).resolve().parents[1]
PB40 = "examples/fixtures/intake/pb_40/geometry.json"


def load(p):
    return json.loads((ROOT / p).read_text(encoding="utf-8"))


def quiet(*a):
    pass


def card(i, f, **m):
    return {"id": i, "step_sha256": i, "features": {n: 0.0 for n in B.NAMES} | f, "methods": {k: {"outcome": v} for k, v in m.items()}}


# ---------------------------------------------------------------- 特征、距离
def test_features_say_what_the_part_offers():
    plate, shaft, ring = (B.features(load(f"examples/fixtures/intake/{i}/geometry.json")) for i in ("edm_demo01", "edm_counter2", "edm_inner_bb"))
    assert all(set(f) == set(B.NAMES) and all(0 <= v <= 1 for v in f.values()) for f in (plate, shaft, ring))
    assert plate["pins"] > 0.5 and plate["base"] > 0.8 and plate["shaft"] == 0          # 两个能插销的孔、大平底
    assert shaft["shaft"] > 0.8 and shaft["long"] > 0.8 and shaft["pins"] == 0
    assert ring["bore"] > 0.3 and ring["disc"] > 0.8 and ring["shaft"] == 0


def _scaled(g, k):
    g = copy.deepcopy(g)
    for f in g["faces"]:
        f["area_mm2"] *= k * k
        for key in ("point", "center", "axis_point"):
            if key in f:
                f[key] = [v * k for v in f[key]]
        for key in ("bbox_mm", "outline"):
            if key in f:
                f[key] = [[v * k for v in p] for p in f[key]]
        if "radius_mm" in f:
            f["radius_mm"] *= k
    for e in g["edges"]:
        e["length_mm"] *= k
    g["bbox_mm"] = [[v * k for v in p] for p in g["bbox_mm"]]
    g["obb"]["size_mm"], g["obb"]["center"] = [v * k for v in g["obb"]["size_mm"]], [v * k for v in g["obb"]["center"]]
    g["volume_mm3"] *= k**3
    return g


def test_size_is_one_feature_and_the_rest_do_not_move():
    g = load("examples/fixtures/intake/edm_inner_bb/geometry.json")
    a, b = B.features(g), B.features(_scaled(g, 1.5))
    assert b["size"] > a["size"]
    assert all(b[n] == pytest.approx(a[n], abs=2e-4) for n in B.NAMES if n != "size")


def test_distance_and_reasons():
    a = card("a", {"pins": 0.9, "base": 0.9}, pins="passed")
    b = card("b", {"shaft": 1.0, "long": 0.9}, cradle="passed")
    assert B.distance(a["features"], a["features"]) == 0
    assert B.distance(a["features"], b["features"]) == B.distance(b["features"], a["features"]) == pytest.approx(math.sqrt((0.81 * 3 + 1) / len(B.NAMES)))
    n = B.nearest(a["features"], [b, a])
    assert [x.id for x in n] == ["a", "b"] and n[0].like == ("大平面", "同一面上有两个能插销的孔") and n[0].unlike == () and "长外圆" in n[1].unlike
    assert [x.id for x in B.nearest(a["features"], [b, a], skip=["a"])] == ["b"]


# ---------------------------------------------------------------- 投票
def test_vote_follows_the_near_ones_and_silence_is_not_a_no():
    cards = [card("p1", {"pins": 1.0}, pins="passed", site="failed"), card("p2", {"pins": 0.9}, pins="passed", site="crushed"), card("s1", {"shaft": 1.0}, site="passed", pins="failed")]
    v = B.vote(B.nearest({n: 0.0 for n in B.NAMES} | {"pins": 1.0}, cards, 2), cards, ["site", "pins", "chuck"])
    assert [p.family for p in v] == ["pins", "site", "chuck"] and v[0].yes == ("p1", "p2") and v[1].no == ("p1", "p2")
    late = [card("t", {"pins": 1.0}, pins="timeout", site="passed")]                       # 到时间没搜完：不算反对，也不算赞成
    v = {p.family: p for p in B.vote(B.nearest(late[0]["features"], late, 1), late, ["pins", "site"])}
    assert v["pins"].yes == v["pins"].no == () and v["site"].yes == ("t",)


def test_no_cards_keeps_the_given_order():
    assert [p.family for p in B.vote([], [], ["b", "a"])] == ["b", "a"]


# ---------------------------------------------------------------- 送件照着做
def _solve(monkeypatch, passing, cards, limit=99):
    """passing：{族: 力矩范围}；返回 (试过的族, 结果)"""
    done, seen = load("examples/fixtures/intake/pb_40/auto.json"), []

    def fake(cap, fn, *a):
        if fn is not I._template:
            seen.append("scratch")
            return {"value": load("examples/fixtures/auto/wq_gr203_auto.json"), "seconds": 1.0}
        seen.append(a[1])
        v = copy.deepcopy(done) | {"tag": a[1]} if a[1] in passing else {"runs": {}, "auto": {f"{a[1]}_why": ["套不上"]}}
        return {"value": v, "seconds": 1.0}
    monkeypatch.setattr(I, "timed", fake)
    crush = lambda a, g, cap: {"status": "pass", "by": "geometry", "torque_low": passing[a["tag"]][0], "torque_high": passing[a["tag"]][1]}
    return seen, I.solve(PB40, load(PB40), [], I.rules(), {}, lambda: 999, quiet, crush, cards=cards)


def like_pb40(**m):
    return [card("old", B.features(load(PB40)), **m)]


def test_wide_window_stops_at_once(monkeypatch):
    seen, r = _solve(monkeypatch, {"site": (0.5, 1.0)}, like_pb40(site="passed", pins="failed"))
    assert seen == ["site"] and r["route"] == "template" and r["templates"][0]["torque"] == [0.5, 1.0] and r["cases"][0] == {"id": "old", "distance": 0.0, "works": ["site"], "like": r["cases"][0]["like"]}


def test_narrow_window_tries_the_other_promising_family_and_keeps_the_widest(monkeypatch):
    got = {"site": (0.99, 1.0), "vise": (0.9, 1.0), "soft": (0.1, 1.0)}
    seen, r = _solve(monkeypatch, got, like_pb40(site="passed", vise="passed", soft="failed"))
    assert set(seen) == {"site", "vise"} and r["auto"]["tag"] == "vise" and [t["family"] for t in r["templates"] if t.get("chosen")] == ["vise"]        # 软钳口没有案例行得通，不为它多花时间
    seen, r = _solve(monkeypatch, {"site": (0.99, 1.0)}, like_pb40(site="passed", vise="passed"))
    assert set(seen) == {"site", "vise"} and r["auto"]["tag"] == "site" and r["verdict"] == "passed"       # 别的都不成：勉强的照用


def test_wrong_cases_cost_time_not_the_part(monkeypatch):
    """案例全指错了：剩下的族照样全试，一族不漏"""
    seen, r = _solve(monkeypatch, {"flat4": (0.5, 1.0)}, like_pb40(site="passed", vise="passed"))
    assert "flat4" in seen and seen[0] in ("site", "vise") and r["verdict"] == "passed" and r["auto"]["tag"] == "flat4"
    seen, r = _solve(monkeypatch, {}, like_pb40(site="passed"))
    assert sorted(seen[:-1]) == sorted(I.TEMPLATES) and seen[-1] == "scratch" and r["verdict"] != "passed"


def test_a_slow_family_tried_early_does_not_eat_the_others_time(monkeypatch):
    """慢的族排到最前、把时间用满也没搜完：排在它前面的族照样有自己那份时间"""
    caps, real = {}, load("examples/fixtures/intake/pb_40/auto.json")

    def fake(cap, fn, *a):
        if fn is not I._template:
            return {"timeout": True, "seconds": cap}
        caps[a[1]] = cap
        if a[1] == "site":
            return {"timeout": True, "seconds": cap}
        return {"value": real if a[1] == "flat4" else {"runs": {}, "auto": {}}, "seconds": 30.0}
    monkeypatch.setattr(I, "timed", fake)
    crush = lambda a, g, cap: {"status": "pass", "by": "geometry", "torque_low": 0.5, "torque_high": 1.0}
    r = I.solve(PB40, load(PB40), [], I.rules(), {}, lambda: 9999, quiet, crush, cards=like_pb40(site="passed"))
    assert r["verdict"] == "passed" and r["templates"][0]["outcome"] == "timeout" and caps["flat4"] >= 400


def test_a_part_is_not_its_own_case(monkeypatch, tmp_path):
    """库里有这个零件自己的卡：送件时不许拿来当案例"""
    g, seen = load(PB40), []
    monkeypatch.setattr(I, "_read", lambda s, n: {"solids": 1, "geometry": g})
    monkeypatch.setattr(I, "solve", lambda *a, **k: seen.extend(c["id"] for c in k["cards"]) or {"sources": [], "route": "scratch", "verdict": "failed", "auto": None, "gaps": [{"kind": "other_check", "text": "x"}]})
    step, p = tmp_path / "x.step", tmp_path / "cards.json"
    step.write_text("x", encoding="utf-8")
    from tools.fixture_m1.extract_part_occ import sha256_file
    p.write_text(json.dumps({"cards": [card("me", {}) | {"step_sha256": sha256_file(str(step))}, card("other", {})]}), encoding="utf-8")
    monkeypatch.setattr(I.KR, "firm", lambda s, material=None: None)
    I.intake(str(step), home=tmp_path / "h", store=tmp_path / "s", say=quiet, cases=p)
    assert seen == ["other"]


def test_width_counts_from_the_bolt_floor():
    assert B.width([0.13, 1.0]) > 7 and B.width([0.13, 1.0], 0.4) == 2.5 and B.width([0.13, 0.45], 0.4) < B.WIDE and B.width(None) == 0


def test_without_cards_nothing_changes(monkeypatch):
    seen, r = _solve(monkeypatch, {"flat4": (0.99, 1.0), "site": (0.1, 1.0)}, ())
    assert seen == list(I.TEMPLATES)[: list(I.TEMPLATES).index("flat4") + 1] and "cases" not in r and r["auto"]["tag"] == "flat4"


def test_numbers_come_from_the_rule_table():
    t = I.rules()["cases"]
    assert t["nearest"]["value"] == B.K and t["wide_torque"]["value"] == B.WIDE


# ---------------------------------------------------------------- 存下的案例库
def test_cards_match_the_matrix_and_the_self_test_is_honest():
    cards, t = TB.build()
    assert load("examples/fixtures/casebase/cards.json")["cards"] == json.loads(json.dumps(cards)) and load("examples/fixtures/casebase/loo.json") == json.loads(json.dumps(t))
    assert len(TB.FAMS) == 10 and all(set(c["methods"]) == set(TB.FAMS) for c in cards)                         # 每件十族全试过，没有挑着记
    assert t["cases"]["first"] > t["common"]["first"] and t["cases"]["mean_tries"] < t["fixed"]["mean_tries"] / 2
