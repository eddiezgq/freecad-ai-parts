"""F1 定位确定、F2 定位点在哪（ADR-0164 第 3a 节）：教材式标准题，答案是手算的。不联网、不需要 FreeCAD。

零件是 100 × 60 × 40 的方块，占 [0, 100] × [0, 60] × [0, 40]（mm）。接触法向指向零件内部。
"""

from __future__ import annotations

import pytest

from engine.result import FAIL, PASS, UNKNOWN, WARN
from engine.workholding.contacts import Contact, diamond_pin, round_pin
from engine.workholding.faces import Face, check_placement
from engine.workholding.locating import Motion, check_locating

C = Contact.make
BOTTOM3 = [C("A1", (20, 10, 0), (0, 0, 1), "bottom"), C("A2", (80, 10, 0), (0, 0, 1), "bottom"),
           C("A3", (50, 50, 0), (0, 0, 1), "bottom")]
SIDE2 = [C("B1", (20, 0, 20), (0, 1, 0), "front"), C("B2", (80, 0, 20), (0, 1, 0), "front")]
END1 = [C("C1", (0, 30, 20), (1, 0, 0), "left")]


def test_3_2_1_is_fully_located():
    """3-2-1：底面 3 点限 z 移动和绕 x、y 转；侧面 2 点限 y 移动和绕 z 转；端面 1 点限 x 移动"""
    r = check_locating(BOTTOM3 + SIDE2 + END1)
    assert (r.rank, r.count, r.status) == (6, 6, PASS) and not r.free and not r.redundant
    assert "完全定位" in r.result.findings[0].message


def test_four_points_on_one_plane_over_locate():
    """底面 4 点：一个平面只能限 3 个自由度，4 点多 1 个，4 个点一起构成重复约束"""
    bottom4 = [C(f"A{i}", p, (0, 0, 1)) for i, p in enumerate([(10, 10, 0), (90, 10, 0), (90, 50, 0), (10, 50, 0)], 1)]
    r = check_locating(bottom4 + SIDE2 + END1)
    assert (r.rank, r.count, r.status) == (6, 7, WARN)
    assert r.redundant == [["A1", "A2", "A3", "A4"]]
    assert any("过定位" in f.message and "精加工" in f.message for f in r.result.findings)


def test_missing_end_stop_under_locates_along_x():
    """没有端面止推点：零件能沿 x 移动"""
    r = check_locating(BOTTOM3 + SIDE2)
    assert (r.rank, r.status) == (5, FAIL)
    assert len(r.free) == 1 and r.free[0].describe() == "沿 x 方向移动"
    assert "欠定位" in r.result.findings[0].message


def test_through_slot_along_x_allows_partial_location():
    """铣沿 x 的通槽：x 方向的位置不影响加工，工序允许不约束——不完全定位，通过"""
    r = check_locating(BOTTOM3 + SIDE2, allowed_free=[Motion.translation((1, 0, 0))])
    assert r.status == PASS and not r.free_not_allowed
    assert "不完全定位" in r.result.findings[0].message
    # 允许的是别的方向时照样欠定位
    assert check_locating(BOTTOM3 + SIDE2, allowed_free=[Motion.translation((0, 1, 0))]).status == FAIL


def test_plane_and_two_round_pins_over_locate_along_the_pin_line():
    """一面两圆柱销：两销都限制沿两销连线（x）的移动，重复约束"""
    pins = round_pin("P", (20, 30, 0), (0, 0, 1)) + round_pin("Q", (80, 30, 0), (0, 0, 1))
    r = check_locating(BOTTOM3 + pins)
    assert (r.rank, r.count, r.status) == (6, 7, WARN)
    assert r.redundant == [["P-2", "Q-2"]]                     # P-2、Q-2 的法向都沿 x


def test_plane_round_pin_and_diamond_pin_locate_fully():
    """一面一圆柱销一菱形销：菱形销只限垂直于连线的方向，正好补上绕销转动"""
    pins = round_pin("P", (20, 30, 0), (0, 0, 1)) + diamond_pin("Q", (80, 30, 0), (0, 0, 1), toward=(-60, 0, 0))
    assert pins[-1].normal == pytest.approx((0, -1, 0))
    r = check_locating(BOTTOM3 + pins)
    assert (r.rank, r.count, r.status) == (6, 6, PASS)


def test_diamond_pin_turned_wrong_way_is_over_and_under_located_at_once():
    """菱形销装反（接触法向沿连线 x）：x 被两销重复约束，绕圆柱销轴的转动又没约束住"""
    pins = round_pin("P", (20, 30, 0), (0, 0, 1)) + [C("Q", (80, 30, 0), (1, 0, 0))]
    r = check_locating(BOTTOM3 + pins)
    assert (r.rank, r.count, r.status) == (5, 6, FAIL)
    assert [f.describe() for f in r.free] == ["绕过点 (20, 30, 0)、z 方向的轴转动"]
    assert r.redundant == [["P-2", "Q"]]
    assert {f.status for f in r.result.findings} == {FAIL, WARN}


def test_result_does_not_depend_on_units_or_size():
    """同一个 3-2-1 放大 1000 倍、平移到远处，结论不变"""
    far = [C(k.name, tuple(1000 * x + 5e4 for x in k.point), k.normal) for k in BOTTOM3 + SIDE2 + END1]
    assert check_locating(far).status == PASS
    under = [C(k.name, tuple(1000 * x + 5e4 for x in k.point), k.normal) for k in BOTTOM3 + SIDE2]
    assert check_locating(under).free[0].describe() == "沿 x 方向移动"


def test_no_contacts_and_bad_input():
    assert check_locating([]).status == FAIL
    with pytest.raises(ValueError, match="零向量"):
        C("X", (0, 0, 0), (0, 0, 0))
    with pytest.raises(ValueError, match="重复"):
        check_locating([BOTTOM3[0], BOTTOM3[0]])


# ---------- F2 ----------

BOTTOM_FACE = Face.make("bottom", (0, 0, 0), (0, 0, -1), [(0, 0, 0), (100, 0, 0), (100, 60, 0), (0, 60, 0)],
                        holes=[[(40, 20, 0), (60, 20, 0), (60, 40, 0), (40, 40, 0)]])
TOP_FACE = Face.make("top", (0, 0, 40), (0, 0, 1), [(0, 0, 40), (100, 0, 40), (100, 60, 40), (0, 60, 40)],
                     machined=True)


def _one(contact, margin=5.0):
    r = check_placement([contact], [BOTTOM_FACE, TOP_FACE], margin)
    assert len(r.findings) == 1
    return r.findings[0]


def test_point_well_inside_the_datum_face_passes():
    f = _one(C("A1", (20, 10, 0), (0, 0, 1), "bottom"))
    assert f.status == PASS and f.measured == pytest.approx(10.0)       # 离 y = 0 的边 10 mm


def test_too_close_to_the_edge_or_to_a_hole():
    assert _one(C("A", (2, 30, 0), (0, 0, 1), "bottom")).status == FAIL            # 离 x = 0 边 2 mm
    assert _one(C("A", (35, 30, 0), (0, 0, 1), "bottom")).status == PASS           # 离孔边正好 5 mm
    assert _one(C("A", (36, 30, 0), (0, 0, 1), "bottom")).status == FAIL           # 离孔边 4 mm
    assert _one(C("A", (50, 30, 0), (0, 0, 1), "bottom")).status == FAIL           # 落在孔里
    assert _one(C("A", (110, 30, 0), (0, 0, 1), "bottom")).status == FAIL          # 落在面外


def test_wrong_face_direction_or_machined_face():
    assert "要加工" in _one(C("A", (50, 30, 40), (0, 0, -1), "top")).message
    assert "没有垂直顶住" in _one(C("A", (20, 10, 0), (0, 0, -1), "bottom")).message  # 方向反了：拉着零件
    assert "不在面" in _one(C("A", (20, 10, 0.5), (0, 0, 1), "bottom")).message
    assert "没有面" in _one(C("A", (20, 10, 0), (0, 0, 1), "back")).message


def test_margin_not_given_reports_the_distance_as_unknown():
    f = _one(C("A1", (20, 10, 0), (0, 0, 1), "bottom"), margin=None)
    assert f.status == UNKNOWN and "10.0 mm" in f.message and "没给" in f.message


def test_pins_are_not_checked_for_placement():
    r = check_placement(round_pin("P", (20, 30, 0), (0, 0, 1)), [BOTTOM_FACE], 5.0)
    assert r.status == "not_applicable" and r.reason


# ---------- 审查后补的：接近退化、边界、坏输入 ----------

def test_error_gain_flags_nearly_collinear_supports():
    """底面三点几乎共线（第三点只偏 0.001 mm）：数学上满秩，误差放大倍数却大得离谱；给了上限就判不通过"""
    def layout(e):
        return [C("A1", (10, 10, 0), (0, 0, 1)), C("A2", (90, 10, 0), (0, 0, 1)), C("A3", (50, 10 + e, 0), (0, 0, 1))] \
            + SIDE2 + END1
    good, bad = check_locating(layout(40), max_error_gain=100), check_locating(layout(1e-3), max_error_gain=100)
    assert good.rank == bad.rank == 6 and good.status == bad.status == PASS          # 秩只判“定得住”
    assert good.robustness.status == PASS and good.error_gain < 10
    assert bad.robustness.status == FAIL and bad.error_gain > 1e4
    # 倍数随偏移按 1/e 增长（三点越接近共线越差）
    assert check_locating(layout(0.1)).error_gain == pytest.approx(10 * check_locating(layout(1)).error_gain, rel=0.01)


def test_error_gain_limit_not_given_is_unknown():
    r = check_locating(BOTTOM3 + SIDE2 + END1)
    assert r.robustness.status == UNKNOWN and "没给" in r.robustness.findings[0].message
    assert check_locating(BOTTOM3 + SIDE2).robustness is None                       # 秩不足时不算
    with pytest.raises(ValueError):
        check_locating(BOTTOM3 + SIDE2 + END1, max_error_gain=float("nan"))


def test_tiny_tilt_is_still_described_as_a_move():
    """法向有 1e-6 的倾斜时，没约束的运动仍按“沿 x 移动”说，不说成绕远处轴的螺旋运动"""
    tilted = [C("B1", (20, 0, 20), (0, 1, 1e-6)), C("B2", (80, 0, 20), (0, 1, 0))]
    r = check_locating(BOTTOM3 + tilted)
    assert [f.describe() for f in r.free] == ["沿 x 方向移动"]


def test_points_on_the_edge_are_treated_alike():
    """边上的点，不管在哪条边、外轮廓还是孔边，都按离边 0 判"""
    for p in [(0, 30, 0), (100, 30, 0), (40, 30, 0), (60, 30, 0)]:
        f = check_placement([C("A", p, (0, 0, 1), "bottom")], [BOTTOM_FACE], 0.0).findings[0]
        assert f.status == PASS and f.measured == 0.0, p
        assert check_placement([C("A", p, (0, 0, 1), "bottom")], [BOTTOM_FACE], 1.0).status == FAIL


def test_bad_margin_and_bad_faces_are_refused():
    k = [C("A1", (20, 10, 0), (0, 0, 1), "bottom")]
    for bad in (-5.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="边缘余量"):
            check_placement(k, [BOTTOM_FACE], bad)
    with pytest.raises(ValueError, match="不在面的平面上"):
        Face.make("f", (0, 0, 0), (0, 0, -1), [(0, 0, 5), (100, 0, 5), (100, 60, 5)])
    with pytest.raises(ValueError, match="内孔不在外轮廓里"):
        Face.make("f", (0, 0, 0), (0, 0, -1), [(0, 0, 0), (100, 0, 0), (100, 60, 0), (0, 60, 0)],
                  holes=[[(90, 50, 0), (120, 50, 0), (120, 70, 0)]])
    with pytest.raises(ValueError, match="有限数"):
        C("A", (float("nan"), 0, 0), (0, 0, 1))
