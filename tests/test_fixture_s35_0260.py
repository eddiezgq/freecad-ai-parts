"""ADR-0260 S35：两半抱紧座、端面压紧心轴。力和厚度和手算对照；切削载荷只放在露出来的地方。"""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from engine.fixture import arbor as AR
from engine.fixture import assemble as A
from engine.fixture import clasp as CL
from engine.fixture import crush as CR
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import scheme as S
from tests.test_fixture_axle_bore_0260 import _cyl, _plane, _shaft
from tests.test_fixture_endcyl_0260 import _geom, _ring, kit  # noqa: F401
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import route as RT
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parents[1]
SHAFT = [(0.0, 80.0, 20.0), (80.0, 110.0, 26.0), (110.0, 190.0, 17.5)]


class Tube(CR.Firm):
    """竖直的管（外 R 内 r，z 0–h）按解析式给实体：代替读 STEP"""

    def __init__(self, R, r, h, floor=0.0):
        super().__init__(None, self._chords, 157.0)
        self.R, self.r, self.h, self.floor = R, r, h, floor

    def _chords(self, p, d):
        assert abs(abs(d[2]) - 1) < 1e-9
        q = math.hypot(p[0], p[1])
        top = self.h if self.r - 1e-9 <= q <= self.R else self.floor if q < self.r else 0.0
        return [tuple(sorted(((0.0 - p[2]) * d[2], (top - p[2]) * d[2])))] if top else []

    def touch(self, v, p, n):
        b = self._back(v, p)
        return self.r <= math.hypot(b[0], b[1]) <= self.R and min(abs(b[2]), abs(b[2] - self.h)) < 1e-6


def _tube(R=50.0, r=20.0, h=40.0):
    g = _geom([_cyl(R, 0.0, h, False), _cyl(r, 0.0, h, True), _plane(-1, 0.0, _ring(R, 0.0, False), [_ring(r, 0.0, True)]), _plane(1, h, _ring(R, h, True), [_ring(r, h, False)])])
    return g | {"centroid_mm": [0.0, 0.0, h / 2]}


# ---------------------------------------------------------------- 力和厚度
def test_two_studs_pull_straight_without_a_lever():
    """手算：FM = 1000·T/(0.16·P + 0.58·d2·μ + rK·μ)，两根分给 6 个点；斜 30° 顶出来的那点好处只算进压坏，不算进夹得住"""
    t, mu = F.strap_torque(12, 14.0)[0], F._strap_value("strap_clamp_force", "μG")
    low = 1000 * t / (0.16 * 1.75 + 0.58 * (12 - 0.649519 * 1.75) * mu + 9.0 * mu)
    s = {"d": 12, "bolts": 2, "torque": t, "points": 6, "lean": 30.0}
    assert CR.press_min(s) == pytest.approx(2 * low / 6, rel=1e-6)
    assert CR.press_max(s) > CR.press_min(s) and 2 * F.PROOF_LOAD_N[12] >= CR.press_max(s) * 6 * math.cos(math.radians(30))       # 最大也不过保证载荷
    assert CR.press_min(s | {"bolts": 3}) == pytest.approx(1.5 * CR.press_min(s))


def test_m6_stud_uses_its_own_proof_load():
    t = F.strap_torque(6, 8.0)[0]
    assert t == math.floor(11600 * (0.16 + (0.58 * (6 - 0.649519) + 4.0) * F._strap_value("strap_bolt_tension", "μmin")) / 1000) and 6 not in F.PROOF_LOAD_N


def test_cap_is_as_thick_as_the_beam_formula_says(kit):  # noqa: F811
    plate = _plates(kit)[0]
    u = EP.clasp_dims(40.0, plate, 50.0, 156.0, 12)
    assert u.stud == (40 + 12 + 6 + 2) / 2 and u.ridge_half == u.stud + 12          # 60 是 5 的倍数
    f = F.screw_preload(F.strap_torque(12, 14.0)[0], 12, 1.75, F._strap_value("strap_bolt_tension", "μmin"), 7.0)[0]
    t = math.sqrt(6 * f * (u.stud - 10.0) / (50.0 * 156.0))
    assert t <= u.cap < t + 5 and u.cap >= 12


def test_washer_thickness_and_stud_circle():
    """悬臂环：M = F·(r1 − r0)/(2π·r0)，t = √(6M/σ)"""
    assert AR._thick(40000.0, 10.0, 25.0) == pytest.approx(math.sqrt(6 * 40000 * 15 / (2 * math.pi * 10) / 156))
    assert AR.studs(20.0, 12, 1) == 0.0 and AR.studs(9.0, 12, 1) is None and AR.studs(20.0, 12, 3) is None
    at = AR.studs(30.0, 12, 3)
    assert at == 20.5 and at * math.sqrt(3) >= 24 and 30.0 - at - 6.5 == 3.0        # 相邻相距 2d 以上，外边留 3 mm 壁


# ---------------------------------------------------------------- 载荷只放在露出来的地方
def test_load_only_goes_where_the_tool_can_reach():
    assert S.open_span(0.0, 100.0, []) == (0.0, 100.0) and S.open_span(0.0, 100.0, [(-5.0, 30.0), (90.0, 120.0)]) == (30.0, 90.0)
    assert S.open_span(0.0, 8.0, [(9.0, 60.0)]) == (0.0, 8.0) and S.open_span(0.0, 8.0, [(6.0, 60.0)]) is None        # 本来就短的一段
    assert S.open_span(0.0, 40.0, [(-5.0, 32.0)]) is None and S.open_span(0.0, 100.0, [(40.0, 45.0)]) == (45.0, 100.0)
    seg = [(A.Box((0.0, -20.0, 0.0), (100.0, 20.0, 40.0)), (0.0, 100.0, 20.0))]
    p = lambda shade: SimpleNamespace(rotation=((1, 0, 0), (0, 1, 0), (0, 0, 1)), offset=(0, 0, 0), axis=((0.0, 0.0, 20.0), (1.0, 0.0, 0.0)), part_segs=seg, shade=shade)
    assert [q[0] for q in S.top_spots({"faces": []}, p([(-5.0, 30.0)]))[0]] == [30.0, 65.0, 100.0]
    spots, why, _ = S.top_spots({"faces": []}, p([(-5.0, 95.0)]))
    assert spots == [] and "刀切不到" in why


def _plates(kit):  # noqa: F811
    return DR.first_plates(_shaft(SHAFT), J.real_library()[0])


@pytest.fixture(scope="module")
def clasped(kit):  # noqa: F811
    _m16, stock, comps, cands = kit
    p = CL.place("clasp-HH", _shaft(SHAFT), _plates(kit), comps, stock, cands, series=True, firm=SimpleNamespace(touch=lambda v, p, n: True))
    assert p.ok, p.why
    return p


def _straight(kit):  # noqa: F811
    _m16, stock, comps, cands = kit
    g = _shaft([(0.0, 80.0, 20.0), (80.0, 110.0, 26.0), (110.0, 190.0, 20.0)])
    p = CL.place("clasp-HH", g, _plates(kit), comps, stock, cands, series=True, firm=SimpleNamespace(touch=lambda v, p, n: True))
    assert p.ok, p.why
    return p


def test_clasps_leave_the_thickest_step_open(clasped):
    p = clasped
    caps = [q for q in p.pieces if q.role == "clamp"]
    assert [q.name for q in caps] == ["上盖1", "上盖2"] and len(p.shade) == 2
    spots, why, w = S.top_spots(_shaft(SHAFT), p)
    assert w == pytest.approx(52.0), why
    assert not any(b.lo[0] <= s[0] <= b.hi[0] for s in spots for q in caps for b in q.boxes)
    assert not any(A._overlap(a, b) for i, x in enumerate(p.pieces) for y in p.pieces[i + 1:] for a in x.boxes for b in y.boxes)


def test_two_equal_caps_are_both_checked_for_dents(kit):  # noqa: F811
    """两个盖子一样时编号相同：各抱多长都要留着（审查查出：后一个盖掉了前一个）"""
    p = _straight(kit)
    (s,) = p.straps.values()
    assert p.bom[next(iter(p.straps))] == 2 if p.bom else True
    assert sorted(b["where"] for b in s["bored"]) == ["上盖1 的圆槽", "上盖2 的圆槽"] and len(CR.bored(p.straps, 206000.0, 0.3)) == 2


def test_clasp_points_pair_up_and_sit_in_the_middle_of_their_strip(clasped):
    rows = clasped.system.rows
    low, up = [r for r in rows if r.name.startswith("V1")], [r for r in rows if r.name.startswith("上盖1")]
    assert len(low) == len(up) == 6 and sum(r.in_rank for r in low) == 2                       # 定位只算两个
    assert sorted({r.point[0] for r in low}) == pytest.approx(sorted({r.point[0] for r in up}))
    assert sum(r.normal[1] for r in up) == pytest.approx(0) and all(r.normal[2] == pytest.approx(-math.cos(math.radians(30))) for r in up)
    xs, b = sorted({r.point[0] for r in low}), next(q for q in clasped.pieces if q.name == "V1").boxes[0]
    assert xs[1] - xs[0] == pytest.approx(xs[2] - xs[1]) and xs[0] - b.lo[0] >= (xs[1] - xs[0]) / 2 - 1e-6


def test_studs_grow_only_until_they_are_strong_enough(kit):  # noqa: F811
    _m16, stock, comps, cands = kit
    seen = []

    def hold(p):
        s = next(iter(p.straps.values()))
        seen.append(s["d"])
        return CR.press_min(s) / 1500.0
    p = CL.place("clasp-HH", _shaft(SHAFT), _plates(kit), comps, stock, cands, hold, None, True, 3.93, firm=SimpleNamespace(touch=lambda v, p, n: True))
    d = next(iter(p.straps.values()))["d"]
    assert p.ok and seen == sorted(seen) and seen[-1] == d < 16 and CR.press_min(next(iter(p.straps.values()))) / 1500 >= 3.93


def test_clasp_without_the_solid_or_with_a_covered_step_is_refused(kit):  # noqa: F811
    _m16, stock, comps, cands = kit
    p = CL.place("clasp-HH", _shaft(SHAFT), _plates(kit), comps, stock, cands, series=True)
    assert not p.ok and "没给零件实体" in p.why[0]
    p = CL.place("clasp-HH", _shaft([(0.0, 72.0, 20.0)]), _plates(kit), comps, stock, cands, series=True, firm=SimpleNamespace(touch=lambda v, p, n: True))
    assert not p.ok and "露出来" in p.why[-1]


# ---------------------------------------------------------------- 心轴
def _arbor(kit, g, firm, **kw):  # noqa: F811
    _m16, stock, comps, cands = kit
    return AR.place("arbor-N", g, _plates(kit), comps, stock, cands, series=True, firm=firm, **kw)


def test_arbor_pulls_the_ring_down_through_its_bore(kit):  # noqa: F811
    p = _arbor(kit, _tube(), Tube(50.0, 20.0, 40.0))
    assert p.ok, p.why
    up, down = [r for r in p.system.rows if r.role == "support"], [r for r in p.system.rows if r.role == "clamp"]
    assert all(r.point[2] == 25.0 for r in up) and all(r.point[2] == 65.0 for r in down)
    ru, rd = (math.hypot(*rs[0].point[:2]) for rs in (up, down))
    spots = S.top_spots(_tube(), p)[0]
    assert len(spots) == 4 and all(math.hypot(*q[:2]) > rd + 3.0 for q in spots)             # 面的形心在垫圈底下，不放载荷
    q = next(x for x in p.pieces if x.name == "心轴")
    assert len(q.holes) == 3                                                                   # 一根螺柱、两颗装底板的螺钉
    assert ru == pytest.approx(rd) and 23.0 <= rd <= 47.0                                      # 托的一圈正对着压的一圈
    assert len(p.clamp_force_n) == len(down) and sum(p.clamp_force_n) == pytest.approx(CR.press_min(next(iter(p.straps.values()))) * len(down))


def test_three_studs_come_after_one(kit):  # noqa: F811
    n = []

    def hold(p):
        n.append(next(iter(p.straps.values()))["bolts"])
        return float(n[-1])
    p = _arbor(kit, _tube(80.0, 32.0, 40.0), Tube(80.0, 32.0, 40.0), hold=hold, need=2.5)
    assert p.ok and n == sorted(n) and n[-1] == 3 and next(iter(p.straps.values()))["bolts"] == 3
    pl = A.plate_info(p.plate_comp)
    holes = [pl.hole(*h) for q in p.pieces for h in q.holes]
    assert len(holes) == 5 and all(math.dist(a, b) >= 2 * next(iter(p.straps.values()))["d"] - 1e-6 for i, a in enumerate(holes) for b in holes[i + 1:])


@pytest.mark.parametrize(("g", "firm", "word"), [
    (_tube(), Tube(50.0, 20.0, 40.0, floor=8.0), "没有打通"),
    (_tube(50.0, 6.0), Tube(50.0, 6.0, 40.0), "太细"),
    (_tube(24.0, 20.0), Tube(24.0, 20.0, 40.0), "孔口"),
])
def test_arbor_says_why_not(kit, g, firm, word):  # noqa: F811
    p = _arbor(kit, g, firm)
    assert not p.ok and any(word in w for w in p.why), p.why


# ---------------------------------------------------------------- 压坏核算、出图、选路
def test_patch_on_a_thin_shaft_is_smaller():
    g = _tube()
    cs = [{"name": "a", "role": "support", "normal": [0, 0, 1], "point_mm": [30.0, 0.0, 0.0], "face": 2}, {"name": "b", "role": "clamp", "normal": [0, 0, -1], "point_mm": [30.0, 0.0, 40.0], "face": 3}]
    for i, f in enumerate(g["faces"]):
        f["index"] = i

    def r(q):
        s = CR.study("x", cs, [100.0], g, "x.step", "steel", 5.0, q)[0]
        return {b["radius_mm"] for b in s["supports"] + s["loads"]}
    assert r(None) == {8.0} and r(3.0) == {3.0} and r(50.0) == {8.0}


def test_new_pieces_are_drawn_to_size(clasped, kit):  # noqa: F811
    pytest.importorskip("OCP")                               # 画图模块要几何库；只有 FreeCAD 的机器上跳过
    from tools.fixture_m1 import render_case as RC
    p = _arbor(kit, _tube(), Tube(50.0, 20.0, 40.0))
    for q in [*(x for x in clasped.pieces if x.name[:2] in ("V1", "上盖")), *p.pieces]:
        got = RC.end_parts(q.comp_id, q.origin, q.rot, [[b.lo, b.hi] for b in q.boxes])
        assert got, q.comp_id
        P = np.concatenate([t.reshape(-1, 3) for _, t in got])
        lo, hi = np.min([b.lo for b in q.boxes], axis=0), np.max([b.hi for b in q.boxes], axis=0)
        assert np.allclose(P.min(axis=0)[:2], lo[:2], atol=1.6) and np.allclose(P.max(axis=0), hi, atol=1.6), q.comp_id


def test_new_families_only_serve_parts_nothing_else_holds():
    rows = {r["id"]: r for r in json.loads((ROOT / "examples/fixtures/route/route.json").read_text(encoding="utf-8"))["rows"]}
    done = {f.stem for f in (RT.HOME / "wrap").glob("*.json")}
    used = {i for i, r in rows.items() if r["route"] and r["family"] in RT.WRAP}
    # 30 件，加 S39 卡盘重算后掉出来的叶轮壳、倒档齿轮
    assert len(done) == 32 and used <= done and all(rows[i]["route"] == "special" and rows[i]["make"] for i in used)
    now = {"edm_handle_shaft", "edm_shaft_62"}                # 以前五条路都不通，S39 有了弹簧夹头，现成夹具就能夹
    assert {i for i in done if rows[i]["route"] and rows[i]["family"] not in RT.WRAP} == now and all(rows[i]["route"] == "ready" for i in now)
    for i in done - used - now:
        assert "两半抱紧座" in rows[i]["skipped"][-1]["why"] and "端面压紧心轴" in rows[i]["skipped"][-1]["why"], i
