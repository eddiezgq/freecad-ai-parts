"""ADR-0260 S36：仿形座。窝照零件的下表面铣，窝壁只顶不摩擦；用解析形状和手算对照。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from engine.fixture import assemble as A
from engine.fixture import crush as CR
from engine.fixture import pocket as PK
from engine.fixture import scheme as S
from tests.test_fixture_axle_bore_0260 import _shaft
from tests.test_fixture_endcyl_0260 import kit  # noqa: F401
from tests.test_fixture_flat4_0260 import _block
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import route as RT
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parents[1]
L, W, H = 120.0, 70.0, 40.0


class Block(CR.Firm):
    """长方块，下面一头切掉 step 高的台阶（x > cut）：按解析式给实体，任意方向的线都能算"""

    def __init__(self, lo, hi, cut=None, step=0.0):
        super().__init__(self._inside, self._chords, 157.0)
        self.parts = [(lo, hi)] if cut is None else [(lo, (cut, hi[1], hi[2])), ((cut, lo[1], lo[2] + step), hi)]

    def _chords(self, p, d):
        out = []
        for lo, hi in self.parts:
            a, b = -math.inf, math.inf
            for k in range(3):
                if abs(d[k]) < 1e-12:
                    if not lo[k] - 1e-9 <= p[k] <= hi[k] + 1e-9:
                        a, b = 1.0, 0.0
                    continue
                t = sorted(((lo[k] - p[k]) / d[k], (hi[k] - p[k]) / d[k]))
                a, b = max(a, t[0]), min(b, t[1])
            if b > a:
                out.append((a, b))
        out.sort()
        run = out[:1]
        for a, b in out[1:]:
            run = [*run[:-1], (run[-1][0], max(run[-1][1], b))] if a <= run[-1][1] + 1e-9 else [*run, (a, b)]
        return run

    def _inside(self, p, q):
        n = math.dist(p, q)
        d = [(b - a) / n for a, b in zip(p, q, strict=True)]
        return any(a <= 1e-6 and b >= n - 1e-6 for a, b in self._chords(p, d))


def _firm(g, **kw):
    return Block(tuple(g["bbox_mm"][0]), tuple(g["bbox_mm"][1]), **kw)


def _g():
    return _block(L, W, H)


def _put(kit, g, firm, **kw):  # noqa: F811
    _m16, stock, comps, cands = kit
    return PK.place("pocket-N", g, DR.first_plates(g, J.real_library()[0]), comps, stock, cands, series=True, firm=firm, **kw)


@pytest.fixture(scope="module")
def placed(kit):  # noqa: F811
    p = _put(kit, _g(), _firm(_g()))
    assert p.ok, p.why
    return p


# ---------------------------------------------------------------- 下表面
def test_under_reads_the_first_surface_from_below():
    g = _g()
    v, u = next(PK.views(g)), None
    f = _firm(g, cut=g["bbox_mm"][0][0] + 80.0, step=10.0)
    v = next(q for q in PK.views(g) if q.m[2] == (0, 0, 1) or tuple(map(float, q.m[2])) == (0.0, 0.0, 1.0))
    u, lo = PK.Under(v, f), v.ends[0].z
    x0, y = min(b[0][0] for b in v.fb), sum(max(b[1][1] for b in v.fb) for _ in (0,)) - W / 2
    assert u.low(x0 + 40.0, y) == pytest.approx(lo) and u.low(x0 + 100.0, y) == pytest.approx(lo + 10.0) and u.low(x0 - 5.0, y) is None


def test_every_view_is_a_rotation_and_none_is_repeated():
    vs = list(PK.views(_g()))
    assert len(vs) == 6 and len({tuple(map(float, v.m[2])) for v in vs}) == 6
    m = np.array(PK._frame((0.0, -0.6, 0.8)))
    assert np.allclose(m @ m.T, np.eye(3)) and np.linalg.det(m) == pytest.approx(1.0) and np.allclose(m @ [0.0, -0.6, 0.8], [0, 0, -1])


# ---------------------------------------------------------------- 摆法
def test_straps_stand_over_the_pocket_floor_and_walls_push_every_way(placed):
    rows = placed.system.rows
    sup, wall, cl = ([r for r in rows if r.role == q] for q in ("support", "locate", "clamp"))
    assert all(any(math.dist(c.point[:2], s.point[:2]) < 1e-6 and c.point[2] > s.point[2] for s in sup) for c in cl)
    assert all(r.slick and r.unilateral and abs(r.normal[2]) < 1e-9 for r in wall) and not any(r.slick for r in (*sup, *cl))
    for g in range(0, 360, 15):                              # 往哪边推都有壁顶着
        d = (math.cos(math.radians(g)), math.sin(math.radians(g)))
        assert max(r.normal[0] * d[0] + r.normal[1] * d[1] for r in wall) > 0.7
    assert sum(r.in_rank for r in wall) == 3 and all(q.point[2] < min(c.point[2] for c in cl) - 1.5 for q in wall)


def test_seat_never_overlaps_the_part_or_the_straps(placed):
    seat = next(p for p in placed.pieces if p.name == PK.NAME)
    part = placed.part_boxes[0]
    assert not any(A._overlap(b, part) for b in seat.boxes)
    assert not any(A._overlap(a, b) for a in seat.boxes for p in placed.pieces if p is not seat for b in p.boxes)
    pl = A.plate_info(placed.plate_comp)
    d, holes = 2 * 12.0, [pl.hole(*h) for p in placed.pieces for h in p.holes]
    part = placed.part_boxes[0]
    assert all(part.lo[k] + 9.5 <= pl.hole(*h)[k] <= part.hi[k] - 9.5 for h in seat.holes for k in (0, 1))       # 沉孔整个在窝底，不挖壁
    assert len(seat.holes) >= 2 and all(math.dist(a, b) >= d - 1e-6 for i, a in enumerate(holes) for b in holes[i + 1:])


def test_slick_walls_do_not_jam_the_part_against_lifting(placed):
    """窝壁要是带摩擦，对着的两面壁会把零件“卡死”，往上拔多大都夹得住（倍数没有上限）；按无摩擦算，倍数是有限的"""
    from tools.fixture_m1 import auto_plan as AU
    placed.f3 = None
    S.hold_f3(placed, _g(), AU.scheme_load("x"))
    s = next(f.measured for f in placed.f3.result.findings if f.measured is not None)
    up = 0.5 * 1824.0                                        # 轴向力：往上拔
    assert 3.93 < s <= sum(placed.clamp_force_n) / up * 1.02     # 再怎么样也不会超过压板力 ÷ 上拔力


def test_wall_thickness_is_the_cantilever_formula():
    t = PK._p("rim_mm")
    f = 3.931 * 1824 * math.hypot(1.0, 0.5)
    assert 3 * f / t**2 < 157 and 3 * f / 12.0**2 > 157          # 15 mm 够，12 mm 不够


@pytest.mark.parametrize("kw", [{"g": _shaft([(0.0, 100.0, 5.0)])}, {"g": _block(400.0, 70.0, 40.0)}])
def test_says_why_not(kit, kw):  # noqa: F811
    p = _put(kit, kw["g"], _firm(kw["g"]))
    assert not p.ok and p.why


def test_without_the_solid_it_does_not_guess(kit):  # noqa: F811
    p = _put(kit, _g(), None)
    assert not p.ok and "没给零件实体" in p.why[0]


# ---------------------------------------------------------------- 斜着放
def test_collision_lines_follow_the_plate_when_the_part_is_tilted():
    f = Block((0.0, 0.0, 0.0), (40.0, 40.0, 40.0))
    v = next(PK.views(_g()))
    v = type(v)(v.geom, PK._frame((0.0, -math.sqrt(0.5), -math.sqrt(0.5))), (0.0, 0.0, 0.0), v.ends, v.fb, v.cover)
    c = [sum(v.m[r][k] * 20.0 for k in range(3)) for r in range(3)]                              # 方块的中心转过去在哪
    box = lambda dx, h: A.Box(tuple(c[k] + (dx if k == 1 else 0.0) - h for k in range(3)), tuple(c[k] + (dx if k == 1 else 0.0) + h for k in range(3)))
    assert f.hits(v, box(0.0, 3.0)) and f.hits(v, box(24.0, 3.0)) and not f.hits(v, box(33.0, 3.0))          # 对角线半长 28.3，不是 20


# ---------------------------------------------------------------- 画图、选路
def test_screws_never_hollow_out_the_wall():
    """窝底窄得放不下沉孔（宽 16 的条）：在壁外面加矮耳；靠点离每颗螺钉都够远"""
    g = _block(150.0, 16.0, 40.0)
    f = _firm(g)
    v = next(q for q in PK.views(g) if tuple(map(float, q.m[2])) == (0.0, 0.0, 1.0))
    u, z = PK.Under(v, f), v.ends[0].z
    v2 = PK.EC.moved(v, (0.0, 0.0, 20.0 - z))
    u = PK.Under(v2, f)
    plate = PK.F.drilled_plate(600, 600, DR.first_plates(g, J.real_library()[0])[0]).comp
    _mk, boxes, scr, _c = PK.body(u, 50.0, plate, [], A.plate_info(plate))
    lo, hi = ([fn(b[j][k] for b in v2.fb) for k in (0, 1)] for j, fn in ((0, min), (1, max)))
    out = lambda q: math.hypot(*(max(lo[k] - q[k], q[k] - hi[k], 0.0) for k in (0, 1)))
    assert len(scr) >= 2 and all(out(q) >= PK._p("rim_mm") + 9.5 - PK._p("cell_mm") for q in scr)
    assert all(any(b.lo[0] <= q[0] <= b.hi[0] and b.lo[1] <= q[1] <= b.hi[1] for b in boxes) for q in scr)
    ws = PK.walls(u, 50.0, [(hi[0], (lo[1] + hi[1]) / 2)], 12.5)
    assert ws and all(math.dist(w[0][:2], (hi[0], (lo[1] + hi[1]) / 2)) >= 12.5 for w in ws)


def test_drawn_seat_is_a_ring_around_the_part():
    pytest.importorskip("OCP")                               # 画图模块要几何库；只有 FreeCAD 的机器上跳过
    from tools.fixture_m1 import render_case as RC
    part = RC.box_tris((-30.0, -20.0, 20.0), (30.0, 20.0, 60.0))
    t = RC.form_seat([[(-45.0, -35.0, 0.0), (45.0, 35.0, 40.0)]], part)
    P = t.reshape(-1, 3)
    assert np.allclose(P.min(axis=0), (-45, -35, 0), atol=0.8) and np.allclose(P.max(axis=0), (45, 35, 40), atol=0.8)
    top = t[np.all(np.abs(t[..., 2] - 40.0) < 1e-9, axis=1)].mean(axis=1)
    assert not np.any((np.abs(top[:, 0]) < 28) & (np.abs(top[:, 1]) < 18))
    c = t.mean(axis=1)
    assert np.any((np.abs(c[:, 0]) < 28) & (np.abs(c[:, 1]) < 18) & (np.abs(c[:, 2] - 19.95) < 0.01))               # 窝底在零件下表面


def test_wrap_keeps_what_was_tried(monkeypatch):
    seen = []
    monkeypatch.setattr(RT.TK, "row", lambda gp, step, f, g: seen.append(f) or {"family": f, "outcome": "failed"})
    monkeypatch.setattr(RT.I, "solid", lambda *a: __import__("contextlib").nullcontext())
    r = RT.wrap("edm_camshaft", "x", {"methods": [{"family": "clasp", "outcome": "crushed"}, {"family": "arbor", "outcome": "failed"}]})
    assert seen == ["pocket", "bolt"] and [m["family"] for m in r["methods"]] == ["clasp", "arbor", "pocket", "bolt"]


def test_pocket_only_serves_parts_no_other_family_holds():
    rows = {r["id"]: r for r in json.loads((ROOT / "examples/fixtures/route/route.json").read_text(encoding="utf-8"))["rows"]}
    got = [i for i, r in rows.items() if r["route"] and r["family"] == "pocket"]
    assert all(rows[i]["route"] == "special" and rows[i]["s_star"] >= 3.93 for i in got)
    for i in got:
        assert all(m["outcome"] != "passed" for m in RT.cards()[i]["methods"]), i               # 案例库里一族都不成的才轮到它
