"""机器人库第 3 步（ADR-0142 第 7 节）：按端口对接、关节转动、基座、转一下、存取，以及 C1、C3 的补充规则。
用库里的 XM540-W270 和生成的结构件，只用 attach_component、set_joint 拼一台 4 轴桌面臂，全程不输坐标。
纯函数，不联网、不调用 LLM、不需要 FreeCAD。"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from engine.link import check_link
from engine.result import FAIL, PASS
from freecad_addon.core import attach as A
from freecad_addon.core import live_check
from freecad_addon.core.pose import Pose, quat_axis_angle
from freecad_addon.core.project import diff, rebuild_calls, record
from kb.library import JsonLibrary, WithGenerated
from mcp_server import tools
from mcp_server.layout import LayoutSession

LIB = JsonLibrary(Path(__file__).resolve().parent.parent / "data" / "library")
XM = "smart_actuator.robotis.xm540-w270"


def _gen(lib, kind, dims, holes, **kw):
    return tools.generate_structural(lib, kind, dims, holes, **kw)["component"]["id"]


def build_arm(lib=None):
    """底座法兰 → j1（舵盘朝下压在底座上，壳体转）→ 支架 → j2 → 支架 → j3 → 支架 → j4 → 末端法兰"""
    lib = lib or WithGenerated(LIB)
    base = _gen(lib, "flange_plate", {"diameter_mm": 80, "thickness_mm": 5},
                {"face_a": {"pcd_mm": 60, "count": 4, "diameter_mm": 5.5}, "face_b": {"mate": f"{XM}.output_flange"}})
    ub = _gen(lib, "u_bracket", {"height_mm": 55, "width_mm": 32, "thickness_mm": 3},
              {"base": {"mate": f"{XM}.mount_bottom"}}, for_actuator=XM)
    end = _gen(lib, "flange_plate", {"diameter_mm": 50, "thickness_mm": 5},
               {"face_a": {"mate": f"{XM}.mount_bottom"}, "face_b": {"pcd_mm": 36, "count": 4, "thread": "M3"}})
    s = LayoutSession(lambda: lib, lambda: None)
    s.place("base", base)
    steps = [s.attach(XM, "base.face_b"), s.attach(ub, "j1.mount_bottom"), s.attach(XM, "bracket.side_a"),
             s.attach(ub, "j2.mount_bottom"), s.attach(XM, "bracket2.side_a"), s.attach(ub, "j3.mount_bottom"),
             s.attach(XM, "bracket3.side_a"), s.attach(end, "j4.mount_bottom")]
    return s, lib, steps


def _pos(s, inst):
    return s.scene.pose(inst).translation


def test_build_a_4_axis_arm_without_coordinates():
    s, lib, steps = build_arm()
    assert [x["instance"] for x in steps] == ["j1", "bracket", "j2", "bracket2", "j3", "bracket3", "j4", "flange"]
    assert [x["port"] for x in steps] == ["output_flange", "base", "output_flange", "base", "output_flange", "base",
                                         "output_flange", "face_a"]
    # 支架接上输出舵盘以后，惰轮那侧自动连上
    assert steps[2]["connected"] == ["bracket.side_a ↔ j2.output_flange", "bracket.side_b ↔ j2.idler_flange"]
    assert "其他能接的" in steps[2]["reason"] and "idler_flange" in steps[2]["reason"]
    st = s.state()
    assert st["ground"] == "base" and st["joints"] == {"j1": 0.0, "j2": 0.0, "j3": 0.0, "j4": 0.0}
    assert len(st["connections"]) == 11
    # j1 舵盘朝下压在底座上：舵盘面在底座上面 z = 5，输出轴向朝下（指进底座）
    _, o, a = s.scene.port_world("j1.output_flange")
    assert o == pytest.approx((0, 0, 5), abs=1e-9) and a == pytest.approx((0, 0, -1), abs=1e-12)
    # 每个支架都在执行器外侧，惰轮法兰与支架另一侧板重合
    for j, b in (("j2", "bracket"), ("j3", "bracket2"), ("j4", "bracket3")):
        _, oi, _ = s.scene.port_world(f"{j}.idler_flange")
        _, ob, _ = s.scene.port_world(f"{b}.side_b")
        assert math.dist(oi, ob) < 1e-6
    # 实时校验：接口没有不通过（安装面孔位也比了）
    r = live_check.check(st, lib.get)
    c1 = next(c for c in r["checks"] if c["check"] == "C1")
    c3 = next(c for c in r["checks"] if c["check"] == "C3")
    assert c1["status"] == PASS
    assert r["overall"] != FAIL and c3["status"] != FAIL
    assert any("孔距 20 × 16 mm 一致" in f["message"] for f in c3["findings"])


def test_joint_turns_the_far_side_and_returns():
    s, _, _ = build_arm()
    before = {n: (_pos(s, n), s.scene.pose(n).rotation) for n in s.scene.instances}
    _, o, axis = s.scene.port_world("j2.output_flange")
    out = s.set_joint("j2", 30)
    # 基座在支架一侧：j2 壳体和它后面的件绕 j2 输出轴转 −30°（舵盘相对壳体转 +30°）
    assert out["moved"] == ["bracket2", "bracket3", "flange", "j2", "j3", "j4"]
    r = Pose(quat_axis_angle(axis, -30.0))
    for n in ("j3", "flange"):
        p0 = before[n][0]
        want = tuple(o[k] + r.apply(tuple(p0[i] - o[i] for i in range(3)))[k] for k in range(3))
        assert _pos(s, n) == pytest.approx(want, abs=1e-9)
    for n in ("base", "j1", "bracket"):
        assert _pos(s, n) == before[n][0]
    assert s.state()["joints"]["j2"] == 30.0
    s.set_joint("j2", 0)
    for n, (p, q) in before.items():
        assert _pos(s, n) == pytest.approx(p, abs=1e-9)


def test_ground_decides_which_side_moves():
    s, _, _ = build_arm()
    p_base, p_flange = _pos(s, "base"), _pos(s, "flange")
    s.set_ground("flange")
    s.set_joint("j2", 45)
    assert _pos(s, "flange") == p_flange and _pos(s, "base") != pytest.approx(p_base)
    assert s.state()["ground"] == "flange"


def test_closed_loop_is_refused():
    s, _, _ = build_arm()
    with pytest.raises(tools.ToolInputError, match="不是关节"):
        s.set_joint("bracket", 10)
    # 支架一侧板上的端口被拆开前不能用“转一下”转它（惰轮也连着：闭环）
    with pytest.raises(tools.ToolInputError, match="闭环"):
        s.turn("bracket.side_a", "j2.output_flange", 90)


def test_turn_a_mount_face_by_90_degrees():
    s, _, _ = build_arm()
    _, o, a = s.scene.port_world("j1.mount_bottom")
    before = _pos(s, "j2")
    out = s.turn("j1.mount_bottom", "bracket.base", 90)
    assert "j2" in out["moved"] and "j1" not in out["moved"]
    r = Pose(quat_axis_angle(a, 90.0))
    want = tuple(o[k] + r.apply(tuple(before[i] - o[i] for i in range(3)))[k] for k in range(3))
    assert _pos(s, "j2") == pytest.approx(want, abs=1e-9)


def test_attach_refuses_taken_or_impossible_ports():
    s, _, _ = build_arm()
    with pytest.raises(tools.ToolInputError, match="已与"):
        s.attach(XM, "j1.mount_bottom")
    with pytest.raises(tools.ToolInputError, match="能接的有"):
        s.attach(XM, "flange.face_b", port="mount_bottom")
    assert "j5" not in s.scene.instances                              # 没接上的不留在场景里


def test_saved_arm_restores_with_joint_angles():
    s, lib, _ = build_arm()
    s.set_joint("j2", 30)
    s.set_joint("j3", -45)
    s.set_ground("base")
    rec = record(s.state(), None, None, lib.get)
    assert rec["layout"]["joints"]["j3"] == -45.0 and rec["layout"]["ground"] == "base"

    fresh = WithGenerated(LIB)
    calls, missing = rebuild_calls(rec, LIB.get)
    assert not missing
    t = LayoutSession(lambda: fresh, lambda: None)
    for name, a in calls:
        if name == "restore_generated":
            tools.restore_generated(fresh, a["component"])
        elif name == "place_component":
            t.place(a["instance"], a["component_id"], a["position_mm"], a["rotation_axis"], a["rotation_deg"])
        elif name == "connect_ports":
            out = t.connect(a["a"], a["b"], a["roll_deg"], a["offset_mm"], a["keep_pose"])
            assert out.get("kept") or out["moved"] == [], (a, out)      # 位置已对上的只登记、不挪
        elif name == "set_ground":
            t.set_ground(a["instance"])
        else:
            t.set_joint(a["instance"], a["angle_deg"], a["move"])
    assert not diff(s.state(), t.state())["changed"]
    assert t.state()["joints"] == s.state()["joints"]
    t.set_joint("j3", 0)                                               # 重新打开后接着转，回零与原来一致
    s.set_joint("j3", 0)
    assert not diff(s.state(), t.state())["changed"]


def test_two_structural_parts_meet_face_to_face():
    lib = WithGenerated(LIB)
    lk = _gen(lib, "link", {"length_mm": 100, "width_mm": 24, "thickness_mm": 3},
              {"end_a": {"pcd_mm": 12, "count": 4, "diameter_mm": 3.4}, "end_b": {"pcd_mm": 12, "count": 4,
                                                                                 "diameter_mm": 3.4}})
    s = LayoutSession(lambda: lib, lambda: None)
    s.place("link", lk)
    s.attach(lk, "link.end_b")
    _, oa, aa = s.scene.port_world("link.end_b")
    _, ob, ab = s.scene.port_world("link2.end_a")
    assert math.dist(oa, ob) < 1e-9 and aa == pytest.approx(tuple(-x for x in ab))      # 轴向相反
    assert s.state()["connections"][0]["opposed"] is True
    # end_b 在第一根的底面（z = 0）：第二根翻过来贴在底面下面（z 从 −3 到 0），不是插进第一根里
    box = next(i["bbox_mm"] for i in s.state()["instances"] if i["instance"] == "link2")
    assert box["max_mm"][2] == pytest.approx(0.0, abs=1e-9) and box["min_mm"][2] == pytest.approx(-3.0, abs=1e-9)


def test_c1_ignores_motion_for_structural_and_c3_checks_mount_faces():
    lib = WithGenerated(LIB)
    xm = LIB.get(XM)
    fp = lib.get(_gen(lib, "flange_plate", {"diameter_mm": 50, "thickness_mm": 5},
                      {"face_a": {"pitch_x_mm": 20, "pitch_y_mm": 16, "diameter_mm": 2.9},
                       "face_b": {"pcd_mm": 36, "count": 4, "thread": "M3"}}))
    assert fp["ports"][0]["motion"] == "rotating" and fp["ports"][0]["type"] == "mechanical.mount_face"
    r = check_link(xm, "mount_bottom", fp, "face_a")                 # 固定的安装面接“转动”的结构件端口
    assert r["findings"][0]["status"] == PASS and "不比运动方式" in r["findings"][0]["message"]
    assert r["status"] == PASS and any("孔距 20 × 16 mm 一致" in f["message"] for f in r["findings"])
    swapped = lib.get(_gen(lib, "flange_plate", {"diameter_mm": 50, "thickness_mm": 5},
                           {"face_a": {"pitch_x_mm": 16, "pitch_y_mm": 20, "diameter_mm": 2.9},
                            "face_b": {"pcd_mm": 36, "count": 4, "thread": "M3"}}))
    assert "两向对调" in str(check_link(xm, "mount_bottom", swapped, "face_a")["findings"])
    wrong = lib.get(_gen(lib, "flange_plate", {"diameter_mm": 50, "thickness_mm": 5},
                         {"face_a": {"pitch_x_mm": 24, "pitch_y_mm": 16, "diameter_mm": 2.9},
                          "face_b": {"pcd_mm": 36, "count": 4, "thread": "M3"}}))
    bad = check_link(xm, "mount_bottom", wrong, "face_a")
    assert bad["status"] == FAIL and "对不上" in str(bad["findings"])
    small = lib.get(_gen(lib, "flange_plate", {"diameter_mm": 50, "thickness_mm": 5},
                         {"face_a": {"pitch_x_mm": 20, "pitch_y_mm": 16, "diameter_mm": 2.5},
                          "face_b": {"pcd_mm": 36, "count": 4, "thread": "M3"}}))
    assert check_link(xm, "mount_bottom", small, "face_a")["status"] == FAIL      # Ø2.5 < M2.5 间隙孔 2.9
    # 两个不是结构件的端口仍比运动方式
    assert check_link(xm, "output_flange", xm, "idler_flange")["findings"][0]["status"] == PASS
    assert check_link(xm, "output_flange", xm, "mount_bottom")["status"] == FAIL     # 类型配不上


def test_port_choice_rules():
    lib = WithGenerated(LIB)
    xm = LIB.get(XM)
    ub = lib.get(_gen(lib, "u_bracket", {"height_mm": 55, "width_mm": 32, "thickness_mm": 3},
                      {"base": {"mate": f"{XM}.mount_bottom"}}, for_actuator=XM))
    pick, cands = A.choose(ub, "base", xm)
    assert pick.port == "mount_bottom" and pick.status == PASS
    assert cands[0].port == "mount_bottom"
    assert all(c.port not in ("output_flange", "idler_flange") for c in cands)     # 类型配不上的不列
    pick, cands = A.choose(ub, "side_a", xm)
    assert pick.port == "output_flange" and cands[1].port == "idler_flange"      # 一样好时按数据顺序


def test_arm_bom_lists_every_part_with_mass():
    from freecad_addon.core.bom_view import bom

    s, lib, _ = build_arm()
    b = bom(s.state(), lib.get)
    rows = {r["model"].split("-")[0]: r for r in b["rows"]}
    assert b["count"] == 9 and rows["XM540"]["quantity"] == 4 and rows["UB"]["quantity"] == 3
    assert sum(r["quantity"] for r in b["rows"] if r["category"] == "structural") == 5
    assert b["total_mass_kg"] is not None and b["total_mass_kg"] > 4 * rows["XM540"]["unit_mass_kg"]
