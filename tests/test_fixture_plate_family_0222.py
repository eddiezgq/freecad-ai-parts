"""ADR-0222 C2b 代码 B：转接板 + 目录侧压器（族 connection_plate_side_clamp）生成与强度校核。不联网、不需要 FreeCAD。

手算对照题（目录件用代码 A 的测试件：外形 60 × 40 × 30、推压面高 10–20、标定夹紧力 6000 N、装法螺纹 M12；底板孔系 M12、孔距 50）：
- R2：沉孔深 = 头高 12 + 0.5 = 12.5，沉孔径 = 头径 18 + 2 = 20；两列孔距 = 50·ceil((40 + 20)/50) = 100，两排孔距 50
- R3：板长 = ceil5(max(60, 50 + 4×12)) = 100，板宽 = ceil5(max(40, 100 + 48)) = 150；前排到板后边 a = 100 − 24 = 76，到目录件侧面 c = 50 − 20 = 30
- R4：下限 max(1.0×12, 12.5 + 6, 10) = 18.5 → 20；R5：h = 20 + 20 = 40，合成件高 50
- FA = 6000×40/(2×76) = 1578.95 N；FM,min = 43000/2 = 21500 N
- 防滑（钢底板）：0.1×(2×(21500 − 1578.95) + 2×21500) = 8284.2 N ≥ 6000，不判不行；没给 SG、FZ 判不了
- 拉伸：43000 + 1578.95 = 44578.9 N ≤ 48900 N，判不了；弯曲：6×1578.95×30/((48 − 20)×20²) = 25.4 MPa ≤ 345，判不了
数值都是测试用，不是厂商数据。"""

from __future__ import annotations

import json

import pytest

from engine.fixture import assemble as A
from engine.fixture import family as FM
from engine.result import FAIL, PASS, UNKNOWN
from tests.test_fixture_side_clamp_0222 import PUSH_X, PUSH_Y, el, problem, side_clamp
from tests.test_schema import _validator

STEEL = el("base_plate", 600, 400, 50, material="steel")
IRON = el("base_plate", 600, 400, 50, material="cast_iron")


def _by_id(m):
    return {c.id: c for c in m.checks}


def _force(c, f):
    c["params"]["clamping_force_n"]["value"] = float(f)
    return c


def test_hand_calculation_geometry_and_checks():
    m = FM.side_clamp_on_plate(side_clamp(), STEEL)
    assert m.comp is not None and m.thickness_mm == 20.0
    p = m.comp["params"]
    assert (p["length_mm"]["value"], p["width_mm"]["value"], p["adapter_thickness_mm"]["value"]) == (100.0, 150.0, 20.0)
    assert p["height_mm"]["value"] == 50.0 and p["push_face_height_range_mm"]["value"] == [30.0, 40.0]
    assert sorted(map(tuple, p["adapter_holes_mm"]["value"])) == [(-24.0, -50.0), (-24.0, 50.0), (26.0, -50.0), (26.0, 50.0)]
    port = m.comp["ports"][0]
    assert port["frame"]["origin_mm"][:2] == [-24.0, -50.0]
    assert port["spec"]["positions_mm"] == [[0.0, 0.0], [50.0, 0.0], [0.0, 100.0], [50.0, 100.0]]
    ck = _by_id(m)
    assert {c.status for c in m.checks} == {UNKNOWN}                 # 没有原文前最好是判不了
    assert "8284.2 N ≥ F = 6000 N" in ck["plate_slip"].text and "1578.9 N" in ck["plate_slip"].text
    assert "44578.9 N ≤ Fp = 48900 N" in ck["bolt_tension"].text
    sigma = 6 * (6000 * 40 / 152) * 30 / (28 * 400)
    assert sigma == pytest.approx(25.37, abs=0.01) and f"{sigma:.1f} MPa" in ck["plate_bending"].text
    assert "ReH = 345 MPa" in ck["plate_bending"].text                # t = 20 > 16


def test_generated_part_is_a_labelled_valid_design():
    cat = side_clamp()
    c = FM.side_clamp_on_plate(cat, STEEL).comp
    assert not list(_validator("component.schema.json").iter_errors(c))
    assert c["status"] == "design" and c["vendor"].startswith("问渠自研设计")
    p = c["params"]
    for k in ("length_mm", "width_mm", "adapter_thickness_mm", "adapter_holes_mm", "height_mm", "material", "strength_class"):
        assert p[k]["method"] == "design" and p[k]["source"]["doc"] == "src-fap-fixture-families" and " R" in p[k]["source"]["note"]
    for k in ("push_face_width_mm", "push_reach_range_mm", "push_open_reach_mm", "clamping_force_n"):
        got, orig = p[k], cat["params"][k]
        assert got["value"] == orig["value"] and got.get("when") == orig.get("when")
        assert got["source"]["formula"] == orig["source"]["formula"] and "装在转接板上" in got["source"]["note"]
    assert "84 N·m" in c["note"] and "S355J2" in c["note"] and "SG" in c["note"]
    assert FM.side_clamp_on_plate(side_clamp(), STEEL).comp["id"] == c["id"]      # 同样输入同一件
    assert json.dumps(cat, sort_keys=True) == json.dumps(side_clamp(), sort_keys=True)  # 目录件没被改


def test_slip_can_pass_only_with_sg_and_fz_given():
    cat = _force(side_clamp(), 4000)
    m = FM.side_clamp_on_plate(cat, STEEL, sg=(1.5, "测试用"), fz_n=(2000.0, "测试用"))
    s = _by_id(m)["plate_slip"]
    fa = 4000 * 40 / 152
    lim = 0.1 * (2 * (21500 - 2000 - fa) + 2 * (21500 - 2000)) / 1.5
    assert s.status == PASS and f"{lim:.1f} N" in s.text
    m = FM.side_clamp_on_plate(_force(side_clamp(), 6000), STEEL, sg=(1.5, "测试用"), fz_n=(2000.0, "测试用"))
    assert _by_id(m)["plate_slip"].status == UNKNOWN                  # 超了也只判不了（族表：其他判不了）
    m = FM.side_clamp_on_plate(cat, STEEL, sg=(0.8, "测试用"), fz_n=(2000.0, "测试用"))
    assert _by_id(m)["plate_slip"].status == UNKNOWN                  # SG < 1
    m = FM.side_clamp_on_plate(cat, IRON, sg=(1.5, "测试用"), fz_n=(2000.0, "测试用"))
    assert _by_id(m)["plate_slip"].status == UNKNOWN and "不是钢" in _by_id(m)["plate_slip"].text


def test_slip_failure_gives_no_part():
    m = FM.side_clamp_on_plate(_force(side_clamp(), 60000), STEEL)
    assert m.comp is None and "防滑不行" in m.why and "20–25 mm" in m.why


def test_bolt_tension_failure_gives_no_part():
    cat = _force(side_clamp(heights=(190.0, 200.0)), 5000)
    cat["params"]["height_mm"]["value"] = 210.0
    m = FM.side_clamp_on_plate(cat, STEEL)
    fa = 5000 * 220 / 152
    assert 43000 + fa > 48900
    assert m.comp is None and "螺钉拉伸不行" in m.why and "保证载荷" in m.why
    assert all(c.status != FAIL for c in m.checks if c.id != "bolt_tension")


def test_bending_hand_calculation():
    cks = {c.id: c for c in FM.plate_checks(d=12, force_n=6000, h_mm=40, a_mm=76, c_mm=300, t_mm=10, base_material="steel")}
    sigma = 6 * (6000 * 40 / 152) * 300 / (28 * 100)
    assert sigma == pytest.approx(1015.0, abs=0.5)
    assert cks["plate_bending"].status == FAIL and "ReH = 355 MPa" in cks["plate_bending"].text


def test_engagement_needs_grade_and_depth():
    cat = side_clamp()
    m = FM.side_clamp_on_plate(cat, STEEL, base_grade=("S235JR", "测试用"), tapped_depth_mm=(10.0, "测试用"))
    assert m.comp is None and "旋合不行" in m.why and "12 mm" in m.why
    m = FM.side_clamp_on_plate(cat, STEEL, base_grade=("S235JR", "测试用"), tapped_depth_mm=(15.0, "测试用"))
    assert _by_id(m)["base_thread_engagement"].status == UNKNOWN and "人工核对" in _by_id(m)["base_thread_engagement"].text
    m = FM.side_clamp_on_plate(cat, STEEL, base_grade=("C45", "测试用"), tapped_depth_mm=(10.0, "测试用"))
    assert _by_id(m)["base_thread_engagement"].status == UNKNOWN       # 牌号不在表里
    m = FM.side_clamp_on_plate(cat, STEEL, tapped_depth_mm=(10.0, "测试用"))
    assert _by_id(m)["base_thread_engagement"].status == UNKNOWN       # 只写 steel


def test_refusals_say_why():
    cat = side_clamp()
    A._port(cat, "mount")["spec"]["thread"]["value"] = "M30"
    m = FM.side_clamp_on_plate(cat, STEEL)
    assert m.comp is None and "超过 25 mm" in m.why
    cat = side_clamp()
    del A._port(cat, "mount")["spec"]["thread"]
    assert "装法螺纹没写" in FM.side_clamp_on_plate(cat, STEEL).why
    cat = side_clamp()
    del cat["params"]["push_reach_range_mm"]
    assert "缺 push_reach_range_mm" in FM.side_clamp_on_plate(cat, STEEL).why


def test_generated_part_is_searched_like_a_side_clamp():
    comp = FM.side_clamp_on_plate(side_clamp(heights=(0.0, 5.0)), STEEL).comp
    assert comp["params"]["push_face_height_range_mm"]["value"] == [20.0, 25.0]
    pr = problem([comp], [PUSH_X, PUSH_Y])
    from tests.test_fixture_side_clamp_0222 import PLATES
    a = A.search(PLATES, pr)
    assert a.status == "ok", a.stuck
    sc = [c for c in a.columns if c.parts[-1].elem.comp_id == comp["id"]]
    assert {c.target for c in sc} == {"S1", "S2"}
    for c in sc:
        top = c.parts[-1]
        assert top.origin[2] + 20 - 1e-6 <= c.press[2] <= top.origin[2] + 25 + 1e-6


def test_code_values_match_source_titles():
    src = {s["id"]: s["title"] for s in FM.table()["sources"]}
    for d, fm in FM.FM_TABLE_N.items():
        assert f"M{d} {fm / 1000:.1f} kN / {FM.TORQUE_TABLE_NM[d]:g} N·m" in src["wuerth-dino-6"]
    for d, fp in FM.PROOF_LOAD_N.items():
        assert f"M{d} {int(fp):,}".replace(",", " ") in src["bossard-f004"]
    dks = "、".join(f"M{d} {v[0]:g}" for d, v in FM.SHCS_HEAD_MM.items())
    ks = "、".join(f"M{d} {v[1]:g}" for d, v in FM.SHCS_HEAD_MM.items())
    assert dks in src["misumi-iso4762"] and ks in src["misumi-iso4762"]
    assert "S235（Rm > 360）1.0d、S355（Rm > 500）0.9d" in src["bossard-f039"] and "GJL 250 1.0d" in src["bossard-f039"]
    assert "> 16 mm 不小于 345 MPa" in src["arvedi-en10025-2"]
    assert FM._cap_value("plate_slip", "αA") == 2.0 and FM._cap_value("plate_slip", "μT") == 0.1


def _holes_clear_edges(comp, d):
    p = comp["params"]
    L, W = p["length_mm"]["value"], p["width_mm"]["value"]
    for x, y in p["adapter_holes_mm"]["value"]:
        assert L / 2 - abs(x) >= 2 * d - 1e-9 and W / 2 - abs(y) >= 2 * d - 1e-9


def test_review_thickness_steps_up_when_bending_fails(monkeypatch):
    monkeypatch.setattr(FM, "REH_THICK_MPA", 20.0)                    # 测试用：t = 20 时 25.4 MPa 不行，t = 25 时 18.3 MPa 不判不行
    m = FM.side_clamp_on_plate(side_clamp(), STEEL)
    assert m.thickness_mm == 25.0 and m.comp["params"]["push_face_height_range_mm"]["value"] == [35.0, 45.0]
    fa = 6000 * 45 / 152
    assert f"{6 * fa * 30 / (28 * 625):.1f} MPa" in _by_id(m)["plate_bending"].text


def test_review_long_wide_catalog_and_edge_distances():
    for L, W in ((60, 40), (130, 40), (60, 170), (83, 47)):
        cat = side_clamp()
        cat["params"]["length_mm"]["value"], cat["params"]["width_mm"]["value"] = float(L), float(W)
        cat["params"]["push_face_width_mm"]["value"] = min(30.0, float(W))
        c = FM.side_clamp_on_plate(cat, STEEL).comp
        p = c["params"]
        assert p["length_mm"]["value"] >= L and p["width_mm"]["value"] >= W
        assert p["length_mm"]["value"] % 5 == 0 and p["width_mm"]["value"] % 5 == 0
        _holes_clear_edges(c, 12)
        ys = {abs(y) for _, y in p["adapter_holes_mm"]["value"]}
        assert min(ys) - 10 >= W / 2 - 1e-9                              # 目录件底面不压沉孔（沉孔径 20）


def _plate_with(thread=None, pitch=None):
    p = el("base_plate", 600, 400, 50, material="steel")
    g = A._port(p, "grid_top")["spec"]
    if thread:
        g["thread"]["value"] = thread
    if pitch:
        g["pitch_y_mm"]["value"] = pitch
    return p


def test_review_more_refusals():
    cat = side_clamp()
    cat["params"]["length_mm"]["value"] = 0.0
    assert "要为正" in FM.side_clamp_on_plate(cat, STEEL).why
    cat = side_clamp()
    cat["params"]["push_face_height_range_mm"]["value"] = [5.0]
    assert "不是数" in FM.side_clamp_on_plate(cat, STEEL).why
    assert "M8–M16" in FM.side_clamp_on_plate(side_clamp(), _plate_with(thread="M6")).why
    assert "不等" in FM.side_clamp_on_plate(side_clamp(), _plate_with(pitch=40.0)).why


def test_review_counterbores_of_two_rows_do_not_overlap():
    p = _plate_with(thread="M16")
    g = A._port(p, "grid_top")["spec"]
    g["pitch_x_mm"]["value"] = g["pitch_y_mm"]["value"] = 25.0
    cat = side_clamp()
    A._port(cat, "mount")["spec"]["thread"]["value"] = "M10"
    c = FM.side_clamp_on_plate(cat, p).comp
    xs = sorted({x for x, _ in c["params"]["adapter_holes_mm"]["value"]})
    assert xs[1] - xs[0] == 50.0                                         # 沉孔径 26 > 孔距 25：取 2 个节距
    _holes_clear_edges(c, 16)


def test_review_given_inputs_make_a_different_part():
    a = FM.side_clamp_on_plate(side_clamp(), STEEL).comp
    b = FM.side_clamp_on_plate(side_clamp(), STEEL, base_grade=("S235JR", "测试用"), tapped_depth_mm=(15.0, "测试用")).comp
    assert a["id"] != b["id"]
