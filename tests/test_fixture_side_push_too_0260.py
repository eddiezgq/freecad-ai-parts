"""ADR-0260 S5 第十六步（S7）：上压拼好后再加侧推——加在已拼好的夹具上，已有的件一件不动，加不上就原样。测试件是取整数，不是厂商数据"""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from engine.fixture import assemble as A
from engine.fixture import gap as G
from engine.fixture import realpart as R
from tests.test_fixture_side_clamp_0222 import PLATES, PUSH_X, PUSH_Y, problem, side_clamp
from tools.fixture_m1 import auto_plan as AU

NAME = {1: "−y", 2: "−x"}.__getitem__


@pytest.fixture(scope="module")
def located():
    pr = problem([], [])
    a = A.search(PLATES, pr)
    assert a.status == "ok", a.stuck
    return pr, a


def _run(located, cands, points):
    pr, a = located
    return a, G.push_too(PLATES[0], pr, a, {c["id"]: c for c in cands}, [1, 2], points, NAME)


def test_both_directions_and_nothing_already_placed_moves(located):
    base, (a, made, carry, text) = _run(located, [side_clamp()], lambda k, *_: ([PUSH_Y if k == 1 else PUSH_X], ""))
    assert a.pose == base.pose and a.columns[:len(base.columns)] == base.columns
    assert sorted(c.press_dir[:2] for c in a.columns if c.press is not None) == [(-1.0, 0.0), (0.0, -1.0)]
    assert made == {} == carry and "直接拧在底板上" in text and "没加上" not in text


def test_one_direction_when_the_other_has_no_point(located):
    base, (a, _, _, text) = _run(located, [side_clamp()], lambda k, *_: ([PUSH_X], "") if k == 2 else ([], "对面没有平面"))
    assert len(a.columns) == len(base.columns) + 1 and "另一个方向没加上" in text and "对面没有平面" in text


def test_next_point_is_tried_when_the_first_does_not_fit(located):
    far = A.LocPoint("S0", (PUSH_X.point[0], PUSH_X.point[1], 200.0), PUSH_X.normal, 0.0)       # 够不着的高度
    _, (a, _, _, _) = _run(located, [side_clamp()], lambda k, *_: ([far, PUSH_X], "") if k == 2 else ([], "没有"))
    assert a is not None


def test_nothing_fits_or_no_usable_clamp_leaves_the_fixture_alone(located):
    _, (a, made, carry, text) = _run(located, [side_clamp()], lambda k, *_: ([], "没有点"))
    assert a is None and made == {} == carry and "照旧只上压" in text
    bare = side_clamp()
    del bare["params"]["push_face_width_mm"]
    _, (a, _, _, text) = _run(located, [bare], lambda k, *_: 1 / 0)                               # 缺推压参数的件不拿来试
    assert a is None and "没有推压参数齐全的侧压器" in text


def test_rows_lie_on_plate_holes_nearest_the_locators_first():
    """竖直面 x = 100（朝 +x）对着朝 −x 的基准：点在孔排线上（底板坐标 y = y0 + k·50）、高度在推压范围里、离边够、离定位点近的在前"""
    face = R.Face("F9", (100.0, 0.0, 0.0), (1.0, 0.0, 0.0), ((100.0, 0.0, 0.0), (100.0, 200.0, 0.0), (100.0, 200.0, 60.0), (100.0, 0.0, 60.0)))
    datum = R.Face("F1", (0.0, 0.0, 0.0), (-1.0, 0.0, 0.0), ((0.0, 0.0, 0.0), (0.0, 200.0, 0.0), (0.0, 200.0, 60.0), (0.0, 0.0, 60.0)))
    pl = NS(x0=-200.0, px=50.0, nx=9, y0=-150.0, py=50.0, ny=7)
    a = NS(pose=(0, 0.0, -90.0, 10.0))
    pts, why = R._push_rows(datum, [(0.0, 90.0, 20.0)], [face], a, pl, [(18.0, 30.0)], 5.0, 0.0)
    assert why == "" and [p.point[1] for p in pts] == [90.0, 40.0, 140.0, 190.0]
    assert all(8.0 <= p.point[2] <= 20.0 and p.normal == (-1.0, 0.0, 0.0) for p in pts)             # 离底板 18–30，零件底面高 10
    assert R._push_rows(datum, [(0.0, 90.0, 20.0)], [face], a, pl, [(90.0, 95.0)], 5.0, 0.0)[0] == []  # 高过零件
    wide = R._push_rows(datum, [(0.0, 90.0, 20.0)], [face], a, pl, [(18.0, 30.0)], 5.0, 0.0, 46.0)[0]  # 整个推压面（宽 46）要落在面上
    assert [p.point[1] for p in wide] == [90.0, 40.0, 140.0]
    assert "没有不加工" in R._push_rows(datum, [(0.0, 90.0, 20.0)], [], a, pl, [(18.0, 30.0)], 5.0, 0.0)[1]


def test_autoplan_keeps_side_push_only_when_better():
    from tests.test_fixture_more_clamps_0260 import _fake, _s
    base = _fake(1.0)
    better = AU.side_push_too(base, lambda f, aux: _fake(1.5))
    assert _s(better) == 1.5 and "第十六步" in better.notes[-1] and "不用" not in better.notes[-1]
    same = _fake(1.0)
    assert AU.side_push_too(same, lambda f, aux: _fake(1.0)) is same and "（不用）" in same.notes[-1]
    done = _fake(4.0)
    done.checks["F3"].status = "pass"
    assert AU.side_push_too(done, lambda f, aux: 1 / 0) is done and done.notes == []                # 已经通过的不重拼


def test_frozen_job_library_leaves_out_named_models():
    """定版作业的库可以锁：点名的型号既不进库存、也不当候选；写错型号报错"""
    from tools.fixture_m1 import run_job as J
    comps = {"a": {"model": "04515-121"}, "b": {"model": "03083-12050"}}
    _, stock, got, cands = J.library("real", {"without": ["04515-121"]}, {}, comps)
    assert set(got) == set(stock) == {"b"} and cands == {}
    assert set(J.library("real", {"without": ["03083"]}, {}, comps)[2]) == {"a"}                       # 写系列号去掉整个系列
    with pytest.raises(ValueError, match="库里没有"):
        J.library("real", {"without": ["04515-999"]}, {}, comps)
