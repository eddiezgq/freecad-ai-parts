"""组合夹具接问渠CAM（ADR-0164 第 10 节）的纯函数部分：刀具扫掠区 → 禁区（手算）、禁区挡住拼装、夹具 → 程序坐标与工件零点、
安全高度。不联网、不需要 FreeCAD。数值只用于测试。"""

from __future__ import annotations

import pytest

from engine.fixture import cam_link as CL
from engine.fixture.assemble import Box, search
from tests.test_fixture_assemble import PLATES, box_part

EM = CL.ToolShape(1, "EM10", ((0.0, 22.0, 5.0), (22.0, 35.0, 5.0), (35.0, 110.0, 31.75)), True)
DR = CL.ToolShape(2, "DR8.5", ((0.0, 0.0, 4.25),), False)


def test_keepout_boxes_by_hand():
    """零件顶面高 60。T1 在 (50..70, 20) 切到 −4（程序坐标）：刃部 x ∈ [45, 75]、z 从 56 起；
    刀柄（最上面一段）半径 31.75、从刀尖最低处 + 35 = 91 一直往上。T2 钻孔 (100, 50) 到 −20、R 平面 2：一孔一组"""
    prog = {"ops": [
        {"tool": {"n": 1}, "moves": [{"t": "rapid", "x": 50, "y": 20, "z": 6}, {"t": "rapid", "x": 50, "y": 20, "z": 2},
                                     {"t": "feed", "x": 50, "y": 20, "z": -4}, {"t": "feed", "x": 70, "y": 20, "z": -4},
                                     {"t": "rapid", "x": 70, "y": 20, "z": 6}]},
        {"tool": {"n": 2}, "moves": [{"t": "rapid", "x": 100, "y": 50, "z": 6},
                                     {"t": "drill", "x": 100, "y": 50, "z": -20, "r": 2, "f": 100}]}]}
    boxes, notes = CL.keepout(prog, {1: EM, 2: DR}, 60.0)
    assert len(boxes) == 4 and any("刀柄" in n for n in notes)
    cutter, shank, holder, drill = boxes
    assert cutter.lo == pytest.approx((45, 15, 56)) and cutter.hi == pytest.approx((75, 25, 2 + 22 + 60))
    assert shank.lo[2] == pytest.approx(56 + 22) and shank.hi[2] == pytest.approx(62 + 35)
    assert holder.lo == pytest.approx((50 - 31.75, 20 - 31.75, 56 + 35)) and holder.hi[2] == CL.UP
    assert drill.lo == pytest.approx((95.75, 45.75, 40)) and drill.hi[2] == CL.UP     # 刀柄不知道：刃部一直往上


def test_keepout_refuses_what_it_cannot_read():
    with pytest.raises(ValueError, match="刀具外形"):
        CL.keepout({"ops": [{"tool": {"n": 9}, "moves": []}]}, {}, 10.0)
    with pytest.raises(ValueError, match="缺坐标"):
        CL.keepout({"ops": [{"tool": {"n": 1}, "moves": [{"t": "feed", "x": 1}]}]}, {1: EM}, 10.0)


def test_keepout_keeps_clamps_off_the_machined_area():
    """箱体 150 × 100 × 80，顶面中间 70 × 40 是禁区（零件坐标 z 从 70 起往上）：压臂（含立柱）都在禁区外；
    禁区盖住整个顶面时压不了，原因里写明刀具扫掠区"""
    prob = box_part(150, 100, 80, 20)
    prob.keepout = [Box((40, 30, 70), (110, 70, CL.UP))]
    a = search(PLATES, prob)
    assert a.status == "ok"
    for c in a.columns:
        for p in c.parts:
            for b in p.solid():
                k = Box(_posed((40, 30, 70), a.pose), _posed((110, 70, CL.UP), a.pose))
                lo = tuple(min(k.lo[i], k.hi[i]) for i in range(3))
                hi = tuple(max(k.lo[i], k.hi[i]) for i in range(3))
                assert not all(b.lo[i] < hi[i] - 1e-6 and lo[i] < b.hi[i] - 1e-6 for i in range(3)), c.target
    prob.keepout = [Box((-10, -10, 70), (160, 110, CL.UP))]
    b = search(PLATES, prob)
    assert b.status == "stuck" and "刀具扫掠区" in " ".join(b.stuck.values())


def _posed(p, pose):
    from engine.fixture.assemble import _pose_point

    rot, tx, ty, z0 = pose
    return _pose_point(p, rot, (tx, ty, z0))


def test_fixtures_in_program_coordinates():
    """程序原点 = 零件包络最低角摆好、抬到顶面；夹具 box 都减去它；工件零点 = 原点 + 底板厚（底板底面贴工作台）"""
    a = search(PLATES, box_part(150, 100, 80, 20))
    assert a.status == "ok"
    o = CL.program_origin(a, 80.0)
    assert o[2] == pytest.approx(a.pose[3] + 80.0)
    fx, off = CL.fixtures(a, o, 40.0, Box((-200, -200, -40), (200, 200, 0)))
    plate = next(f for f in fx if f["id"] == "plate")
    assert plate["box_mm"][2] == pytest.approx(-40 - o[2]) and plate["box_mm"][5] == pytest.approx(-o[2])
    assert off == pytest.approx([o[0], o[1], 40 + o[2]])
    n = sum(len(p.solid()) for c in a.columns for p in c.parts)
    assert len(fx) == n + 1
    assert CL.clearance_z(fx[1:], None) is None
    assert CL.clearance_z(fx[1:], 10) == pytest.approx(max(max(f["box_mm"][5] for f in fx[1:]), 0) + 10)
    with pytest.raises(ValueError):
        CL.clearance_z(fx, -1)


def test_lift_rapids_keeps_entry_points_and_cycles():
    """横移抬到 30：先竖直抬、横移、再竖直下到原来的下刀点（0.5）；切削不动；钻孔循环的 safe 抬到 30；说明行照留"""
    mv = [{"t": "comment", "text": "x"}, {"t": "rapid", "x": 0, "y": 0, "z": 6},
          {"t": "rapid", "x": 10, "y": 0, "z": 0.5}, {"t": "feed", "x": 10, "y": 0, "z": -3},
          {"t": "rapid", "x": 10, "y": 0, "z": 6}, {"t": "drill", "x": 40, "y": 0, "z": -10, "r": 2, "safe": 5}]
    out = CL.lift_rapids(mv, 30.0)
    xyz = [(m["x"], m["y"], m["z"]) for m in out if m["t"] == "rapid"]
    assert xyz == [(0, 0, 30), (0, 0, 6), (0, 0, 30), (10, 0, 30), (10, 0, 0.5), (10, 0, 6)]
    assert out[0]["t"] == "comment" and any(m["t"] == "feed" and m["z"] == -3 for m in out)
    assert next(m for m in out if m["t"] == "drill")["safe"] == 30
    boxes, _ = CL.keepout({"ops": [{"tool": {"n": 1}, "moves": mv}]}, {1: EM}, 0.0)     # 说明行不算走刀
    assert boxes


def test_tool_shape_notes_are_reported():
    ts = CL.ToolShape(3, "X", ((0.0, 10.0, 3.0),), True, ("T3：刀具 X 没写柄径，刀杆碰撞没查",))
    _, notes = CL.keepout({"ops": [{"tool": {"n": 3}, "moves": [{"t": "feed", "x": 0, "y": 0, "z": 0}]}]}, {3: ts}, 0.0)
    assert any("柄径" in n for n in notes)
