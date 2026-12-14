"""CAM 工作台外轮廓（FreeCAD 算、圆弧切入切出）的磨损模式刀补（ADR-0225）：圆弧前后各加一段长 r 的直线，
刀补在进来的直线上开（顺时针绕 G41、逆时针 G42）、出去的直线上关；圆弧上不开关；12 家出程序、回读一致。"""

from __future__ import annotations

import math
import re

import pytest

from analysis import cam
from analysis.cam import machines, paths, posttrial, sim
from tests.verification import record_verdict

ALL = ["fanuc", "hnc", "haas-mill", "knd-fi-mill", "mazak-smooth-mill", "mitsubishi-m800-mill", "syntec-mill", "okuma-osp-mill",
       "siemens", "heidenhain", "num-flexium", "fagor-8065"]
R = 5.0


def _loop(cw=True, z=-5.0):
    """FreeCAD 外轮廓的样子：在 P 直下刀、沿 100×60 方块外偏一个刀具半径走一圈回到 P"""
    pts = [(50.0, -R), (-R, -R), (-R, 60 + R), (100 + R, 60 + R), (100 + R, -R), (50.0, -R)]
    if not cw:
        pts = pts[::-1]
    mv = [{"t": "rapid", "x": 50.0, "y": -R, "z": 5.0}, {"t": "feed", "x": 50.0, "y": -R, "z": z, "f": 200.0}]
    mv += [{"t": "feed", "x": x, "y": y, "z": z, "f": 600.0} for x, y in pts[1:]]
    return mv + [{"t": "rapid", "x": 50.0, "y": -R, "z": 5.0}]


def test_lead_lines_tangent_and_comp_side():
    """直线与圆弧相切、长 r，开补偿在进来的直线上（顺时针 left / 逆时针 right），关在出去的直线上；不开时与原来一样"""
    for cw, side in ((True, "left"), (False, "right")):
        base = paths.lead_arcs(_loop(cw), R)
        mv = paths.lead_arcs(_loop(cw), R, comp="wear")
        on = [k for k, m in enumerate(mv) if m.get("comp") == side]
        off = [k for k, m in enumerate(mv) if m.get("comp") == "off"]
        assert len(on) == len(off) == 1 and on[0] < off[0]
        a, b, c = mv[on[0] - 1], mv[on[0]], mv[on[0] + 1]        # S'、S、圆弧第一点
        assert math.dist((a["x"], a["y"]), (b["x"], b["y"])) == pytest.approx(R)
        d1 = (b["x"] - a["x"], b["y"] - a["y"])
        d2 = (c["x"] - b["x"], c["y"] - b["y"])
        cosang = (d1[0] * d2[0] + d1[1] * d2[1]) / (math.hypot(*d1) * math.hypot(*d2))
        assert cosang > math.cos(math.radians(6))               # 相切（圆弧按 5° 一段折线）
        q, q2 = mv[off[0] - 1], mv[off[0]]
        assert math.dist((q["x"], q["y"]), (q2["x"], q2["y"])) == pytest.approx(R)
        assert len(mv) == len(base) + 2                          # 只多了进、出两段直线
        assert all(not m.get("comp") for m in base)


def _job(post, cw=True):
    prog = {"number": 6001, "title": "外轮廓磨损模式", "ops": [
        {"tool": {"n": 1, "d": 2 * R, "kind": "endmill"}, "spindle": {"rpm": 3000}, "safe": 5.0, "title": "外轮廓",
         "moves": paths.lead_arcs(_loop(cw), R, comp="wear")}]}
    return {"mode": "program", "machine": "EX-VMC", "program": prog, "stock": {"box": [-20, -20, 120, 80], "height": 40},
            "machine_sim": posttrial.MSIM_MILL, "post": post}


@pytest.mark.parametrize("post", ALL)
def test_bench_profile_wear_release(post):
    """12 家都出程序、回读一致；开补偿那一段在直线上（不在圆弧上）"""
    r = cam.run(_job(post))
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][0]
    assert p["release"] is not None, [x["text"] for x in p["checks"] if x["level"] == "error"]
    assert not [x for x in p["checks"] if x["level"] == "error"]
    t = p["release"]["text"]
    assert re.search(r"\bG41\b|\bRL\b", t) and re.search(r"\bG40\b|\bR0\b", t)
    rc = [m for m in sim.parse(p["gcode"], machines.get("EX-VMC"), wear_comp=True)["moves"] if m.get("rc")]
    assert rc and {m["rc"] for m in rc} == {41}
    record_verdict((f"工作台外轮廓磨损模式刀补（{post}）：直线上开关补偿，出程序、回读一致",
                    f"Workbench contour wear-mode compensation ({post}): comp switched on straight leads, released, read-back matches"),
                   "pass", "pass")


def test_bench_profile_wear_ccw_is_g42():
    """逆时针绕的外轮廓：刀在走向右侧，G42"""
    r = cam.run(_job("fanuc", cw=False))
    t = r["data"]["programs"][0]["release"]["text"]
    assert re.search(r"^G42 D01 ", t, re.MULTILINE) and not re.search(r"\bG41\b", t)


def test_comp_rejected_on_other_moves():
    """comp 只能写在 feed 段上；倾斜面、五轴联动工序不收"""
    job = _job("fanuc")
    job["program"]["ops"][0]["moves"][0]["comp"] = "left"          # 写在快移上
    r = cam.run(job)
    assert r["status"] == "failed" and any("comp 只能写在 feed 段上" in m for m in r["messages"]), r["messages"]
