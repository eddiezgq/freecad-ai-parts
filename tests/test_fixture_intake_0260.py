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
from tools.fixture_m1 import auto_plan as AU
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
    shutil.copytree(ROOT / "tests/fixtures/schemes_before_s23", store)      # 查的是走法，用 S23 以前的库：正式库里会压坏的方案不再当样板
    shutil.copy(ROOT / "tests/fixtures/fixture-causes/wq_gr302_scheme_before_s22.json", store / "wq_gr302.json")      # S22 起这件改用模板，只给同族用；这里要一个不同族的盘套旧方案
    step = tmp_path / "New Part.step"
    step.write_text("x")
    import hashlib
    sha = hashlib.sha256(b"x").hexdigest()
    monkeypatch.setattr(I, "_read", lambda s, n: {"solids": 1, "geometry": _g(sha)})
    monkeypatch.setattr(I, "crusher", lambda step, material: lambda auto, g, cap: {"status": "pass", "by": "geometry", "material": "Q235", "assumed": True, "seconds": 0.0})      # 假 STEP 读不了；压不压得坏另有测试（ADR-0260 S23）
    monkeypatch.setattr(I.KR, "firm", lambda step, material=None: None)      # 同上：没有实体，“压在厚实处”这一族不放（S24，另有测试）
    return {"step": step, "kw": {"home": tmp_path / "intake", "store": store, "say": quiet}, "store": store, "home": tmp_path / "intake"}


def _valid(r):
    assert not (e := [x.message for x in Draft202012Validator(SCHEMA).iter_errors(r)]), e


def test_reuse_same_family_first_and_stored_as_unconfirmed(box):
    """同族的旧方案在库里（几何一样、指纹不同）：直接改它，不从头搜"""
    r = I.intake(box["step"], **box["kw"])
    _valid(r)
    assert (r["id"], r["route"], r["verdict"]) == ("new_part", "reuse", "passed") and "scratch" not in r and r["sources"][0]["id"] == "nist_ftc_11"
    s = json.loads((box["store"] / "new_part.json").read_text(encoding="utf-8"))
    assert s["trust"] == {"level": "illustrative"} and s["result"]["hold"]["status"] == "pass"
    v = Draft202012Validator(load("schema/fixture-scheme-record.schema.json"))
    assert not [e.message for e in v.iter_errors(s)]
    assert I.usage(I.past(box["home"])) == {"nist_ftc_11": {"tried": 1, "passed": 1, "timeout": 0}}
    again = I.intake(box["step"], name="second", **box["kw"])               # 同一个零件再送一次：直接给刚存的
    _valid(again)
    assert again["route"] == "same_part" and again["scheme"] == "new_part"


def test_order_family_scratch_others(box, monkeypatch):
    """次序照规则表：同族 → 从头搜 → 不同族"""
    assert I.rules()["route"]["order"] == ["same_part", "family_template", "template", "family_reuse", "scratch", "other_reuse"]
    seen = []
    done = load("tests/fixtures/before_s24/auto/nist_ftc_11_auto.json")

    def fake(cap, fn, *a):
        if fn is I._template:
            seen.append(a[1])
            return {"value": {"runs": {}, "auto": {f"{a[1]}_why": ["套不上"]}}, "seconds": 1.0}
        seen.append(a[1]["id"] if len(a) > 1 else "scratch")
        return {"value": {"ok": len(seen) == 17, "stage": "照旧搭法", "tries": [], "out": done} if len(a) > 1 else load("examples/fixtures/auto/wq_gr203_auto.json"), "seconds": 1.0}
    monkeypatch.setattr(I, "timed", fake)
    recs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(box["store"].glob("*.json"))]
    r = I.solve(DISC, _g(), recs, I.rules(), {}, lambda: 999, quiet)
    assert seen[:16] == ["endcyl", "axle", "cradle", "pins", "bore", "flat4", "site", "vise", "chuck", "soft", "clasp", "arbor", "pocket", "bolt", "nist_ftc_11", "scratch"] and seen[16] != "nist_ftc_11" and r["route"] == "reuse" and r["scratch"]["outcome"] == "failed"
    assert [s["outcome"] for s in r["sources"]][:2] == ["failed", "passed"]


def test_family_scheme_made_by_a_template_goes_first(box, monkeypatch):
    """同族的旧方案是用模板做成的：先照它做，还没轮到直接套模板"""
    seen, done = [], load("tests/fixtures/before_s24/auto/nist_ftc_11_auto.json")
    monkeypatch.setattr(I, "timed", lambda cap, fn, *a: seen.append(a[1]["id"]) or {"value": {"ok": True, "stage": "照模板放件", "tries": [], "out": done}, "seconds": 1.0})
    recs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(box["store"].glob("*.json"))]
    next(r for r in recs if r["id"] == "nist_ftc_11")["scheme"]["template"] = "endcyl-DS"
    r = I.solve(DISC, _g(), recs, I.rules(), {}, lambda: 999, quiet)
    assert seen == ["nist_ftc_11"] and r["route"] == "reuse" and "templates" not in r


def test_template_result_is_recorded_and_judged_by_the_same_ruler(box, monkeypatch):
    """套上了：不改旧方案、不从头搜；套不上的写明卡在哪"""
    from tools.fixture_m1 import intake_index as IX
    done = load("examples/fixtures/intake/pb_40/auto.json")
    g = load("examples/fixtures/intake/pb_40/geometry.json")
    monkeypatch.setattr(I, "timed", lambda cap, fn, *a: {"value": done if a[1] == "flat4" else {"runs": {}, "auto": {"pins_why": ["最低的平面上没有两个能插销的孔"], "endcyl_why": ["端面 + 孔套定位盘 + 侧面止转：没有认出轴线竖直、下端是平端面的外圆"]}}, "seconds": 2.0})
    r = I.solve("examples/fixtures/intake/pb_40/geometry.json", g, [], I.rules(), {}, lambda: 999, quiet)
    assert (r["route"], r["verdict"], "scratch" in r) == ("template", "passed", False)
    assert [t["outcome"] for t in r["templates"]] == ["failed"] * 5 + ["passed"] and r["templates"][0]["why"] == ["没有认出轴线竖直、下端是平端面的外圆"]
    d = IX.fits([{"id": "pb_40", "templates": r["templates"]}])
    d = {k["family"]: k for k in d}
    assert d["flat4"]["passed"] == ["pb_40"] and d["endcyl"]["failed"] == {"没有这族模板要的面": ["pb_40"]} and d["pins"]["failed"] == {"底面上没有两个能插销的孔": ["pb_40"]}
    with AU.given(machined_face=3):                         # 压板正压在这个面上：这一族不算成
        f = I.fit(done, g, "flat4")
        assert f["outcome"] == "failed" and "压板压着" in f["why"][0]
        assert IX.fits([{"id": "x", "templates": [{"family": "flat4", **f}]}])[-9]["failed"] == {"加工面被压着或没朝上": ["x"]}


def test_wanted_face_blocked_everywhere_ends_with_that_reason(monkeypatch):
    """每条路做出来的都压着加工面：接着试完别的路，最后说清是加工面的事；从头搜过了关也不算"""
    done, g = load("examples/fixtures/intake/pb_40/auto.json"), load("examples/fixtures/intake/pb_40/geometry.json")
    recs = [load(f"tests/fixtures/schemes_before_s23/{k}.json") for k in ("j2_hsg", "nist_ftc_06")]      # S23 起 j2_hsg 改用四点模板，排序会变；这里只查走法
    seen = []

    def fake(cap, fn, *a):
        seen.append("scratch" if len(a) == 1 else a[1] if isinstance(a[1], str) else a[1]["id"])
        return {"value": {"ok": True, "stage": "照旧搭法", "tries": [], "out": done} if len(a) > 1 and isinstance(a[1], dict) else done, "seconds": 1.0}
    monkeypatch.setattr(I, "timed", fake)
    with AU.given(machined_face=3):
        r = I.solve("examples/fixtures/intake/pb_40/geometry.json", g, recs, I.rules(), {}, lambda: 999, quiet)
    assert seen == ["endcyl", "axle", "cradle", "pins", "bore", "flat4", "site", "vise", "chuck", "soft", "clasp", "arbor", "pocket", "bolt", "j2_hsg", "scratch", "nist_ftc_06"] and r["verdict"] == "failed" and r["scratch"]["outcome"] == "failed"
    assert "F3" in r["gaps"][0]["text"] and "压板压着" in r["gaps"][0]["text"]


def test_template_not_finished_is_not_called_impossible(box, monkeypatch):
    """模板到时间停下或程序出错、别的都没成：没有结论，不说做不成"""
    monkeypatch.setattr(I, "timed", lambda cap, fn, *a: {"timeout": True, "seconds": 1.0} if fn is I._template else {"value": load("examples/fixtures/auto/wq_gr203_auto.json"), "seconds": 1.0})
    r = I.solve(DISC, _g(), [], I.rules(), {}, lambda: 999, quiet)
    assert r["verdict"] == "timeout" and "模板“四点等高支承”" in r["gaps"][-1]["text"]


def test_raw_base_switches_the_flat_template_off(box):
    """底面是毛坯：直接套、改旧方案、从头搜最后那一步都不许出四点等高支承"""
    gp = "examples/fixtures/intake/pb_40/geometry.json"
    with AU.given(raw_base=True):
        a = I._template(gp, "flat4")
        assert not a["runs"] and a["auto"]["flat4_why"] == [AU.RAW] and I.fit(a, load(gp), "flat4")["why"] == [AU.RAW]
        rec = load("examples/fixtures/schemes/pb_40.json")
        assert not I._adapt(gp, rec)["ok"]
        r = I.solve(gp, load(gp), [rec], I.rules(), {}, lambda: 0, quiet)
        assert r["sources"][0]["outcome"] == "not_tried"


def test_falls_through_to_scratch_by_itself(box, monkeypatch):
    done = load("tests/fixtures/before_s24/auto/nist_ftc_11_auto.json")
    monkeypatch.setattr(I, "_adapt", lambda p, r: {"ok": False, "tries": [{"stage": "照旧搭法", "assembled": False}], "out": None})
    monkeypatch.setattr(I, "_scratch", lambda p: done | {"geometry": p})
    monkeypatch.setattr(I, "_finish", lambda a, g: a)
    r = I.intake(box["step"], **box["kw"])
    _valid(r)
    assert r["route"] == "scratch" and r["verdict"] == "passed" and [s["outcome"] for s in r["sources"]] == ["failed", *["not_tried"] * (len(r["sources"]) - 1)]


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
    monkeypatch.setattr(I, "_scratch", lambda p: load("examples/fixtures/auto/wq_gr203_auto.json") | {"geometry": p})
    t["limits_s"]["scratch"]["value"] = 60
    r = I.intake(box["step"], table=t, **box["kw"])                            # 从头搜试完了没成，旧方案没试完：也不能说做不成
    _valid(r)
    assert r["id"] == "new_part.2" and r["scratch"]["outcome"] == "failed" and r["verdict"] == "timeout" and r["gaps"][0]["kind"] == "no_support_place" and "不等于做不成" in r["gaps"][-1]["text"]


def test_failed_source_goes_last_next_time(box, monkeypatch):
    monkeypatch.setattr(I, "_adapt", lambda p, r: {"ok": False, "tries": [{"stage": "照旧搭法", "assembled": True, "s": 1.234}], "out": None})
    monkeypatch.setattr(I, "_scratch", lambda p: load("examples/fixtures/auto/wq_gr203_auto.json") | {"geometry": p})
    r = I.intake(box["step"], **box["kw"])
    _valid(r)
    assert r["verdict"] == "failed" and r["gaps"][0]["kind"] == "no_support_place" and "孔距 50" in r["gaps"][0]["text"]
    old = I.dead_ends(_g(), I.past(box["home"]), 0.9)
    first = r["sources"][1]["id"]                                              # 不同族的里原来排第一的
    assert "1.23 倍" in old[first] and not r["sources"][1]["family"]
    seen = []
    monkeypatch.setattr(I, "timed", lambda cap, fn, *a: seen.append((a[1]["id"] if isinstance(a[1], dict) else a[1]) if len(a) > 1 else "scratch") or {"timeout": True, "seconds": 1.0})
    recs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(box["store"].glob("*.json")) if p.stem != "new_part"]
    out = I.solve(DISC, _g(), recs, I.rules(), {first: old[first]}, lambda: 999, quiet)
    assert seen[:16] == ["endcyl", "axle", "cradle", "pins", "bore", "flat4", "site", "vise", "chuck", "soft", "clasp", "arbor", "pocket", "bolt", "nist_ftc_11", "scratch"] and seen[-1] == first and out["sources"][-1]["before"] == old[first]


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
    r0 = load("tests/fixtures/before_s24/auto/nist_ftc_11_auto.json")["runs"]["real"]["rotation"]
    down = next(i for i, f in enumerate(g["faces"]) if f["surface"] == "plane" and sum(a * b for a, b in zip(r0[2], f["normal"], strict=True)) < -0.99)
    monkeypatch.setattr(I, "_adapt", lambda p, r: {"ok": True, "stage": "照模板放件", "tries": [], "out": load("tests/fixtures/before_s24/auto/nist_ftc_11_auto.json") | {"geometry": p}})
    monkeypatch.setattr(I, "_finish", lambda a, g: a)
    r = I.intake(box["step"], face=down, **box["kw"])
    _valid(r)
    assert r["verdict"] == "failed" and "没朝上" in r["gaps"][0]["text"] and r["given"] == {"machined_face": down}


def test_given_force_halves_the_margin(box):
    """切削力翻倍，能放大的倍数减半；给了工况的不进库，下次不给工况时不会拿它当同一个零件的方案"""
    from tools.fixture_m1 import auto_plan as AU
    from tools.fixture_m1 import small_bricks as SB
    s = {}
    for f in (100.0, 200.0):
        r = I.intake(box["step"], force=f, **box["kw"])
        _valid(r)
        assert "scheme" not in r and r["given"] == {"cutting_force_n": f}
        run = json.loads((ROOT / r["result"]).read_text(encoding="utf-8"))["runs"]["real"]
        s[f] = SB.summary(run, _g())["s"]
        assert any("送件人给的" in m for it in run["items"].values() for _, m in it["findings"])
    assert s[100.0] == pytest.approx(2 * s[200.0], rel=0.01) and not AU.GIVEN
    assert not (box["store"] / "new_part.json").exists() and I.intake(box["step"], **box["kw"])["route"] == "reuse"


@pytest.mark.parametrize("kw", [{"force": 0}, {"force": -50.0}, {"force": float("inf")}, {"force": float("nan")}, {"face": -1}, {"face": 9999}])
def test_bad_inputs_are_refused(box, kw):
    with pytest.raises(ValueError):
        I.intake(box["step"], **kw, **box["kw"])
    assert not I.past(box["home"])


def test_store_never_loses_what_people_confirmed(box, monkeypatch):
    """人确认过的、已经过关的不被程序盖掉；重送另记一条，套用次数接着数"""
    I.intake(box["step"], **box["kw"])
    p = box["store"] / "new_part.json"
    first = p.read_text(encoding="utf-8")
    bad = json.loads(first)
    bad["result"]["hold"]["status"] = "fail"
    assert not I.keep(p, bad, box["home"]) and p.read_text(encoding="utf-8") == first
    used = json.loads(first) | {"trust": {"level": "used", "by": "x", "date": "2026-12-25"}}
    p.write_text(json.dumps(used), encoding="utf-8")
    assert not I.keep(p, json.loads(first), box["home"]) and json.loads(p.read_text(encoding="utf-8")) == used
    corpus = box["store"] / "wqls_l.json"
    assert not I.keep(corpus, json.loads(first), box["home"])                 # 语料里的不动
    assert I.intake(box["step"], **box["kw"])["id"] == "new_part.2" and I.usage(I.past(box["home"]))["nist_ftc_11"]["tried"] == 1


def test_given_face_moves_the_load_in_templates():
    from tools.fixture_m1 import auto_plan as AU
    with AU.given(machined_face=3):
        assert AU.scheme_load("x")["face"] == 3
    assert AU.scheme_load("x")["face"] is None
    from engine.fixture import scheme as S
    g = _g()
    up = [i for i, f in enumerate(g["faces"]) if f["surface"] == "plane" and f["normal"][2] > 0.999]
    p = S.Placement.__new__(S.Placement)
    p.rotation, p.offset, p.axis, p.part_segs = ((1, 0, 0), (0, 1, 0), (0, 0, 1)), (0.0, 0.0, 0.0), None, []
    for i in up:
        spots, where, _ = S.top_spots(g, p, i)
        assert f"F{i}（" in where and all(abs(q[2] - g["faces"][i]["center"][2]) < 1e-6 for q in spots)
    down = next(i for i, f in enumerate(g["faces"]) if f["surface"] == "plane" and f["normal"][2] < -0.999)
    assert S.top_spots(g, p, down)[0] == [] and "没朝上" in S.top_spots(g, p, down)[1]


def test_clamp_on_the_machined_face_is_not_a_pass(box):
    """默认方案的压板就压在最上面那个面上：送件人说要加工它，就不能算做成"""
    r0 = I.intake(box["step"], **box["kw"])
    rot = json.loads((ROOT / r0["result"]).read_text(encoding="utf-8"))["runs"]["real"]["rotation"]
    f = max((i for i, x in enumerate(_g()["faces"]) if x["surface"] == "plane" and sum(a * b for a, b in zip(rot[2], x["normal"], strict=True)) > 0.999), key=lambda i: _g()["faces"][i]["area_mm2"])
    r = I.intake(box["step"], face=f, **box["kw"])
    _valid(r)
    assert r0["verdict"] == "passed" and r["verdict"] == "failed" and "压板压着" in r["gaps"][0]["text"]


@pytest.mark.parametrize("part, kind", [("nist_ctc_01", "missing_element"), ("nist_ctc_02", "no_locating"), ("nist_ctc_04", "no_locating"), ("nist_ftc_10", "no_clamp_place"),
                                        ("wq_gr203", "no_support_place"), ("wq_gr302", "hold_short"), ("wq_takeuplink", "no_locating"), ("wqls_u", "missing_data")])
def test_causes_on_known_failures(part, kind):
    from tools.fixture_m1 import small_bricks as SB
    old = {"nist_ctc_01": "s21", "wq_gr302": "s22"}         # 后来做成了的，用没做成时的记录
    a = load(f"tests/fixtures/fixture-causes/{part}_before_{old[part]}.json" if part in old else f"examples/fixtures/auto/{part}_auto.json")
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


# ---------------------------------------------------------------- 资料页
def _page(part, rec=None, before=None):
    from tools.fixture_m1 import sheet as SH
    a = load(f"tests/fixtures/fixture-causes/{part}_before_{before}.json" if before in ("s22", "s23") else f"tests/fixtures/before_s24/auto/{part}_auto.json" if before else f"examples/fixtures/auto/{part}_auto.json")
    rec = rec or {"id": part, "date": "2026-12-25", "part": {"name": part, "step": "x.step", "step_sha256": "0" * 64, "bbox_mm": [1, 2, 3]}, "sources": [], "route": "scratch",
                  "scratch": {"outcome": "passed", "seconds": 1}, "verdict": "passed", "seconds": {"合计": 1}}
    return SH, a, SH.build(rec, SH.case_of(rec, a, load(a["geometry"])), a, {})


@pytest.mark.parametrize("part, want", [
    ("wqls_l", ("双头螺柱 M12 × 160（DIN 6379）", "调高螺钉 M16，长不小于 96", "平顶垫块 M12，150 × 50，高 50", "沉头内六角螺钉 M12 × 30")),
    ("wq_bodyts", ("内六角圆柱头螺钉 M8 × ", "定做压板 M8")),
    ("wq_lowershaft", ("装 V 形块，每块两颗", "压住可调挡块", "拧上高 15 的支承钉")),
    ("nist_ftc_06", ("内六角圆柱头螺钉 M12 × 25（ISO 4762，8.8 级）", "压住可调挡块", "按零件开孔的底板 800 × 500 × 50")),
    ("nist_ctc_03", ("先在压板后端下面装 平顶垫块 M12，150 × 50，高 75",)),
    ("nist_ftc_11", ("定心销 Ø32", "小孔距过渡板 M12 转 M8"))])
def test_sheet_lists_what_the_shop_needs(part, want):
    SH, a, page = _page(part, before={"wq_lowershaft": "s23"}.get(part, "s24"))      # 下轴 S23 改用两块 V 形块托两段，新方案不用支承钉：这里查有支承钉的那种搭法
    assert all(w in page for w in want), [w for w in want if w not in page]
    assert "要人查" not in page and "还没有经人确认" in page and "示意通过" in page
    run = a["runs"]["real"]
    straps = sum(n for k, n in run["assembly"]["bom"].items() if ".css-" in k or ".csh-" in k)
    assert sum(n for name, n, w in SH.screws(run) if "双头螺柱" in name or w.startswith("压紧用")) == straps      # 每块压板一套


def test_part_goes_on_before_clamping():
    from tools.fixture_m1 import sheet as SH
    assert SH.in_order(["底板", "压紧 1", "压紧 2", "零件转 0° 放上"]) == ["底板", "零件转 0° 放上", "压紧 1", "压紧 2"]


def test_failed_sheet_says_why_and_what_to_add():
    from tools.fixture_m1 import sheet as SH
    rec = {"id": "x", "date": "2026-12-25", "part": {"step": "x.step"}, "given": {"cutting_force_n": 300}, "sources": [{"id": "wqls_l", "similarity": 0.4, "outcome": "timeout", "seconds": 180}], "route": "scratch", "verdict": "failed",
           "scratch": {"outcome": "failed", "seconds": 3}, "gaps": [{"kind": "missing_element", "text": "没有合用的螺柱", "need": "更长的双头螺柱"}], "seconds": {"合计": 200}}
    page = SH.build(rec, None, None, {})
    assert "库里缺件" in page and "更长的双头螺柱" in page and "备料" not in page and "到时间停下" in page and "示意通过" not in page
    assert "主切削力用的是送件人给的" in page and "不是这个零件真实的切削力" not in page


# ---------------------------------------------------------------- 做不成时的 AI 说明
def _failed(verdict="failed"):
    return {"id": "x", "part": {"name": "x"}, "verdict": verdict, "gaps": [{"kind": "no_locating", "text": "只有外圆", "need": "外圆加端面的模板"}, {"kind": "time_limit", "text": "停下"}]}


@pytest.mark.parametrize("t, verdict, word", [
    ({"why": "因为{{g1}}，也{{g2}}。", "next": "先补模板。", "pick": 1}, "failed", None),
    ({"why": "因为{{g1}}。", "next": "先补模板。", "pick": 1}, "failed", "没说到"),
    ({"why": "因为{{g1}}、{{g2}}，差 3 倍。", "next": "先补模板。", "pick": 1}, "failed", "自己写了数"),
    ({"why": "因为{{g1}}、{{g2}}，要两块压板。", "next": "先补模板。", "pick": 1}, "failed", "自己写了数"),
    ({"why": "因为{{g1}}、{{g2}}。", "next": "建议修改零件。", "pick": 1}, "failed", "改零件"),
    ({"why": "因为{{g1}}、{{g2}}，做不成。", "next": "先补模板。", "pick": 1}, "timeout", "没搜完"),
    ({"why": "因为{{g1}}、{{g2}}。", "next": "先补模板。", "pick": 2}, "failed", "pick"),
    ({"why": "因为{{g1}}、{{g2}}、{{g7}}。", "next": "先补模板。", "pick": 1}, "failed", "不在原因里")])
def test_reason_is_checked(t, verdict, word):
    from assist import fixture_intake_explain as IE
    a = IE.audit(t, _failed(verdict))
    assert (not a["bad"]) if word is None else any(word in b for b in a["bad"]), a["bad"]
    if word is None:
        assert a["pick"] == "外圆加端面的模板" and "定不了位" in a["sections"][0]["sentences"][0]["text"]


def test_given_material_grade_is_a_name_not_a_number():
    """原因里写了的牌号可以照说；没写过的牌号、别的数照样不许"""
    from assist import fixture_intake_explain as IE
    rec = _failed()
    rec["gaps"][0]["text"] = "压强超过上限（Q235，没给材料，按它假定）"
    bad = lambda w: IE.audit({"why": "因为{{g1}}、{{g2}}，" + w, "next": "先补模板。", "pick": 1}, rec)["bad"]
    assert not bad("材料按 Q235 假定。") and bad("材料按 Q345 假定。") and bad("材料按 Q235 假定，超了 2 成。") and bad("上限 Q235.5。")


def test_no_hole_part_does_not_ask_for_a_bore_template():
    """一个圆柱面都没有的零件，不许建议“用外圆或孔定位”的模板"""
    old = [{"kind": "no_locating", "text": "一种都没有", "need": "用外圆或孔"}, {"kind": "time_limit", "text": "停下"}]
    flat = lambda n, a: {"surface": "plane", "normal": n, "area_mm2": a}
    g = {"faces": [flat([0, 0, 1], 900), flat([0, 0, -1], 900), flat([1, 0, 0], 40), flat([0, 1, 0], 60)]}
    new = G.by_shape(old, g)
    assert new[0]["need"] == G.NO_ROUND and "2 个侧面里最大的 60 mm²" in new[0]["text"] and new[1] == old[1]
    assert G.by_shape(old, {"faces": [*g["faces"], {"surface": "cylinder", "area_mm2": 5}]}) == old


def test_reachable_height_is_not_reported_as_too_high():
    """LS-HS 实测：高度够得到、差 0 mm，原来却建议“抬高 22 mm、放低 -11 mm”"""
    from types import SimpleNamespace

    from engine.fixture import dfmf as D
    r = lambda b: [SimpleNamespace(side=[(32.0, b)], z0=10.0, area=1.0, plate="P")]
    ok = D._height_advice("第二", "F14", 9, 33, r(32.0), "孔排线落不到面上")
    assert "单看高度顶得到" in ok and "孔排线" in ok and "建议" not in ok and "-" not in ok
    assert G.classify(ok)[0] == "no_support_place"
    assert "建议" in D._height_advice("第二", "F14", 30, 33, r(32.0))


def test_scheme_that_needs_a_missing_support_is_not_made_and_says_so():
    """要靠库里没有的辅助支承才夹得住的（ADR-0260 S19 起）不算做成：判定、资料页、总表和补库清单都要写明"""
    from tools.fixture_m1 import intake_index as IX
    from tools.fixture_m1 import sheet as SH
    rec = json.loads((ROOT / "examples/fixtures/intake/pb_40/intake.json").read_text(encoding="utf-8"))
    auto, geom, case = (json.loads((ROOT / f"examples/fixtures/intake/pb_40/{n}.json").read_text(encoding="utf-8")) for n in ("auto", "geometry", "case"))
    assert rec["verdict"] == "passed" and "gaps" not in rec and I.lacking(auto) == {} == I.lacking({})
    run = auto["runs"]["real"]
    run["items"]["夹得住"]["findings"] += [["warn", f"压点 P{k} 在支承点围成的范围外：正下方自动加辅助支承往上顶"] for k in range(5)]
    run["drill"]["depends"] = "这个结论要靠 5 个辅助支承顶在压板正下方"
    assert I._ok(auto, geom)[0] is False
    bad = {**rec, "verdict": "failed", "gaps": I.lacking(auto)["gaps"]}
    page = SH.build(bad, case, auto, {})
    assert "做不成" in page and "5 个辅助支承" in page and "能调高、能锁紧" in page and "备料" not in page
    d = {"parts": [{"id": "pb_40", "verdict": "failed", "route": "reuse", "seconds": 1, "gaps": ["missing_element"]}], "needs": IX.needs([bad]), "usage": {}, "families": []}
    assert "做不成" in IX.markdown(d) and "改旧方案" in IX.markdown(d) and d["needs"][0]["parts"] == ["pb_40"]


def test_template_reason_beats_the_generic_one():
    """关节轴实测：盘套模板试过、卡在压紧位置，不许再说库里没有这种模板"""
    got = G.causes({}, said=["首选定位方式“hole+face”现有拼装器还不会拼，也没有一面两销、3-2-1 可用", "方案族模板：压紧点 r = 21（沿孔轴线两侧）落不进对面平面组 plane4", "按模板放不下：压紧点 r = 21（沿孔轴线两侧）落不进对面平面组 plane4"])
    assert [g["kind"] for g in got] == ["no_clamp_place"] and "压紧位置" in got[0]["need"]


@pytest.mark.parametrize("rid", sorted(p.parent.name for p in (ROOT / "examples/fixtures/intake").glob("*/intake.json")))
def test_recorded_explanations_pass(rid):
    from assist import fixture_intake_explain as IE
    from ingest.llm_extract import RecordedClient
    r = IE.explain(*IE.load(rid), RecordedClient(IE.RECORDINGS_DIR), model=IE.FE.DEFAULT_MODEL)
    assert r["accepted"], r["rounds"][-1]


def test_rerun_evidence_is_valid_and_fast():
    """S20 用空库重送 12 件的记录：格式对，结论和当时的正式结果一件不差（S22 改了两件的结论），轴承座两分钟、关节壳体一分钟以内"""
    from tools.fixture_m1 import intake_index as IX
    new = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in IX.RERUN.glob("*.json")}
    old = {r["id"]: r for r in I.past()}
    blind = {p["id"] for d in ("blind-s25", "blind-s26", "blind-s27", "blind-s28", "blind-s30") for p in json.loads((ROOT / f"examples/fixtures/{d}/list.json").read_text(encoding="utf-8"))["parts"]}      # 五次盲测的 100 件是后来才有的
    assert new.keys() == old.keys() - blind
    for r in new.values():
        _valid(r)
        now = old[r["id"]]["verdict"]                       # S20 只算夹不夹得住；S23 加算压不压得坏，“会压坏”的那时都是过关
        assert r["verdict"] == {"upper_shaft": "timeout", "upper_arm_plate": "failed", "joint_shaft": "failed"}.get(r["id"], "passed" if now == "crushed" else now), r["id"]
    assert (old["upper_shaft"]["verdict"], old["upper_arm_plate"]["verdict"]) == ("crushed", "unsuited")
    assert new["pb_40"]["seconds"]["合计"] < 120 and new["j2_hsg"]["seconds"]["合计"] < 60
    assert sum(r["seconds"]["合计"] for r in new.values()) < 25 * 60
