"""ADR-0222 C2b 代码 A：侧压器（推压件）拼装。测试件（数值取整，不是厂商数据）：外形 60 × 40 × 30，推的方向为元件 +x，
推压面高 10–20 mm、宽 30 mm，可用行程 2–60 mm（比孔距 50 大，孔位总有一个落在行程里），松开后退进外形 2 mm；
标定夹紧力 6000 N（测试用，工况“用扭力扳手拧到 10 N·m”，结构化写成拧紧力矩 10 N·m）。只夹紧、不定位。不联网、不需要 FreeCAD。"""

from __future__ import annotations

import pytest

from engine.fixture import assemble as A
from engine.fixture import chain
from engine.result import FAIL, PASS, UNKNOWN
from engine.workholding.clamping import Friction
from tests.test_fixture_assemble import LIB, SLIDE, el


def _pv(v, why):
    return {"value": v, "source": {"formula": why}, "method": "computed", "confidence": 1.0, "reviewed": False}


def side_clamp(reach=(2.0, 60.0), open_=-2.0, heights=(10.0, 20.0), when=(("tightening_torque_nm", 10.0),)):
    c = el("side_clamp", 60, 40, 30, clamping_force_n=6000, clamping_force_condition="用扭力扳手拧到 10 N·m（测试用）")
    c["params"].update(push_face_height_range_mm=_pv(list(heights), "测试件"), push_face_width_mm=_pv(30.0, "测试件"),
                       push_reach_range_mm=_pv(list(reach), "测试件"), push_open_reach_mm=_pv(open_, "测试件"))
    if when is not None:
        c["params"]["clamping_force_n"]["when"] = dict(when)
    c["id"] += f"-r{reach[0]:g}-{reach[1]:g}-o{open_:g}"
    return c


L_, W_, H_ = 200.0, 120.0, 40.0
ZS = 10.0                                       # 侧面定位、侧压点离零件底面的高度


def problem(extra, side_clamps, stock=4):
    lib = [*LIB, *extra]
    pts = [A.LocPoint("A1", (20, 15, 0), (0, 0, 1), SLIDE), A.LocPoint("A2", (L_ - 20, 15, 0), (0, 0, 1), SLIDE),
           A.LocPoint("A3", (L_ / 2, W_ - 15, 0), (0, 0, 1), SLIDE),
           A.LocPoint("B1", (40, 0, ZS), (0, 1, 0), SLIDE), A.LocPoint("B2", (L_ - 40, 0, ZS), (0, 1, 0), SLIDE),
           A.LocPoint("C1", (0, W_ / 2, ZS), (1, 0, 0), SLIDE)]
    return A.Problem(A.Part("测试件", [A.Box((0, 0, 0), (L_, W_, H_))]), pts, [], {c["id"]: stock for c in lib},
                     {c["id"]: c for c in lib}, side_clamps=list(side_clamps))


PLATES = [el("base_plate", 600, 400, 50, material="cast_iron")]
PUSH_X = A.LocPoint("S1", (L_, W_ / 2, ZS), (-1, 0, 0), SLIDE)          # 对面是定位点 C1（+x 推向 C1）
PUSH_Y = A.LocPoint("S2", (L_ / 2, W_, ZS), (0, -1, 0), SLIDE)          # 对面是定位点 B1、B2


def test_kind_row_is_clamp_only_horizontal_and_grouped():
    c = side_clamp()
    assert chain.group(c) == "sidepush" and chain.can(c, "clamp") and not chain.can(c, "locate")
    row = chain.row(c)
    assert all(n[2] == 0 for f in row["faces"] for n in f["normals"])
    assert "push_reach_range_mm" in chain.needs(c)


def test_side_clamp_pushes_from_the_side_opposite_a_locator():
    a = A.search(PLATES, problem([side_clamp()], [PUSH_X, PUSH_Y]))
    assert a.status == "ok", a.stuck
    sc = [c for c in a.columns if c.parts[-1].elem.kind == "side_clamp"]
    assert {c.target for c in sc} == {"S1", "S2"}
    names = {n for n, _, _ in a.contacts}
    assert {"C1", "B1", "B2"} <= names                                  # 推的对面有定位点
    assert not any(n in names for n in ("S1", "S2"))                    # 侧压器不算定位点
    for c in sc:
        top = c.parts[-1]
        bx = top.box()
        n = c.press_dir
        axis = 0 if abs(n[0]) > 0.5 else 1
        face = bx.hi[axis] if n[axis] > 0 else bx.lo[axis]
        reach = (c.press[axis] - face) * (1 if n[axis] > 0 else -1)
        assert 2 - 1e-6 <= reach <= 60 + 1e-6 and reach == pytest.approx(c.reach)
        assert top.origin[2] + 10 - 1e-6 <= c.press[2] <= top.origin[2] + 20 + 1e-6
        d = A._rot(1.0, 0.0, c.rot)
        assert (d[0], d[1]) == pytest.approx((n[0], n[1]))              # 推的方向 = 元件 +x 转过来
    assert any("侧压器推压面推向零件" in s and "拧到 10 N·m" in s for s in a.steps)


def test_f3_uses_the_rated_force_only_at_the_catalog_torque():
    from engine.workholding.clamping import Load, LoadCase
    a = A.search(PLATES, problem([side_clamp()], [PUSH_X, PUSH_Y]))
    pose = a.pose
    cases = [LoadCase("铣削", (Load("F", (300.0, 0.0, 0.0), (pose[1] + L_ / 2, pose[2] + W_ / 2, pose[3] + H_)),))]
    out = A.checks(a, Friction(0.16, "测试用"), cases, torque={"side_clamp": 10.0})
    assert out["F3"].status in (PASS, FAIL) and out["F3"].findings[0].measured is not None
    low = A.checks(a, Friction(0.16, "测试用"), cases, torque={"side_clamp": 5.0})
    assert low["F3"].status == UNKNOWN                                  # 力矩对不上目录工况：标定力不进 F3
    none = A.checks(a, Friction(0.16, "测试用"), cases)
    assert none["F3"].status == UNKNOWN                                  # 没给力矩：判不了


def test_cannot_release_or_bad_params_are_skipped():
    bad = side_clamp(open_=60.0)                                         # 松开位置不小于行程上限：哪个位置都松不开（ADR-0222 C3，Eddie 12-11 定）
    s = A._Search(A.plate_info(PLATES[0]), problem([bad], [PUSH_X]))
    assert any("松不开" in m for m in s.skipped)
    ok = side_clamp(open_=2.0)                                           # 松开位置等于行程下限：按位置判，能用
    s = A._Search(A.plate_info(PLATES[0]), problem([ok], [PUSH_X]))
    assert not any("松不开" in m for m in s.skipped)
    a = A.search(PLATES, problem([ok], [PUSH_X]))
    sc = [c for c in a.columns if c.parts[-1].elem.kind == "side_clamp"]
    assert a.status == "ok" and sc and all(c.reach > 2.0 for c in sc)    # 取的推压距离等于松开位置的不用
    tight = side_clamp(reach=(2.0, 60.0), open_=2.0)
    tight["params"]["push_reach_range_mm"]["value"] = [2.0, 2.0 + 1e-9]   # 只能取在松开位置上：拼不上
    assert A.search(PLATES, problem([tight], [PUSH_X])).status == "stuck"
    bad = side_clamp(heights=(20.0, 10.0))
    s = A._Search(A.plate_info(PLATES[0]), problem([bad], [PUSH_X]))
    assert any("推压参数不对" in m for m in s.skipped)
    c = side_clamp()
    del c["params"]["push_face_width_mm"]
    s = A._Search(A.plate_info(PLATES[0]), problem([c], [PUSH_X]))
    assert any("缺推压面" in m for m in s.skipped)


def test_without_side_clamp_it_is_stuck_and_says_so():
    a = A.search(PLATES, problem([], [PUSH_X]))
    assert a.status == "stuck" and "侧压器" in a.stuck["S1"]


def test_push_height_out_of_reach_is_stuck():
    a = A.search(PLATES, problem([side_clamp(heights=(200.0, 210.0))], [PUSH_X]))
    assert a.status == "stuck"


def test_review_missing_height_wide_face_and_off_centre_mount():
    c = side_clamp()
    del c["params"]["height_mm"]
    pr = problem([c], [PUSH_X])
    assert A._side_footprint(pr, "clamp") is None                        # 缺高不崩、不剪
    s = A._Search(A.plate_info(PLATES[0]), pr)
    assert any("缺高" in m for m in s.skipped)
    wide = side_clamp()
    wide["params"]["push_face_width_mm"]["value"] = 50.0                 # 比元件宽 40 还宽
    s = A._Search(A.plate_info(PLATES[0]), problem([wide], [PUSH_X]))
    assert any("推压参数不对" in m for m in s.skipped)
    off = side_clamp()
    m = A._port(off, "mount")
    m["frame"]["origin_mm"][0] = 20.0                                    # 安装孔偏向推压端 20 mm
    fp = A._side_footprint(problem([off], [PUSH_X]), "clamp")
    assert fp[0] == pytest.approx(2 + 60) and fp[1] == pytest.approx(2 + 30 - 20)
