"""“组合夹具”面板的数据与操作（ADR-0164 第 5a 节）：打开零件、AI 出候选（写定的回答代替真实模型）、改点、重新校核。
不联网、不需要 FreeCAD。"""

from __future__ import annotations

from assist import fixture_design as D
from freecad_addon.core.fixture_plan_model import PlanModel
from tests.test_fixture_plan import HUMAN, Scripted, as_tool, cand, std_points


def model():
    return PlanModel.from_case(D.CASES / "box-a.json")


def test_ai_candidates_are_listed_passing_first():
    m = model()
    bad = as_tool(cand(std_points(150, 100, 20), clamp="right"))
    m.run_ai(Scripted([{"candidates": [bad]}, {"candidates": [as_tool(HUMAN["box-a"])]}]))
    assert len(m.candidates) == 2 and m.candidates[0].clamp_face == "top"     # 过校核的排前面
    assert "第一个候选没过" in m.ai_log[0]


def test_edit_a_point_and_recheck():
    m = model()
    m.set_candidates([HUMAN["box-a"]])
    assert m.check().passed
    assert [r[1] for r in m.check_rows()][:4] == ["通过", "通过", "通过", "通过"]
    m.set_point("A1", "bottom", ("1", "15", "0"))                           # 挪到离边 1 mm
    assert m.evaluation is None and m.rows()[0] == ["A1", "bottom", "1", "15", "0"]
    ev = m.check()
    assert not ev.passed and any(r[1] == "不通过" and r[3] == "#c62828" for r in m.check_rows())
    m.set_point("A1", "bottom", ("20", "15", "0"))
    assert m.check().passed


def test_bad_input_is_refused_with_a_message():
    m = model()
    try:
        m.check()
    except ValueError as exc:
        assert "先选零件" in str(exc)
    m.set_candidates([HUMAN["box-a"]])
    try:
        m.set_point("A1", "bottom", ("x", "1", "0"))
    except ValueError as exc:
        assert "数字" in str(exc)


def test_coordinates_are_not_rounded_and_nan_is_refused():
    m = model()
    m.set_candidates([HUMAN["box-a"]])
    m.set_point("A1", "bottom", ("20.123456789", "15", "0"))
    assert m.rows()[0][2] == "20.123456789"
    try:
        m.set_point("A1", "bottom", ("nan", "15", "0"))
        raise AssertionError("应拒收")
    except ValueError as exc:
        assert "有限数" in str(exc)
