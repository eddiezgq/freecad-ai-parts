"""ADR-0260 S41：螺钉穿过零件自己的孔锁紧。力、压应力、弯曲和手算对照；孔不合用的各种情形说得出原因。"""

from __future__ import annotations

import math
from collections import Counter
from types import SimpleNamespace

import numpy as np
import pytest

from engine.fixture import assemble as A
from engine.fixture import bolt as BT
from engine.fixture import bore as BO
from engine.fixture import crush as CR
from engine.fixture import family as F
from engine.fixture import kit as K
from engine.fixture import matrices as M
from engine.fixture import scheme as S
from tests.test_fixture_axle_bore_0260 import _cyl, _plane
from tests.test_fixture_endcyl_0260 import _geom, _ring, kit  # noqa: F401
from tests.test_fixture_s35_0260 import _plates


class Plate(CR.Firm):
    """圆板（半径 R，z 0–h）按解析式给实体。bore：中心孔半径；pts：小孔 (x, y, 半径)；extra：另加的圆柱 (x, y, 半径, z0, z1)"""

    def __init__(self, R, h, bore, pts, extra=(), floor=()):
        super().__init__(None, self._chords, 156.7)
        self.R, self.h, self.bore, self.pts, self.extra, self.floor = R, h, bore, pts, extra, floor

    def _spans(self, x, y):
        out = []
        if self.bore <= math.hypot(x, y) <= self.R and all(math.dist((x, y), p[:2]) >= p[2] - 1e-9 for p in self.pts):
            out.append((0.0, self.h))
        out += [(a, b) for u, w, r, a, b in self.extra if math.dist((x, y), (u, w)) <= r]
        out.sort()
        got = []
        for a, b in out:
            if got and a <= got[-1][1] + 1e-9:
                got[-1] = (got[-1][0], max(b, got[-1][1]))
            else:
                got.append((a, b))
        return got

    def _chords(self, p, d):
        if abs(abs(d[2]) - 1) < 1e-9:
            return sorted(tuple(sorted(((a - p[2]) * d[2], (b - p[2]) * d[2]))) for a, b in self._spans(p[0], p[1]))
        st = 0.25                                            # 横着的线：一小段一小段判
        on = [t for t in ((k + 0.5) * st for k in range(-400, 400)) if any(a <= p[2] <= b for a, b in self._spans(p[0] + t * d[0], p[1] + t * d[1]))]
        return [(t - st / 2, t + st / 2) for t in on]


def _at(n, pcd, r, turn=0.0):
    return [(pcd / 2 * math.cos(2 * math.pi * k / n + turn), pcd / 2 * math.sin(2 * math.pi * k / n + turn), r) for k in range(n)]


def _hole(x, y, r, h):
    f = _cyl(r, 0.0, h, True)
    return f | {"axis_point": [x, y, 0.0], "bbox_mm": [[x - r, y - r, 0.0], [x + r, y + r, h]]}


def _disc(R=60.0, h=20.0, bore=20.0, pts=()):
    g = _geom([_cyl(R, 0.0, h, False), *([_cyl(bore, 0.0, h, True)] if bore else []), *(_hole(x, y, r, h) for x, y, r in pts),
               _plane(-1, 0.0, _ring(R, 0.0, False)), _plane(1, h, _ring(R, h, True))])
    return g | {"centroid_mm": [0.0, 0.0, h / 2]}


def _place(kit, fid, R=60.0, h=20.0, bore=20.0, pts=(), extra=(), **kw):  # noqa: F811
    _m16, stock, comps, cands = kit
    return BT.place(fid, _disc(R, h, bore, pts), _plates(kit), comps, stock, cands, series=True, firm=Plate(R, h, bore, pts, extra), **kw)


SIX = _at(6, 80.0, 4.5)


# ---------------------------------------------------------------- 力
@pytest.mark.parametrize("d", [4, 5, 6, 8, 10, 12, 16])
def test_torque_never_passes_the_proof_load(d):
    """手算：FM = 1000·T/(0.16·P + 0.58·d2·0.08 + d/2·0.08)，力矩向下取到 0.1，最大预紧力不超过保证载荷，也不少于它的 95%"""
    f = BT.fastener(d)
    t, top = BT.preload(d)
    den = 0.16 * f["pitch_mm"] + 0.58 * (d - 0.649519 * f["pitch_mm"]) * 0.08 + d / 2 * 0.08
    assert top == pytest.approx(1000 * t / den) and 0.95 * f["proof_n"] < top <= f["proof_n"]


def test_fastener_table_agrees_with_what_is_already_sourced():
    for d in (8, 10, 12, 16):
        f = BT.fastener(d)
        assert (f["head_d_mm"], f["head_h_mm"]) == F.SHCS_HEAD_MM[d] and f["proof_n"] == F.PROOF_LOAD_N[d] and f["pitch_mm"] == F.ISO261_COARSE[d]
    assert BT.fastener(6)["proof_n"] == F.PROOF_STUD_N[6]


def test_least_force_uses_the_outer_edge_of_the_washer():
    s = {"d": 8, "bolts": 4, "torque": 20.0, "points": 16, "lean": 0.0, "pitch": 1.25, "arm": [4.0, 7.785]}
    den = lambda mu, r: 0.16 * 1.25 + 0.58 * (8 - 0.649519 * 1.25) * mu + r * mu
    assert CR.press_min(s) == pytest.approx(20000.0 / den(0.16, 7.785) / 4) and CR.press_max(s) == pytest.approx(20000.0 / den(0.08, 4.0) / 4)


# ---------------------------------------------------------------- 放件
def test_screws_go_through_the_parts_own_holes(kit):  # noqa: F811
    p = _place(kit, "bolt-P", pts=SIX)
    assert p.ok, p.why
    seat, heads = next(x for x in p.pieces if x.name == "锁紧座"), [x for x in p.pieces if x.role == "clamp"]
    assert len(heads) == 3
    off = p.offset
    mine = [(round(x.origin[0] - off[0], 2), round(x.origin[1] - off[1], 2)) for x in heads]
    assert all(any(math.dist(m, q[:2]) < 0.02 for q in SIX) for m in mine)
    pins = [b for b in seat.boxes if abs((b.hi[0] - b.lo[0]) - 9.0) < 0.01]
    assert len(pins) == 2 and not any(math.dist(((b.lo[0] + b.hi[0]) / 2 - off[0], (b.lo[1] + b.hi[1]) / 2 - off[1]), m) < 1.0 for b in pins for m in mine)      # 销不占锁螺钉的孔
    up, down = [r for r in p.system.rows if r.role == "support"], [r for r in p.system.rows if r.role == "clamp"]
    assert len(up) == len(down) == 12 and all(a.point[:2] == b.point[:2] for a, b in zip(up, down, strict=True))                     # 凸台正对垫圈
    assert {b.point[2] - a.point[2] for a, b in zip(up, down, strict=True)} == {20.0}
    s = next(iter(p.straps.values()))
    assert s["d"] == 8 and s["bolts"] == 3 and p.clamp_force_n == pytest.approx([CR.press_min(s)] * 12)
    loc = M.locating(p.system, M.scheme_family("bolt-P"), *p.axis)
    assert loc.rank == 6 and loc.result.status != "fail"


def test_pins_are_capped_and_screw_heads_do_not_rub(kit, monkeypatch):  # noqa: F811
    """横向力靠凸台上的摩擦和定位的销：销的力有上限，螺钉头下不算摩擦"""
    from engine.workholding import clamping as CL
    from tools.fixture_m1 import auto_plan as AU
    seen = {}
    was = CL.check_clamping_spans

    def spy(sup, cl, *a, **k):
        seen.update(sup=sup, cl=cl)
        return was(sup, cl, *a, **k)
    monkeypatch.setattr(CL, "check_clamping_spans", spy)
    p = _place(kit, "bolt-P", pts=SIX)
    S.hold_f3(p, _disc(pts=SIX), AU.scheme_load("x", False))
    rub, pins = [x for x in seen["sup"] if x.friction.mu > 0], [x for x in seen["sup"] if x.friction.mu == 0]
    assert len(rub) == 12 and all(x.max_normal_n is None for x in rub) and len(pins) == 6 and all(0 < x.max_normal_n < 2e4 for x in pins) and len(seen["cl"]) == 12 and all(c.friction.mu == 0 for c in seen["cl"])
    assert p.f3 is not None


def test_pin_force_is_capped_by_the_hole_wall_and_by_bending():
    """手算：Ø9 销伸进 8 mm，孔壁 258.5×9×8；座面以上 3 mm 起、力作用在 7 mm 高，弯曲 156·π·4.5³/4 ÷ 7。止口：4 厚的墙"""
    h = BT.Hole((0.0, 0.0), 4.5, 23.0, 43.0)
    assert BT.hold_cap(h, 20.0, False, 258.5) == pytest.approx(min(258.5 * 9 * 8, 156 * math.pi * 4.5**3 / 4 / 7.0) / math.sqrt(2))
    assert BT.hold_cap(h, 20.0, True, 258.5) == pytest.approx(min(258.5 * 9 * 4, 156 * 16 / (6 * 5.0) * 4.5 * math.pi / 3) / math.sqrt(2))


def test_centre_boss_when_no_hole_is_left_for_pins(kit):  # noqa: F811
    three = _at(3, 80.0, 4.5)
    p = _place(kit, "bolt-P", pts=three)
    assert not p.ok and any("插销" in w for w in p.why)
    p = _place(kit, "bolt-S", pts=three)
    assert p.ok, p.why
    loc = M.locating(p.system, M.scheme_family("bolt-S"), *p.axis)
    assert loc.rank == 5 and loc.result.status != "fail"                                     # 绕中心孔转动豁免
    boss = next(b for b in next(x for x in p.pieces if x.name == "锁紧座").boxes if abs(b.hi[0] - b.lo[0] - 40.0) < 0.01)
    assert boss.hi[2] - p.offset[2] == pytest.approx(8.0)                                                                                # 伸进中心孔 8 mm


def test_more_screws_when_three_are_not_enough(kit):  # noqa: F811
    n = []

    def hold(p):
        n.append(next(iter(p.straps.values()))["bolts"])
        return float(n[-1])
    p = _place(kit, "bolt-S", pts=_at(8, 90.0, 3.3), hold=hold, need=5.5)
    assert p.ok and n == [3, 4, 5, 6] and next(iter(p.straps.values()))["bolts"] == 6


@pytest.mark.parametrize(("kw", "word"), [
    ({"pts": _at(2, 80.0, 4.5)}, "三个以上"),
    ({"pts": SIX, "extra": [(x, y, 4.5, 5.0, 10.0) for x, y, _ in SIX]}, "没有上下打通"),
    ({"pts": SIX, "extra": [(x * 1.22, y * 1.22, 3.0, 0.0, 30.0) for x, y, _ in SIX]}, "孔口没有一圈平的"),
    ({"pts": SIX, "extra": [(x * 1.22, y * 1.22, 3.0, -10.0, 1.0) for x, y, _ in SIX]}, "孔口没有一圈平的"),
    ({"R": 30.0, "pts": _at(6, 50.0, 4.5)}, "孔口没有一圈平的"),
    ({"pts": [(30.0 + 8 * k, 20.0 * (k - 1), 4.5) for k in range(3)], "bore": 20.0}, "围不住重心"),
])
def test_says_why_the_holes_do_not_serve(kit, kw, word):  # noqa: F811
    p = _place(kit, "bolt-S", **kw)
    assert not p.ok and any(word in w for w in p.why), p.why


def test_torque_is_cut_when_the_hole_rim_would_crush():
    """手算：M8 垫圈最小外径 15.57，孔 Ø12 只剩一窄圈：F/(π(R² − r²)) 超过许用，按比例少拧"""
    f = Plate(60.0, 20.0, 0.0, [(40.0, 0.0, 6.0)])
    v = SimpleNamespace(m=((1, 0, 0), (0, 1, 0), (0, 0, 1)), off=(0.0, 0.0, 0.0))
    g = BT.Grip(0.0, 20.0, 6.05, 7.785, 10.0, True, tuple(range(12)))
    sh = BT.share(v, f, (40.0, 0.0), g, 8)[0]
    p = BT.preload(8)[1] / (math.pi * (7.785**2 - 6.05**2))
    assert BT.bearing_limit(f) == pytest.approx(258.6, abs=0.1) and p > 258.6 and sh == pytest.approx(BT.bearing_limit(f) / p)


def test_a_tall_thin_pillar_is_refused():
    """手算：σ = 0.16·F·h/W，W = π/32·(D⁴ − d⁴)/D"""
    g = BT.Grip(0.0, 20.0, 4.5, 7.785, 8.0, True, tuple(range(12)))
    w = math.pi / 32 * (16.0**4 - 8.0**4) / 16.0
    assert BT.bend(g, 8, 10.0) == pytest.approx(0.16 * BT.preload(8)[1] * 10.0 / w)
    assert BT.bend(g, 8, 10.0) < 156 < BT.bend(g, 8, 30.0)


def _blind(x, y, r, deep, h):
    """从底面往上的盲孔"""
    f = _cyl(r, 0.0, deep, True)
    return f | {"axis_point": [x, y, 0.0], "bbox_mm": [[x - r, y - r, 0.0], [x + r, y + r, deep]]}


def _stub(kit, r=2.5, deep=20.0, **kw):  # noqa: F811
    """一根短轴：外圆 Ø60、高 80，底面 8 个盲孔；只有孔底以上是实的"""
    _m16, stock, comps, cands = kit
    pts = _at(8, 40.0, r)
    g = _geom([_cyl(30.0, 0.0, 80.0, False), *(_blind(x, y, r, deep, 80.0) for x, y, _ in pts), _plane(-1, 0.0, _ring(30.0, 0.0, False)), _plane(1, 80.0, _ring(30.0, 80.0, True))])
    return BT.place("bolt-U", g | {"centroid_mm": [0.0, 0.0, 40.0]}, _plates(kit), comps, stock, cands, series=True,
                    firm=Plate(30.0, 80.0, 0.0, pts, [(x, y, r, deep, 80.0) for x, y, _ in pts]), **kw)


def test_pulled_down_from_below_into_its_own_threads(kit):  # noqa: F811
    p = _stub(kit)
    assert p.ok, p.why
    s = next(iter(p.straps.values()))
    assert s["d"] == 5 and s["bolts"] == 3 and not p.lids                                       # Ø5 可能是 M5 也可能是 M6 的底孔：取细的；上面没有东西
    seat = next(x for x in p.pieces if x.name == "锁紧座")
    assert sum(len(x.boxes) for x in p.pieces if x.role == "clamp") == 3
    up, down = [r for r in p.system.rows if r.role == "support"], [r for r in p.system.rows if r.role == "clamp"]
    assert all(a.point[:2] == b.point[:2] and b.point[2] - a.point[2] == pytest.approx(7.5) for a, b in zip(up, down, strict=True))      # 旋合 1.5 倍直径
    pl = A.plate_info(p.plate_comp)
    c = (p.offset[0], p.offset[1])
    assert all(math.dist(pl.hole(*h), c) > 30.0 + F.SHCS_HEAD_MM[F._plate_thread(p.plate_comp)[2]][0] / 2 for h in seat.holes)            # 座先和零件装好：底板螺钉要从零件外面拧
    assert {r.name[:2] for r in p.system.rows if r.role == "locate"} == {"止口"}                 # 没有中心孔：外圆落进止口
    assert CR.press_min(s) * 12 == pytest.approx(sum(p.clamp_force_n))


def _view(faces, zc=40.0):
    return next(v for v in BO.views(_geom(faces) | {"centroid_mm": [0.0, 0.0, zc]}) if tuple(v.m[2]) == (0, 0, 1))


def _tube_face(x, y, r, z0, z1):
    return _cyl(r, z0, z1, True) | {"axis_point": [x, y, 0.0], "bbox_mm": [[x - r, y - r, z0], [x + r, y + r, z1]]}


def test_thread_behind_a_counterbore_counts_from_where_it_starts():
    """底面先有 12 深的让位孔 Ø5.5，再是 Ø4.2 螺纹 8 深：螺钉要伸到螺纹里，吃进去 8 − 0.8 = 7.2，不是从孔口数"""
    from engine.fixture import arbor as AR
    pts = _at(8, 40.0, 2.1)
    v = _view([_cyl(30.0, 0.0, 80.0, False), *(f for x, y, r in pts for f in (_tube_face(x, y, 2.75, 0.0, 12.0), _tube_face(x, y, r, 12.0, 20.0))), _plane(-1, 0.0, _ring(30.0, 0.0, False)), _plane(1, 80.0, _ring(30.0, 80.0, True))])

    class Deep(Plate):
        def _spans(self, x, y):
            q = min(math.dist((x, y), p[:2]) for p in self.pts)
            return [] if math.hypot(x, y) > 30.0 else [(20.0, 80.0)] if q < 2.1 else [(12.0, 80.0)] if q < 2.75 else [(0.0, 80.0)]
    f = Deep(30.0, 80.0, 0.0, pts)
    h = BT.holes(v)[0]
    d, _p, g = BT.pull(v, f, h, 0.0, 80.0, AR.Column(v, f, h.c))
    assert d == 5 and g.b == 0.0 and g.a == pytest.approx(12.0 + 7.2) and g.bite == 1.0


def test_two_thin_walls_do_not_add_up():
    """同一轴线、一样粗，中间空着的两截：只算下面 3.2 mm 那截"""
    from engine.fixture import arbor as AR
    pts = _at(6, 40.0, 2.1)
    v = _view([_cyl(30.0, 0.0, 23.2, False), *(f for x, y, r in pts for f in (_tube_face(x, y, r, 0.0, 3.2), _tube_face(x, y, r, 20.0, 23.2))), _plane(-1, 0.0, _ring(30.0, 0.0, False)), _plane(1, 23.2, _ring(30.0, 23.2, True))])

    class Two(Plate):
        def _spans(self, x, y):
            return [] if math.hypot(x, y) > 30.0 or any(math.dist((x, y), p[:2]) < 2.1 for p in self.pts) else [(0.0, 3.2), (20.0, 23.2)]
    h = BT.holes(v)[0]
    f = Two(30.0, 23.2, 0.0, pts)
    g = BT.pull(v, f, h, 0.0, 23.2, AR.Column(v, f, h.c))[2]
    assert (h.z0, h.z1) == (0.0, 3.2) and g.bite == pytest.approx(0.64)


def test_screw_length_and_counterbore_go_together(kit):  # noqa: F811
    """螺钉取标准长度，沉孔深度跟着定：头下面 + 长度 = 螺纹吃到的高度；头下面到凸台顶还有料"""
    import re
    p = _stub(kit)
    sid = next(iter(p.straps))
    L = float(re.search(r"lsu-m5x([\d.]+)-", sid)[1])
    note = p.designed[next(x for x in p.pieces if x.name == "锁紧座").comp_id]["note"]
    sink = float(re.search(r"深 ([\d.]+) mm", note)[1])
    a, b = (next(r.point[2] for r in p.system.rows if r.role == w) for w in ("clamp", "support"))
    assert L in {12, 16, 20, 25, 30, 35, 40} and sink + L == pytest.approx(a, abs=0.01) and sink >= 6.0 and b - sink >= 5.0
    assert p.steps.index(next(s for s in p.steps if "对角交替拧到" in s)) == 1 and sum("落平" in s for s in p.steps) == 1          # 先落平再拧，写在一步里


def test_ring_wall_is_checked_for_bending_too():
    """手算：八颗螺钉的横向力一起推，W = π/32·(D⁴ − d⁴)/D"""
    g = BT.Grip(0.0, 20.0, 4.5, 7.785, 8.0, True, tuple(range(12)))
    assert BT.ring_bend((0.0, 0.0, 45.0), g, 8, 30.0) == pytest.approx(8 * 0.16 * BT.preload(8)[1] * 30.0 / (math.pi / 32 * (106.0**4 - 74.0**4) / 106.0))


def test_short_threads_and_plain_holes_are_refused(kit):  # noqa: F811
    p = _stub(kit, deep=3.5)
    assert not p.ok and any("不够 0.6 倍直径" in w for w in p.why), p.why
    p = _stub(kit, r=2.75)
    assert not p.ok and any("对不上螺纹" in w for w in p.why), p.why


def test_short_threads_take_less_torque(kit):  # noqa: F811
    """螺纹深 5.3 mm，底上留一扣 0.8，吃进去 4.5 mm = 0.9 倍直径：力矩按 0.9 打折"""
    p = _stub(kit, deep=5.3)
    s = next(iter(p.straps.values()))
    full = BT.preload(5)[0]
    assert s["torque"] == pytest.approx(math.floor(full * 0.9 * 10 + 1e-9) / 10) and s["rated"] == full


def test_fine_pitch_pulls_harder_at_the_same_torque():
    """手算：M12×1.5 的螺距小，同样力矩拉得更紧；力矩按保证载荷倒推，所以要小一点"""
    t, f = BT.preload(12, 1.5)
    den = 0.16 * 1.5 + 0.58 * (12 - 0.649519 * 1.5) * 0.08 + 6 * 0.08
    assert f == pytest.approx(1000 * t / den) and 0.95 * 48900 < f <= 48900 and t < BT.preload(12)[0]


def test_tall_pillars_join_into_one_ring():
    """中间的轮毂往下垂 30：单个凸台太细太高，六个孔在一个圆上、下面让得开，连成一圈墙"""
    hub = [(0.0, 0.0, 36.5, -30.0, 20.0)]
    pts = _at(6, 90.0, 4.5)
    g = _geom([_cyl(60.0, 0.0, 20.0, False), _cyl(36.5, -30.0, 0.0, False), *(_hole(x, y, r, 20.0) for x, y, r in pts), _plane(-1, 0.0, _ring(60.0, 0.0, False), [_ring(36.5, 0.0, True)]),
               _plane(-1, -30.0, _ring(36.5, -30.0, False)), _plane(1, 20.0, _ring(60.0, 20.0, True))]) | {"centroid_mm": [0.0, 0.0, 5.0]}
    v = next(v for v in BO.views(g) if tuple(v.m[2]) == (0, 0, 1))
    q = next(BT.lays("bolt-P", v, Plate(60.0, 20.0, 0.0, pts, hub), []))
    assert q.wall == pytest.approx((0.0, 0.0, 45.0), abs=1e-3)
    row = BT._round_wall(q, 0.0)
    assert len(row) >= 24 and all(math.hypot((b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2) == pytest.approx(45.0, abs=1e-3) for b in row)
    why = []
    hit = Plate(60.0, 20.0, 0.0, pts, [*hub, (45.0 * math.cos(0.5), 45.0 * math.sin(0.5), 4.0, -25.0, 0.0)])
    assert not list(BT.lays("bolt-P", v, hit, why)) and any("太细太高" in w for w in why)          # 圈上有东西挡着：连不成


@pytest.mark.parametrize(("D", "blind", "d"), [(5.0, True, (5, 0.8)), (5.0, False, (6, 1)), (6.0, True, (6, 1)), (6.0, False, None), (6.8, False, (8, 1.25)), (6.647, True, (8, 1.25)), (8.4, False, None), (8.376, True, (10, 1.5)),
                                            (10.2, True, (12, 1.75)), (10.526, True, (12, 1.5)), (10.8, False, (12, 1.25)), (12.78, False, (14, 1.25)), (9.5, True, None), (3.3, True, (4, 0.7)), (7.0, False, None)])
def test_thread_is_guessed_from_the_hole(D, blind, d):
    """M5 公称 5.0；M6 底孔 5.0；M8 底孔 6.75–6.8、小径 6.647；M10 小径 8.376；M12 底孔 10.25、小径 10.106。M12×1.5 底孔 10.5；M14×1.25 底孔 12.75。
    通孔不按公称直径认，和过孔一样大的（M8 的 8.4、M6 的 7.0）当光孔"""
    assert BT.thread_of(BT.Hole((0.0, 0.0), D / 2, 0.0, 20.0), blind) == d


def test_a_notched_rim_counts_only_what_touches(kit):  # noqa: F811
    """孔靠近外边，垫圈一角悬空：碰得到的不到三分之二不用；用的话压应力按碰得到的算"""
    p = _place(kit, "bolt-S", pts=_at(6, 107.0, 4.5))
    assert p.ok, p.why
    n = len([r for r in p.system.rows if r.role == "support"])
    assert n == 12 and all(math.hypot(r.point[0] - p.offset[0], r.point[1] - p.offset[1]) < 60.0 for r in p.system.rows if r.role == "support")
    f, v = Plate(60.0, 20.0, 0.0, [(40.0, 0.0, 4.5)]), SimpleNamespace(m=((1, 0, 0), (0, 1, 0), (0, 0, 1)), off=(0.0, 0.0, 0.0))
    full, part = (float(BT.share(v, f, (40.0, 0.0), BT.Grip(0.0, 20.0, 5.0, 5.785, 10.0, True, tuple(range(k))), 6)[0]) for k in (12, 8))
    assert part == pytest.approx(full * 8 / 12)


def test_heads_keep_the_cutter_away(kit):  # noqa: F811
    """顶面就是孔口那个面：螺钉头比它高，四周 3 mm 内不放切削载荷"""
    p = _place(kit, "bolt-P", pts=SIX)
    spots = S.top_spots(_disc(pts=SIX), p)[0]
    assert len(spots) >= 4 and all(math.dist(q[:2], h[:2]) > h[2] for q in spots for h in p.lids) and all(h[2] == pytest.approx(11.0) for h in p.lids)
    p.lids = [(*spots[0][:2], 5.0, 1e3)]
    assert spots[0] not in S.top_spots(_disc(pts=SIX), p)[0]
    p.lids = [(*spots[0][:2], 5.0, 0.0)]                                                        # 头沉在下面的不碍事
    assert spots[0] in S.top_spots(_disc(pts=SIX), p)[0]


def test_base_screws_clear_the_pillars(kit):  # noqa: F811
    p = _place(kit, "bolt-P", pts=SIX)
    seat = next(x for x in p.pieces if x.name == "锁紧座")
    pl = A.plate_info(p.plate_comp)
    db = F._plate_thread(p.plate_comp)[2]
    hs, posts = [pl.hole(*h) for h in seat.holes], seat.boxes[1:]
    assert len(hs) >= 2 and all(math.dist(h, ((b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2)) >= (b.hi[0] - b.lo[0]) / 2 + F.SHCS_HEAD_MM[db][0] / 2 for h in hs for b in posts)


# ---------------------------------------------------------------- 出图、单子
def test_screws_are_stock_and_the_seat_is_made(kit):  # noqa: F811
    from tools.fixture_m1 import sheet as SH
    p = _place(kit, "bolt-P", pts=SIX)
    got = K.split(Counter(x.comp_id for x in p.pieces), 10.0)
    assert got[K.STOCK] == {"screw-m8x29.6": 3, "washer-m8": 3} and len(got[K.PART]) == 1
    names = [SH.friendly(x.comp_id) for x in p.pieces]
    assert names[0].startswith("锁紧座 Ø") and names[1] == "内六角螺钉 M8，长不小于 29.6，加平垫圈"


def test_new_pieces_are_drawn_to_size(kit):  # noqa: F811
    pytest.importorskip("OCP")
    from tools.fixture_m1 import render_case as RC
    for q in _place(kit, "bolt-P", pts=SIX).pieces:
        got = RC.end_parts(q.comp_id, q.origin, q.rot, [[b.lo, b.hi] for b in q.boxes])
        assert got, q.comp_id
        P = np.concatenate([t.reshape(-1, 3) for _, t in got])
        assert np.allclose(P.min(axis=0), np.min([b.lo for b in q.boxes], axis=0), atol=0.5) and np.allclose(P.max(axis=0), np.max([b.hi for b in q.boxes], axis=0), atol=0.5), q.comp_id
