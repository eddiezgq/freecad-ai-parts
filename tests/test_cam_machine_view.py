"""问渠CAM 整机运动回放（ADR-0152）：回放每一帧整台机床的位姿——画的就是整机仿真查的。

标准题：五轴圆锥台（例子 3，示例摇篮式 EX-5AX-AC）。每个采样点“刀具一侧位姿 × 零位刀尖”与“工件一侧位姿 × 回放刀尖”
在机床坐标里重合；逆解结果就是整机仿真查碰撞时用的那一组；整段不超程。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from analysis import cam
from analysis.cam import machine_sim as MS
from analysis.cam import machines as M
from analysis.cam import replay as R
from analysis.cam.machine_view import MachineView

SETUP = Path(__file__).resolve().parents[1] / "examples/wenquest-cam/03-cone-5axis/setup.json"


@pytest.fixture(scope="module")
def cone():
    r = cam.run(json.loads(SETUP.read_text(encoding="utf-8")))
    p = r["data"]["programs"][0]
    rin = p["replay_in"]
    mach = M.get("EX-5AX-AC")
    rp = R.Replay(p["gcode"], mach, rin, p["checks"])
    mi = rin["machine"]
    return rp, MachineView(mi["model"], rp.parsed, mi["cfg"], mi["stock"]), mi


def test_replay_stores_machine_sim_inputs(cone):
    """整机仿真的输入随回放存：机床模型、仿真设置、毛坯（不存位姿大数组）"""
    _rp, _mv, mi = cone
    assert mi["model"]["id"] == "EX-5AX-AC" and "work_offset_mm" in mi["cfg"] and "trace" not in mi
    json.dumps(mi)


def test_tool_side_meets_work_side(cone):
    """刀尖：刀具一侧位姿作用在零位刀尖上 = 工件一侧位姿作用在回放刀尖（程序坐标）上，处处 < 1e-6 mm"""
    rp, mv, _ = cone
    n = 0
    for f in rp.frames:
        if f["home"] or f["i"] not in mv._by:
            continue
        for s in (0.0, 0.5, 1.0):
            q = mv.q_at(f["i"], s)
            a = mv.tip_machine(q, f["tool"])
            b = (mv.poses(q)["work"] @ np.append(rp.tip(f["i"], s), 1.0))[:3]
            n += 1
            if s in (0.0, 1.0):                     # 采样点上严格重合；段内线性插值只在采样点之间，另查偏差小
                assert np.linalg.norm(a - b) < 1e-6, (f["line"], s, a, b)
            else:
                assert np.linalg.norm(a - b) < 0.05, (f["line"], s, a, b)
    assert n > 100


def test_trace_is_what_collision_check_used(cone):
    """回放的轴位置就是整机仿真查碰撞时逆解的那一组：带碰撞检查跑一遍记下的 trace 与只逆解的 trace 一样；结论、指纹不受 trace 影响"""
    rp, mv, mi = cone
    tr: list = []
    with_trace = MS.run(mi["model"], rp.parsed, mi["cfg"], mi["stock"], trace=tr)
    plain = MS.run(mi["model"], rp.parsed, mi["cfg"], mi["stock"])
    assert with_trace["fingerprint"] == plain["fingerprint"] and with_trace["status"] == plain["status"]
    assert len(tr) == len(mv.trace) == plain["samples"]
    for (m1, s1, q1), (m2, s2, q2) in zip(tr, mv.trace, strict=True):
        assert (m1, s1) == (m2, s2) and all(abs(q1[k] - q2[k]) < 1e-12 for k in q1)


def test_components_follow_their_axes(cone):
    """摇篮跟 A 转、回转工作台跟 A、C 转；部件位姿与整机仿真查碰撞时的一样"""
    rp, mv, _ = cone
    f = next(f for f in rp.frames if f["i"] in mv._by and not f["rapid"])
    q = mv.q_at(f["i"], 0.5)
    P = mv.poses(q)
    for c in mv.components:
        assert np.allclose(P["components"][c["id"]], MS._prefix_pose(mv.model, c["attached"], q))
    assert abs(q["A"]) > 1.0                       # 侧刃铣 15° 锥面：A 转了
    tab = P["components"]["rotary-table"]
    assert np.allclose(tab[:3, :3] @ [0, 0, 1], P["work"][:3, :3] @ [0, 0, 1])     # 工作台面法向跟工件一起倾


def test_readout_states(cone):
    """轴读数：整段不超程；近行程头标 near、超出标 over；连续回转的 C 不报"""
    rp, mv, _ = cone
    for f in rp.frames:
        for r in mv.readout(mv.q_at(f["i"], 1.0)):
            assert r["state"] != "over"
    rd = {r["id"]: r for r in mv.readout({"X": 0, "Y": 0, "Z": 0, "A": -118.0, "C": 1000.0})}
    assert rd["A"]["state"] == "near" and rd["C"]["state"] == "ok" and rd["A"]["unit"] == "°"
    assert {r["id"]: r["state"] for r in mv.readout({"A": 40.0})}["A"] == "over"


def test_tool_parts_from_library(cone):
    """刀具按仿真设置里的刀长画：刃部从刀尖起；没填刀长的刀号返回空"""
    _rp, mv, _ = cone
    parts = mv.tool_parts(1)
    assert parts and parts[0]["part"] == "cutter" and parts[0]["r"] == pytest.approx(5.0)
    assert mv.tool_parts(99) == []
