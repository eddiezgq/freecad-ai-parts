"""ADR-0260 S27：三爪卡盘软爪抱外圆、撑内孔，平口钳装软钳口，大孔的定心轴头。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine.fixture import chuck as CH
from engine.fixture import crush as CR
from engine.fixture import endparts as EP
from engine.fixture import grip as G
from engine.fixture import matrices as M
from engine.fixture import scheme as S
from engine.fixture import soft as SO
from ingest import kurt_vise as KV
from ingest import rohm_chuck as RC
from tools.fixture_m1 import crush as KR
from tools.fixture_m1 import sheet as SH

ROOT = Path(__file__).resolve().parents[1]
CHUCKS = {c["id"]: c for c in (RC.build(s) for s in RC.SIZES)}
VISE = KV.build()
E, NU = 206000.0, 0.3


@pytest.fixture(scope="module")
def occ():
    pytest.importorskip("OCP")
    import tempfile

    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from tools.fixture_m1 import intake as I
    cyl = lambda r, h, p=(0, 0, 0), d=(0, 0, 1): BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*p), gp_Dir(*d)), r, h).Shape()
    box = lambda a, b: BRepPrimAPI_MakeBox(gp_Pnt(*a), gp_Pnt(*b)).Shape()
    cut, fuse = (lambda a, b: BRepAlgoAPI_Cut(a, b).Shape()), (lambda a, b: BRepAlgoAPI_Fuse(a, b).Shape())
    tmp = tempfile.TemporaryDirectory()

    def load(name, shape):
        w = STEPControl_Writer()
        w.Transfer(shape, STEPControl_AsIs)
        w.Write(f"{tmp.name}/{name}.step")
        return I._read(f"{tmp.name}/{name}.step", name)["geometry"], KR.firm(f"{tmp.name}/{name}.step")
    ring = cut(cyl(60, 40), cyl(50, 40))
    notched = ring
    for k in range(3):                                      # 三个缺口，爪要转开才抱得到外圆
        a = math.radians(120 * k)
        notched = cut(notched, cyl(8, 40, (60 * math.cos(a), 60 * math.sin(a), 0)))
    yield {"ring": load("ring", ring), "notched": load("notched", notched), "stub": load("stub", fuse(cyl(60, 40), cyl(20, 30, (0, 0, -30)))),
           "ell": load("ell", fuse(box((0, 0, 0), (60, 14, 10)), box((0, 0, 0), (12, 14, 40)))), "bar": load("bar", cyl(15, 120, d=(1, 0, 0))),
           "step": load("step", fuse(box((0, 0, 0), (20, 40, 20)), box((0, 25, 0), (60, 40, 20)))), "step2": load("step2", fuse(box((10, 0, 0), (60, 30, 20)), box((0, 20, 0), (60, 30, 20)))),
           "grooved": load("grooved", cut(cyl(60, 40), cut(cyl(70, 13, (0, 0, 6)), cyl(52, 13, (0, 0, 6))))), "counterbore": load("counterbore", cut(cut(cyl(70, 30), cyl(20, 30)), cyl(40, 12))),
           "ledge": load("ledge", fuse(box((0, 0, 0), (50, 20, 30)), box((0, -8, 0), (50, 28, 6))))}
    tmp.cleanup()


# ---------------------------------------------------------------- 数据
def test_library_chucks_are_what_the_ingest_builds():
    for c in CHUCKS.values():
        assert json.loads((ROOT / "data/library/fixture_element" / f"{c['id']}.json").read_text(encoding="utf-8")) == json.loads(json.dumps(c))
    assert CHUCKS["fixture_element.roehm-gmbh.duro-m-250"]["params"]["clamping_force_n"]["value"] == 63000


def test_each_jaw_gets_a_third_and_both_ends_are_spread():
    s = {"chuck": "c", "torque": 75.0, "max": 150.0, "force_n": 21000.0, "points": 2}
    assert CR.press_max(s) == pytest.approx(21000 * 0.5 * 1.25 / 2) and CR.press_min(s) == pytest.approx(21000 * 0.5 * 0.75 / 2)
    assert CR.slack({"c": s}) == 1.0                        # 按需要选的力矩不算“降过”


# ---------------------------------------------------------------- 卡盘
def _chuck(occ, name, fid, **kw):
    g, firm = occ[name]
    return g, firm, CH.place(fid, g, [], CHUCKS, {}, {}, firm=firm, **kw)


def test_three_jaws_pull_evenly_and_carry_the_end_face(occ):
    _g, _f, p = _chuck(occ, "ring", "chuck-O")
    assert p.ok, p.why
    jaws = [r for r in p.system.rows if r.name.startswith("软爪")]
    for k in range(3):                                      # 夹紧爪的力等于另两个爪的反力：法向加起来是零
        assert sum(r.normal[k] for r in jaws) == pytest.approx(0.0, abs=1e-9)
    assert all(math.hypot(*r.point[:2]) == pytest.approx(60.0) and r.point[0] * r.normal[0] + r.point[1] * r.normal[1] < 0 for r in jaws)
    seat = CHUCKS[p.plate]["params"]["height_mm"]["value"] + CH._p("seat_mm")
    assert [r.point[2] for r in p.system.rows if r.role == "support"] == pytest.approx([seat] * 3)
    fam = M.scheme_family("chuck-O")
    assert M.locating(p.system, fam, *p.axis).result.status == "pass"
    assert S.bom_of(p, p.plate) == {p.plate: 1, next(iter(p.designed)): 3}


def test_inside_grip_pushes_outwards(occ):
    _g, _f, p = _chuck(occ, "ring", "chuck-I")
    assert p.ok, p.why
    assert all(r.point[0] * r.normal[0] + r.point[1] * r.normal[1] > 0 and math.hypot(*r.point[:2]) == pytest.approx(50.0) for r in p.system.rows if r.name.startswith("软爪"))
    cs = [{"point_mm": [sum(p.rotation[r][k] * (c.point[r] - p.offset[r]) for r in range(3)) for k in range(3)], "normal": [sum(p.rotation[r][k] * c.normal[r] for r in range(3)) for k in range(3)]} for c in p.system.rows if c.role == "clamp"]
    g = occ["ring"][0]
    assert all(g["faces"][CR.face_near(g, c["point_mm"], c["normal"])].get("inner") for c in cs)      # 有限元的力加在孔壁上


def test_jaws_turn_away_from_notches(occ):
    _g, _f, p = _chuck(occ, "notched", "chuck-O")
    assert p.ok, p.why
    for r in p.system.rows:
        if r.name.startswith("软爪"):
            a = math.degrees(math.atan2(r.point[1], r.point[0])) % 120
            assert min(a, 120 - a) > 7                       # 缺口在 0°、120°、240°，半角约 7.6°


def test_long_stub_below_the_face_would_hit_the_chuck(occ):
    _g, _f, p = _chuck(occ, "stub", "chuck-O")
    assert p.ok, p.why
    why: list[str] = []
    down = [q for v in G.views(occ["stub"][0]) if v.m[2][2] == 1 for q in CH.lays(v, "chuck-O", CHUCKS, occ["stub"][1], why)]
    assert all(q.straps[q.plate]["bored"][0]["r"] == pytest.approx(20.0) for q in down)      # 短轴朝下：只能抱短轴，抱不了大外圆
    assert any("碰到卡盘面" in w for w in why)


def test_torque_is_the_smallest_step_that_leaves_half_spare():
    class P:
        steps, straps = [], {"c": {"chuck": "c", "torque": 100.0, "max": 100.0, "force_n": 30000.0, "points": 1}}
        clamp_force_n, clamp_force, f3 = [], [], None
        system = type("Y", (), {"rows": [type("R", (), {"role": "clamp"})()]})()
    p = P()
    s = G.tune(p, lambda q: q.straps["c"]["torque"] / 10, [0.15, 0.25, 0.4, 0.6, 0.8, 1.0], 5.0)
    assert (s, p.straps["c"]["torque"]) == (6.0, 60.0) and p.clamp_force_n == [pytest.approx(30000 * 0.6 * 0.75)]


# ---------------------------------------------------------------- 软钳口
def _soft(occ, name, **kw):
    g, firm = occ[name]
    return g, firm, SO.place("soft-PP", g, [], {VISE["id"]: VISE}, {}, {}, firm=firm, **kw)


def test_odd_shape_is_held_at_opposed_solid_spots(occ):
    _g, firm, p = _soft(occ, "ell")
    assert p.ok, p.why
    fix, mov = ([r for r in p.system.rows if r.name.startswith(n)] for n in ("固定软钳口", "活动软钳口"))
    back = lambda q: [sum(p.rotation[r][k] * (q[r] - p.offset[r]) for r in range(3)) for k in range(3)]
    for a, b in zip(fix, mov, strict=True):
        assert (a.point[0], a.point[2]) == (b.point[0], b.point[2]) and firm.solid(back(a.point), back(b.point))
    top = max(b.hi[2] for q in p.pieces if ".sjv-" in q.comp_id for b in q.boxes)
    assert p.part_boxes[0].hi[2] >= top + SO._p("expose_mm") - 1e-6
    assert top >= VISE["params"]["push_face_height_range_mm"]["value"][1] - 1e-6      # 不低于钳身，刀碰不到


def test_ledge_is_never_above_something_lower_further_out(occ):
    """下面有翻边：台阶从外面推进来，托不到翻边里头高出来的地方"""
    g, firm = occ["ledge"]
    for v in G.views(g):
        for p in SO.lays(v, {VISE["id"]: VISE}, firm, []):
            for r in p.system.rows:
                if r.role == "support" and r.normal[2] == 1.0:
                    out = [q for q in (r.point[1] + s * d for s in ((1,) if r.point[1] > 0 else (-1,)) for d in (3, 6, 9))]
                    w = SO._runs(type("V", (), {"m": p.rotation, "off": p.offset})(), firm, (r.point[0], out[0], 0.0), 2)
                    assert not w or w[0][0] >= r.point[2] - 0.05


def test_round_bar_lies_on_two_slopes_and_may_turn(occ):
    _g, _f, p = _soft(occ, "bar")
    assert p.ok, p.why
    lay = next(q for v in G.views(occ["bar"][0]) for q in SO.lays(v, {VISE["id"]: VISE}, occ["bar"][1], []) if q.axis[1] == (1.0, 0.0, 0.0))
    ups = [r for r in lay.system.rows if r.role == "support"]
    assert len(ups) == 4 and all(r.normal[2] == pytest.approx(math.cos(math.radians(30)), abs=1e-6) for r in ups)
    fam = M.scheme_family("soft-PP")
    assert M.locating(lay.system, fam, *lay.axis).result.status == "pass"
    bare = M.locating(lay.system, {k: v for k, v in fam.items() if k != "exempt_dof"}, *lay.axis)
    assert bare.result.status != "pass" and any("转动" in m.describe() for m in bare.free)
    b = lay.straps[next(iter(lay.straps))]["bored"]
    assert b and b[0]["r"] == pytest.approx(15.0) and CR.bored(lay.straps, E, NU)[0][1] < CR._p("dent_yield_ratio") * 235


def test_soft_jaw_scheme_is_eased_by_its_vise(occ):
    _g, firm, p = _soft(occ, "ell")
    G.set_torque(p, 1.0)
    back = lambda q, off: [sum(p.rotation[r][k] * (q[r] - (p.offset[r] if off else 0.0)) for r in range(3)) for k in range(3)]
    cs = [{"role": r.role, "element": r.element, "name": r.name, "point_mm": back(r.point, True), "normal": back(r.normal, False)} for r in p.system.rows]
    full = CR.straight(cs, CR.forces(cs, p.straps)[0], firm.solid, firm.chords)
    firm = type(firm)(firm.solid, firm.chords, 0.6 * full)
    assert firm.ease(p)
    s = p.straps[next(iter(p.straps))]
    assert s["torque"] < 108.5 and sum("手柄只拧到" in t for t in p.steps) == 1


# ---------------------------------------------------------------- 大孔轴头、单子
def test_big_bore_spigot_leaves_room_for_supports():
    from engine.fixture import family as F
    from tools.fixture_m1 import drilled as DR
    from tools.fixture_m1 import run_job as J
    plate = F.drilled_plate(400, 400, DR.refs(J.real_library()[0])[0]).comp
    small, big = EP.pin_seat("round", 40.0, 8.0, 30.0, plate), EP.pin_seat("round", 90.0, 8.0, 30.0, plate)
    assert small[1] == 50.0 and big[1] == 88.0 and "定心轴头" in big[0].why


def test_sheet_gives_the_wrench_torque():
    s = {"chuck": "c", "torque": 60.0, "max": 150.0, "force_n": 21000.0, "points": 2, "bored": []}
    t = SH.torque({"straps": {"c": s}}, {"status": "pass", "torque_low": 0.5, "torque_high": 1.0})
    assert "卡盘扳手" in t and "30–60 N·m" in t


# ---------------------------------------------------------------- 独立审查提的
def test_soft_contacts_and_stops_have_steel_behind_them(occ):
    """每个夹紧点都落在自己那块软钳口里；挡肩外面还有零件的，钳口推进去时那块钢留不住"""
    seen = 0
    for name in ("step", "step2", "ell", "ledge"):
        g, firm = occ[name]
        for v in G.views(g):
            for p in SO.lays(v, {VISE["id"]: VISE}, firm, []):
                fix, mov = (next(q for q in p.pieces if q.name == n).boxes[0] for n in ("固定软钳口", "活动软钳口"))
                seen += 1
                for r in p.system.rows:
                    if r.name.startswith("固定"):
                        assert r.point[1] >= fix.lo[1] - 1e-6
                    if r.name.startswith("活动"):
                        assert r.point[1] <= mov.hi[1] + 1e-6
                    if r.name == "凹槽挡肩":
                        assert r.point[1] >= fix.lo[1]
                        w = type("V", (), {"m": p.rotation, "off": p.offset})()
                        assert all(b <= r.point[1] + 0.06 for _, b in SO._runs(w, firm, (r.point[0] - r.normal[0] * 0.5, 0.0, r.point[2]), 1))
                    if r.role == "support":
                        assert r.point[1] >= fix.lo[1] - 1e-6 or r.point[1] <= mov.hi[1] + 1e-6
    assert seen


def test_jaw_on_teeth_or_grooves_counts_only_what_it_touches(occ):
    whole, groove = (_chuck(occ, n, "chuck-O")[2] for n in ("ring", "grooved"))
    a, b = (p.straps[p.plate]["bored"][0] for p in (whole, groove))
    assert a["length"] > 1.5 * b["length"] and CR.bored(groove.straps, E, NU)[0][1] > CR.bored(whole.straps, E, NU)[0][1]


def test_small_hole_is_still_preferred_to_a_big_counterbore(occ):
    from engine.fixture import bore as BO
    g, _ = occ["counterbore"]
    assert {round(h.d) for v in BO.views(g) if (h := BO.bore(v))} == {40}


def test_only_a_lying_bar_may_turn():
    fam = M.scheme_family("soft-PP")
    assert len(M.exempt_motions(fam, (0, 0, 0), (0.0, 0.0, 1.0))) == 1 and len(M.exempt_motions(fam, (0, 0, 0), (1.0, 0.0, 0.0))) == 2


def test_tune_keeps_the_best_torque_not_the_last():
    class P:
        steps, straps = [], {"c": {"chuck": "c", "torque": 100.0, "max": 100.0, "force_n": 30000.0, "points": 1}}
        clamp_force_n, clamp_force, f3 = [], [], None
        system = type("Y", (), {"rows": [type("R", (), {"role": "clamp"})()]})()
    p = P()
    s = G.tune(p, lambda q: {40.0: 4.5}.get(q.straps["c"]["torque"], 0.01), [0.15, 0.4, 1.0], 9.0)
    assert (s, p.straps["c"]["torque"]) == (4.5, 40.0)
