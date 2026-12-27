"""ADR-0260 S19：大平面四点等高支承、压板正对支承；靠辅助支承才夹得住的不再算过关。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import flat4 as F4
from engine.fixture import scheme as S
from tests.test_fixture_endcyl_0260 import _geom, _ring, kit  # noqa: F401
from tools.fixture_m1 import auto_plan as AU
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import intake as I
from tools.fixture_m1 import sheet as SH

ROOT = Path(__file__).resolve().parents[1]


def _block(L=120.0, W=70.0, H=40.0, holes=()):
    """平放的块；holes：[(x, y, r)] 竖直通孔"""
    a, b = L / 2, W / 2
    pl = lambda n, o, hs=(): {"surface": "plane", "normal": list(n), "point": list(o[0]), "center": list(o[0]), "outline": [list(p) for p in o], "holes": list(hs),
                              "area_mm2": math.dist(o[0], o[1]) * math.dist(o[1], o[2]) - sum(math.pi * r * r for _x, _y, r in holes if n[2])}
    top = [(-a, -b, H), (a, -b, H), (a, b, H), (-a, b, H)]
    bot = [(-a, -b, 0.0), (-a, b, 0.0), (a, b, 0.0), (a, -b, 0.0)]
    fs = [pl((0, 0, 1), top, [_ring(r, H, False, c=(x, y)) for x, y, r in holes]), pl((0, 0, -1), bot, [_ring(r, 0.0, True, c=(x, y)) for x, y, r in holes])]
    for n, p, q in (((0, -1, 0), bot[0], bot[3]), ((1, 0, 0), bot[3], bot[2]), ((0, 1, 0), bot[2], bot[1]), ((-1, 0, 0), bot[1], bot[0])):
        fs.append(pl(n, [p, q, (q[0], q[1], H), (p[0], p[1], H)]))
    fs += [{"surface": "cylinder", "axis_point": [x, y, 0.0], "axis_dir": [0, 0, 1], "radius_mm": r, "inner": True, "center": [x, y, H / 2], "area_mm2": 2 * math.pi * r * H,
            "bbox_mm": [[x - r, y - r, 0.0], [x + r, y + r, H]]} for x, y, r in holes]
    return _geom(fs) | {"centroid_mm": [0.0, 0.0, H / 2]}


def _down(g):
    return next(v for v in F4.views(g) if v.geom["faces"][v.ends[0].faces[0]]["normal"] == [0, 0, -1])


# ---------------------------------------------------------------- 压紧点
def test_four_points_sit_near_the_corners_and_keep_off_the_edges():
    v = _down(_block())
    pts = F4.press_points(v, 0.0, 15.0)
    assert sorted((round(abs(p[0]), 6), round(abs(p[1]), 6)) for p in pts) == [(20.0, 45.0)] * 4 or sorted((round(abs(p[0]), 6), round(abs(p[1]), 6)) for p in pts) == [(45.0, 20.0)] * 4
    assert len({(p[0] > 0, p[1] > 0) for p in pts}) == 4 and all(p[2] == 40.0 for p in pts)


def test_a_corner_hole_pushes_the_point_away_and_hollow_corners_give_nothing():
    v = _down(_block(holes=[(45.0, 20.0, 5.0)]))
    pts, hole = F4.press_points(v, 0.0, 15.0), None
    c = v.geom["faces"][-1]["axis_point"]
    hole = S._rot(v.m, c)[:2]
    assert all(math.dist(p[:2], hole) >= 5.0 + 15.0 - EC.CHORD_MM for p in pts)
    assert F4.press_points(_down(_block(L=60.0, W=25.0)), 0.0, 15.0) is None                 # 太窄，支承钉放不下
    fs = _block()["faces"]
    fs.append({"surface": "other", "center": [0, 0, 20], "area_mm2": 1.0, "bbox_mm": [[-60, -35, 10], [60, 35, 30]]})
    assert F4.press_points(_down(_geom(fs)), 0.0, 15.0) is None                              # 查不清的面按空腔算


# ---------------------------------------------------------------- 摆件
@pytest.fixture(scope="module")
def placed(kit):  # noqa: F811
    rp, stock, comps, cands = kit
    g = _block()
    m16 = [p for p in DR.first_plates(g, rp) if F._plate_thread(p)[2] == 16]
    return g, F4.place("flat4-321", g, m16, comps, stock, cands, series=True), kit


def test_clamps_stand_over_equal_supports_without_auxiliary_ones(placed):
    _g, p, _k = placed
    assert p.ok, p.why
    rows = p.system.rows
    sup = [r.point for r in rows if r.role == "support"]
    cl = [r.point for r in rows if r.role == "clamp"]
    assert len(sup) == 4 and len(cl) == 4 and len({round(s[2], 6) for s in sup}) == 1
    assert all(min(math.dist(c[:2], s[:2]) for s in sup) < 1e-6 for c in cl)
    assert sum(r.role == "locate" for r in rows) == 3 and not any(r.role == "aux" for r in rows)
    assert not p.clashes and not EC.floating(p) and any("磨到等高" in s for s in p.steps) and any("要人确认" in n for n in p.notes)
    box = p.part_boxes[0]
    for r in rows:                                          # 挡块真的碰在零件侧面上
        if r.role == "locate":
            ax = 0 if abs(r.normal[0]) > 0.5 else 1
            assert min(abs(r.point[ax] - box.lo[ax]), abs(r.point[ax] - box.hi[ax])) < 1e-6 and box.lo[2] < r.point[2] < box.hi[2]


def test_pieces_do_not_touch_the_part_except_at_contacts(placed):
    _g, p, _k = placed
    b = p.part_boxes[0]
    for q in p.pieces:
        for x in q.boxes:
            deep = min(min(x.hi[k], b.hi[k]) - max(x.lo[k], b.lo[k]) for k in range(3))
            assert deep < 0.01, q.name


def test_old_geometry_is_left_alone(kit):  # noqa: F811
    rp, stock, comps, cands = kit
    g = _block(holes=[(0.0, 0.0, 10.0)])
    del g["faces"][-1]["bbox_mm"]
    p = F4.place("flat4-321", g, DR.first_plates(g, rp), comps, stock, cands)
    assert not p.ok and p.why == [EC.NEED]


def test_part_that_would_tip_over_is_refused(kit):  # noqa: F811
    """重心在四个支承外面，一放就翻：不出方案；没有重心数据的也不出"""
    rp, stock, comps, cands = kit
    g = _block() | {"centroid_mm": [58.0, 0.0, 30.0]}
    v = _down(g)
    pts = F4.press_points(v, 0.0, 15.0)
    assert not F4.steady(v, pts) and F4.steady(_down(_block()), pts)
    m16 = [p for p in DR.first_plates(g, rp) if F._plate_thread(p)[2] == 16]
    p = F4.place("flat4-321", g, m16, comps, stock, cands, series=True)
    assert not p.ok and any("会翻" in w for w in p.why)
    del g["centroid_mm"]
    p = F4.place("flat4-321", g, m16, comps, stock, cands, series=True)
    assert p.why == [F4.NO_COG]


def test_supports_leave_room_for_a_spanner(placed):
    _g, p, _k = placed
    sup = [q for q in p.pieces if q.role == "support"]
    dia = max(b.hi[1] - b.lo[1] for b in sup[0].boxes)
    assert min(math.dist(a.origin[:2], b.origin[:2]) for i, a in enumerate(sup) for b in sup[i + 1:]) >= dia + 10.0 - 1e-6
    plate = p.plate_comp
    assert EP.rest_post(45.0, plate, slim=True).comp["params"]["contact_diameter_mm"]["value"] == 30.0
    m12 = next(q for q in DR.first_plates(_g, _k[0]) if F._plate_thread(q)[2] == 12)
    assert EP.rest_post(20.0, m12, slim=True).comp is None                                   # 20 不到 1.75 × 12


def test_split_bottom_counts_as_one_base():
    """底面中间一条通槽，两只脚同高：合起来是一个底面，四个支承分在两只脚上"""
    g = _block(L=200.0, W=100.0)
    b = next(f for f in g["faces"] if f["normal"] == [0, 0, -1])
    i = b["index"]
    a = {**b, "outline": [[-100, -50, 0.0], [-100, 50, 0.0], [-20, 50, 0.0], [-20, -50, 0.0]], "area_mm2": 8000.0}
    c = {**b, "index": len(g["faces"]), "outline": [[20, -50, 0.0], [20, 50, 0.0], [100, 50, 0.0], [100, -50, 0.0]], "point": [20, -50, 0.0], "area_mm2": 8000.0}
    g["faces"][i] = a
    g["faces"].append(c)
    v = next(v for v in F4.views(g) if i in v.ends[0].faces)
    assert set(v.ends[0].faces) == {i, c["index"]}
    pts = F4.press_points(v, 0.0, 15.0)
    long = 0 if max(abs(p[0]) for p in pts) > max(abs(p[1]) for p in pts) else 1
    assert min(p[long] for p in pts) < -60 and max(p[long] for p in pts) > 60


def test_turning_keeps_points_on_the_same_faces():
    v = _down(_block(L=120.0, W=70.0))
    w = F4.turned(v)
    for i in range(len(v.fb)):
        poly = w.poly(i)[0] if abs(w.up(i)) > 0.5 else None
        if poly:
            assert min(p[0] for p in poly) == pytest.approx(w.fb[i][0][0]) and max(p[1] for p in poly) == pytest.approx(w.fb[i][1][1])
    a, b = v.fb[1], w.fb[1]
    assert a[1][0] - a[0][0] == pytest.approx(b[1][1] - b[0][1]) and w.ends[0].z == v.ends[0].z


# ---------------------------------------------------------------- 不靠辅助支承
def test_lacking_always_gives_a_reason():
    """清单里写的是别的叫法（液压浮动辅助支承）也要说出缺什么，不许空着"""
    run = {"items": {"夹得住": {"findings": [["warn", "压点 P1 在支承点围成的范围外：正下方自动加辅助支承往上顶"]]}},
           "bom_lines": [{"id": "液压浮动辅助支承（目录件，型号待选）", "count": 1}], "assembly": {"columns": []}}
    assert I.floats(run) == 1 and "1 个辅助支承" in I.lacking({"runs": {"real": run}})["gaps"][0]["text"]


def _load(rid, name):
    return json.loads((ROOT / "examples/fixtures/intake" / rid / f"{name}.json").read_text(encoding="utf-8"))


def test_scheme_that_leans_on_auxiliary_supports_is_not_a_pass():
    """同一套方案，夹得住过关但要靠辅助支承：不算过关，写明缺什么"""
    auto, g = _load("pb_40", "auto"), _load("pb_40", "geometry")
    assert I._ok(auto, g)[0] and I.lacking(auto) == {}
    run = auto["runs"]["real"]
    run["items"]["夹得住"]["findings"].append(["warn", "压点 P1 在支承点围成的范围外：正下方自动加辅助支承往上顶"])
    run["bom_lines"].append({"id": "辅助支承（型号待选）", "count": 5, "note": "额定承载不够"})
    if not I.floats(run):                                   # 计数的那句话以 drilled.aux_count 认的为准
        pytest.fail("辅助支承没数出来")
    assert not I._ok(auto, g)[0] and "辅助支承" in I.lacking(auto)["gaps"][0]["text"]


def test_pb_40_is_buildable_now():
    rec, auto = _load("pb_40", "intake"), _load("pb_40", "auto")
    run = auto["runs"]["real"]
    assert rec["verdict"] == "passed" and "gaps" not in rec and not DR.run_aux(run) and not run["drill"]["bad"]
    assert run["scheme"]["family"] == "flat4-321" and AU.SB.summary(run, _load("pb_40", "geometry"))["s"] > 3.9312
    loc = run["system"]["locating"]
    assert loc["status"] == "warn" and not loc["free"] and "过定位" in loc["text"][0] and "精加工" in loc["text"][0]      # 四个支承定一个平面：精基准才可接受
    page = SH.build(rec, _load("pb_40", "case"), auto, {})
    assert "用这套以前先确认" in page and "加工平" in page and "正上方" in page and "还装不出来" not in page


def test_sheet_lists_how_far_each_clamp_is_from_a_support():
    old = {n: json.loads((ROOT / f"tests/fixtures/flange_before_s23/{n}.json").read_text(encoding="utf-8")) for n in ("auto", "intake", "case")}      # 法兰 S23 改用两销定位，会多一句“孔要确认”
    auto = old["auto"]
    gaps = SH.press_gaps(auto)
    assert gaps and all(v >= 0 for _, v in gaps) and SH.press_gaps({}) == [] and SH.base_condition(auto) == ""
    page = SH.build(old["intake"], old["case"], auto, {})
    assert "压板离支承多远" in page and "用这套以前先确认" not in page
