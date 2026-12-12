"""ADR-0222 C3：目录侧压器加按侧压点设计的转接板（族 connection_plate_side_clamp R7、R4）。不联网、不需要 FreeCAD。

测试目录侧压器 examples/fixtures/test_side_clamp_catalog.json（测试件，不是厂商数据）：外形 30 × 40 × 20，推压面高 2–16、宽 20，
行程 1–4，松开退到 0，标定夹紧力 4000 N（拧到 10 N·m），装法两颗 M6。底板孔系 M12、孔距 50，第一孔 (−275, −175)。

手算题：接触点 (37, 12, 30)，推的方向 −x（sgn = −1）。
- 前后：推压面目标 = 37 + 2.5 = 39.5；δ = (−(39.5 + 275) − 24) mod 50 = 11.5；前排到板前沿 2d + δ = 35.5；
  两排孔距 50；板长 = ceil5(max(30, 50 + 24 + 35.5)) = 110；a = 110 − 35.5 = 74.5
- 横向：k = 1 时 e = fmod(12 − 25 + 175, 50) = 12，50 < 40 + 20 + 24 不够；k = 2 时 fmod(137, 50) = 37 → −13，
  100 ≥ 40 + 20 + 26；元件 +y 在世界里是 −y，所以 e（元件坐标）= 13；板宽 = ceil5(100 + 26 + 48) = 175；c = 50 − 20 = 30
- 高度：最薄板 20（M12 沉孔 12.5 + 6 → 18.5 → 20），推压面 22–36，盖住 30；h = 36
- FA,近 = 4000×36/74.5×63/100 = 1217.72 N，FA,远 = 4000×36/74.5×37/100 = 715.17 N
- 防滑（钢底板）：0.1×((21500 − 1217.72) + (21500 − 715.17) + 2×21500) = 8406.71 N
- 弯曲：近 1217.72×17 = 20701，远 715.17×43 = 30752，取远：σ = 6×715.17×43/(28×20²) = 16.47 MPa
- 孔位（元件坐标）：前排 x = 55 − 35.5 = 19.5、后排 −30.5；两列 y = −13 ± 50"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from engine.fixture import assemble as A
from engine.fixture import decide as DC
from engine.fixture import family as FM
from engine.fixture import gap as G
from tests.test_fixture_side_clamp_0222 import PUSH_X, PUSH_Y, el, problem
from tests.test_schema import _validator

ROOT = Path(__file__).resolve().parents[1]
CAT = json.loads((ROOT / "examples" / "fixtures" / "test_side_clamp_catalog.json").read_text(encoding="utf-8"))
STEEL = el("base_plate", 600, 400, 50, material="steel")
BIG = el("base_plate", 800, 600, 50, material="steel")


def _ck(m):
    return {c.id: c for c in m.checks}


def test_catalog_test_part_is_valid_and_needs_an_adapter():
    assert not list(_validator("component.schema.json").iter_errors(CAT))
    assert "不是厂商数据" in CAT["vendor"]
    s = A._Search(A.plate_info(STEEL), problem([CAT], [PUSH_X]))
    a = A.search([STEEL], problem([CAT], [PUSH_X]))
    assert a.status == "stuck"                                   # 两颗 M6、孔距 30，直接装不上孔网
    assert s is not None


def test_hand_calculation_offset_layout_and_checks():
    m = FM.side_clamp_for_point(CAT, STEEL, (37.0, 12.0, 30.0), (-1.0, 0.0, 0.0))
    assert m.comp is not None and m.thickness_mm == 20.0
    p = m.comp["params"]
    assert p["length_mm"]["value"] == 110.0 and p["width_mm"]["value"] == 175.0
    assert p["push_face_height_range_mm"]["value"] == [22.0, 36.0]
    assert p["adapter_top_size_mm"]["value"] == [30.0, 40.0]
    assert sorted(map(tuple, p["adapter_holes_mm"]["value"])) == [(-30.5, -63.0), (-30.5, 37.0), (19.5, -63.0), (19.5, 37.0)]
    assert " R7：" in p["width_mm"]["source"]["note"]
    ck = _ck(m)
    near, far = 4000 * 36 / 74.5 * 63 / 100, 4000 * 36 / 74.5 * 37 / 100
    assert f"{near:.1f}" in ck["bolt_tension"].text and f"{far:.1f}" in ck["bolt_tension"].text
    assert f"{43000 + near:.1f}" in ck["bolt_tension"].text
    slip = 0.1 * ((21500 - near) + (21500 - far) + 2 * 21500)
    assert f"{slip:.1f}" in ck["plate_slip"].text
    sigma = 6 * far * 43 / (28 * 20 ** 2)
    assert abs(sigma - 16.47) < 0.01 and f"{sigma:.1f}" in ck["plate_bending"].text and "×43/" in ck["plate_bending"].text
    assert not list(_validator("component.schema.json").iter_errors(m.comp))


def test_zero_offset_is_the_old_layout():
    old = FM.side_clamp_on_plate(CAT, STEEL)
    new = FM.side_clamp_on_plate(CAT, STEEL, overhang_mm=0.0, lateral_mm=0.0)
    assert old.comp == new.comp
    fa = 4000 * 36 / (2 * (old.comp["params"]["length_mm"]["value"] - 24))
    assert "FA = F·h/(2·a)" in _ck(old)["bolt_tension"].text and f"{fa:.1f}" in _ck(old)["bolt_tension"].text


def test_plate_checks_lever_split_sums_and_symmetric_case():
    from engine.fixture.family import plate_checks
    sym = {c.id: c.text for c in plate_checks(d=12, force_n=4000, h_mm=36, a_mm=74.5, c_mm=30, t_mm=20, base_material="steel")}
    off = {c.id: c.text for c in plate_checks(d=12, force_n=4000, h_mm=36, a_mm=74.5, c_mm=30, t_mm=20, base_material="steel",
                                                e_mm=13, sy_mm=100)}
    fa = 4000 * 36 / (2 * 74.5)
    assert f"{0.1 * (2 * (21500 - fa) + 2 * 21500):.1f}" in sym["plate_slip"]
    assert f"{0.1 * (2 * (21500 - fa) + 2 * 21500):.1f}" in off["plate_slip"]   # 两颗的减量之和不变，防滑不变
    with pytest.raises(ValueError):
        plate_checks(d=12, force_n=4000, h_mm=36, a_mm=74.5, c_mm=30, t_mm=20, base_material="steel", e_mm=31, sy_mm=100)


def test_height_drives_thickness_or_refuses():
    hi = FM.side_clamp_for_point(CAT, STEEL, (37.0, 12.0, 39.5), (-1.0, 0.0, 0.0))
    assert hi.thickness_mm == 25.0 and hi.comp["params"]["push_face_height_range_mm"]["value"] == [27.0, 41.0]
    low = FM.side_clamp_for_point(CAT, STEEL, (37.0, 12.0, 19.0), (-1.0, 0.0, 0.0))
    assert low.comp is None and "低 3 mm" in low.why
    top = FM.side_clamp_for_point(CAT, STEEL, (37.0, 12.0, 60.0), (-1.0, 0.0, 0.0))
    assert top.comp is None and "25" in top.why


def test_offsets_out_of_range_are_refused():
    assert "R7" in FM.side_clamp_on_plate(CAT, STEEL, lateral_mm=30.0).why
    assert "R3" in FM.side_clamp_on_plate(CAT, STEEL, overhang_mm=50.0).why


@pytest.mark.parametrize("push", [(-1.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, -1.0, 0.0)])
def test_generated_piece_lands_on_the_point_in_the_search(push):
    """各个推的方向：按点生成的件在搜索里推压面正对接触点、推压距离 = 行程中点"""
    P = (37.0, 12.0, 30.0)
    m = FM.side_clamp_for_point(CAT, STEEL, P, push)
    prob = problem([m.comp], [])
    s = A._Search(A.plate_info(STEEL), prob)
    cols = s.columns_for_side_clamp("S", P, push, 0.0)
    mine = [c for c in cols if c.parts[-1].elem.comp_id == m.comp["id"]]
    assert mine, m.why
    assert any(c.reach == pytest.approx(2.5) for c in mine)
    c = next(c for c in mine if c.reach == pytest.approx(2.5))
    assert c.press == pytest.approx(P)


def test_envelope_is_plate_plus_catalog_and_front_layer_goes_to_tip():
    m = FM.side_clamp_for_point(CAT, STEEL, (37.0, 12.0, 30.0), (-1.0, 0.0, 0.0))
    e = A.elem_info(m.comp)
    assert e.adapter == (20.0, 30.0, 40.0)
    top = A.Placed(e, (0.0, 0.0, 0.0), 0)
    bx = top.box()
    plate, cat = A._push_body(top, bx, 0, 1.0, bx.hi[0])
    assert plate.hi[2] == 20.0 and plate.lo == bx.lo
    assert cat.lo[2] == 20.0 and cat.hi[2] == bx.hi[2] and cat.hi[0] - cat.lo[0] == 30.0 and cat.hi[1] - cat.lo[1] == 40.0
    cut = A._cut_front(plate, 0, 1.0, bx.hi[0], 3.0)
    assert cut.hi[0] == pytest.approx(bx.hi[0] - 3.0)
    assert A._cut_front(A.Box((0, 0, 0), (2, 1, 1)), 0, 1.0, 2.0, 3.0) is None
    plain = A.elem_info(CAT)
    assert plain.adapter is None


def test_route_order_and_plated_option():
    assert DC.ROUTES.index("目录件") < DC.ROUTES.index("目录件加转接板") < DC.ROUTES.index("自研")
    no = DC.plated("x", None, {}, [], "拼不上")
    assert not no.ok and no.route == "目录件加转接板"


def test_on_plates_generates_one_adapter_per_point_and_verifies():
    hi = [A.LocPoint(p.name, (*p.point[:2], 25.0), p.normal, p.slide_mm) for p in (PUSH_X, PUSH_Y)]   # 推压面最低 22 mm
    prob = problem([], hi)
    low, why, _ = G.on_plates([STEEL], problem([], [PUSH_X]), [PUSH_X], CAT, "测试")
    assert low is None and "低 2 mm" in why                        # 侧压点离底板 20 mm，最薄板推压面最低 22 mm
    a, text, made = G.on_plates([STEEL, BIG], prob, hi, CAT, "测试")     # 大底板先试（600 × 400 上 S2 的板伸出底板边）
    assert a is not None and a.status == "ok", text
    ids = {c["id"] for c in made}
    used = {c.parts[-1].elem.comp_id for c in a.columns if c.press is not None}
    assert used <= ids and len(used) == 2 and "各一块" in text
    assert sum("装卸间隙约 2.5 mm" in x for x in a.steps) == 2          # 推压距离取行程中点 2.5，松开退到 0
    opt = DC.plated(CAT["id"], a, {}, made, text)
    assert opt.ok and opt.new_pieces == 2 * sum(n for k, n in a.bom.items() if k in ids)


def test_catalog_side_clamps_skip_composites():
    m = FM.side_clamp_for_point(CAT, STEEL, (37.0, 12.0, 30.0), (-1.0, 0.0, 0.0))
    prob = problem([m.comp], [PUSH_X])
    got = G.catalog_side_clamps(prob, {CAT["id"]: CAT})
    assert list(got) == [CAT["id"]]


@pytest.mark.parametrize("push", [(1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, -1.0, 0.0)])
@pytest.mark.parametrize("width", [25.0, 32.5, 40.0])
def test_generated_holes_land_on_the_grid(push, width):
    """审查补：按点生成的板，四个孔反推到底板坐标都落在孔网上（两列孔距由 k 定，不在板里重算，免得差半个节距）"""
    c = json.loads(json.dumps(CAT))
    c["params"]["width_mm"]["value"] = width
    c["params"]["push_face_width_mm"]["value"] = min(20.0, width)
    pl = A.plate_info(STEEL)
    made = 0
    for x in range(-60, 60, 7):
        for y in range(-60, 60, 9):
            m = FM.side_clamp_for_point(c, STEEL, (float(x), float(y), 30.0), push)
            if m.comp is None:
                continue
            made += 1
            port = m.comp["ports"][0]
            o = port["frame"]["origin_mm"]
            L = m.comp["params"]["length_mm"]["value"]
            ex, ey = push[:2], (-push[1], push[0])
            face = (x - push[0] * 2.5, y - push[1] * 2.5)                  # 推压距离取行程中点 2.5
            cx, cy = face[0] - ex[0] * L / 2, face[1] - ex[1] * L / 2
            for px, py in port["spec"]["positions_mm"]:
                lx, ly = o[0] + px, o[1] + py
                wx, wy = cx + lx * ex[0] + ly * ey[0], cy + lx * ex[1] + ly * ey[1]
                assert (wx - pl.x0) / 50 == pytest.approx(round((wx - pl.x0) / 50), abs=1e-6)
                assert (wy - pl.y0) / 50 == pytest.approx(round((wy - pl.y0) / 50), abs=1e-6)
    assert made > 100
    assert "整数倍" in FM.side_clamp_on_plate(CAT, STEEL, columns_mm=75.0).why


# ---------------------------------------------------------------- C4：侧压点高度按目录件加转接板选
def test_adapter_push_heights_hand_calculation():
    """测试目录件推压面 2–16 mm、装法 M6；M12 孔网板厚下限 max(6, 12 + 0.5 + 6, 10) = 18.5 → 20 mm，两档 20、25 mm"""
    hs, why = FM.adapter_push_heights(CAT, STEEL)
    assert why == "" and hs == [(22.0, 41.0)]
    c = json.loads(json.dumps(CAT))
    c["params"]["push_face_height_range_mm"]["value"] = [2.0, 4.0]       # 窄推压面：两档之间有空当，不合并
    hs, _ = FM.adapter_push_heights(c, STEEL)
    assert hs == [(22.0, 24.0), (27.0, 29.0)]
    del c["params"]["push_face_height_range_mm"]
    hs, why = FM.adapter_push_heights(c, STEEL)
    assert hs == [] and "推压面高度范围" in why


def test_on_plates_reselects_points_at_reachable_heights():
    """原来的侧压点太低（低于最薄板推压面 22 mm）；给了 reselect 就按够得着的高度重选，转接板生成得出"""
    seen = []

    def reselect(located, hs):
        seen.append(hs)
        return [A.LocPoint(p.name, (*p.point[:2], 25.0), p.normal, p.slide_mm) for p in (PUSH_X, PUSH_Y)], ""
    low = [A.LocPoint(p.name, (*p.point[:2], 5.0), p.normal, p.slide_mm) for p in (PUSH_X, PUSH_Y)]
    a0, why0, _ = G.on_plates([STEEL, BIG], problem([], low), low, CAT, "测试")
    assert a0 is None and "最薄一档板（20 mm）上推压面最低 22 mm" in why0
    a, text, made = G.on_plates([STEEL, BIG], problem([], low), low, CAT, "测试", reselect)
    assert a is not None and a.status == "ok", text
    assert seen and all(h == [(22.0, 41.0)] for h in seen)
    assert len(made) == 2


def test_on_plates_reselect_without_points_says_why():
    a, text, made = G.on_plates([STEEL], problem([], [PUSH_X]), [PUSH_X], CAT, "测试", lambda located, hs: ([], "面上没有点"))
    assert a is None and made == [] and "选不出侧压点：面上没有点" in text and "22–41" in text


def test_front_layer_is_cut_per_body_box():
    """推压距离小于 cover_mm 时，本体前面那一层按板、目录件各切一块（ADR-0222 C4）：板宽 × 板厚一块，目录件宽 × 目录件高一块。
    目录件旁边、板面以上的凸台不再算碰（原来两块拼成一大块会碰）；板前沿高度上的凸台照样算碰"""
    P = (37.0, 12.0, 30.0)
    m = FM.side_clamp_for_point(CAT, STEEL, P, (-1.0, 0.0, 0.0))
    base = problem([m.comp], [])
    prob = A.Problem(A.Part("测试件", base.part.boxes, 5.0), base.points, [], base.stock, base.comps)
    s = A._Search(A.plate_info(STEEL), prob)
    c = next(c for c in s.columns_for_side_clamp("S", P, (-1.0, 0.0, 0.0), 0.0)
             if c.parts[-1].elem.comp_id == m.comp["id"] and c.reach == pytest.approx(2.5))
    assert len(c.tips()) == 2
    cat, plate = c.tip, c.tip_more[0]
    assert cat.hi[1] - cat.lo[1] == pytest.approx(40.0) and cat.lo[2] == pytest.approx(20.0)
    assert plate.hi[1] - plate.lo[1] == pytest.approx(175.0) and (plate.lo[2], plate.hi[2]) == pytest.approx((0.0, 20.0))
    for b in c.tips():
        assert (b.lo[0], b.hi[0]) == pytest.approx((37.0, 42.0))                  # 厚 cover_mm，从接触平面往外
    side = cat.hi[1] + 10.0                                                         # 目录件旁边、板宽以内
    above = A.Box((37.5, side, 25.0), (60.0, side + 10.0, 35.0))                    # 板面以上：不碰
    front = A.Box((37.5, side, 5.0), (60.0, side + 10.0, 15.0))                     # 板前沿高度上：碰
    assert not A._conflict(c, [], [above], prob.stock, Counter())
    assert A._conflict(c, [], [front], prob.stock, Counter())


def test_op10_record_test_catalog_reselects_heights():
    """工序 10 公开记录 test_catalog 那套（ADR-0222 C4）：原来侧压点离底板 19 mm、转接板一块都生成不了；
    现在按够得着的高度重选，三块都生成得出（加不加得上照实记）"""
    rec = json.loads((ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10_result.json").read_text(encoding="utf-8"))
    g = rec["runs"]["test_catalog"]["gap"]
    text = g["plated"][0][2]
    assert "生成了 3 块转接板" in text and "低 3 mm" not in text
    assert rec["runs"]["catalog_side"]["gap"]["decision"]["choice"]["route"] == "目录件加转接板"
