"""ADR-0260 S24：压点选在厚实处的模板、逐块压板降力矩、新元件"""
import json
import math
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from engine.fixture import crush as CR
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import matrices as M
from engine.fixture import site as T
from tools.fixture_m1 import crush as KR
from tools.fixture_m1 import sheet as SH

ROOT = Path(__file__).resolve().parents[1]
DONE = {"箱体": "wqls_l", "板": "nist_ftc_09", "薄壁": "nist_ctc_03", "块": "nist_ftc_06", "盘套": "nist_ftc_11", "轴": "wq_lowershaft", "叉架": "wq_takeuplever"}


def load(p):
    return json.loads((ROOT / p).read_text(encoding="utf-8"))


def stored(part):
    r = load(f"examples/fixtures/schemes/{part}.json")
    return r, load(r["source"]["result"])["runs"]["real"]


def plate(d="M12"):
    from tools.fixture_m1 import auto_plan as AU
    real = AU.J.real_library()[0]
    return next(p for p in [*AU.DR.small_plates(real), *AU.DR.first_plates({"bbox_mm": [[0, 0, 0], [50, 50, 50]]}, real)] if F._plate_thread(p)[1] == d)


@pytest.mark.parametrize("shape", DONE)
def test_every_typical_class_holds_without_crushing(shape):
    r, _run = stored(DONE[shape])
    h, c = r["result"]["hold"], r["result"]["crush"]
    assert h["status"] == "pass" and h["s_star"] >= h["required"] and c["status"] == "pass" and c["stress_mpa"] * c["torque_high"] <= c["allow_mpa"] + 0.1
    assert c["torque_low"] <= c["torque_high"]


@pytest.mark.parametrize("part", ["wqls_l", "nist_ctc_03", "nist_ftc_06", "nist_ftc_11", "wq_takeuplever", "nist_ftc_08", "sc_arm1", "wq_bodyts"])
def test_every_strap_presses_right_over_a_support(part):
    r, run = stored(part)
    assert r["scheme"]["template"].startswith("site-")
    sup = [c for c in r["scheme"]["contacts"] if c["role"] == "support"]
    cl = [c for c in r["scheme"]["contacts"] if c["role"] == "clamp"]
    assert len(cl) >= 2
    for c in cl:
        assert any(math.dist([b - a - t * n for a, b, n in zip(c["point_mm"], s["point_mm"], c["normal"], strict=True)], (0, 0, 0)) < 0.01
                   for s in sup for t in [sum((b - a) * n for a, b, n in zip(c["point_mm"], s["point_mm"], c["normal"], strict=True))] if t > 0), c["name"]
    for s in (run["straps"] or {}).values():               # 降过力矩的：不低于额定的四成，而且记下了原来的额定值
        assert not s.get("rated") or 0.4 <= s["torque"] / s["rated"] < 1


class Block:
    """100 × 100 × 20 的实心板，底面在 z = 0"""
    lo, hi = (-50.0, -50.0, 0.0), (50.0, 50.0, 20.0)

    def solid(self, a, b):
        return all(lo - 1e-9 <= x <= hi + 1e-9 for p in (a, b) for lo, x, hi in zip(self.lo, p, self.hi, strict=True))

    def chords(self, p, d):
        t0, t1 = -math.inf, math.inf
        for lo, hi, x, v in zip(self.lo, self.hi, p, d, strict=True):
            if abs(v) < 1e-12:
                if not lo < x < hi:
                    return []
                continue
            a, b = sorted(((lo - x) / v, (hi - x) / v))
            t0, t1 = max(t0, a), min(t1, b)
        return [(t0, t1)] if t1 > t0 else []


def firm(allow=156.7):
    b = Block()
    return CR.Firm(b.solid, b.chords, allow)


def placed(x, straps, y=0.0):
    rows = [NS(role="support", point=(x, y, 0.0), normal=(0.0, 0.0, 1.0), element="s", name="支承1"), NS(role="clamp", point=(x, y, 20.0), normal=(0.0, 0.0, -1.0), element="c", name="压板1")]
    return NS(system=NS(rows=rows), rotation=((1, 0, 0), (0, 1, 0), (0, 0, 1)), offset=(0.0, 0.0, 0.0), straps=straps, clamp_force_n=[10000.0], clamp_force=["压板1：……"], steps=[])


SET = {"body": "css-m12-150x40x40", "torque": 65.0, "a": 60.0, "b": 90.0, "heel": 16}


def test_easing_lowers_torque_and_force_together_and_never_exceeds_the_allowable():
    p = placed(0.0, {"c": dict(SET)})
    assert firm(1e6).ease(p) and p.straps["c"] == SET and p.clamp_force_n == [10000.0]      # 压不坏的不动
    full = firm(1.0)._unit_stress((0, 0, 20.0), (0, 0, 0.0), [0, 0, -1]) * CR.press_max(SET)
    f = firm(full * 0.7)
    assert f.ease(p)
    s = p.straps["c"]
    assert s["torque"] == 45.0 and s["rated"] == 65.0 and p.clamp_force_n[0] == pytest.approx(10000 * 45 / 65)
    assert CR.press_max(s) * full / CR.press_max(SET) <= full * 0.7 + 1e-6
    assert "45 N·m" in p.steps[-1] and CR.slack(p.straps) == pytest.approx(45 / 65)
    assert not firm(full * 0.3).ease(placed(0.0, {"c": dict(SET)}))                         # 降到四成以下容易松：不要
    assert not firm().ease(placed(0.0, {}))                                                  # 不是系列压板，力的上限不知道


def test_the_sheet_never_says_rated_torque_when_a_strap_was_eased():
    c = {"status": "pass", "torque_low": 0.2, "torque_high": 1.0}
    run = {"straps": {"c": SET | {"torque": 45.0, "rated": 65.0}}, "system": {"rows": [{"role": "clamp", "name": "压板1", "element": "c"}]}}
    t = SH.torque(run, c)
    assert "可以拧到额定" not in t and "26–45 N·m" in t and "65 N·m" in t and "压板1" in t      # 下限不低于额定的四成
    assert "可以拧到额定" in SH.torque({"straps": {"c": SET}}, c)
    say = KR.say({"status": "pass", "by": "geometry", "material": "Q235", "assumed": True, "stress_mpa": 150.0, "allow_mpa": 156.7, "eased": True, **c})
    assert "额定" not in say


def view(z=30.0):
    return NS(m=((1, 0, 0), (0, 1, 0), (0, 0, 1)), off=(0.0, 0.0, z), ends=[NS(z=z)], geom={"faces": []}, fb=[((-50.0, -50.0, z), (50.0, 50.0, z + 20.0))])


def test_exact_collision_tests():
    from engine.fixture.assemble import Box
    f, v = firm(), view()
    assert f.hits(v, Box((40, 40, 40), (60, 60, 60))) and not f.hits(v, Box((50, -10, 0), (70, 10, 60))) and not f.hits(v, Box((-10, -10, 0), (10, 10, 30)))
    assert not f.round_hits(v, (62.5, 0.0), 12.45, 45.0) and f.round_hits(v, (60.0, 0.0), 12.45, 45.0) and not f.round_hits(v, (0.0, 0.0), 10.0, 29.9)
    assert f.touch(v, (50.0, 0.0, 40.0), (-1.0, 0.0, 0.0)) and not f.touch(v, (51.0, 0.0, 40.0), (-1.0, 0.0, 0.0))


def test_new_elements_follow_their_rules():
    p = plate()
    mk, D, H = EP.side_post(30.0, p)
    assert (D, H) == (25.0, 35.0) and mk.comp["params"]["element_kind"]["value"] == "stop"
    assert EP.side_post(30.0, p, 32.0)[2] == 32.0 and EP.side_post(30.0, p, 30.2)[2] == 31.0      # 不高出零件侧面，至少高出接触点 1 mm
    assert EP.side_post(200.0, p)[0].comp is None
    assert EP.press_foot(60.0, p)[1] == 20.0 and EP.press_foot(5.0, p)[0].comp is None and EP.press_foot(101.0, p)[0].comp is None
    m8 = plate("M8")
    mk, scr = EP.nest_plate((60.0, 105.0), [(0.0, 0.0), (10.0, 30.0), (-10.0, 30.0)], 15.5, m8)
    assert mk.comp and len(scr) == 4 and EP.nest_plate((60.0, 105.0), [scr[0]] * 3, 15.5, m8)[0].comp is None
    fam = {f["id"] for f in load("schema/rules/fixture-families.json")["families"]}
    assert {"side_post", "press_foot", "nest_plate"} <= fam


def test_the_template_table_matches_the_code():
    t = T.table()
    assert {e["by"] for e in t["entries"]} | {"turned"} == set(T.NO_WAY) and all(M.is_template(e["id"]) for e in t["entries"])
    assert all(e["flat_base"] for e in t["entries"] if e["supports"] > 3 or e["by"] == "nest")
    assert T.place("site-P3", {"faces": [], "cover": {"boxes": [1]}, "centroid_mm": [0, 0, 0]}, [], {}, {}, None).why == ["没给零件实体，哪里厚实、柱碰不碰零件都查不了"]


def test_picks_puts_supports_where_straps_cannot_reach():
    rest = [(-40.0, -40.0, 0.0), (40.0, -40.0, 0.0), (40.0, 40.0, 0.0), (-40.0, 40.0, 0.0)]
    press = [(-40.0, -40.0, 20.0, 1, 0.01, 0.0, 0.0), (40.0, -40.0, 20.0, 1, 0.01, 0.0, 0.0)]      # 只有一边压得到
    got = T.picks(rest, press, 3, 2, (0.0, -10.0), 20.0)
    assert got and all(len(s) == 3 and len(p) == 2 for s, p in got)
    assert all({q[:2] for q in p} <= {q[:2] for q in s} for s, p in got) and max(q[1] for q in got[0][0]) > 0      # 压板下都有支承；另一边只放支承


def test_nest_says_the_base_must_be_flat():
    """整面托着是过定位：定位那一项给提醒，方案前提写明底面要平"""
    _r, run = stored("wq_takeuplever")
    loc = run["system"]["locating"]
    assert loc["rank"] == 6 and loc["status"] == "warn" and "过定位" in loc["text"][0]
    assert "底面必须已经平" in next(e["condition"] for e in T.table()["entries"] if e["id"] == "site-N3")
