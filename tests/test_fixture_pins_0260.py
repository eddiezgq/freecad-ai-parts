"""ADR-0260 S21：一面两销的直接模板——两个销插孔，压板压低台阶、正对支承；三个支承不够才加。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine.fixture import assemble as A
from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import flat4 as F4
from engine.fixture import pins as PN
from tests.test_fixture_endcyl_0260 import _ring, kit  # noqa: F401
from tests.test_fixture_flat4_0260 import _block, _down
from tools.fixture_m1 import auto_plan as AU
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import intake as I
from tools.fixture_m1 import sheet as SH

ROOT = Path(__file__).resolve().parents[1]
HOLES = [(-80.0, 0.0, 6.0), (80.0, 0.0, 6.0), (0.0, 0.0, 6.0)]


def _part(holes=HOLES, H=30.0):
    g = _block(L=240.0, W=140.0, H=H, holes=holes)
    for f in g["faces"]:
        if f["surface"] == "cylinder":
            f["area_mm2"] = 2 * math.pi * f["radius_mm"] * (f["bbox_mm"][1][2] - f["bbox_mm"][0][2])
    return g


# ---------------------------------------------------------------- 孔
def test_farthest_pair_and_only_whole_holes_open_at_the_base():
    v = _down(_part())
    hs = PN.holes(v)
    assert len(hs) == 3 and {h.into for h in hs} == {8.0}
    a, b = PN.pairs(hs)[0]
    assert math.dist((a.x, a.y), (b.x, b.y)) == pytest.approx(160.0)
    g = _part()
    cyl = [f for f in g["faces"] if f["surface"] == "cylinder"]
    cyl[0]["bbox_mm"][0][2] = 10.0                          # 孔不从底面开起
    cyl[1]["area_mm2"] *= 0.5                               # 孔壁缺一半
    assert len(PN.holes(_down(g))) == 1


def test_split_hole_walls_count_together_and_big_holes_go_first():
    g = _part([(-80.0, 0.0, 3.0), (80.0, 0.0, 3.0), (-40.0, 30.0, 5.0), (40.0, 30.0, 5.0)])
    f = next(x for x in g["faces"] if x["surface"] == "cylinder")
    f["area_mm2"] /= 2
    g["faces"].append({**f, "index": len(g["faces"])})      # 一个孔拆成两半
    hs = PN.holes(_down(g))
    assert len(hs) == 4 and {h.d for h in PN.pairs(hs)[0]} == {10.0}      # 细孔离得远也排在后面


def test_thin_plate_through_hole_lets_the_pin_reach_the_top():
    assert {round(h.into, 3) for h in PN.holes(_down(_part(H=3.5)))} == {3.5}
    g = _part(H=3.5)
    top = next(f for f in g["faces"] if f["surface"] == "plane" and f["normal"] == [0, 0, 1])
    top["holes"] = []                                       # 上面封死：盲孔，太浅的不用
    assert not PN.holes(_down(g))


def test_far_small_circle_is_not_a_ring_around_the_point():
    """远处的小孔各点离轴线也差不多远，以前会被当成绕轴线的大圈（S18 起的错）"""
    far = [p[:2] for p in _ring(3.0, 0.0, True, c=(350.0, 0.0))]
    assert EC._around(far, (0.0, 0.0)) is None and EC._around(far, (350.0, 0.0)) == pytest.approx(3.0)


# ---------------------------------------------------------------- 支承、摆件
def test_layouts_hold_the_centre_of_gravity_and_keep_apart():
    cand = [(x, y, 40.0, 0) for x in (-100, -50, 0, 50, 100) for y in (-50, 0, 50)]
    for k in (3, 4, 6):
        got = PN.layouts(cand, k, (5.0, 0.0), 32.0)
        assert got and all(len(t) == k and PN._margin(t[:4], (5.0, 0.0)) >= 5.0 for t in got)
        assert all(math.dist(a[:2], b[:2]) >= 32.0 for t in got for i, a in enumerate(t) for b in t[i + 1:])
    assert not PN.layouts(cand, 3, (140.0, 0.0), 32.0)      # 重心在外面：一放就翻


@pytest.fixture(scope="module")
def placed(kit):  # noqa: F811
    rp, stock, comps, cands = kit
    g = _part()
    return g, PN.place("pins-P3", g, DR.first_plates(g, rp), comps, stock, cands, series=True), kit


def test_three_supports_two_pins_and_every_clamp_over_a_support(placed):
    _g, p, _k = placed
    assert p.ok, p.why
    rows = p.system.rows
    sup, cl = ([r.point for r in rows if r.role == q] for q in ("support", "clamp"))
    assert len(sup) == len(cl) == 3 and all(min(math.dist(c[:2], s[:2]) for s in sup) < 1e-6 for c in cl)
    loc = [r for r in rows if r.role == "locate"]
    assert [r.contact for r in loc] == ["short_pin", "short_pin", "diamond_pin"] and not any(r.unilateral for r in loc)
    a, b = loc[0].point, loc[2].point
    assert abs(sum((b[k] - a[k]) * loc[2].normal[k] for k in range(3))) < 1e-6       # 菱形销只管垂直于两孔连线的方向
    assert not p.clashes and not EC.floating(p) and not any("磨到等高" in s for s in p.steps) and any("精孔" in n for n in p.notes)
    box = p.part_boxes[0]
    for q in p.pieces:
        for x in q.boxes[:-1] if q.name.endswith("销座") else q.boxes:               # 销本来就在孔里
            assert min(min(x.hi[k], box.hi[k]) - max(x.lo[k], box.lo[k]) for k in range(3)) < 0.01, q.name


def test_seat_goes_into_the_locating_bore(placed):
    from tests.test_schema import _validator
    _g, p, k = placed
    seats = [c for c in p.designed.values() if c["params"]["element_kind"]["value"].startswith("locating_pin")]
    assert len(seats) == 2 and all(not list(_validator("component.schema.json").iter_errors(c)) and DR._bore(c) for c in seats)
    std = next(q for q in k[0] if not F.is_drilled(q))
    assert EP.pin_seat("round", 12.0, 8.0, 10.0, std)[0].comp is None and EP.pin_seat("round", 12.0, 8.0, 5.0, p.plate_comp)[0].comp is None


def test_no_holes_no_scheme(kit):  # noqa: F811
    rp, stock, comps, cands = kit
    g = _part([(0.0, 0.0, 6.0)])
    p = PN.place("pins-P3", g, DR.first_plates(g, rp), comps, stock, cands, series=True)
    assert not p.ok and "没有两个能插销的孔" in p.why[0]


def test_oversize_layouts_are_dropped_early(placed):
    _g, p, (_rp, _stock, comps, cands) = placed
    t = EC.Try()
    v = EC.moved(_down(_g), (0.0, 0.0, 10.0))
    plate = p.plate_comp
    pts = [(100.0, 0.0, 40.0, 0, (1.0, 0.0))]
    from engine.fixture import scheme as S
    pool = S._pool(comps, cands)
    args = (t, v, pts, pool, plate, A.plate_info(F.drilled_plate(1200, 600, plate).comp), {"force_need_n": None, "series": True})
    assert isinstance(EC._straps(*args), list) and EC._straps(*args, (250.0, 150.0)) == EC.ROOM


# ---------------------------------------------------------------- 毛坯底面、正式结果
def test_raw_base_keeps_only_three_supports(monkeypatch):
    seen = []

    def run(fid, *a, **k):
        seen.append(fid)
        raise KeyboardInterrupt
    monkeypatch.setattr(AU.S, "run", run)
    p = next(x for x in AU.corpus() if "ctc_05" in x)
    with AU.given(raw_base=True), pytest.raises(KeyboardInterrupt):
        I._template(p, "pins")
    ents = PN.table()["entries"]
    assert seen == ["pins-P3"] and [e["id"] for e in ents if not e["flat_base"]] == ["pins-P3"]


@pytest.mark.parametrize("part", ["nist_ctc_01", "nist_ctc_05"])
def test_two_big_parts_pass_now(part):
    auto = json.loads((ROOT / f"examples/fixtures/auto/{part}_auto.json").read_text(encoding="utf-8"))
    run, g = auto["runs"]["real"], json.loads((ROOT / auto["geometry"]).read_text(encoding="utf-8"))
    ok, x = I._ok(auto, g)
    assert ok and x["s"] > 3.9312 and run["scheme"]["family"] == "pins-P3" and run["system"]["locating"]["status"] == "pass"
    assert max(v for _, v in SH.press_gaps(auto)) == 0.0 and "精孔" in SH.base_condition(auto)
    assert sorted(h["use"] for h in run["drill"]["holes"] if h["bore_mm"]) == ["圆柱销座", "菱形销座"]
    assert F4.table()["entries"][0]["condition"] != SH.base_condition(auto)


# ---------------------------------------------------------------- 审查找出来的装错的情形
def _cyl(x, y, r, z0, z1, inner):
    return {"surface": "cylinder", "axis_point": [x, y, z0], "axis_dir": [0, 0, 1], "radius_mm": r, "inner": inner, "center": [x, y, (z0 + z1) / 2],
            "area_mm2": 2 * math.pi * r * (z1 - z0), "bbox_mm": [[x - r, y - r, z0], [x + r, y + r, z1]]}


def _disc(x, y, r, z, up):
    return {"surface": "plane", "normal": [0, 0, 1 if up else -1], "point": [x, y, z], "center": [x, y, z], "outline": [list(p) for p in _ring(r, z, up, c=(x, y))], "holes": [], "area_mm2": math.pi * r * r}


def _add(g, *fs):
    for f in fs:
        g["faces"].append({**f, "index": len(g["faces"])})
    return g


def test_ring_groove_with_a_boss_inside_is_not_a_hole():
    """环槽中间有凸台：销插不进去"""
    for z in (0.0, 1.0):                                    # 凸台齐平、缩进 1 mm
        g = _add(_part(), _cyl(-80.0, 0.0, 4.0, z, 10.0, False), _disc(-80.0, 0.0, 4.0, z, False))
        assert {h.x for h in PN.holes(_down(g))} & {80.0, -80.0} and len(PN.holes(_down(g))) == 2


def test_shallow_blind_hole_under_a_boss_is_not_through():
    """薄底板的盲孔，正上方有个大一圈的凸台：不许当通孔把销顶到底"""
    g = _part(H=4.0)
    top = next(f for f in g["faces"] if f["surface"] == "plane" and f["normal"] == [0, 0, 1])
    top["holes"] = [[list(p) for p in _ring(10.0, 4.0, False, c=(x, 0.0))] for x in (-80.0, 80.0, 0.0)]
    assert not PN.holes(_down(g))


def test_screw_counterbore_is_the_last_choice():
    g = _part([(-80.0, 0.0, 9.0), (80.0, 0.0, 9.0), (-30.0, 0.0, 5.0), (30.0, 0.0, 5.0)])
    for f in g["faces"]:
        if f["surface"] == "cylinder" and f["radius_mm"] == 9.0:
            f["bbox_mm"][1][2] = 12.0
            f["area_mm2"] = 2 * math.pi * 9.0 * 12.0
    _add(g, _cyl(-80.0, 0.0, 5.5, 12.0, 30.0, True), _cyl(80.0, 0.0, 5.5, 12.0, 30.0, True))
    assert {h.d for h in PN.pairs(PN.holes(_down(g)))[0]} == {10.0}


def test_four_corner_part_gets_four_supports(monkeypatch):
    """只有四个角能压、重心居中：三个围不住，要接着试四个"""
    seen = []

    class No:
        ok, why = False, ["压板伸得进来的压紧点围不住零件重心"]
    monkeypatch.setattr(AU.S, "run", lambda fid, *a, **k: seen.append(fid) or (No, None))
    I._template(next(x for x in AU.corpus() if "ctc_05" in x), "pins")
    assert list(dict.fromkeys(seen)) == ["pins-P3", "pins-P4", "pins-P6"]
