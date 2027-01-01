"""ADR-0260 S39：三爪的力都按有限算；弹簧夹头、胀套心轴。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine.fixture import chuck as CH
from engine.fixture import collet as CO
from engine.fixture import crush as CR
from engine.fixture import grip as G
from engine.fixture import scheme as S
from ingest import hainbuch as HB
from ingest import rohm_chuck as RC

ROOT = Path(__file__).resolve().parents[1]
JAWS = {c["id"]: c for c in [*map(RC.build, RC.SIZES), *map(RC.build_bar, RC.BAR)]}
ROUND = {c["id"]: c for c in (HB.manok(), *map(HB.mando, HB.MANDO))}


@pytest.fixture(scope="module")
def occ(tmp_path_factory):
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from tools.fixture_m1 import crush as KR
    from tools.fixture_m1 import intake as I
    tmp = tmp_path_factory.mktemp("s39")
    cyl = lambda r, h, z=0.0: BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, z), gp_Dir(0, 0, 1)), r, h).Shape()
    cut, fuse = (lambda a, b: BRepAlgoAPI_Cut(a, b).Shape()), (lambda a, b: BRepAlgoAPI_Fuse(a, b).Shape())
    slab = lambda r, h, t: BRepPrimAPI_MakeBox(gp_Pnt(r - t, -50, -1), 60, 100, h + 2).Shape()
    flat = cut(cyl(9, 40), slab(9, 40, 1.5))

    def load(name, shape):
        w = STEPControl_Writer()
        w.Transfer(shape, STEPControl_AsIs)
        w.Write(f"{tmp}/{name}.step")
        return I._read(f"{tmp}/{name}.step", name)["geometry"], KR.firm(f"{tmp}/{name}.step"), f"{tmp}/{name}.step"
    return {"rod": load("rod", cyl(8, 40)), "headed": load("headed", fuse(cyl(9, 20), cyl(20, 6, 20))), "both": load("both", fuse(fuse(cyl(9, 6), cyl(20, 6, 6)), cyl(9, 6, 12))),
            "long": load("long", cyl(9, 100)), "flat": load("flat", flat), "tube": load("tube", cut(cyl(50, 81), cyl(33, 81))), "low": load("low", cut(cyl(50, 18), cyl(33, 18))),
            "blind": load("blind", cut(cyl(50, 81), cyl(33, 61))), "step": load("step", fuse(cut(cyl(50, 81), cyl(33, 81)), cut(cyl(33.5, 8, 35), cyl(32.6, 8, 35)))),
            "collar": load("collar", fuse(fuse(cyl(9, 30), cyl(9.45, 3, 12)), cyl(20, 6, 30))), "rib": load("rib", fuse(fuse(cyl(9, 30), cyl(20, 6, 30)), BRepPrimAPI_MakeBox(gp_Pnt(0, -0.6, 10), 13, 1.2, 20).Shape())),
            "tall": load("tall", cut(cyl(40, 40), cyl(33, 40))), "pin": load("pin", cyl(3, 40)), "drum": load("drum", cyl(28, 60))}


def _place(occ, name, fid, comps=ROUND, **kw):
    g, firm, _ = occ[name]
    return CH.place(fid, g, [], comps, {}, {}, firm=firm, **kw)


def _times(occ, name, p, share=1.0):
    from tools.fixture_m1 import auto_plan as AU
    G.set_torque(p, share)
    S.hold_f3(p, occ[name][0], AU.scheme_load(name))
    return next((f.measured for f in p.f3.result.findings if f.measured is not None), None)


# ---------------------------------------------------------------- 数据
def test_library_holds_what_the_ingest_builds():
    for c in ROUND.values():
        assert json.loads((ROOT / "data/library/fixture_element" / f"{c['id']}.json").read_text(encoding="utf-8")) == json.loads(json.dumps(c))
        assert c["license"] == "params-only" and not any(v["reviewed"] for v in c["params"].values())
    assert all(95 < total - h < 105 for *_, h, total in HB.MANDO.values())      # 总长 − 前段长 = 座高：五个规格一致，尺寸含义没读错


def test_force_limits_are_the_makers_own():
    s = {"chuck": "x", "torque": 30.0, "max": 75.0, "force_n": 94000 / 3, "points": 1, "round": True}
    assert 3 * CR.press_min(s) <= 22000 and 3 * CR.press_max(s) >= 44000        # 52 号说明书：30 N·m 时 22–44 kN
    s |= {"torque": 55.0, "max": 90.0, "force_n": 105000 / 3}
    assert 3 * CR.press_min(s) <= 44000 and 3 * CR.press_max(s) >= 72000        # 65 号：55 N·m 时 44–72 kN


# ---------------------------------------------------------------- 三爪：力有限
def test_wide_jaws_on_a_small_round_hold_a_finite_number_of_times(occ):
    """修之前两个爪互相顶死，报没有上限（S38 盲测的光学壳体）"""
    p = _place(occ, "drum", "chuck-O", JAWS)
    assert p.ok and "-p" not in next(iter(p.designed)), p.why          # 方爪，爪面每边到 23°
    assert all(r.pushed for r in p.system.rows if r.role == "locate")
    s = _times(occ, "drum", p)
    assert s is not None and 0 < s < 100
    assert _times(occ, "drum", p, 0.5) == pytest.approx(s / 2, rel=0.02)        # 只靠摩擦：和夹紧力成正比


# ---------------------------------------------------------------- 弹簧夹头
def test_collet_takes_what_the_jaws_cannot(occ):
    assert not _place(occ, "rod", "chuck-O", JAWS).ok
    p = _place(occ, "rod", "chuck-C")
    assert p.ok, p.why
    H = ROUND[p.plate]["params"]["height_mm"]["value"]
    z = [r.point[2] for r in p.system.rows if r.role != "support"]
    assert max(z) <= H and min(z) >= H - CH._p("grip_max_mm") and all(r.pushed for r in p.system.rows if r.role == "locate")
    assert p.part_boxes[0].hi[2] >= H + CH._p("expose_mm") - 1e-6 and 0 < _times(occ, "rod", p) < 100


def test_nothing_thicker_goes_below_the_collet_face(occ):
    p = _place(occ, "headed", "chuck-C")
    assert p.ok and p.part_boxes[0].hi[0] == pytest.approx(20.0)
    H = ROUND[p.plate]["params"]["height_mm"]["value"]
    assert p.part_boxes[0].lo[2] == pytest.approx(H - 19.0)                      # 大头离夹头端面 1 mm，小头插进去 19 mm
    p = _place(occ, "both", "chuck-C")
    assert not p.ok


def test_collet_reach_and_flats(occ):
    p = _place(occ, "long", "chuck-C")
    assert not p.ok and any("太深" in w for w in p.why)
    p = _place(occ, "flat", "chuck-C")
    assert p.ok, p.why
    s = next(iter(p.straps.values()))
    assert s["full"]["arc_deg"] * CH.PIE / 2 in (pytest.approx(40, abs=0.01), pytest.approx(25, abs=0.01), pytest.approx(57, abs=0.01))
    assert s["bored"][0]["width"] <= 2 * 9 * math.sin(math.radians(s["full"]["arc_deg"] * CH.PIE / 2)) + 1e-6


# ---------------------------------------------------------------- 胀套心轴
def test_mandrel_stays_below_the_top_face(occ):
    p = _place(occ, "tube", "chuck-M")
    assert p.ok, p.why
    kit = next(x for x in p.pieces if x.role == "locate")
    assert max(b.hi[2] for b in kit.boxes) <= p.part_boxes[0].hi[2] - CH._p("expose_mm") + 1e-6
    n = [r for r in p.system.rows if r.role != "support"]
    assert all(r.normal[0] * r.point[0] + r.normal[1] * r.point[1] > 0 for r in n)      # 力朝外撑
    q = ROUND[p.plate]["params"]
    assert max(r.point[2] for r in n) - min(r.point[2] for r in n) <= q["grip_length_mm"]["value"]


def test_mandrel_needs_a_clear_through_hole(occ):
    """修之前后两件都说放得下：盲孔扳手够不到拉杆，孔里高 0.4 mm 的台阶心轴穿不过"""
    p = _place(occ, "blind", "chuck-M")
    assert not p.ok and any("扳手够不到" in w or "穿不进" in w for w in p.why)
    p = _place(occ, "step", "chuck-M")
    assert not p.ok and any("穿不进" in w for w in p.why)


def test_half_used_sleeve_gets_half_the_torque(occ):
    p = _place(occ, "tall", "chuck-M")
    assert p.ok, p.why
    z = [r.point[2] for r in p.system.rows if r.role != "support"]
    s, q = next(iter(p.straps.values())), ROUND[p.plate]["params"]
    assert max(z) - min(z) < 0.5 * q["grip_length_mm"]["value"] and s["max"] < 0.6 * q["max_tightening_torque_nm"]["value"]
    assert s["force_n"] / s["max"] == pytest.approx(q["clamping_force_n"]["value"] / 3 / q["max_tightening_torque_nm"]["value"], rel=1e-6)
    p = _place(occ, "low", "chuck-M")
    assert not p.ok and any("太短" in w for w in p.why)


def test_small_steps_and_thin_ribs_keep_a_part_out_of_the_collet(occ):
    """修之前都说放得下：外圆上高 0.45 mm 的台阶，1.2 mm 厚的筋"""
    for name in ("collar", "rib"):
        p = _place(occ, name, "chuck-C")
        assert not p.ok and any("更粗" in w or "粗的地方" in w for w in p.why), (name, p.why)


def test_stop_reaches_under_its_support_points(occ):
    p = _place(occ, "pin", "chuck-C")
    assert p.ok, p.why
    r = p.pieces[1].boxes[0].hi[0]
    assert r == pytest.approx(2.5) and all(math.hypot(*x.point[:2]) < r for x in p.system.rows if x.role == "support")


def test_spread_pushes_outward_inside_a_bore():
    half, r = math.radians(57), 33.0
    cs = [{"name": "挡环1", "role": "support", "point_mm": [40.0, 0.0, 0.0], "normal": [0.0, 0.0, 1.0]}]
    for k in range(3):
        a = half * ((2 * k + 1) / 3 - 1)
        cs.append({"name": f"胀套1-{k}", "role": "clamp", "point_mm": [r * math.cos(a), r * math.sin(a), 10.0], "normal": [math.cos(a), math.sin(a), 0.0]})
    got = CR.spread(cs, 100.0, {"r": r, "arc_deg": 38.0, "over": half / math.sin(half), "inner": True})
    assert len(got) == 6 and all(math.hypot(*c["point_mm"][:2]) == pytest.approx(r) for c, _ in got)
    assert all(c["point_mm"][k] / r == pytest.approx(c["normal"][k]) for c, _ in got for k in (0, 1))
    assert sum(f * c["normal"][0] for c, f in got) == pytest.approx(300.0, rel=0.02)


def test_devices_do_not_mix():
    comps = JAWS | ROUND
    assert {c["id"] for c in CH.chucks(comps)} == set(JAWS)
    assert [c["id"].split(".")[-1] for c in CO.devices(comps, False)] == ["manok-plus-65"] and len(CO.devices(comps, True)) == 5


def test_drawing_and_names(occ):
    np = pytest.importorskip("numpy")
    from tools.fixture_m1 import render_case as RD
    for name, fid in (("rod", "chuck-C"), ("tube", "chuck-M")):
        p = _place(occ, name, fid)
        dev, kit = p.pieces
        b = [((*x.lo,), (*x.hi,)) for x in kit.boxes]
        t = np.concatenate([x for _, x in RD.round_kit(kit.comp_id, b)]).reshape(-1, 3)
        assert t[:, 2].min() == pytest.approx(min(x[0][2] for x in b)) and t[:, 2].max() <= max(x[1][2] for x in b) + 0.31
        h = np.concatenate([x for _, x in RD.round_holder(dev.comp_id, [((*x.lo,), (*x.hi,)) for x in dev.boxes])]).reshape(-1, 3)
        assert h[:, 2].max() <= ROUND[p.plate]["params"]["height_mm"]["value"] + 0.31
