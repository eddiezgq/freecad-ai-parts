"""ADR-0260 S22：横放的轴（两块 V 形块托不同直径、轴线等高）、一孔一面（齿轮、盘），以及“不适合压板夹具”的结论。"""

from __future__ import annotations

import itertools
import math

import pytest

from engine.fixture import axle as AX
from engine.fixture import bore as BO
from engine.fixture import endcyl as EC
from engine.fixture import family as F
from engine.fixture import scheme as S
from tests.test_fixture_endcyl_0260 import _geom, _ring, kit  # noqa: F401
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import intake as I

STEPS = [(0.0, 60.0, 20.0), (60.0, 90.0, 26.0), (90.0, 160.0, 17.5)]


def _plane(n, z, outer, holes=()):
    c = [sum(p[k] for p in outer) / len(outer) for k in range(3)]
    a = lambda q: abs(sum(q[i - 1][0] * q[i][1] - q[i][0] * q[i - 1][1] for i in range(len(q)))) / 2
    return {"surface": "plane", "normal": [0, 0, n], "point": [0, 0, z], "center": c, "area_mm2": a(outer) - sum(a(h) for h in holes), "outline": outer, "holes": list(holes)}


def _cyl(r, z0, z1, inner):
    return {"surface": "cylinder", "axis_point": [0, 0, z0], "axis_dir": [0, 0, 1], "radius_mm": r, "inner": inner, "center": [0, 0, (z0 + z1) / 2],
            "area_mm2": 2 * math.pi * r * (z1 - z0), "bbox_mm": [[-r, -r, z0], [r, r, z1]]}


def _shaft(steps=STEPS, bore=0.0, key=None):
    """阶梯轴，轴线 z。key：(z0, z1, 半径)，+y 一侧的键槽，宽 8、深 5"""
    fs, z0, z1 = [], steps[0][0], steps[-1][1]
    hole = lambda z, up: [_ring(bore, z, up)] if bore else []
    for a, b, r in steps:
        fs.append(_cyl(r, a, b, False))
    fs += [_plane(-1, z0, _ring(steps[0][2], z0, False), hole(z0, True)), _plane(1, z1, _ring(steps[-1][2], z1, True), hole(z1, False))]
    for (_, b, r), (_, _, q) in itertools.pairwise(steps):
        fs.append(_plane(1 if r > q else -1, b, _ring(max(r, q), b, r > q), [_ring(min(r, q), b, r < q)]))
    if bore:
        fs.append(_cyl(bore, z0, z1, True))
    if key:
        a, b, r = key
        y = math.sqrt(r * r - 16)
        fs.append({"surface": "plane", "normal": [0, 1, 0], "point": [0, r - 5, a], "center": [0, r - 5, (a + b) / 2], "area_mm2": 8 * (b - a),
                   "outline": [[-4, r - 5, a], [-4, r - 5, b], [4, r - 5, b], [4, r - 5, a]], "holes": []})
        fs += [{"surface": "plane", "normal": [-s, 0, 0], "point": [4 * s, 0, a], "center": [4 * s, r - 2.5, (a + b) / 2], "area_mm2": 5 * (b - a),
                "outline": [[4 * s, r - 5, a], [4 * s, y, a], [4 * s, y, b], [4 * s, r - 5, b]], "holes": []} for s in (1, -1)]
    g = _geom(fs)
    v = sum(r * r * (b - a) for a, b, r in steps)
    end = next(i for i, f in enumerate(fs) if f["surface"] == "plane")
    return g | {"edges": [{"faces": [i, end], "kind": "convex", "length_mm": 2 * math.pi * f["radius_mm"]} for i, f in enumerate(fs) if f["surface"] == "cylinder"],
                "centroid_mm": [0.0, 0.0, sum(r * r * (b - a) * (a + b) / 2 for a, b, r in steps) / v]}


def _gear(drop=5.0, key=True, bore=20.0, R=100.0, n=40):
    """齿轮：外面是齿（没有外圆面），轮缘 z = 0–40，轮毂两头各伸出 drop，中心孔（key：带键槽）"""
    ccw = lambda p, up: p if up else p[::-1]
    teeth = lambda z, up: ccw([[r * math.cos(2 * math.pi * (k + d) / n), r * math.sin(2 * math.pi * (k + d) / n), z]
                                                             for k in range(n) for r, d in ((R - 6, 0.0), (R - 6, 0.4), (R, 0.55), (R, 0.85))], up)

    def mouth(z, up):
        q = _ring(bore, z, True)
        if key:
            q = [p for p in q if not (abs(p[0]) <= 6 and p[1] > 0)]
            i = next(i for i in range(len(q)) if q[i - 1][0] > 6 > -6 > q[i][0] and q[i][1] > 0)
            q = [*q[:i], [6, math.sqrt(bore**2 - 36), z], [6, bore + 4, z], [-6, bore + 4, z], [-6, math.sqrt(bore**2 - 36), z], *q[i:]]
        return q if up else q[::-1]
    web, z0, z1 = R - 30, -drop, 40 + drop
    fs = [_plane(-1, 0.0, teeth(0.0, False), [_ring(web, 0.0, True)]), _plane(1, 40.0, teeth(40.0, True), [_ring(web, 40.0, False)]),
          _plane(-1, z0, _ring(web - 35, z0, False), [mouth(z0, True)]), _plane(1, z1, _ring(web - 35, z1, True), [mouth(z1, False)]),
          _plane(-1, 10.0, _ring(web, 10.0, False), [_ring(web - 35, 10.0, True)]), _plane(1, 30.0, _ring(web, 30.0, True), [_ring(web - 35, 30.0, False)]),
          _cyl(web, 0.0, 10.0, True), _cyl(web, 30.0, 40.0, True), _cyl(web - 35, z0, 10.0, False), _cyl(web - 35, 30.0, z1, False), _cyl(bore, z0, z1, True)]
    p = teeth(0.0, True)
    for a, b in zip(p, [*p[1:], p[0]], strict=True):
        n_ = [b[1] - a[1], a[0] - b[0], 0.0]
        ln = math.hypot(*n_)
        fs.append({"surface": "plane", "normal": [q / ln for q in n_], "point": a, "center": [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, 20.0], "area_mm2": 40 * ln, "outline": [a, b, [b[0], b[1], 40.0], [a[0], a[1], 40.0]], "holes": []})
    if key:
        fs.append({"surface": "plane", "normal": [0, -1, 0], "point": [0, bore + 4, 0], "center": [0, bore + 4, 20], "area_mm2": 12 * (z1 - z0), "outline": [[-6, bore + 4, z0], [6, bore + 4, z0], [6, bore + 4, z1], [-6, bore + 4, z1]], "holes": []})
    return _geom(fs) | {"centroid_mm": [0.0, 0.0, 20.0]}


def _run(mod, fid, g, kit, **kw):  # noqa: F811
    rp, stock, comps, cands = kit
    return mod.place(fid, g, DR.first_plates(g, rp), comps, stock, cands, series=True, **kw)


# ---------------------------------------------------------------- 横放的轴
@pytest.fixture(scope="module")
def shaft(kit):  # noqa: F811
    return _run(AX, "axle-VV", _shaft(), kit)


def test_two_vees_of_different_diameter_hold_the_axis_level(shaft):
    assert shaft.ok, shaft.why
    rows = {r.name: r for r in shaft.system.rows}
    zs, ds = [], []
    for v in ("V1", "V2"):
        a, b = rows[f"{v}-a"], rows[f"{v}-b"]
        half = (b.point[1] - a.point[1]) / 2
        ds.append(round(half * 2 * math.sqrt(2), 3))
        zs.append(a.point[2] + half)
        assert abs(a.point[2] - b.point[2]) < 1e-9
    assert sorted(ds) == [35.0, 40.0] and abs(zs[0] - zs[1]) < 1e-6
    assert shaft.axis[1] == (1.0, 0.0, 0.0) and abs(shaft.axis[0][2] - zs[0]) < 1e-6
    # 槽底 + D/√2 就是轴线高：和族规则 R4 一致
    for p in (q for q in shaft.pieces if q.kind == "v_block"):
        c = shaft.designed[p.comp_id]["params"]
        tg = c["height_mm"]["value"] - c["v_width_mm"]["value"] / 2
        d = ds[int(p.name[1]) - 1]
        assert tg + d / math.sqrt(2) == pytest.approx(zs[0], abs=2e-3)


def test_every_strap_presses_straight_over_a_vee(shaft):
    rows = shaft.system.rows
    cl = [r for r in rows if r.role == "clamp"]
    assert len(cl) == 2
    for r in cl:
        near = [q for q in rows if q.contact == "short_v" and abs(q.point[0] - r.point[0]) < 1e-6]
        assert len(near) == 2 and abs(sum(q.point[1] for q in near) / 2 - r.point[1]) < 1e-6
    assert not shaft.clashes and shaft.part_segs and S.top_spots(_shaft(), shaft)[2] == pytest.approx(52.0)       # 示意载荷放在最粗那段的顶上


def test_keyway_is_turned_away_from_the_contact_lines():
    g = _shaft(key=(10.0, 50.0, 20.0))
    (k, p), = AX.axes(g)
    vs = AX.views(g, k, p)
    st = AX.seats(vs[0], AX.radii(vs[0]), 50.0, 40.0)
    big = [s for s in st if s.seg.r == 20.0]
    assert big and [AX.touches(v, big[0]) for v in vs].count(False) == 1        # 键槽朝上的那个滚转角不要，压板会压在槽上
    assert all(AX.touches(v, s) for v in vs for s in st if s.seg.r == 17.5)


def test_short_slot_between_the_sample_points_is_seen_too():
    g = _shaft(key=(14.0, 22.0, 20.0))
    (k, p), = AX.axes(g)
    vs = AX.views(g, k, p)
    st = [s for s in AX.seats(vs[0], AX.radii(vs[0]), 50.0, 40.0) if s.seg.r == 20.0]
    assert st and all([AX.touches(v, s) for v in vs].count(False) == 1 for s in st)


def test_blind_bore_away_from_the_press_point_does_not_make_the_seat_hollow():
    g = _shaft()
    g["faces"].append(_cyl(15.0, 0.0, 8.0, True))
    (k, p), = AX.axes(g)
    v = AX.views(g, k, p)[0]
    st = {round(s.mid): s for s in AX.seats(v, AX.radii(v), 50.0, 40.0) if s.seg.r == 20.0}
    assert st[30].seg.ri == 0.0 and not st[30].thin and st[25].seg.ri == 15.0


def test_vee_too_tall_for_its_length_is_refused(shaft):
    assert "立不稳" in F.v_block_side_flange(20.0, 20.0, shaft.plate_comp, None, 200.0, True)[0].why


def test_seat_keeps_off_thicker_steps_and_short_collars_are_not_used():
    g = _shaft([(0.0, 60.0, 20.0), (60.0, 70.0, 26.0), (70.0, 160.0, 17.5)])
    (k, p), = AX.axes(g)
    v = AX.views(g, k, p)[0]
    st = AX.seats(v, AX.radii(v), 50.0, 40.0)
    assert st and all(s.seg.r != 26.0 for s in st)
    assert all(s.x + 25.0 <= 59.0 + 1e-6 for s in st if s.seg.r == 20.0) and all(s.x - 25.0 >= 71.0 - 1e-6 for s in st if s.seg.r == 17.5)
    assert all(s.c0 < s.mid < s.c1 for s in st)


def test_thin_hollow_seat_goes_last_and_is_reported(kit):  # noqa: F811
    p = _run(AX, "axle-VV", _shaft([(0.0, 60.0, 30.0), (60.0, 90.0, 36.0), (90.0, 160.0, 27.5)], bore=8.0), kit)
    assert p.ok and [n for n in p.notes if "是空心的" in n and "没有算" in n]
    g = _shaft([(0.0, 60.0, 20.0), (60.0, 90.0, 26.0), (90.0, 160.0, 17.5)], bore=14.0)
    (k, q), = AX.axes(g)
    v = AX.views(g, k, q)[0]
    assert {s.seg.r: s.thin for s in AX.seats(v, AX.radii(v), 50.0, 40.0)} == {20.0: False, 26.0: False, 17.5: True}


def test_one_short_collar_is_not_a_shaft(kit):  # noqa: F811
    p = _run(AX, "axle-VV", _shaft([(0.0, 40.0, 30.0)]), kit)
    assert not p.ok and "没有两段够长" in p.why[0]


def test_level_vee_only_on_a_drilled_plate(kit, shaft):  # noqa: F811
    std = next(q for q in kit[0] if not F.is_drilled(q) and F._plate_thread(q)[2] == 12)
    assert F.v_block_side_flange(40.0, 40.0, std, None, 60.0, True)[0].comp is None
    a, u = F.v_block_side_flange(40.0, 40.0, shaft.plate_comp, None, 61.234, True)
    assert u.axis_height(40.0) == pytest.approx(61.234, abs=1e-3) and u.W < F.v_block_side_flange(40.0, 40.0, shaft.plate_comp)[1].W and a.comp
    assert F.v_block_side_flange(40.0, 40.0, shaft.plate_comp, None, 40.0, True)[0].comp is None        # 槽底会低于凸缘
    with pytest.raises(StopIteration):
        next(c for c in shaft.designed.values() if not c["license"])


# ---------------------------------------------------------------- 一孔一面
@pytest.fixture(scope="module")
def gear(kit):  # noqa: F811
    return _run(BO, "bore-P3", _gear(), kit)


def test_gear_sits_on_the_rim_with_the_hub_hanging(gear):
    assert gear.ok, gear.why
    rows = gear.system.rows
    sup, cl = ([r.point for r in rows if r.role == q] for q in ("support", "clamp"))
    pin = [r for r in rows if r.role == "locate"]
    c = pin[0].point
    assert len(sup) == len(cl) == 3 and all(min(math.dist(a[:2], b[:2]) for b in sup) < 1e-6 for a in cl)
    assert all(70.0 < math.dist(q[:2], c[:2]) < 94.0 for q in sup)              # 都在轮缘上，不在轮毂上
    assert [r.contact for r in pin] == ["short_pin", "short_pin"] and not any(r.unilateral for r in pin)
    low = gear.part_boxes[0].lo[2]
    assert sup[0][2] - low == pytest.approx(5.0) and low >= 2.0 and not gear.clashes and not EC.floating(gear)
    seat = next(q for q in gear.pieces if q.kind == "locating_pin_round")
    assert seat.boxes[0].hi[2] <= low - 0.9 and any("悬空" in s for s in gear.steps)


def test_keyed_bore_counts_but_a_blocked_or_off_centre_one_does_not():
    down = lambda g: next(v for v in BO.views(g) if v.m[2][2] == 1)
    v = down(_gear())
    h = BO.bore(v)
    assert h is not None and h.d == 40.0 and h.into == 8.0
    g = _gear()
    g["faces"].append(_plane(-1, 2.0, _ring(10.0, 2.0, False)))                 # 孔里有个凸台
    assert BO.bore(down(g)) is None
    g = _gear() | {"centroid_mm": [12.0, 0.0, 20.0]}                             # 孔不在零件中间
    assert all(BO.bore(v) is None for v in BO.views(g))


def test_bar_across_the_bore_blocks_the_pin_but_an_oil_hole_does_not():
    down = lambda g: next(v for v in BO.views(g) if v.m[2][2] == 1)
    bar = {"surface": "cylinder", "axis_point": [0, 0, 0.0], "axis_dir": [1, 0, 0], "radius_mm": 3.0, "center": [0, 0, 0], "area_mm2": 700.0}
    g = _gear()
    g["faces"].append({**bar, "inner": False, "bbox_mm": [[-20.0, -3.0, -3.0], [20.0, 3.0, 3.0]]})
    assert BO.bore(down(g)) is None
    g = _gear()
    g["faces"].append({**bar, "inner": True, "bbox_mm": [[19.8, -3.0, -3.0], [35.0, 3.0, 3.0]]})
    assert BO.bore(down(g)) is not None


@pytest.mark.parametrize("drop", [8.0, 40.0])
def test_long_hubs_are_lifted_high_enough(kit, drop):  # noqa: F811
    p = _run(BO, "bore-P3", _gear(drop=drop), kit)
    assert p.ok, p.why
    assert min(b.lo[2] for b in p.part_boxes) >= 10.0 and not p.clashes


def test_small_gear_has_no_room_for_seat_and_supports(kit):  # noqa: F811
    """GR203 那样的小齿轮：销座和支承抢地方，如实说放不下"""
    from tests.test_fixture_endcyl_0260 import _cup
    fs = _cup(R=32.0, ri=17.5, h=50.0, floor=0.0)
    fs = [f for f in fs if not (f["surface"] == "plane" and f["point"][2] == 0.0)] + [_plane(-1, 0.0, _ring(32.0, 0.0, False), [_ring(17.5, 0.0, True)])]
    p = _run(BO, "bore-P3", _geom(fs) | {"centroid_mm": [0.0, 0.0, 25.0]}, kit)
    assert not p.ok and any("圆柱销座碰到支承" in w for w in p.why)


# ---------------------------------------------------------------- 不适合压板夹具
def _sheet(t, holes=()):
    from tests.test_fixture_flat4_0260 import _block
    g = _block(L=100.0, W=50.0, H=t, holes=list(holes))
    for f in g["faces"]:
        if f["surface"] == "cylinder":
            f["area_mm2"] = 2 * math.pi * f["radius_mm"] * t
    return g


def test_only_thin_sheets_without_any_round_hole_are_unsuited():
    t = I.rules()
    assert I.unsuited(_sheet(4.0), t) and not I.unsuited(_sheet(8.0), t) and not I.unsuited(_sheet(4.0, [(0.0, 0.0, 5.0)]), t)
    g = _sheet(4.0, [(0.0, 0.0, 5.0)])
    f = next(f for f in g["faces"] if f["surface"] == "cylinder")
    f["area_mm2"] /= 2                                      # 长圆孔的半圆头不算圆孔
    assert I.unsuited(g, t)
    g["faces"].append({**f, "index": len(g["faces"])})      # 拆成两半的整圆孔算
    assert not I.unsuited(g, t)
    del f["bbox_mm"]
    assert not I.unsuited(g, t)                             # 分不清的按有孔算
