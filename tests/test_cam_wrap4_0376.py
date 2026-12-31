"""ADR-0376：缠绕（对标清单 A13 第二部分）——展开面上的刀路缠到四轴立加的 A 轴上，写 X Y Z A 联动（转台联动、不用刀尖跟随）。
示例机床 EX-VMC4A（虚构）。修之前：程序里的 wrap 工序不认（缠绕不做），A 与直线轴同一段的程序仿真报“非 RTCP 的五轴程序读不了”，
各项红；修之后绿。"""

from __future__ import annotations

import math

import pytest

from analysis import cam
from analysis.cam import machines, postproc, sim
from tests.verification import record

R, DEPTH, F = 20.0, -1.0, 300.0
MILL_POSTS = sorted(k for k, v in postproc.posts().items() if v["mill"])


def _moves():
    """一圈环槽（展开面上沿 y 走 2πR，分 8 段）+ 一段螺旋槽（x 走 30、y 走 πR/2，转 90°），深 1 mm"""
    L = 2 * math.pi * R
    mv = [{"t": "rapid", "x": 0, "y": 0, "z": 5}, {"t": "feed", "x": 0, "y": 0, "z": DEPTH, "f": F / 2}]
    mv += [{"t": "feed", "x": 0, "y": L * k / 8, "z": DEPTH, "f": F} for k in range(1, 9)]
    mv += [{"t": "feed", "x": 30, "y": L + L / 4, "z": DEPTH, "f": F}, {"t": "rapid", "x": 30, "y": L + L / 4, "z": 5}]
    return mv


def _setup(post="fanuc", center=None, machine="EX-VMC4A"):
    s = {"mode": "program", "machine": machine, "post": post,
         "program": {"number": 7301, "title": "缠绕", "ops": [{"tool": {"n": 1, "d": 6, "kind": "endmill"}, "spindle": {"rpm": 6000},
                                                               "safe": 5.0, "title": "环槽 + 螺旋槽", "wrap": {"radius_mm": R}, "moves": _moves()}]},
         "stock": {"box": [-10, -20, 40, 20], "height": 40, "top": 20},
         "machine_sim": {"work_offset_mm": [0, 0, 125], "tools": {"1": {"tool": "EM6", "length_mm": 80}}}}
    if center is not None:
        s["index_center_mm"] = center
        s["stock"] = {"box": [-10, -20, 40, 20], "height": 40, "top": 20 + center[2]}
    return s


def _feeds(p, center=(0.0, 0.0, 0.0)):
    m = {**machines.get("EX-VMC4A"), "index_center_mm": list(center)}
    return [x for x in sim.parse(p["gcode"], m)["moves"] if x["t"] == "feed"]


def test_wrap_on_cylinder_radius_and_time():
    """刀尖在工件上始终在半径 R − 1 = 19 的圆柱面上（误差 < 1e-9 mm）；环槽写成只转 A 的 G01，F 按 FANUC 合成速度（度当毫米）：
    45° 一段 F = 300 × 45 / (19 × π/4) = 904.7；切削时间 = 下刀 6 mm / 150 + 环槽 2π·19 / 300 + 螺旋 √(30² + (19·π/2)²) / 300（< 0.1 s）"""
    r = cam.run(_setup())
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][0]
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    fd = _feeds(p)
    rad = [math.hypot(x["b"][1], x["b"][2]) for x in fd[1:]]
    assert max(abs(v - (R + DEPTH)) for v in rad) < 1e-9
    g = p["gcode"].splitlines()
    assert "A45.0 F904.7" in g and "X30.0 A450.0 F672.6" in g
    r19 = R + DEPTH
    exact = 60 * (6 / (F / 2) + 2 * math.pi * r19 / F + math.hypot(30, r19 * math.pi / 2) / F)
    record(("缠绕：环槽 + 螺旋槽的切削时间", "wrap: ring + helical groove cutting time"), p["time"]["cut_s"], exact, tol=0.1, rel=False,
           unit="s", formula="6/150 + 2π·19/300 + √(30² + (19π/2)²)/300（分 → 秒）")
    assert p["time"]["cut_s"] == pytest.approx(exact, abs=0.1)


def test_wrap_axis_off_work_zero():
    """A 轴线不过工件零点（index_center_mm = [0, 0, −15]）：刀尖到 A 轴线的距离仍是 19，正式程序出得来"""
    c = [0.0, 0.0, -15.0]
    p = cam.run(_setup(center=c))["data"]["programs"][0]
    assert p["release"] is not None, [x["text"] for x in p["checks"] if x["level"] == "error"]
    rad = [math.hypot(x["b"][1] - c[1], x["b"][2] - c[2]) for x in _feeds(p, c)[1:]]
    assert max(abs(v - (R + DEPTH)) for v in rad) < 1e-9


@pytest.mark.parametrize("post", MILL_POSTS)
def test_wrap_posts(post):
    """FANUC 写法各家、西门子（FGROUP(X,Y,Z,A) … FGROUP()）都出正式程序（回读一致）；海德汉的四轴联动没做，不出正式程序、说明原因"""
    p = cam.run(_setup(post))["data"]["programs"][0]
    t = (p["release"] or {}).get("text", "")
    if post == "heidenhain":
        assert p["release"] is None and any("海德汉的四轴联动（缠绕）还没做" in c["text"] for c in p["checks"])
        return
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert "A45.0 F904.7" in t.splitlines()
    if post == "siemens":
        assert "FGROUP(X,Y,Z,A)" in t and "FGROUP()" in t


def test_wrap_errors():
    """不是四轴立加（EX-5AX-AC 开了倾斜面）、没写半径、切深超过半径、缠绕里写钻孔：报设置错误"""
    r = cam.run(_setup(machine="EX-5AX-AC"))
    assert r["status"] == "failed" and "缠绕要在四轴机床上做" in r["messages"][0]
    s = _setup()
    s["program"]["ops"][0]["wrap"] = {}
    r = cam.run(s)
    assert r["status"] == "failed" and "wrap.radius_mm" in r["messages"][0]
    s = _setup()
    s["program"]["ops"][0]["moves"][1]["z"] = -25.0
    r = cam.run(s)
    assert r["status"] == "failed" and "超过圆柱半径" in r["messages"][0]
    s = _setup()
    s["program"]["ops"][0]["moves"].append({"t": "drill", "x": 0, "y": 0, "z": -3, "r": 2, "f": 100})
    r = cam.run(s)
    assert r["status"] == "failed" and "缠绕只收直线走刀" in r["messages"][0]


def test_sim_reads_four_axis_simultaneous():
    """仿真：A 轴立加上 X、A 同一段（没开刀尖跟随）按转台联动读——不再报“非 RTCP 的五轴程序读不了”；
    G01 只写 A 的段（环槽）也切削：A0 → A90、程序 Z10 是工件上从 (0, 0, 10) 转到 (0, 10, 0) 的圆弧，按 1° 拆 90 段"""
    lines = ("G21 G17 G90 G94", "T1 M06", "G54", "S1000 M03", "G91 G28 Z0.0", "G90", "G00 A0.0", "G43 Z20.0 H01",
             "G00 X0.0 Y0.0", "G01 Z10.0 F100.0", "A90.0 F500.0", "X5.0 A100.0", "M30")
    r = sim.parse("\n".join(lines), machines.get("EX-VMC4A"))
    assert not [w for w in r.get("warnings", r.get("warns", [])) if w.get("level") == "error"]
    fd = [x for x in r["moves"] if x["t"] == "feed"]
    ring = [x for x in fd if x["line"] == 11]
    assert len(ring) == 90 and ring[-1]["b"] == pytest.approx((0.0, 10.0, 0.0), abs=1e-9)
    assert all(abs(math.hypot(x["b"][1], x["b"][2]) - 10.0) < 1e-9 for x in ring)
    assert sum(x["deg_len"] for x in ring) == pytest.approx(90.0)
    last = [x for x in fd if x["line"] == 12]
    assert last[-1]["b"][0] == pytest.approx(5.0) and sum(x["deg_len"] for x in last) == pytest.approx(math.hypot(5.0, 10.0))
