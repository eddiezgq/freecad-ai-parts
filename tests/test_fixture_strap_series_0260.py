"""系列压板、平顶垫块（族 clamp_strap_series、heel_block_flat，ADR-0260 S16）。不联网、不需要 FreeCAD"""

import json
import math
import re
from pathlib import Path

import pytest

from engine.fixture import family as F
from engine.fixture import groupplate as GP
from engine.result import FAIL
from tools.fixture_m1 import run_job as J

FAM = json.loads((Path(__file__).resolve().parents[1] / "schema/rules/fixture-families.json").read_text(encoding="utf-8"))
RULE = {r["id"]: r["text"] for f in FAM["families"] if f["id"] == F.SERIES_FAMILY for r in f["rules"]}


@pytest.fixture(scope="module")
def lib():
    plates, comps = J.real_library()
    std = {m: next(p for p in plates if f"01126-{m}" in p["id"]) for m in ("212", "216")}
    return {"M12": std["212"], "M16": std["216"], "drill": F.drilled_plate(800, 600, std["212"]).comp}, comps


def test_sizes_match_the_rule_table():
    text = RULE["R1"]
    for d, ss in F.STRAP_SERIES.items():
        for s in ss:
            assert re.search(rf"c {s.c:g}、a {s.a0:g}–{s.a1:g}、宽 {s.width:g}、厚 {s.t:g}", text), (d, s.name)
    assert "短 c 105" in text and "M20" in text


@pytest.mark.parametrize("d", [8, 12, 16])
def test_thickness_is_the_thinnest_that_holds_over_the_travel(d):
    """R1：全行程不判不行；再薄 5 mm 就有不行的"""
    from dataclasses import replace
    for s in F.STRAP_SERIES[d]:
        bad = lambda q: [a for a in range(int(q.a0), int(q.a1) + 1, 5) if any(c.status == FAIL for c in F.series_checks(d, q, a))]
        assert bad(s) == [] and bad(replace(s, t=s.t - 5))


def test_heel_force_by_hand():
    """M12 中压板 a = 100：Fh = 49849×105/(105 + 50 − 6.75)：a' = 105，b = 50，dk = 13.5"""
    s = F.STRAP_SERIES[12][1]
    c = next(c for c in F.series_checks(12, s, 100) if c.id == "heel_screw_compression")
    fm = 1000 * 65 / (0.16 * 1.75 + 0.58 * (12 - 0.649519 * 1.75) * 0.08 + 7 * 0.08)
    assert f"= {fm * 105 / (105 + 50 - 6.75):.0f} N" in c.text and f"{math.pi * 13.5 ** 2 / 4:.1f}" in c.text


def test_foot_never_lands_on_a_plate_hole(lib):
    plates, comps = lib
    for th, bore in (("M12", 12.0), ("M16", 16.0)):
        for s in F.STRAP_SERIES[int(th[1:])]:
            dk = F.heel_dk(s.heel)
            for a in range(int(s.a0), int(s.a1) + 1, 5):
                b = s.c - a
                kinds = [k for k, *_ in F.heel_landings(30.0, b, plates[th], s.heel, F.heel_pads(comps, th))]
                clear = min(abs(b - 50 * k) for k in range(6)) - dk / 2 - bore / 2
                assert ("plate" in kinds) == (clear >= 2.0)


def test_every_height_seen_so_far_comes_from_the_series(lib):
    plates, comps = lib
    seen = [(13.04, 37), (12.7, 48), (23.34, 78), (39.49, 96), (58.26, 60), (72, 40), (98.11, 95), (107.8, 35), (117.6, 33), (98.01, 58)]
    for z, reach in seen:
        for p in ("M12", "drill"):
            sm = F.clamp_strap_series(z, reach, plates[p], comps)
            s = sm.setting
            assert sm.comp is not None and s["a"] >= reach and s["body"].startswith("css-m12-")
            assert abs(s["hr"] + s["p"] - z - F.LAND_H_MM) < 1e-6 and s["p"] <= 45
            assert not any(c.status == FAIL for c in sm.checks)
    assert F.clamp_strap_series(148.3, 55, plates["M16"], comps).setting["hr"] == 125.0


def test_outside_the_series_falls_back_and_says_so(lib):
    plates, comps = lib
    sm = F.strap_for(39.5, 160, plates["M12"], comps, series=True)
    assert "系列外" in sm.why and sm.setting is None
    old = F.strap_for(39.5, 60, plates["M12"], comps)                       # 不开系列：和原来一样
    assert old.comp["id"] == F.clamp_strap(39.5, 60, plates["M12"], comps).comp["id"] and ".csh-" in old.comp["id"]


def test_flat_blocks(lib):
    plates, _ = lib
    assert F.flat_heights(12) == (25.0, 50.0, 75.0, 100.0) and F.flat_heights(16) == (50.0, 75.0, 100.0, 125.0)
    b = F.flat_block(50.0, plates["M12"]).comp
    assert [p["id"] for p in b["ports"]] == ["mount"] and F.flat_block(60.0, plates["M12"]).comp is None


def test_same_body_different_setting_is_one_part():
    a, b = "fixture_element.fap-design.css-m12-130x40x35-a40-z13.04-aaaa", "fixture_element.fap-design.css-m12-130x40x35-a55-z72-bbbb"
    assert F.strap_body(a) == F.strap_body(b) and F.strap_body("fixture_element.fap-design.csh-m12-1x2x3-a4-z5-c").endswith("-c")


def test_a_family_can_share_block_and_stud(lib):
    """FTC-06 族三个高度：同一档垫块、同一种螺柱，只拧调高螺钉"""
    plates, comps = lib
    got = F.common_setting([F.clamp_strap_series(z, 35, plates["drill"], comps).setting for z in (98.01, 107.8, 117.6)])
    assert got == {"landing": "block", "hr": 75.0, "stud": 200.0}
    far = F.common_setting([F.clamp_strap_series(z, 35, plates["drill"], comps).setting for z in (58.0, 117.6)])
    assert far["hr"] is None


def test_retuning_in_place_is_its_own_action():
    x = GP.Item("s", "css", "1", (0, 0), 0, (), (40, 72.0))
    y = GP.Item("s", "css", "1", (0, 0), 0, (), (40, 82.0))
    got = GP.changeover([x], [y])
    assert len(got["adjust"]) == 1 and not got["stay"] and not got["swap"]
    assert len(GP.changeover([x], [x])["stay"]) == 1


def test_a_foot_on_the_plate_keeps_off_other_parts_holes():
    a = GP.Fixture("a", (GP.Hole(-50, 0, None, "h"), GP.Hole(50, 0, None, "h")), (-60, -20, 60, 20))
    b = GP.Fixture("b", (GP.Hole(-50, 0, None, "h"), GP.Hole(50, 0, None, "h")), (-60, -20, 60, 20), ((50.0, 0.0, 14.0),))
    (sh,), _ = GP.plates([a, b], [(300, 200)], 12.0)
    assert GP.problems(sh, [a, b]) == [] and len(sh.holes) > 2              # 孔全重合时脚会踩到 a 的孔，所以要错开
    sh.spots["b"] = GP.Spot("b", 0, sh.spots["a"].dx, sh.spots["a"].dy)
    sh.holes = [[*sh.spots["a"].at(h.x, h.y), None, {"a": "h"}] for h in a.holes]
    assert any("踩到" in t for t in GP.problems(sh, [a, b]))


def test_force_uses_the_heel_screw_not_the_hole(lib):
    """压板的力要按调高螺钉到螺柱的距离算：顶底板的没有后端孔，垫块的孔位也不在螺钉正下方"""
    plates, comps = lib
    fm = 1000 * 65 / (0.16 * 1.75 + 0.58 * (12 - 0.649519 * 1.75) * 0.08 + 7 * 0.08)
    for z, p in ((13.04, "M12"), (72, "M12"), (72, "drill"), (39.49, "drill")):
        sm = F.clamp_strap_series(z, 40, plates[p], comps)
        s = sm.setting
        bh, a = s["b"] + 13.5 / 2, s["a"] - 5
        assert F.strap_force_max(sm.comp, sm.heel_dia({})) == pytest.approx(fm * bh / (a + bh), rel=1e-6)


def test_only_mode_never_makes_custom_ones(lib):
    plates, comps = lib
    assert F.strap_for(39.5, 160, plates["M12"], comps, series="only").comp is None


def test_small_grid_has_a_short_strap():
    """25 mm 孔距的小底板上，M8 短压板后端顶在往后第 1 个孔的支承钉上"""
    from tools.fixture_m1 import small_bricks as SB
    plates, comps = J.real_library()
    ad = SB.adapters(SB.base_plate(plates))[0]
    sm = F.clamp_strap_series(12.0, 38, ad, comps)
    assert sm.setting["body"] == "css-m8-80x30x20" and (sm.setting["landing"], sm.setting["a"], sm.setting["b"]) == ("pad", 40.0, 25.0)


def test_a_different_block_is_a_swap_not_a_retune():
    """没有共同垫块可用时，同一种压板垫法不同要写成换，不能写成原地调"""
    from tools.fixture_m1 import group_plate as TG
    cid = "fixture_element.fap-design.css-m12-130x40x35-a40-z{}-x"
    run = lambda z, hr: {"straps": {cid.format(z): {"body": "css-m12-130x40x35", "landing": "block", "hr": hr, "a": 40.0, "z": z}}, "scheme": {"pieces": [
        {"id": cid.format(z), "name": "压板1", "rot": 0, "boxes": [[[-6, -6, 0], [6, 6, z]]]}]}}
    a, b = run(58.0, 25.0), run(117.6, 75.0)
    go = lambda apart: TG.table(TG.items(a, None, (400, 400), (), apart), TG.items(b, None, (400, 400), (), apart))
    assert len(go(frozenset())["adjust"]) == 1
    got = go(frozenset({"css-m12-130x40x35"}))
    assert not got["adjust"] and got["swap"][0]["id_from"].endswith("@block-25") and got["swap"][0]["id"].endswith("@block-75")


def test_keep_test_carries_the_scheme_bookkeeping():
    """只重拼真件库那套时，测试件库按模板放的这条账不能丢"""
    from tools.fixture_m1 import auto_plan as AU
    old = {"runs": {"test": 1, "real": 2}, "auto": {"scheme_used": ["test", "real"]}}
    new = {"runs": {"real": 3}, "auto": {"scheme_used": ["real"]}}
    AU.keep_test(old, new)
    assert new == {"runs": {"test": 1, "real": 3}, "auto": {"scheme_used": ["test", "real"]}}
    plain = {"runs": {"real": 3}, "auto": {}}
    AU.keep_test(old, plain)
    assert plain["auto"] == {}
