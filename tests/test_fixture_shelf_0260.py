"""架子（ADR-0260 S30）：架上拿什么、板上添哪几个孔、要新做什么；用过以后孔和新做的常备件留在架上"""

import copy
import hashlib
import json
import shutil
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from engine.fixture import groupplate as GP
from engine.fixture import kit as K
from engine.fixture import shelf as SH
from tools.fixture_m1 import intake as I
from tools.fixture_m1 import kit as TK
from tools.fixture_m1 import sheet as SHEET

ROOT = Path(__file__).resolve().parents[1]
D = K.PRE
DISC = "examples/fixtures/parts/nist_ftc_11_geometry.json"
SIZES = {"M12": [[400, 400], [800, 600]]}
STRAP, POST, PIN = f"{D}css-m12-130x40x35-a35-z60-1cabc98883", f"{D}sp-m12-d25x40-4cc890af", f"{D}ps-m12-c10-od25x9-b4341d5d"


def load(p):
    return json.loads((ROOT / p).read_text(encoding="utf-8"))


def fx(pts, bore=None, feet=()):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return {"thread": "M12", "size_mm": [300.0, 300.0, 50.0], "holes": [[*p, bore, "支承1"] for p in pts], "box": [min(xs) - 10, min(ys) - 10, max(xs) + 10, max(ys) + 10], "feet": [list(f) for f in feet]}


TRI = [(0.0, 0.0), (60.0, 0.0), (0.0, 80.0)]
EMPTY = {"format": SH.FORMAT, "kit": {"css-m12-130x40x35": 2}, "plates": []}


def test_what_is_taken_and_what_is_made():
    x = SH.need("a", {STRAP: 3, PIN: 1, POST: 2, f"{D}sjv-152.4x40x64.07-f2aff617": 1, f"{D}sjv-152.4x35x64.07-f2aff618": 1}, None, EMPTY, 50.0, SIZES)
    assert x["take"] == {"css-m12-130x40x35": 2}
    assert {(m["what"], m["count"], m["why"]) for m in x["make"]} == {("css-m12-130x40x35", 1, "架上不够"), ("sp-m12-d25x40", 2, "架上没有"), ("seat-m12-od25x9", 1, "架上没有"),
                                                                    ("软钳口（一副）", 2, "照零件加工的钳口、爪"), ("pin-c10", 1, "专用件")}
    assert x["n"] == 5 and x["holes"] == 0 and "plate" not in x


def test_second_same_part_needs_nothing_new():
    """第一件起新板、做新柱；做完上架，同样的第二件什么都不用做，一个孔都不用添"""
    bom, q = {STRAP: 2, POST: 1}, fx(TRI)
    a = SH.need("a", bom, q, EMPTY, 50.0, SIZES)
    assert a["plate"]["new"] and a["plate"]["size_mm"] == [400.0, 400.0] and a["n"] == 2 and a["holes"] == 3
    was = copy.deepcopy(EMPTY)
    s = SH.use(EMPTY, "a", a, q)
    assert was == EMPTY and s["kit"]["sp-m12-d25x40"] == 1 and s["plates"][0]["parts"] == ["a"] and len(s["plates"][0]["holes"]) == 3      # 原来的架子没被改
    b = SH.need("b", bom, q, s, 50.0, SIZES)
    assert (b["n"], b["holes"], b["plate"]["new"], b["plate"]["same"]) == (0, 0, False, 3)


def test_holes_are_added_without_hurting_the_others():
    q1, q2 = fx(TRI, feet=[(30.0, 40.0, 12.0)]), fx([(0.0, 0.0), (45.0, 0.0), (0.0, 50.0), (45.0, 50.0)], bore=12.0)
    s = SH.use(EMPTY, "a", SH.need("a", {}, q1, EMPTY, 50.0, SIZES), q1)
    x = SH.need("b", {}, q2, s, 50.0, SIZES)
    assert not x["plate"]["new"] and len(x["plate"]["add"]) == 4 - x["plate"]["same"] and x["holes"] == len(x["plate"]["add"]) + len(x["plate"].get("bore", [])) and x["n"] == 0
    p = SH.use(s, "b", x, q2)["plates"][0]
    sh = GP.Shared(tuple(p["size_mm"]), 12.0, {"a": GP.Spot("a", *SH.need("a", {}, q1, EMPTY, 50.0, SIZES)["plate"]["spot"]), "b": GP.Spot("b", *x["plate"]["spot"])}, p["holes"], p["feet"])
    assert not GP.problems(sh, [SH.fixture("a", q1), SH.fixture("b", q2)])


def test_other_thread_or_too_big_gets_its_own_plate():
    s = SH.use(EMPTY, "a", SH.need("a", {}, fx(TRI), EMPTY, 50.0, SIZES), fx(TRI))
    big = fx([(-300.0, 0.0), (300.0, 0.0)])
    x = SH.need("b", {}, big, s, 50.0, SIZES)
    assert x["plate"]["new"] and x["plate"]["plate"] == "M12-2" and x["plate"]["size_mm"] == [800.0, 600.0]
    huge = SH.need("c", {}, fx([(-600.0, 0.0), (600.0, 0.0)]), s, 50.0, SIZES)
    assert "plate" not in huge and huge["n"] == 1 and huge["holes"] == 2 and "放不下" in huge["make"][0]["why"]


def test_fewest_new_things_wins_then_fewest_holes():
    k = [SH.key({"n": 1, "holes": 0}, 9.0), SH.key({"n": 0, "holes": 9}, 4.0), SH.key({"n": 0, "holes": 3}, 4.0), SH.key({"n": 0, "holes": 3}, 5.0)]
    assert sorted(k) == [k[3], k[2], k[1], k[0]]


# ---------------------------------------------------------------- 送件
def _run(monkeypatch, passing, shelf=EMPTY, cards=()):
    """passing：{族: 元件清单}"""
    g, seen = load("examples/fixtures/intake/pb_40/geometry.json"), []

    def fake(cap, fn, *a):
        seen.append(a[1] + ("-" if I.AU.NO_PINS else ""))
        assert I.EP.KIT is not None                                       # 只许用系列高度
        return {"value": {"runs": {"real": {"assembly": {"bom": passing[seen[-1]]}}}} if seen[-1] in passing else {"runs": {}, "auto": {}}, "seconds": 1.0}
    monkeypatch.setattr(I, "timed", fake)
    monkeypatch.setattr(I, "fit", lambda a, g_, f: {"outcome": "passed", "s_star": 5.0} if a["runs"] else {"outcome": "failed", "why": ["套不上"]})
    r = I.shelf_solve("x", g, "x", shelf, lambda: 999, lambda *a: None, lambda a, g_, c: {"status": "pass", "torque_low": 0.5, "torque_high": 1.0}, cards)
    assert I.EP.KIT is None and not I.AU.NO_PINS
    return seen, r


def test_nothing_new_stops_at_once(monkeypatch):
    seen, r = _run(monkeypatch, {"vise": {"fixture_element.kurt-manufacturing-company.dx6": 1}, "site": {}}, EMPTY | {"kit": {"kurt-manufacturing-company.dx6": 1}})
    assert seen == ["vise"] and r["route"] == "shelf" and r["shelf"]["n"] == 0


def test_the_one_with_fewest_new_things_is_chosen(monkeypatch):
    from engine.fixture import casebase as B
    f = B.features(load("examples/fixtures/intake/pb_40/geometry.json"))
    cards = [{"id": "old", "features": f, "methods": {"site": {"outcome": "passed"}, "pins": {"outcome": "passed"}}}]
    jaws = {f"{D}sjv-152.4x40x64.07-f2aff617": 2, f"{D}pf-m12-d20x55-1665bcec": 1}
    seen, r = _run(monkeypatch, {"soft": jaws, "pins": {PIN: 1, POST: 1, STRAP: 3}, "site": {POST: 1}}, cards=cards)
    assert set(seen) == {"vise", "chuck", "soft", "site", "pins"} and r["shelf"]["n"] == 1        # 有过关的了，没有案例行得通的族不再试
    assert [t["family"] for t in r["templates"] if t.get("chosen")] == ["site"]


def test_site_with_pins_is_tried_again_without(monkeypatch):
    from engine.fixture import casebase as B
    cards = [{"id": "old", "features": B.features(load("examples/fixtures/intake/pb_40/geometry.json")), "methods": {"site": {"outcome": "passed"}}}]
    seen, r = _run(monkeypatch, {"site": {PIN: 1, POST: 1}, "site-": {POST: 1}}, cards=cards)
    assert seen == ["vise", "chuck", "soft", "site", "site-"] and r["shelf"]["n"] == 1 and r["templates"][-1]["no_pins"] and r["templates"][-1]["chosen"]


def test_none_passes_goes_through_every_family(monkeypatch):
    seen, r = _run(monkeypatch, {})
    assert sorted(seen) == sorted(I.TEMPLATES) and r["auto"] is None and r["verdict"] == "failed"


# ---------------------------------------------------------------- 存下的架子
def test_saved_shelf_is_what_s29_found():
    d, s = load("examples/fixtures/kit/kit.json"), load("examples/fixtures/kit/shelf.json")
    assert s == json.loads(json.dumps(TK.shelf(d))) and set(s["kit"]) == set(d["curve"][-1]["kit"]) and len(s["plates"]) == 7


@pytest.mark.parametrize("pid", ["edm_demo01", "edm_cyl_head", "wq_lowershaft"])
def test_a_part_already_on_a_plate_fits_its_own_holes(pid):
    """已经在板上的零件再来一次：一个孔都不用添"""
    d, s = load("examples/fixtures/kit/kit.json"), load("examples/fixtures/kit/shelf.json")
    q = next(m["plate"] for m in load(f"examples/fixtures/kit/parts/{pid}.json")["methods"] if m["family"] == d["shared"]["family"][pid])
    p = SH.fit_plate(pid, q, s["plates"], TK.params()["shared_plates_mm"][q["thread"]])
    assert p["add"] == [] and not p["new"] and pid in next(b for b in s["plates"] if b["id"] == p["plate"])["parts"]


def test_every_kind_has_a_chinese_name():
    for b in [*load("examples/fixtures/kit/shelf.json")["kit"], "pin-c10", "pin-r9.842", "spigot-m16-70", "hs-m12-d40-100x105x39.5", "sd-m12-d40-40x50x18", "pf-m12-d20x55", "np-m8-60x110x12"]:
        assert any("\u4e00" <= ch <= "\u9fff" for ch in SHEET.shelf_name(b)), b


def test_names_keep_their_decimals():
    n = SHEET.shelf_name
    assert (n("sp-m12-d25x31.5"), n("pin-r9.842"), n("kurt-manufacturing-company.dx6"), n("norelem-normelemente-gmbh-co-kg.02040-110")) == ("定位柱 sp-m12-d25x31.5", "菱形销 Ø9.842", "平口钳 dx6", "支承钉、挡块（诺瑞勒）02040-110")


def test_old_hole_that_needs_a_counterbore_is_counted():
    """现成的孔没有孔口定位孔、这套要：位置一样也得加工，算进孔数、写明在哪"""
    s = SH.use(EMPTY, "a", SH.need("a", {}, fx(TRI), EMPTY, 50.0, SIZES), fx(TRI))
    x = SH.need("b", {}, fx(TRI, bore=12.0), s, 50.0, SIZES)
    assert x["plate"]["add"] == [] and x["plate"]["same"] == 3 and x["holes"] == 3 and [h[2] for h in x["plate"]["bore"]] == [12.0] * 3
    y = SH.need("c", {}, fx(TRI, bore=12.0), SH.use(s, "b", x, fx(TRI, bore=12.0)), 50.0, SIZES)
    assert y["holes"] == 0 and "bore" not in y["plate"]


def test_no_pins_leaves_only_post_layouts(monkeypatch):
    """不做销的一次：用销、用托板的摆法一条都不放；平时都放"""
    by, seen = {e["id"]: e["by"] for e in load("schema/rules/scheme-site.json")["entries"]}, []

    class No:
        ok, why = False, ["围不住"]
    monkeypatch.setattr(I.AU, "FIRM", object())
    monkeypatch.setattr(I.AU.S, "run", lambda eid, *a, **k: seen.append(by[eid]) or (No(), None))
    I._template("examples/fixtures/intake/pb_40/geometry.json", "site")
    assert {"pins", "nest"} <= set(seen)
    seen.clear()
    with I.AU.no_pins():
        I._template("examples/fixtures/intake/pb_40/geometry.json", "site")
    assert seen and not {"pins", "nest"} & set(seen) and not I.AU.NO_PINS


def test_whole_intake_with_a_shelf(tmp_path, monkeypatch):
    """架上的路一套都不成：退回原来的走法，照实数要新做什么；做成了记到自己的架子文件，起点那份不动；给了工况的不记"""
    store, step, now = tmp_path / "schemes", tmp_path / "New Part.step", tmp_path / "shelf-now.json"
    shutil.copytree(ROOT / "tests/fixtures/schemes_before_s23", store)
    step.write_text("x")
    monkeypatch.setattr(I, "_read", lambda s, n: {"solids": 1, "geometry": load(DISC) | {"step_sha256": hashlib.sha256(b"x").hexdigest()}})
    monkeypatch.setattr(I, "crusher", lambda step, material: lambda auto, g, cap: {"status": "pass", "by": "geometry", "material": "Q235", "assumed": True, "seconds": 0.0})
    monkeypatch.setattr(I.KR, "firm", lambda step, material=None: None)
    monkeypatch.setattr(I, "shelf_solve", lambda *a, **k: {"auto": None, "templates": [{"family": "vise", "outcome": "failed", "why": ["夹不住"], "seconds": 1.0}]})
    kw, was = {"home": tmp_path / "intake", "store": store, "say": lambda *a: None, "shelf": now}, I.SHELF.read_bytes()
    v = Draft202012Validator(load("schema/fixture-intake-record.schema.json"))
    r = I.intake(step, **kw)
    assert not [e.message for e in v.iter_errors(r)] and r["verdict"] == "passed" and r["route"] != "shelf" and r["shelf_tried"][0]["family"] == "vise"
    s = json.loads(now.read_text(encoding="utf-8"))
    assert r["shelf"]["n"] > 0 and (plate := next(m["what"] for m in r["shelf"]["make"] if m["what"].endswith("01126-21240060"))) in s["kit"] and I.SHELF.read_bytes() == was
    again = I.intake(step, name="second", **kw)                                 # 同一个零件再来：架上都有了，板上的孔也现成
    assert not [e.message for e in v.iter_errors(again)] and again["route"] == "same_part" and again["shelf"]["holes"] == 0 and plate in again["shelf"]["take"] and again["shelf"]["n"] == r["shelf"]["n"] - 1
    before = now.read_bytes()
    given = I.intake(step, name="third", force=500.0, **kw)
    assert now.read_bytes() == before and given["given"]


def test_schema_takes_the_new_record():
    v = Draft202012Validator(load("schema/fixture-intake-record.schema.json")["properties"]["shelf"])
    q = fx(TRI)
    x = json.loads(json.dumps(SH.need("a", {STRAP: 3, PIN: 1}, q, EMPTY, 50.0, SIZES)))
    assert not list(v.iter_errors(x))


# ---------------------------------------------------------------- 第五次盲测露出来的三处程序错
def test_skew_side_face_is_said_not_crashed():
    from dataclasses import replace

    from engine.fixture import dfmf as D
    from tests.test_fixture_dfmf import box_faces
    f = box_faces()
    f[1] = replace(f[1], normal=(0.7071, 0.7071, 0.0))
    got = D.plan(f, 5.0, 50.0, [D.Reach("板", 1.0, 10.0, ((20.0, 45.0),))])
    assert got.points is None and got.findings[0][0] == "fail" and "斜的" in got.findings[0][1]


def test_unlimited_hold_is_not_a_pass():
    """载荷放大多少倍都夹得住（靠反力自锁）：最少拧多紧定不了，说没有结论，不报程序出错"""
    sr = {"scheme": {"contacts": [], "template": "chuck-O"}, "result": {"hold": {"status": "unknown", "illustrative": True}}}
    c = I.KR._check(sr, {}, {}, "x.step", None, None, "/tmp")
    assert c["status"] == "unknown" and "没有上限" in c["why"]


def test_unify_that_never_ends_keeps_the_part_as_is(monkeypatch):
    """并面停不下来的零件：到时间就用原样，同一个零件不再试"""
    pytest.importorskip("OCP")
    import time

    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox

    from tools.fixture_m1 import extract_part_occ as X
    monkeypatch.setattr(X, "UNIFY_S", 0.3)
    monkeypatch.setattr(X, "_STUCK", set())
    monkeypatch.setattr(X, "_unify", lambda s: time.sleep(30))
    s, t0 = BRepPrimAPI_MakeBox(10.0, 20.0, 30.0).Shape(), time.perf_counter()
    assert X.whole(s) is s and time.perf_counter() - t0 < 10 and len(X._STUCK) == 1
    t0 = time.perf_counter()
    assert X.whole(s) is s and time.perf_counter() - t0 < 0.2


def test_fifth_blind_result_is_what_the_record_says():
    """头一遍：两边各过 12 件，新做 15 比 26 样——少 42%，没到少一半；正式库里的记录和成绩单对得上；倒档齿轮 S39 重算后改判会压坏，成绩单是当时的，不改"""
    d = load("examples/fixtures/blind-s30/first.json")
    ids = [p["id"] for p in load("examples/fixtures/blind-s30/list.json")["parts"]]
    assert [p["id"] for p in d["parts"]] == ids and len(set(ids)) == 20
    ok = {a: [p for p in d["parts"] if p[a]["verdict"] == "passed"] for a in ("shelf", "cases")}
    assert [p["id"] for p in ok["shelf"]] == [p["id"] for p in ok["cases"]] and len(ok["shelf"]) == 12
    n = {a: sum(p[a]["need"]["n"] for p in ok[a]) for a in ok}
    assert n == {"shelf": 15, "cases": 26} and n["shelf"] > n["cases"] / 2
    v = Draft202012Validator(load("schema/fixture-intake-record.schema.json"))
    for p in load("examples/fixtures/blind-s30/fixed.json")["parts"]:
        r = load(f"examples/fixtures/intake/{p['id']}/intake.json")
        if p["id"] == "edm_rev_gear_c":
            assert not [e.message for e in v.iter_errors(r)] and r["verdict"] == "crushed" and "scheme" not in r
            continue
        assert not [e.message for e in v.iter_errors(r)] and r["verdict"] == p["shelf"]["verdict"] and r.get("shelf") == p["shelf"].get("need"), p["id"]


def test_shelf_now_grew_from_the_start():
    """现在的架子：从起点长出来，起点的孔和件一样不少"""
    a, b = load("examples/fixtures/kit/shelf.json"), load("examples/fixtures/kit/shelf-now.json")
    assert all(b["kit"].get(k, 0) >= n for k, n in a["kit"].items()) and len(b["plates"]) == len(a["plates"]) + 1
    for p, q in zip(a["plates"], b["plates"], strict=False):
        assert p["id"] == q["id"] and q["parts"][:len(p["parts"])] == p["parts"] and [h[:2] for h in q["holes"][:len(p["holes"])]] == [h[:2] for h in p["holes"]]
