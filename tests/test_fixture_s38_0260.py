"""ADR-0260 S38：圆件。尖头爪、扇形爪、加宽垫高的台阶、力气大的齿条卡盘，和两处说错的话。"""

from __future__ import annotations

import itertools
import json
import math
import re
import shutil
from pathlib import Path

import pytest

from engine.fixture import chuck as CH
from engine.fixture import crush as CR
from engine.fixture import endparts as EP
from ingest import rohm_chuck as RC

ROOT = Path(__file__).resolve().parents[1]
SCROLL = {c["id"]: c for c in map(RC.build, RC.SIZES)}
ALL = SCROLL | {c["id"]: c for c in map(RC.build_bar, RC.BAR)}


@pytest.fixture(scope="module")
def occ(tmp_path_factory):
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from tools.fixture_m1 import crush as KR
    from tools.fixture_m1 import intake as I
    tmp = tmp_path_factory.mktemp("s38")
    at = lambda z: gp_Ax2(gp_Pnt(0, 0, z), gp_Dir(0, 0, 1))
    cyl = lambda r, h, z=0.0: BRepPrimAPI_MakeCylinder(at(z), r, h).Shape()
    cut, fuse = (lambda a, b: BRepAlgoAPI_Cut(a, b).Shape()), (lambda a, b: BRepAlgoAPI_Fuse(a, b).Shape())

    posts = fuse(cyl(60, 40), BRepPrimAPI_MakeBox(gp_Pnt(-100, -100, 40), 200, 200, 8).Shape())      # 上面一块方板，挂三根细柱
    for k in range(3):
        a = math.radians(120 * k + 15)
        posts = fuse(posts, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(80 * math.cos(a), 80 * math.sin(a), 0.0), gp_Dir(0, 0, 1)), 14, 40).Shape())

    def load(name, shape):
        w = STEPControl_Writer()
        w.Transfer(shape, STEPControl_AsIs)
        w.Write(f"{tmp}/{name}.step")
        return I._read(f"{tmp}/{name}.step", name)["geometry"], KR.firm(f"{tmp}/{name}.step"), f"{tmp}/{name}.step"
    return {"rod": load("rod", cyl(12, 40)), "hair": load("hair", cyl(8, 40)), "ring": load("ring", cut(cyl(60, 30), cyl(50, 30))),
            "posts": load("posts", posts), "skirt": load("skirt", fuse(cyl(40, 40), cyl(15, 83, -21.5))),
            "cham": load("cham", fuse(fuse(BRepPrimAPI_MakeCone(at(0.0), 48, 60, 8.7).Shape(), cyl(60, 30, 8.7)), BRepPrimAPI_MakeCone(at(38.7), 60, 48, 8.7).Shape()))}


def _jaw(p) -> str:
    return next(iter(p.designed))


def _place(occ, name, comps=SCROLL, **kw):
    g, firm, _ = occ[name]
    return CH.place("chuck-O", g, [], comps, {}, {}, firm=firm, **kw)


# ---------------------------------------------------------------- 数据和尺寸
def test_library_holds_what_the_ingest_builds():
    for c in ALL.values():
        assert json.loads((ROOT / "data/library/fixture_element" / f"{c['id']}.json").read_text(encoding="utf-8")) == json.loads(json.dumps(c))
    for d, _h, kg in ((206, 81, 18.6), (256, 92, 34.5), (322, 111, 64.0)):      # 目录只标字母 D：按重量反算是盘高
        assert 1.05 < math.pi / 4 * d * d * _h * 7.85e-6 / kg < 1.2


def test_pointed_jaws_never_touch_each_other():
    for r in (7.0, 10.0, 17.0, 30.0):
        w = CH.pointed(r, 30.0)
        corner = math.sqrt(r * r - w * w / 4)               # 爪边在弧上的角点离 120° 扇区边的距离
        assert corner * math.sin(math.radians(60)) - w / 2 * math.cos(math.radians(60)) > 0.4 or w == 30.0
        j = CH.Jaw(5, 15, 30.0, w, 30)
        assert all(j.half(x) <= max(w / 2, math.sqrt(3) * x) for x in (r, r + 5, r + 20)) and j.half(200) == 15.0


def test_jaw_is_never_bent_past_the_limit(occ):
    big = {k: c for k, c in ALL.items() if "duro-t-250" in k}
    p = _place(occ, "cham", big)
    assert p.ok, p.why
    s = next(iter(p.straps.values()))
    q = big[s["chuck"]]["params"]
    assert s["force_n"] / s["max"] == pytest.approx(q["clamping_force_n"]["value"] / 3 / q["max_tightening_torque_nm"]["value"], rel=1e-3)
    assert s["max"] <= q["max_tightening_torque_nm"]["value"]
    pc = next(x for x in p.pieces if x.name == "软爪1")
    size = p.designed[pc.comp_id]["params"]
    arm = sum(r.point[2] for r in p.system.rows if r.name.startswith("软爪1-")) / sum(r.name.startswith("软爪1-") for r in p.system.rows) - q["height_mm"]["value"]
    assert 1.25 * s["force_n"] * arm * 6 / (size["width_mm"]["value"] * size["length_mm"]["value"] ** 2) <= CH._p("jaw_stress_mpa") * 1.001
    one = CH.Jaw(5, 15, 22.0, 22.0, 30.0)                   # 单薄的爪配大卡盘：一定要少拧
    assert CH.bend(185000.0, 27.0, one.w, one.ledge + one.deep) > CH._p("jaw_stress_mpa")


# ---------------------------------------------------------------- 放得下放不下
def test_thin_rod_gets_pointed_or_full_jaws_and_a_hair_does_not(occ):
    p = _place(occ, "rod")
    assert p.ok and re.search(r"-(p|t[\d.]+)", _jaw(p)), p.why
    p = _place(occ, "hair")
    assert not p.ok and any("太细" in w for w in p.why)


def test_big_chamfer_takes_a_wider_ledge(occ):
    p = _place(occ, "cham")
    assert p.ok and "-l15" in _jaw(p), (p.why, list(p.designed))


def test_skirt_below_the_face_takes_the_higher_seat(occ):
    p = _place(occ, "skirt")
    assert p.ok, p.why
    seat = next(r.point[2] for r in p.system.rows if r.role == "support") - SCROLL[p.plate]["params"]["height_mm"]["value"]
    assert seat == pytest.approx(25.0)


def test_old_jaws_and_small_chucks_come_first(occ):
    p = _place(occ, "ring", ALL)
    assert p.ok and p.plate in SCROLL and not re.search(r"-(p|t|l)", _jaw(p).split(".sjc-")[1])


def test_no_face_to_rest_on_is_said_as_such(occ):
    g, firm, _ = occ["cham"]
    why: list[str] = []
    from engine.fixture import grip as G
    for v in G.views(g):
        list(CH.lays(v, "chuck-O", SCROLL, firm, why))
    assert any("旁边没有朝下的端面" in w for w in why)


# ---------------------------------------------------------------- 扇形爪
def test_full_jaws_push_with_the_chuck_force_only(occ):
    with CH.full_grip():
        p = _place(occ, "ring")
    assert p.ok and "-p" in _jaw(p)
    jaws = [r for r in p.system.rows if r.name.startswith("软爪")]
    assert all(r.pushed for r in jaws if r.role == "locate") and not any(r.pushed for r in p.system.rows if r.role != "locate")
    assert all(sum(r.normal[k] for r in jaws) == pytest.approx(0.0, abs=1e-9) for k in range(3))


def test_full_jaws_do_not_hold_without_limit(occ):
    from engine.fixture import scheme as S
    from tools.fixture_m1 import auto_plan as AU
    g, _f, _ = occ["ring"]
    with CH.full_grip():
        p = _place(occ, "ring")
    from engine.fixture import grip as G
    G.set_torque(p, 1.0)
    S.hold_f3(p, g, AU.scheme_load("ring"))
    s = next((f.measured for f in p.f3.result.findings if f.measured is not None), None)
    assert s is not None and 0.5 < s < 50
    G.set_torque(p, 0.5)
    S.hold_f3(p, g, AU.scheme_load("ring"))
    assert next(f.measured for f in p.f3.result.findings if f.measured is not None) == pytest.approx(s / 2, rel=0.02)      # 只靠摩擦：和夹紧力成正比


def test_full_jaws_see_posts_beside_their_face(occ):
    """扇形爪越往外越宽：离爪中线远的立柱也要躲（修之前这里说放得下）"""
    p = _place(occ, "posts", ALL)
    if p.ok and "-p" in _jaw(p):
        turn = next(x.rot for x in p.pieces if x.name == "软爪1")
        for k in range(3):
            a = (120 * k + 15 - turn) % 120
            assert min(a, 120 - a) > 50
    with CH.full_grip():
        assert not _place(occ, "posts", ALL).ok


def _contacts(half: float, n: int, r: float = 60.0) -> list[dict]:
    out = [{"name": f"台阶{k}", "role": "support", "point_mm": [57.5 * math.cos(2 * math.pi * k / 3), 57.5 * math.sin(2 * math.pi * k / 3), 0.0], "normal": [0.0, 0.0, 1.0]} for k in range(3)]
    for j in range(3):
        for k in range(n):
            a = 2 * math.pi * j / 3 + half * ((2 * k + 1) / n - 1)
            out += [{"name": f"软爪{j}-{k}-{z}", "role": "locate" if j else "clamp", "point_mm": [r * math.cos(a), r * math.sin(a), z], "normal": [-math.cos(a), -math.sin(a), 0.0]} for z in (10.0, 20.0)]
    return out


def test_spread_adds_up_to_the_jaw_force():
    """每个爪各点的合力（顺着爪的方向）等于爪力（修之前小 8%–17%）"""
    half = math.radians(57)
    got = CR.spread(_contacts(half, 3), 100.0, {"r": 60.0, "arc_deg": 38.0, "over": half / math.sin(half)})
    one = [(c, f) for c, f in got if c["name"].startswith("软爪0-")]
    assert -sum(f * c["normal"][0] for c, f in one) == pytest.approx(600.0, rel=0.01)


def test_spread_keeps_the_force_and_the_circle():
    cs = _contacts(math.radians(57), 3)
    got = CR.spread(cs, 100.0, {"r": 60.0, "arc_deg": 38.0})
    assert sum(f for _, f in got) == pytest.approx(100.0 * 18) and len(got) == 18 * 2
    assert all(math.hypot(*c["point_mm"][:2]) == pytest.approx(60.0) and c["point_mm"][2] in (10.0, 20.0) for c, _ in got)
    assert all(c["point_mm"][k] / 60 == pytest.approx(-c["normal"][k]) for c, _ in got for k in (0, 1))
    a = sorted(math.degrees(math.atan2(c["point_mm"][1], c["point_mm"][0])) % 360 for c, _ in got if c["point_mm"][2] == 10.0)
    assert max(y - x for x, y in itertools.pairwise(a)) < 26      # 隔得匀，没有大空档


@pytest.mark.skipif(not (shutil.which("ccx") or shutil.which("CalculiX")), reason="没有 CalculiX")
def test_full_jaws_bend_a_thin_ring_far_less_than_three_points(occ):
    """标准题：外径 120、壁厚 10、高 30 的环，每爪 30 kN。均匀环压 3F/(2π)/(壁厚×高) = 47.7 MPa"""
    from analysis.fea import fixture_crush as FE
    g, _f, step = occ["ring"]
    mid, ccx = CR.table()["default_material"]["id"], shutil.which("ccx") or shutil.which("CalculiX")

    def top(cs, full):
        n = sum(c["role"] == "clamp" for c in cs)
        r = FE.run(lambda h: CR.study("b", cs, [30000.0 / n] * n, g, step, mid, h, None, full)[0], [8, 5.6], ccx, exclude_mm=10, agree=0.2, enough=lambda s: False)
        assert r.get("stress_mpa"), r
        return r["stress_mpa"]
    three, full = top(_contacts(0.0, 1), {"r": 60.0, "arc_deg": 0.1}), top(_contacts(math.radians(57), 3), {"r": 60.0, "arc_deg": 38.0})
    assert 47.7 < full < 2.5 * 47.7 and three > 4 * full


def test_drawing_reads_the_jaw_shape_from_its_name():
    np = pytest.importorskip("numpy")
    from tools.fixture_m1 import render_case as RD
    for mk, wide in ((EP.soft_jaw_chuck(120.0, False, 40.0, 65.0, 95.25, 15.0, 5.0, 95.25, True), 95.0), (EP.soft_jaw_chuck(34.0, False, 40.0, 35.0, 30.0, 15.0, 5.0, 19.05), 19.0)):
        r = float(re.search(r"-o([\d.]+)-", mk.comp["id"])[1]) / 2
        boxes = [((0, 0, 80.0), (1, 1, 95.0)), ((0, 0, 80.0), (1, 1, 120.0))]
        L = 60.0
        t = np.concatenate([x for _, x in RD.chuck_jaw(mk.comp["id"], (r, 0.0, 80.0), 0, boxes)]).reshape(-1, 3)
        rr = np.hypot(t[:, 0], t[:, 1])
        assert rr.min() == pytest.approx(r - 5.0, abs=0.05) and t[:, 2].min() == pytest.approx(80.0) and t[:, 2].max() == pytest.approx(120.0)
        on = t[np.abs(rr - r) < 0.05]
        assert 2 * np.abs(on[:, 1]).max() == pytest.approx(wide, abs=1.0)
        assert np.abs(t[:, 1]).max() <= CH.Jaw(5, 15, wide, wide, L, pie=wide > 90).half(t[np.argmax(np.abs(t[:, 1])), 0]) + 1.0 or wide < 90      # 画的不超出查碰用的外形


def test_special_is_not_called_untried(tmp_path, monkeypatch, occ):
    from tools.fixture_m1 import route as TR
    no = lambda f: {"family": f, "outcome": "failed", "why": ["夹不住"]}
    monkeypatch.setattr(TR, "HOME", tmp_path)
    monkeypatch.setattr(TR.I, "_rel", lambda p: str(p))
    monkeypatch.setattr(TR.TK, "row", lambda gp, step, f, g: no(f))
    monkeypatch.setattr(TR.ME, "one", lambda gp, step, f: (no(f), None))
    monkeypatch.setattr(TR, "std", lambda *a: {"verdict": "failed", "tried": [no("site") | {"thread": "M12"}]})
    monkeypatch.setattr(TR, "lug", lambda *a: {"verdict": "passed", "chosen": {"added": 3.0}})
    r = TR.one("rod", occ["rod"][2], say=lambda s: None)
    assert r["route"] is None and [x["route"] for x in r["skipped"]] == list(TR.RT.ROUTES) and all(x["why"] != "没有算过" for x in r["skipped"])


def test_crushing_jaws_are_swapped_for_full_ones(monkeypatch):
    from tools.fixture_m1 import methods as ME
    seen = []

    def fake(gpath, step, family, cap):
        seen.append(CH.FULL)
        return {"family": family, "outcome": "passed" if CH.FULL else "crushed", "s_star": 5.0, "seconds": 1.0}, None
    monkeypatch.setattr(ME, "_one", fake)
    assert ME.one("g", "s", "chuck")[0]["outcome"] == "passed" and seen == [False, True] and not CH.FULL
    seen.clear()
    assert ME.one("g", "s", "vise")[0]["outcome"] == "crushed" and seen == [False]
