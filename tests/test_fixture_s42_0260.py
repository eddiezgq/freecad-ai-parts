"""ADR-0260 S42：高件底下锁紧、上面抱住（扶正架）。力和应力与手算对照；求交、碰撞提速以后结论和原来一样。"""

from __future__ import annotations

import itertools
import math
import random

import numpy as np
import pytest

from engine.fixture import bolt as BT
from engine.fixture import bore as BO
from engine.fixture import crush as CR
from engine.fixture import scheme as S
from engine.fixture import steady as SY
from tests.test_fixture_axle_bore_0260 import _cyl, _plane
from tests.test_fixture_endcyl_0260 import _geom, _ring, kit  # noqa: F401
from tests.test_fixture_s35_0260 import _plates
from tests.test_fixture_s41_0260 import Plate, _at, _blind

LIM, ALLOW = 258.5, 156.7


def _least(d, t):
    """手算：M d 粗牙拧 t N·m 的最小拉力，μ = 0.16，头下摩擦半径取头的外半径"""
    f = BT.fastener(d)
    return 1000 * t / (0.16 * f["pitch_mm"] + 0.58 * (d - 0.649519 * f["pitch_mm"]) * 0.16 + f["head_d_mm"] / 2 * 0.16)


# ---------------------------------------------------------------- 力
@pytest.mark.parametrize(("D", "L"), [(25, 60.0), (25, 140.0), (32, 100.0), (40, 80.0)])
def test_one_post_by_hand(D, L):
    t = SY.post(D)
    hand = min(156 * math.pi * D**3 / 32 / L,                                                                  # 柱身弯曲
               _least(t["foot_d_mm"], BT.preload(t["foot_d_mm"])[0]) * D / 2 / L,                              # 根部：螺柱拉住，绕边翻
               0.1 * _least(t["top_d_mm"], BT.preload(t["top_d_mm"])[0]),                                     # 板和柱顶的摩擦
               0.05 * 3.931 * 3 * 206000 * math.pi * D**4 / 64 / L**3)                                         # 切削力下弯 0.05 mm
    assert SY.foot_force(D, L)[0] == pytest.approx(hand, rel=1e-4)


def test_pinch_keeps_a_thin_wall_within_the_allowable():
    """壁厚 4、板厚 20：抱紧的环向应力加上横推的，合起来正好不超过许用；实心的拧到全力矩"""
    thin, solid = SY.Band((0.0, 0.0), 25.0, 80.0, 100.0, 4.0), SY.Band((0.0, 0.0), 25.0, 80.0, 100.0, 25.0)
    d, t, low = SY.pinch(thin, LIM, ALLOW)
    full, top = BT.preload(10)
    assert d == 10 and t < full
    high = top * t / full
    s = high / (4 * 20) + low / (2 * 4 * 20)
    assert s <= ALLOW * 1.001 and s > ALLOW * 0.95 and low == pytest.approx(_least(10, t), rel=1e-4)
    assert SY.pinch(solid, LIM, ALLOW)[1] == full
    assert SY.pinch(SY.Band((0.0, 0.0), 25.0, 90.0, 100.0, 25.0), LIM, ALLOW)[0] == 4                          # 板只有 10 厚：放得下头的最大一号是 M4


def test_each_side_takes_no_more_than_the_posts_can():
    b = SY.Band((0.0, 0.0), 25.0, 120.0, 140.0, 25.0)
    f, why = SY.force(b, 25, 4, -20.0, LIM, ALLOW)
    assert f == pytest.approx(SY.foot_force(25, 150.0)[0] * 4 / (1 + 4 * 0.16)) and why == "立柱的变形"
    b = SY.Band((0.0, 0.0), 25.0, 120.0, 140.0, 4.0)
    f, why = SY.force(b, 40, 4, 110.0, LIM, ALLOW)                                                              # 壁薄、柱子短：抱紧的力说了算
    assert f == pytest.approx(SY.pinch(b, LIM, ALLOW)[2]) and why == "抱紧的力"


# ---------------------------------------------------------------- 放件
def _tall(extra=(), faces=(), h=160.0):
    """高 h 的短轴 Ø60，底面 8 个 Ø5 盲孔"""
    pts = _at(8, 40.0, 2.5)
    g = _geom([_cyl(30.0, 0.0, h, False), *(_blind(x, y, r, 20.0, h) for x, y, r in pts), *faces, _plane(-1, 0.0, _ring(30.0, 0.0, False)), _plane(1, h, _ring(30.0, h, True))]) | {"centroid_mm": [0.0, 0.0, h / 2]}
    return g, Plate(30.0, h, 0.0, pts, [*((x, y, r, 20.0, h) for x, y, r in pts), *extra])


def _place(kit, g, firm, score, need=4.0):  # noqa: F811
    _m16, stock, comps, cands = kit
    seen = []

    def hold(p):
        seen.append(p)
        return score(p)
    return BT.place("bolt-U", g, _plates(kit), comps, stock, cands, hold=hold, series=True, need=need, firm=firm), seen


def _steady(p):
    return [x for x in p.pieces if x.name == "扶正架"]


def test_steady_frame_only_when_the_bottom_is_not_enough(kit):  # noqa: F811
    g, firm = _tall()
    p, _ = _place(kit, g, firm, lambda p: 3.8)                                                                  # 要求 4.0/1.1 = 3.64：够了，不多做一件
    assert p.ok and not _steady(p)
    p, seen = _place(kit, g, firm, lambda p: 3.8 if _steady(p) else 1.0)
    assert p.ok and len(_steady(p)) == 1
    assert "d25x" in _steady(p)[0].comp_id                                                                      # 细的够就用细的
    assert "d40x" in next(_steady(q)[0].comp_id for q in seen if _steady(q))                                    # 先试最粗的
    _p, seen = _place(kit, g, firm, lambda p: 1.0)
    assert sum(bool(_steady(q)) for q in seen) <= 3 and not any("d25x" in x.comp_id for q in seen for x in _steady(q))      # 最粗的都不够，细的不试


def test_frame_stands_clear_and_below_the_cutter(kit):  # noqa: F811
    g, firm = _tall()
    p, _ = _place(kit, g, firm, lambda p: 3.8 if _steady(p) else 1.0)
    seat, fr = next(x for x in p.pieces if x.name == "锁紧座"), _steady(p)[0]
    posts, ring, top = fr.boxes[:4], fr.boxes[4:], p.offset[2] + 160.0
    assert all(b.lo[2] == seat.boxes[0].hi[2] and b.hi[2] == ring[0].lo[2] for b in posts)                      # 立柱站在座面上，顶着板
    assert max(b.hi[2] for b in ring) <= top - 3.0 + 1e-6 and ring[0].hi[2] - ring[0].lo[2] == pytest.approx(20.0)
    mid = lambda b: ((b.lo[0] + b.hi[0]) / 2 - p.offset[0], (b.lo[1] + b.hi[1]) / 2 - p.offset[1])
    assert all(math.hypot(*mid(b)) >= 30.0 + 12.5 + 4.0 - 1e-6 for b in posts)
    assert all(math.hypot(*mid(b)) + 12.5 <= (seat.boxes[0].hi[0] - seat.boxes[0].lo[0]) / 2 for b in posts)    # 都站在圆底上
    assert seat.boxes[0].hi[2] >= 30.0
    i, j = (next(k for k, s in enumerate(p.steps) if w in s) for w in ("穿上来拧进零件", "抱紧零件"))
    assert i < j and "只铣顶面" in "".join(p.notes)                                                             # 先锁底下，再抱


def test_grip_rows_rub_and_are_capped(kit, monkeypatch):  # noqa: F811
    from engine.workholding import clamping as CL
    from tools.fixture_m1 import auto_plan as AU
    g, firm = _tall()
    p, _ = _place(kit, g, firm, lambda p: 3.8 if _steady(p) else 1.0)
    rows = [r for r in p.system.rows if r.name.startswith("扶正板")]
    assert len(rows) == 4 and all(r.unilateral and not r.in_rank and not r.slick and r.cap_n for r in rows)
    assert np.allclose(np.sum([r.normal for r in rows], axis=0), 0.0)
    for r in rows:                                                                                              # 接触点在外圆上，法向指向轴线
        v = [r.point[k] - p.offset[k] for k in (0, 1)]
        assert math.hypot(*v) == pytest.approx(30.0, abs=0.02) and v[0] * r.normal[0] + v[1] * r.normal[1] == pytest.approx(-30.0, abs=0.02)
    seen, was = {}, CL.check_clamping_spans
    monkeypatch.setattr(CL, "check_clamping_spans", lambda sup, cl, *a, **k: seen.update(sup=sup) or was(sup, cl, *a, **k))
    S.hold_f3(p, g, AU.scheme_load("x", False))
    got = [x for x in seen["sup"] if x.contact.name.startswith("扶正板")]
    assert len(got) == 4 and all(x.friction.mu > 0 and x.max_normal_n == rows[0].cap_n for x in got)


def _view(g):
    return next(v for v in BO.views(g) if tuple(v.m[2]) == (0, 0, 1))


def test_band_needs_a_free_round_surface_high_up():
    g, firm = _tall()
    b = SY.bands(_view(g), firm, 0.0)[0]
    assert (b.r, b.z0, b.z1, b.wall) == (30.0, 137.0, 157.0, 30.0)
    for wall in (4.0, 5.5):                                                                                     # 薄壁：量出来不许比真的厚，最多小半毫米
        firm.bore = 30.0 - wall
        assert wall - 0.5 - 1e-9 <= SY.bands(_view(g), firm, 0.0)[0].wall <= wall
    lug = _cyl(4.0, 130.0, 160.0, False) | {"axis_point": [33.0, 0.0, 0.0], "bbox_mm": [[29.0, -4.0, 130.0], [37.0, 4.0, 160.0]]}
    g, firm = _tall([(33.0, 0.0, 4.0, 130.0, 160.0)], [lug])
    assert not SY.bands(_view(g), firm, 0.0)                                                                    # 外圆旁边凸出一块：抱不住


def _frame(extra=(), keep=(), foot=-3.0):
    g, firm = _tall(extra)
    return SY.frames(_view(g), firm, 0.0, foot, list(keep), LIM)


def test_slit_runs_between_the_posts_and_screws_miss_each_other():
    """剖缝在两根立柱正中间；抱紧螺钉横穿剖缝，它的沉孔和柱顶螺钉的过孔隔着 2 mm 以上"""
    for f in _frame():
        ang = [math.degrees(math.atan2(y, x)) for x, y in f.at]
        assert all(min(abs((a - f.slit) % 90 - 45), 90) < 0.5 for a in ang)
        u = (math.cos(math.radians(f.slit)), math.sin(math.radians(f.slit)))
        d = f.pinch[0]
        head, top = BT.fastener(d)["head_d_mm"] / 2 + 0.5, SY.post(f.D)["top_d_mm"] / 2 + 0.5
        assert all(abs(abs(p[0] * u[0] + p[1] * u[1]) - f.side) >= head + top + 2.0 - 0.1 for p in f.at)
        assert f.side - head >= 30.0 + 2.0 - 1e-9 and f.R >= f.side + head + 3.0 - 0.1 and f.R >= math.hypot(*f.at[0]) + f.D / 2


def test_nothing_over_or_beside_the_plate():
    over = _frame([(0.0, 0.0, 80.0, 158.5, 159.5)])
    assert over and all(math.hypot(*p) >= 80.0 + 12.5 for f in over for p in f.at)                              # 上面盖着法兰：立柱站到它外面，螺钉、扳手才下得去
    assert not _frame([(0.0, 0.0, 125.0, 158.5, 159.5)])                                                        # 法兰太大，站不出去
    g, firm = _tall([(95.0, 0.0, 6.0, 140.0, 155.0)], [_cyl(6.0, 140.0, 155.0, False) | {"axis_point": [95.0, 0.0, 0.0], "bbox_mm": [[89.0, -6.0, 140.0], [101.0, 6.0, 155.0]]}])
    assert not SY.frames(_view(g), firm, 0.0, -3.0, [], LIM)                                                         # 板外面同一高度有东西：两半推不进来


def test_contacts_need_metal_behind_them():
    """外圆有一道 30° 的槽：立柱（接触的四处）转开它；两道正对的宽槽就不抱了"""
    g, firm = _tall()
    was = firm._spans
    cut = lambda ws: (lambda x, y: [] if math.hypot(x, y) > 20.0 and any(abs((math.degrees(math.atan2(y, x)) - w + 180) % 360 - 180) < 14.0 for w in ws) else was(x, y))
    firm._spans = cut([0.0])
    f = SY.frames(_view(g), firm, 0.0, -3.0, [], LIM)[0]
    assert all(abs((math.degrees(math.atan2(y, x)) + 180) % 360 - 180) > 20.0 for x, y in f.at)
    firm._spans = cut([0.0, 60.0, 120.0])
    assert not SY.bands(_view(g), firm, 0.0)


def test_whole_plate_is_checked_against_the_part(kit):  # noqa: F811
    """扶正板按整块圆环和零件求交：抽样的线漏掉的也查得出来"""
    g, firm = _tall()
    firm.overlap = lambda m, off, r0, r1, z0, z1, c=(0.0, 0.0): 5.0
    p, _ = _place(kit, g, firm, lambda p: 3.8 if _steady(p) else 1.0)
    assert not _steady(p)


def test_seat_drawing_has_the_post_holes(kit):  # noqa: F811
    g, firm = _tall()
    p, _ = _place(kit, g, firm, lambda p: 3.8 if _steady(p) else 1.0)
    seat = next(x for x in p.pieces if x.name == "锁紧座")
    assert "另攻 4 个 M12（装扶正架的立柱）" in p.designed[seat.comp_id]["note"]
    plate = float(_steady(p)[0].comp_id.split("-r")[1].split("-")[0])
    assert (seat.boxes[0].hi[0] - seat.boxes[0].lo[0]) / 2 >= plate - 0.1
    step = next(s for s in p.steps if "抱紧零件" in s)
    assert step.count("N·m") == 3                                                                                # 立柱、抱紧、柱顶三处力矩都写了


def test_posts_go_round_what_is_in_the_way():
    """下面有一块凸出的翼：立柱转个角度让开；一整圈法兰就站到外面"""
    g, firm = _tall([(50.0, 0.0, 12.0, 40.0, 60.0)])
    f = SY.frames(_view(g), firm, 0.0, -3.0, [], LIM)[0]
    assert all(math.dist(p, (50.0, 0.0)) >= 12.0 + 12.5 for p in f.at)
    g, firm = _tall([(0.0, 0.0, 70.0, 40.0, 60.0)])
    f = SY.frames(_view(g), firm, 0.0, -3.0, [], LIM)[0]
    assert all(math.hypot(*p) >= 70.0 + 12.5 for p in f.at) and f.R >= max(math.hypot(*p) for p in f.at) + 12.5
    keep = [(math.cos(k * math.pi / 2) * 46.5, math.sin(k * math.pi / 2) * 46.5, 10.0) for k in range(4)]
    g, firm = _tall()
    f = SY.frames(_view(g), firm, 0.0, -3.0, keep, LIM)[0]
    assert all(max(abs(p[0] - q[0]), abs(p[1] - q[1])) >= 22.5 for p in f.at for q in keep)


# ---------------------------------------------------------------- 提速：结论不变
def _drilled():
    """带 30 个圆孔、一圈花边的板"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    s = BRepPrimAPI_MakeBox(gp_Pnt(-50, -50, 0), gp_Pnt(50, 50, 8)).Shape()
    cyl = lambda x, y, r: BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, -1), gp_Dir(0, 0, 1)), r, 10.0).Shape()
    for i, j in itertools.product(range(-2, 3), range(-2, 3)):
        s = BRepAlgoAPI_Cut(s, cyl(16 * i, 16 * j, 3.0)).Shape()
    for k in range(-2, 3):
        s = BRepAlgoAPI_Cut(s, cyl(50, 18 * k, 5.0)).Shape()                                                    # 边上的缺口：不是整圆
    return s


def test_lines_hit_the_same_places_as_the_geometry_library():
    pytest.importorskip("OCP")
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt

    from tools.fixture_m1.rays import Rays
    r, rng = Rays(_drilled()), random.Random(5)
    assert sum(q is not None for q in r.plain) == 2

    def brute(p, d):
        out = []
        for f in r.faces:
            f.Perform(gp_Lin(gp_Pnt(*p), gp_Dir(*d)), -1e5, 1e5)
            out += [f.WParameter(k) for k in range(1, f.NbPnt() + 1)] if f.IsDone() else []
        return sorted(out)
    for i in range(400):
        p = (rng.uniform(-55, 55), rng.uniform(-55, 55), rng.uniform(-5, 12))
        d = (0.0, 0.0, 1.0) if i % 2 else tuple(np.array(q := [rng.gauss(0, 1) for _ in range(3)]) / np.linalg.norm(q))
        a, b = r.line(p, d, -1e5, 1e5), brute(p, d)
        assert len(a) == len(b) and np.allclose(a, b, atol=1e-6), (p, d)
    for x in (2.995, 3.0, 3.005, 44.99, 45.01):                                                                 # 正在孔边、缺口边上的也一样
        assert np.allclose(r.line((x, 0.0, -5.0), (0.0, 0.0, 1.0), -1e5, 1e5), brute((x, 0.0, -5.0), (0.0, 0.0, 1.0)), atol=1e-6)


def test_collision_verdicts_do_not_change():
    """很多小圆柱一起求交：不碰的说不碰；碰了一点的，说得出是哪一件、重叠多少"""
    pytest.importorskip("OCP")
    from tools.fixture_m1 import crush as KR
    sh, eye = _drilled(), [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    ring = lambda r, z0, z1: [[[r * math.cos(t) - 2, r * math.sin(t) - 2, z0], [r * math.cos(t) + 2, r * math.sin(t) + 2, z1]] for t in np.linspace(0, 2 * math.pi, 24, endpoint=False)]
    run = lambda *ps: {"scheme": {"rotation": eye, "offset": [0, 0, 0], "pieces": [{"name": n, "kind": "x", "made": True, "boxes": b} for n, b in ps]}}
    assert KR.collide(run(("锁紧座", ring(40, -10, 0)), ("扶正架", ring(80, -10, 30)), ("螺钉1", [[[-2.5, -2.5, -5], [2.5, 2.5, 12]]])), "", sh) == []
    hit = KR.collide(run(("锁紧座", ring(40, -10, 0)), ("扶正架", [*ring(80, -10, 30), [[4.0, 4.0, 7.0], [12.0, 12.0, 12.0]]])), "", sh)
    assert len(hit) == 1 and hit[0].startswith("扶正架") and float(hit[0].split()[-2]) == pytest.approx(math.pi * 3.98**2 * 0.98, rel=0.03)
    assert KR.collide(run(("压板1", [[[5.0, 5.0, 2.0], [11.0, 11.0, 6.0]]])), "", sh)                          # 整个埋在料里、碰不到任何面：也要报


# ---------------------------------------------------------------- 单子和图
def test_frame_is_on_the_sheet_and_drawn(kit):  # noqa: F811
    from tools.fixture_m1 import render_case as RC
    from tools.fixture_m1 import sheet as SH
    g, firm = _tall()
    p, _ = _place(kit, g, firm, lambda p: 3.8 if _steady(p) else 1.0)
    fr = _steady(p)[0]
    assert SH.friendly(fr.comp_id).startswith("扶正架：4 根立柱 Ø25") and SH.friendly(fr.comp_id).endswith("剖成两半，M10 抱紧")
    note = p.designed[fr.comp_id]["note"]
    assert "剖成两半" in note and "M12" in note
    got = RC.end_parts(fr.comp_id, fr.origin, fr.rot, [[b.lo, b.hi] for b in fr.boxes])
    z = np.concatenate([t.reshape(-1, 3) for _, t in got])
    assert len(got) == 9 and z[:, 2].min() == pytest.approx(fr.boxes[0].lo[2]) and z[:, 2].max() == pytest.approx(fr.boxes[-1].hi[2] + 0.2)
    assert CR.press_min(next(iter(p.straps.values()))) > 0
