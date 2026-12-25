"""新零件自动走完全程（ADR-0260 S17）：走哪条路、时限、卡在哪、进库。不联网、不需要 FreeCAD；读 STEP 的那步用现成几何代替"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from engine.fixture import gapcause as G
from engine.fixture import partfamily as PF
from engine.fixture import reuse as RU
from tools.fixture_m1 import intake as I

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "schema/fixture-intake-record.schema.json").read_text(encoding="utf-8"))
DISC = "examples/fixtures/parts/nist_ftc_11_geometry.json"
load = lambda p: json.loads((ROOT / p).read_text(encoding="utf-8"))
quiet = lambda *a: None


def test_numbers_come_from_the_rule_table():
    t = I.rules()
    lim = {k: v["value"] for k, v in t["limits_s"].items()}
    assert t["route"]["family_similarity"]["value"] == PF.LINK
    assert lim["reuse"] + lim["scratch"] < lim["total"] <= 3600 and lim["other_source"] < lim["family_source"] <= lim["reuse"]
    assert [x["id"] for x in t["trust"]] == list(RU.TRUST)


def test_timed_stops_and_reports_errors():
    t0 = time.perf_counter()
    r = I.timed(0.5, time.sleep, 30)
    assert r["timeout"] and time.perf_counter() - t0 < 8
    assert I.timed(10, max, [1, 3])["value"] == 3
    assert "ZeroDivisionError" in I.timed(10, divmod, 1, 0)["error"]
    assert I.timed(0, max, [1])["timeout"]


@pytest.mark.parametrize("dims, ok", [((1200, 600, 600), True), ((1300, 1200, 600), True), ((601, 700, 800), False), ((10, 1201, 1300), False)])
def test_size(dims, ok):
    assert (I.size_gap(dims) is None) is ok


def _g(sha="a" * 64):
    return load(DISC) | {"step_sha256": sha}


@pytest.fixture
def box(tmp_path, monkeypatch):
    """一个临时的库：没有同一个零件"""
    store = tmp_path / "schemes"
    shutil.copytree(ROOT / "examples/fixtures/schemes", store)
    step = tmp_path / "New Part.step"
    step.write_text("x")
    import hashlib
    sha = hashlib.sha256(b"x").hexdigest()
    monkeypatch.setattr(I, "_read", lambda s, n: {"solids": 1, "geometry": _g(sha)})
    return {"step": step, "kw": {"home": tmp_path / "intake", "store": store, "say": quiet}, "store": store, "home": tmp_path / "intake"}


def _valid(r):
    assert not (e := [x.message for x in Draft202012Validator(SCHEMA).iter_errors(r)]), e


def test_reuse_first_and_stored_as_unconfirmed(box):
    (box["store"] / "nist_ftc_11.json").unlink()
    r = I.intake(box["step"], **box["kw"])
    _valid(r)
    assert (r["id"], r["route"], r["verdict"]) == ("new_part", "reuse", "passed") and "scratch" not in r
    s = json.loads((box["store"] / "new_part.json").read_text(encoding="utf-8"))
    assert s["trust"] == {"level": "illustrative"} and s["result"]["hold"]["status"] == "pass"
    v = Draft202012Validator(load("schema/fixture-scheme-record.schema.json"))
    assert not [e.message for e in v.iter_errors(s)]
    assert I.usage(I.past(box["home"])) == {r["sources"][0]["id"]: {"tried": 1, "passed": 1, "timeout": 0}}
    again = I.intake(box["step"], name="second", **box["kw"])               # 同一个零件再送一次：直接给刚存的
    _valid(again)
    assert again["route"] == "same_part" and again["scheme"] == "new_part"


def test_falls_through_to_scratch_by_itself(box, monkeypatch):
    done = load("examples/fixtures/auto/nist_ftc_11_auto.json")
    monkeypatch.setattr(I, "_adapt", lambda p, r: {"ok": False, "tries": [{"stage": "照旧搭法", "assembled": False}], "out": None})
    monkeypatch.setattr(I, "_scratch", lambda p: done | {"geometry": p})
    monkeypatch.setattr(I, "_finish", lambda a, g: a)
    r = I.intake(box["step"], **box["kw"])
    _valid(r)
    assert r["route"] == "scratch" and r["verdict"] == "passed" and all(s["outcome"] == "failed" for s in r["sources"]) and len(r["sources"]) >= 2


def test_timeout_is_not_called_impossible(box, monkeypatch):
    t = I.rules()
    for k in ("family_source", "other_source", "reuse", "scratch"):
        t["limits_s"][k]["value"] = 0.4
    monkeypatch.setattr(I, "_adapt", lambda p, r: time.sleep(20))
    monkeypatch.setattr(I, "_scratch", lambda p: time.sleep(20))
    r = I.intake(box["step"], table=t, **box["kw"])
    _valid(r)
    assert r["verdict"] == "timeout" and r["gaps"][-1]["kind"] == "time_limit" and "不等于做不成" in r["gaps"][-1]["text"]
    assert r["sources"][0]["outcome"] == "timeout" and not (box["store"] / "new_part.json").exists()
    assert r["sources"][-1]["outcome"] == "not_tried"                          # 改旧方案的总时限用完了，后面的没试
    assert not I.dead_ends(_g(), I.past(box["home"]), 0.9)                     # 停下的不算没改成


def test_failed_source_goes_last_next_time(box, monkeypatch):
    monkeypatch.setattr(I, "_adapt", lambda p, r: {"ok": False, "tries": [{"stage": "照旧搭法", "assembled": True, "s": 1.234}], "out": None})
    monkeypatch.setattr(I, "_scratch", lambda p: load("examples/fixtures/auto/wq_gr203_auto.json") | {"geometry": p})
    r = I.intake(box["step"], **box["kw"])
    _valid(r)
    assert r["verdict"] == "failed" and r["gaps"][0]["kind"] == "no_support_place" and "孔距 50" in r["gaps"][0]["text"]
    old = I.dead_ends(_g(), I.past(box["home"]), 0.9)
    first = r["sources"][0]["id"]
    assert "1.23 倍" in old[first]
    seen = []
    monkeypatch.setattr(I, "timed", lambda cap, fn, *a: seen.append(a[1]["id"] if len(a) > 1 else "scratch") or {"timeout": True, "seconds": 1.0})
    recs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(box["store"].glob("*.json")) if p.stem != "new_part"]
    out = I.solve(DISC, _g(), recs, I.rules(), {first: old[first]}, lambda: 999, quiet)
    assert seen[-1] == "scratch" and seen[-2] == first and out["sources"][-1]["before"] == old[first]


def test_rejected_part(box, monkeypatch):
    monkeypatch.setattr(I, "_read", lambda s, n: {"solids": 7})
    r = I.intake(box["step"], **box["kw"])
    _valid(r)
    assert r["verdict"] == "rejected" and "7 个实体" in r["gaps"][0]["text"] and not (box["store"] / "new_part.json").exists()


def test_name_taken_by_another_part(box):
    with pytest.raises(ValueError, match="另一个零件"):
        I.intake(box["step"], name="wqls_l", **box["kw"])


def test_given_face_not_up_is_not_a_pass(box, monkeypatch):
    g = _g()
    r0 = load("examples/fixtures/auto/nist_ftc_11_auto.json")["runs"]["real"]["rotation"]
    down = next(i for i, f in enumerate(g["faces"]) if f["surface"] == "plane" and sum(a * b for a, b in zip(r0[2], f["normal"], strict=True)) < -0.99)
    monkeypatch.setattr(I, "_adapt", lambda p, r: {"ok": True, "stage": "照模板放件", "tries": [], "out": load("examples/fixtures/auto/nist_ftc_11_auto.json") | {"geometry": p}})
    monkeypatch.setattr(I, "_finish", lambda a, g: a)
    r = I.intake(box["step"], face=down, **box["kw"])
    _valid(r)
    assert r["verdict"] == "failed" and "没朝上" in r["gaps"][0]["text"] and r["given"] == {"machined_face": down}


def test_given_force_changes_the_result_in_proportion():
    """切削力翻倍，能放大的倍数减半（力和倍数成反比）"""
    from tools.fixture_m1 import auto_plan as AU
    s = {}
    for f in (100.0, 200.0):
        with AU.given(cutting_force_n=f):
            cond = AU.illustrative("x", "3-2-1", [0])[1]
        assert cond.cutting.fc_n == f and any("送件人给的" in t[1] for t in cond.illustrative)
        s[f] = cond.cutting.fc_n * cond.cutting.radial_ratio
    assert s[200.0] == 2 * s[100.0] and not AU.GIVEN


@pytest.mark.parametrize("part, kind", [("nist_ctc_01", "missing_element"), ("nist_ctc_02", "no_locating"), ("nist_ctc_04", "no_locating"), ("nist_ftc_10", "no_clamp_place"),
                                        ("wq_gr203", "no_support_place"), ("wq_gr302", "hold_short"), ("wq_takeuplink", "no_locating"), ("wqls_u", "missing_data")])
def test_causes_on_known_failures(part, kind):
    from tools.fixture_m1 import small_bricks as SB
    a = load(f"examples/fixtures/auto/{part}_auto.json")
    x = SB.summary(a["runs"].get("real"), load(a["geometry"]))
    got = G.causes(a["runs"].get("real"), said=[a.get("stuck")], s=x["s"], required=3.9312)
    assert got[0]["kind"] == kind and not any(G.FOLLOWS.search(g["text"]) for g in got)


def test_unknown_message_is_kept_word_for_word():
    run = {"assembly": {"stuck": {"压紧 F1": "一句没见过的话"}}, "items": {}}
    assert G.causes(run) == [{"kind": "other_check", "text": "压紧 F1：一句没见过的话"}] or G.causes(run)[0]["text"].endswith("一句没见过的话")
    assert "要人看" in G.causes({})[0]["text"]
    assert G.hold_gap(0.0, 3.9) is None and "差 2 倍" in G.hold_gap(2.0, 4.0)["text"]


def test_trust_breaks_ties():
    g = load("examples/fixtures/variants/nist_ftc_09-up_geometry.json")
    from engine.fixture import clampcode as C
    a = load("examples/fixtures/schemes/nist_ftc_09.json")
    b = a | {"id": "zz_confirmed", "trust": {"level": "confirmed", "by": "x", "date": "2026-12-25"}}
    assert [h.record["id"] for h in RU.rank(C.code(g), g, [a, b])] == ["zz_confirmed", "nist_ftc_09"]
