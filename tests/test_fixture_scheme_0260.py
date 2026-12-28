"""ADR-0260 S5：方案族模板直接放件（engine/fixture/scheme.py）与 V 形块两侧凸缘装族（v_block_side_flange）。不联网、不需要 FreeCAD。

V 形块手算对照题（缝纫机下轴中段 Ø12；底板诺瑞勒 01126，M12、孔距 50；M12 内六角螺钉头径 18、头高 12）：
- R2：v = ceil5(12) = 15，Dmin 12 ≥ 7.5；让空槽 0.2 × 15 = 3
- R3：Dcb = 18 + 2 = 20；k·25 − 10 ≥ (15 + 12)/2 = 13.5 → k ≥ 1（k = 1 时 15 ≥ 13.5）；tf = ceil5(max(12.5 + 6, 10)) = 20；
  k = 2 时 W = ceil5(100 + 48) = 150；V 脊半宽 13.5
- R4：不给轴线下限 tg = 20，H = 27.5，轴线离底面 20 + 12/√2 = 28.485，接触线离底面 20 + 12/(2√2) = 24.243；
  轴线下限 33 时 tg = ceil5(max(20, 33 − 8.485)) = 25，H = 32.5，轴线 33.485
- R5：L = ceil5(48) = 50
90° V 托直径 D 的接触点：离轴线 D/2，在轴线下方 45°，即 (y ∓ D/(2√2), z − D/(2√2))，法向 (0, ±1/√2, 1/√2)；D = 12 时偏 4.2426

下轴（零件坐标，轴线 y = −52.01、z = 0 沿 +x）的回转剖面（各段外圆面都有一条整圆棱）：
x 20–30 Ø12、30–40 齿轮（没有整圈外圆面，按外包截面）、40–296 Ø12、296–299 Ø44、299–313 Ø42、313–316 Ø44、316–322 Ø12。
下轴放件：Ø12 段长 256，两块 V（长 50）相距 n·50，n = floor((256 − 50 − 2 × 3)/50) = 4 → 200；
槽底 20 时轴线 28.485，挡块顶丝最低 32，落在 x = 20 或 322 的 Ø12 端面上离轴线 3.515，离边 2.485 < 余量 3，不行；
槽底 25 时轴线 33.485，顶丝高 32 离轴线 1.485，离边 4.515 ≥ 3 → 放下；齿顶 Ø44.8 最低处离底板 33.485 − 22.4 = 11.085。
压板压外圆顶：高 33.485 + 6 = 39.485。

FTC-11（Ø63 × 3 的盘，中心孔 Ø32 通孔长 1.5）：端面环带 r 16–31.5，支承圆 r = 23.75；
对面平面（z 0.425）比外缘凸起（外包顶 1.4945）低：压在它外侧 r 28.56–31.5 的环带中间 30.03；
端面离底板 = 库里最矮的平面支承钉 02040-110 的高 10，定位板厚 10 − 2 = 8；销伸进孔 min(8, 0.67 × 1.5) = 1.005，
销接触点高 10 + 1.005/2 = 10.5025。
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine.fixture import assemble as A
from engine.fixture import family as FM
from engine.fixture import matrices as M
from engine.fixture import scheme as S
from engine.fixture import topology as T
from engine.result import FAIL, PASS, UNKNOWN, WARN
from tests.test_schema import _validator
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parent.parent
S45 = math.sqrt(0.5)
PIN_PLATE = {"margin_mm": 15, "gap_mm": 2, "engage_ratio": 0.67, "engage_max_mm": 8}


@pytest.fixture(scope="module")
def lib():
    plates, comps = J.real_library()
    return plates, comps


def _geom(name):
    g = json.loads((ROOT / "examples/fixtures/parts" / f"{name}_geometry.json").read_text(encoding="utf-8"))
    return g, T.recognize(g)


@pytest.fixture(scope="module")
def shaft(lib):
    plates, comps = lib
    g, rec = _geom("wq_lowershaft")
    return g, S.run("shaft-V", g, rec, plates, {k: 4 for k in comps}, comps, {}, 3.0, PIN_PLATE)


@pytest.fixture(scope="module")
def disc(lib):
    plates, comps = lib
    g, rec = _geom("nist_ftc_11")
    return g, S.run("disc-H", g, rec, plates, {k: 4 for k in comps}, comps, {}, 3.0, PIN_PLATE)


# ---------------------------------------------------------------- 族 v_block_side_flange
def test_side_flange_v_block_hand_calc(lib):
    plate = next(p for p in lib[0] if p["id"].endswith("01126-21240060"))
    m, d = FM.v_block_side_flange(12.0, 12.0, plate, 2)
    c = m.comp
    assert c is not None and c["status"] == "design"
    assert not list(_validator("component.schema.json").iter_errors(c))
    p = {k: v["value"] for k, v in c["params"].items()}
    assert p["element_kind"] == "v_block" and p["v_angle_deg"] == 90.0 and p["v_width_mm"] == 15.0
    assert (p["length_mm"], p["width_mm"], p["height_mm"]) == (50.0, 150.0, 27.5)
    assert (d.v, d.k, d.tf, d.tg, d.ridge_half) == (15.0, 2, 20.0, 20.0, 13.5)
    assert d.axis_height(12.0) == pytest.approx(28.485, abs=1e-3)
    assert "接触线离底面 24.24" in c["note"] and "让空槽宽 3" in c["note"]
    assert c["ports"][0]["spec"]["positions_mm"] == [[0.0, 0.0], [0.0, 100.0]]
    assert c["ports"][0]["frame"]["origin_mm"] == [0.0, -50.0, 0.0]
    for k, r in (("v_angle_deg", "R1"), ("v_width_mm", "R2"), ("width_mm", "R3"), ("height_mm", "R4"), ("length_mm", "R5"),
                 ("material", "R6")):
        assert f"v_block_side_flange {r}" in c["params"][k]["source"]["note"]
    assert FM.v_flange_k_min(15.0, 12, 50.0) == 1
    _, d1 = FM.v_block_side_flange(12.0, 12.0, plate)                    # 不给 k 取最小 1
    assert d1.k == 1 and d1.W == 100.0
    m33, d33 = FM.v_block_side_flange(12.0, 12.0, plate, 2, 33.0)        # 轴线下限 33 → 槽底 25
    assert (d33.tg, d33.H) == (25.0, 32.5) and d33.axis_height(12.0) == pytest.approx(33.485, abs=1e-3)
    assert m33.comp["id"] != c["id"]
    assert FM.v_block(12.0, 12.0, plate).comp is None                     # 原族照旧不生成（√2 × 沉孔径）


def test_side_flange_refusals(lib):
    plate = next(p for p in lib[0] if p["id"].endswith("01126-21240060"))
    assert "让空槽" in FM.v_block_side_flange(6.0, 15.0, plate)[0].why  # 6 < 15/2
    assert "沉孔会切进 V 脊" in FM.v_block_side_flange(12.0, 12.0, plate, 0)[0].why
    assert FM.v_block_side_flange(20.0, 12.0, plate)[0].comp is None


# ---------------------------------------------------------------- 几何
def test_frame_is_a_rotation():
    m = S._frame((0.0, 0.0, -1.0), 2, -1.0)
    assert S._rot(m, (0, 0, -1)) == (0.0, 0.0, -1.0)
    m = S._frame((0.0, -1.0, 0.0), 0, 1.0)
    assert S._rot(m, (0, -1, 0)) == (1.0, 0.0, 0.0)
    det = (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
           + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    assert det == 1                                                          # 不镜像
    assert S._frame((0.6, 0.8, 0.0), 0, 1.0) is None


def test_lowershaft_profile():
    g, _ = _geom("wq_lowershaft")
    sl = S.slabs(g, (20.0, -52.00997877807, 0.0), (1.0, 0.0, 0.0))
    got = [(round(a, 3), round(b, 3), r) for a, b, r in sl]
    assert got == [(20.0, 30.0, 6.0), (30.0, 40.0, None), (40.0, 296.0, 6.0), (296.0, 299.0, 22.0), (299.0, 313.0, 21.0),
                   (313.0, 316.0, 22.0), (316.0, 322.0, 6.0)]


def test_v_contacts_hand_calc():
    rows = S.v_contacts("V", 10.0, 0.0, 28.485, 12.0)
    r = 6 * S45
    assert [x.contact for x in rows] == ["short_v", "short_v"] and all(x.in_rank for x in rows)
    assert rows[0].point == pytest.approx((10.0, -r, 28.485 - r)) and rows[0].normal == pytest.approx((0.0, S45, S45))
    assert rows[1].point == pytest.approx((10.0, r, 28.485 - r)) and rows[1].normal == pytest.approx((0.0, -S45, S45))
    for x in rows:                                                          # 接触点离轴线 D/2，法向指向轴线
        v = (0.0, x.point[1], x.point[2] - 28.485)
        assert math.hypot(*v) == pytest.approx(6.0)
        assert all(abs(-v[k] / 6.0 - x.normal[k]) < 1e-9 for k in range(3))


def test_clash_detection():
    pl = A.Plate("p", 600, 400, 50, {}, -275, -175, 50, 50, 12, 8)
    a = S.Piece("a", "A", "v_block", "locate", ((1, 1),), (0, 0, 0), 0, (A.Box((0, 0, 0), (10, 10, 10)),), "a", False)
    b = S.Piece("b", "B", "stop", "locate", ((2, 1),), (0, 0, 0), 0, (A.Box((10, 0, 0), (20, 10, 10)),), "b", False)
    assert S._clash_pairs([a, b], [], pl) == []                             # 只贴着不算碰
    c = S.Piece("c", "C", "stop", "locate", ((1, 1),), (0, 0, 0), 0, (A.Box((30, 0, 0), (40, 10, 10)),), "c", False)
    assert "同一个底板孔" in S._clash_pairs([a, c], [], pl)[0]
    part = [(A.Box((5, 5, 5), (50, 50, 50)), (0.0, 1.0, None))]
    hit = S._clash_pairs([a], part, pl)
    assert len(hit) == 1 and "零件" in hit[0]
    assert S._clash_pairs([a], part, pl, lambda p, k, seg: True) == []      # 按几何保证的接触不按包络查
    far = S.Piece("far", "F", "stop", "locate", (), (0, 0, 0), 0, (A.Box((290, 0, 0), (310, 10, 10)),), "f", False)
    assert "伸出底板" in S._clash_pairs([far], [], pl)[0]


# ---------------------------------------------------------------- 下轴（shaft-V）
def test_lowershaft_placement(shaft):
    _g, (p, _loc) = shaft
    assert p.ok and p.plate.endswith("01126-21240060") and p.part_segs and p.clashes == []   # 最终复核算过、没碰
    names = [x.name for x in p.pieces]
    assert names[:3] == ["V1", "V2", "端面挡块"]
    v1, v2, stop = p.pieces[:3]
    assert v1.comp_id == v2.comp_id and "vbf-m12-v15-50x150x32.5" in v1.comp_id and v1.made
    assert v2.origin[0] - v1.origin[0] == pytest.approx(200.0)               # n = 4 个孔距
    assert stop.comp_id.endswith("03083-12050") and not stop.made
    (y, za) = p.axis[0][1:]
    assert za == pytest.approx(25 + 12 / math.sqrt(2))                       # 槽底 25
    assert v1.origin[1] == pytest.approx(y)                                  # V 轴线在孔排上
    # 齿轮最低处离底板 11.085，零件不碰底板
    assert min(b.lo[2] for b in p.part_boxes) == pytest.approx(za - 22.4, abs=1e-6)
    # 两块 V 的脊都落在 Ø12 段（x 40–296）里、两端各留 3
    off = p.offset[0]
    assert v1.origin[0] - 25 >= 40 + off + 3 - 1e-9 and v2.origin[0] + 25 <= 296 + off - 3 + 1e-9
    rows = {r.name: r for r in p.system.rows}
    st = rows["端面挡块"]
    assert st.contact == "point" and abs(st.point[2] - za) == pytest.approx(1.485, abs=1e-3)
    assert abs(abs(st.point[0] - off) - 20) < 1e-6 or abs(abs(st.point[0] - off) - 322) < 1e-6    # 顶在轴的一头的端面
    for q in (1, 2):
        cl = rows[f"压板{q}"]
        assert cl.role == "clamp" and cl.contact == "clamp_point" and not cl.in_rank
        assert cl.point[2] == pytest.approx(za + 6.0) and cl.normal == (0.0, 0.0, -1.0)
        assert cl.point[0] == pytest.approx(p.pieces[q - 1].origin[0])      # 正对 V 块中间
    assert sorted(r.contact for r in p.system.rows if r.in_rank) == ["point", "short_v", "short_v", "short_v", "short_v"]


def test_lowershaft_no_clash_recheck(shaft):
    """独立复核：元件包络两两、元件与零件剖面盒都不相交（只有 V 脊和 Ø12 段除外）"""
    _g, (p, _) = shaft
    import itertools
    for a, b in itertools.combinations(p.pieces, 2):
        if a.group != b.group:
            assert not any(A._overlap(x, y) for x in a.boxes for y in b.boxes), (a.name, b.name)
    supported = [b for b in p.part_boxes if b.hi[0] - b.lo[0] > 200]        # Ø12 长段
    assert len(supported) == 1
    for x in p.pieces:
        for k, bx in enumerate(x.boxes):
            for pb in p.part_boxes:
                if x.kind == "v_block" and k == 0 and pb is supported[0]:
                    continue
                assert not A._overlap(bx, pb), (x.name, k)
    # 把 V1 挪到齿轮下面就碰
    gear = next(b for b in p.part_boxes if b.lo[2] < p.axis[0][2] - 20)
    v = p.pieces[0]
    dx = (gear.lo[0] + gear.hi[0]) / 2 - v.origin[0]
    moved = S.Piece("V1", v.comp_id, v.kind, v.role, (), v.origin, 0,
                    tuple(A.Box((b.lo[0] + dx, *b.lo[1:]), (b.hi[0] + dx, *b.hi[1:])) for b in v.boxes), "V1", True)
    assert any("零件" in t for t in S._clash_pairs([moved], [(gear, (30.0, 40.0, None))], A.plate_info(
        next(pp for pp in J.real_library()[0] if pp["id"] == p.plate))))


def test_lowershaft_locating_rank_5_with_exemption(shaft):
    _g, (p, loc) = shaft
    assert loc.result.status == PASS and loc.rank == 5 and loc.count == 5
    assert len(loc.free) == 1 and loc.free[0].w != (0.0, 0.0, 0.0)         # 剩下的正是绕轴线转动
    fam = M.scheme_family("shaft-V")
    no = M.locating(p.system)                                               # 不给方案族：少一个自由度判不行
    assert no.result.status == FAIL and no.rank == 5
    angle = M.locating(p.system, fam, *p.axis, needs_angle=True)           # 工序要角向位置：不再豁免
    assert angle.result.status == FAIL
    assert M.locating(p.system, fam).result.status == UNKNOWN              # 没给轴线判不了


def test_lowershaft_items_and_bom(shaft):
    _g, (p, _) = shaft
    assert p.items["装得上"].status == WARN                                # 有自研件要做
    assert p.items["夹得住"].status == UNKNOWN and "切削载荷" in p.items["夹得住"].findings[0].message
    src = {}
    for r in p.bom_lines:
        src.setdefault(r["source"], set()).add(r["id"])
    made = src["要做（自研设计件）"]
    assert any("vbf-m12" in c for c in made) and any("csh-m12" in c for c in made)
    assert any(c.endswith("03083-12050") for c in src["库存现有"])
    assert sum(r["count"] for r in p.bom_lines if "vbf-m12" in r["id"]) == 2
    links = {(lk.how, lk.where) for lk in p.system.links}
    assert any(h == "bolt" for h, _ in links) and any(h == "stack" for h, _ in links)


# ---------------------------------------------------------------- FTC-11（disc-H）
def test_ftc11_placement(disc):
    _g, (p, loc) = disc
    assert p.ok and not p.clashes
    rows = {r.name: r for r in p.system.rows}
    X, Y, zb = p.axis[0]
    assert zb == 10.0
    for k in (1, 2, 3):
        r = rows[f"支承{k}"]
        assert r.contact == "point" and r.normal == (0.0, 0.0, 1.0) and r.point[2] == 10.0
        assert math.hypot(r.point[0] - X, r.point[1] - Y) == pytest.approx(23.75)
    for k in (1, 2):
        r = rows[f"定心销-{k}"]
        assert r.contact == "short_pin" and not r.unilateral and r.point == pytest.approx((X, Y, 10.5025))
    for k in (1, 2):
        r = rows[f"压板{k}"]
        assert not r.in_rank and math.hypot(r.point[0] - X, r.point[1] - Y) == pytest.approx(30.0, abs=0.01)     # 凸台中心：伸出量圆整到 45（ADR-0260 S14）
        assert r.point[2] == pytest.approx(10 + 1.5 + 1.4945, abs=1e-3)
    board = next(x for x in p.pieces if x.role == "board")
    assert board.z_range() == (0.0, 8.0) and len(board.holes) >= 2
    pin = next(x for x in p.pieces if x.role == "pin")
    assert pin.made and pin.comp_id == "MADE-CENTER-PIN-D32"                # 库里没有 Ø32 的定位销
    assert p.missing and "缺件" in p.missing[0] and "Ø32" in p.missing[0]
    assert p.items["库里的件够不够拼"].status == WARN
    assert loc.result.status == PASS and loc.rank == 5
    assert M.locating(p.system).result.status == FAIL


def test_ftc11_picks_library_pin_when_it_fits(lib):
    """库里有头径等于孔径的圆柱定位销就用它（假设孔是 Ø25：02020-x25 头径 25）"""
    plates, comps = lib
    g, rec = _geom("nist_ftc_11")
    g = json.loads(json.dumps(g))
    g["faces"][0]["radius_mm"] = 12.5                                     # 开在端面上那段孔壁改成 Ø25
    p, _loc = S.run("disc-H", g, rec, plates, {k: 4 for k in comps}, comps, {}, 3.0, PIN_PLATE)
    assert p.ok and not p.missing
    pin = next(x for x in p.pieces if x.role == "pin")
    assert not pin.made and pin.comp_id.rsplit(".", 1)[-1] in {"02020-225", "02020-325"}


def test_unknown_family_and_no_candidate(lib):
    plates, comps = lib
    g, rec = _geom("nist_ftc_11")
    with pytest.raises(ValueError):
        S.run("box-P", g, rec, plates, {}, comps, {}, 3.0, PIN_PLATE)
    p, loc = S.run("shaft-V", g, rec, plates, {}, comps, {}, 3.0, PIN_PLATE)   # 盘没有长外圆
    assert not p.ok and loc is None and p.items["装得上"].status == UNKNOWN


def test_to_run_fields(shaft):
    _g, (p, loc) = shaft
    d = S.to_run(p, loc, "库")
    assert d["assembly"]["status"] == "ok" and d["items"]["装得上"]["status"] == WARN
    assert d["system"]["locating"]["rank"] == 5 and d["system"]["family"] == "shaft-V"
    assert d["bom_lines"] and d["scheme"]["pieces"][0]["z_range"] == [0.0, 32.5]
    json.dumps(d)


def test_auto_records_use_scheme():
    for name, fam in (("wq_lowershaft", "cradle-HH"), ("nist_ftc_11", "disc-H")):
        d = json.loads((ROOT / ("tests/fixtures/before_s24/auto" if name == "nist_ftc_11" else "examples/fixtures/auto") / f"{name}_auto.json").read_text(encoding="utf-8"))
        assert d["auto"]["scheme_family"] == fam and set(d["auto"]["scheme_used"]) == set(d["runs"]) >= {"real"}      # S23 换路后的下轴只用真件库算过
        for run in d["runs"].values():
            assert run["assembly"]["status"] == "ok" and run["items"]["装得上"]["status"] in (PASS, WARN)
            assert run["system"]["locating"]["status"] == PASS and run["system"]["locating"]["rank"] == 5


def test_ftc11_no_clash_recheck(disc):
    """独立复核 FTC-11：最终件两两不碰（同组除外）、和零件剖面盒不碰（定心销除外），run 里的 clashes 为空且确实算过"""
    import itertools
    _g, (p, _) = disc
    assert p.part_segs and p.clashes == []
    for a, b in itertools.combinations(p.pieces, 2):
        if a.group != b.group:
            assert not any(A._overlap(x, y) for x in a.boxes for y in b.boxes), (a.name, b.name)
    for x in p.pieces:
        for k, bx in enumerate(x.boxes):
            if k in x.part_free:
                continue
            assert not any(A._overlap(bx, pb) for pb in p.part_boxes), (x.name, k)


def test_moved_piece_onto_part_is_reported(disc, lib):
    """反例：把压板往下挪进零件、把定位板抬到零件里，最终复核一定报碰（run 里的复核用的是同一个函数）"""
    _g, (p, _) = disc
    pl = A.plate_info(next(x for x in lib[0] if x["id"] == p.plate))

    def moved(piece, dz):
        return S.Piece(piece.name, piece.comp_id, piece.kind, piece.role, piece.holes, piece.origin, piece.rot,
                       tuple(A.Box((b.lo[0], b.lo[1], b.lo[2] + dz), (b.hi[0], b.hi[1], b.hi[2] + dz)) for b in piece.boxes),
                       piece.group, piece.made)
    strap = next(x for x in p.pieces if x.name == "压板1")
    board = next(x for x in p.pieces if x.role == "board")
    assert not S._clash_pairs([strap], p.part_segs, pl)
    assert any("压板1 和零件" in t for t in S._clash_pairs([moved(strap, -2.0)], p.part_segs, pl))
    assert any("定位板 和零件" in t for t in S._clash_pairs([moved(board, 3.0)], p.part_segs, pl))


def test_ftc11_press_points_checked(disc):
    _g, (p, _) = disc
    assert any("前提（已核）" in t and "回转盘" in t for t in p.notes)
    assert any("压点在支承圆外" in t and "悬臂约 6.28" in t and "外缘厚 1.5" in t for t in p.steps)
    assert "悬臂约 6.28" in p.items["变形可接受"].findings[0].message
    assert any("settings pin_plate" in t for t in p.steps)
    assert "名义相等，配合出图定" in p.by_geometry[0]
    g, _rec = _geom("nist_ftc_11")
    m = S._frame((0.0, 0.0, -1.0), 2, -1.0)
    hole = next(f for f in _rec["features"] if f["id"] == "hole1")
    assert S._non_revolved_above(g, m, hole, -1.5) == []                  # 端面以上全是回转面
    g2 = json.loads(json.dumps(g))
    g2["faces"][4] = {**g2["faces"][4], "center": [10.0, 0.0, 1.0]}        # 外缘圆环面挪离轴线：不再是回转面
    assert S._non_revolved_above(g2, m, hole, -1.5) == ["F4"]


def test_ftc11_refuses_non_revolved_rim(lib):
    plates, comps = lib
    g, rec = _geom("nist_ftc_11")
    g = json.loads(json.dumps(g))
    g["faces"][4] = {**g["faces"][4], "center": [10.0, 0.0, 1.0]}
    p, loc = S.run("disc-H", g, rec, plates, {k: 4 for k in comps}, comps, {}, 3.0, PIN_PLATE)
    assert not p.ok and loc is None and any("不绕孔轴线回转" in t for t in p.why)


def test_ftc11_pin_diameter_from_datum_side_bore(lib):
    """定心销直径取开在端面上的那段孔壁（不取识别结果里的最小直径）"""
    plates, comps = lib
    g, rec = _geom("nist_ftc_11")
    rec = json.loads(json.dumps(rec))
    for f in rec["features"]:
        if f["id"] == "hole1":
            f["diameters_mm"] = [10.0, 32.0]                               # 识别结果里另有一段小直径：不能拿它当销径
    p, _ = S.run("disc-H", g, rec, plates, {k: 4 for k in comps}, comps, {}, 3.0, PIN_PLATE)
    assert p.ok and next(x for x in p.pieces if x.role == "pin").comp_id == "MADE-CENTER-PIN-D32"
