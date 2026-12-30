"""问渠CAM 2.5 轴工序的刀路连接（ADR-0274，对标清单 A14）：进给高度、螺旋 / 斜线下刀、不抬刀连接、最小抬刀。
标准题与解析式对照：螺旋每圈降深、斜线趟数与斜角、进给高度 = 上一层深度 + 安全距离、最小抬刀高度、不抬刀只在已铣区内。"""

from __future__ import annotations

import itertools
import math

import pytest

from analysis.cam import links2d as L


def _slope_deg(a, b):
    h = math.dist(a[:2], b[:2])
    return math.degrees(math.atan2(abs(a[2] - b[2]), h)) if h > 1e-12 else 90.0


def test_helix_points_standard():
    P, C, deg = (0.0, 0.0), (5.0, 0.0), 2.0
    pts = L.helix_points(P, C, 0.0, -3.0, deg)
    N = math.ceil(3.0 / (2 * math.pi * 5.0 * math.tan(math.radians(deg))))
    assert len(pts) == (N + 1) * L.HELIX_SEG
    # 每圈降 Δz / N：第一圈末回到 P 时 Z = −3 / N
    assert pts[L.HELIX_SEG - 1][2] == pytest.approx(-3.0 / N)
    assert math.dist(pts[L.HELIX_SEG - 1][:2], P) == pytest.approx(0.0, abs=1e-9)
    # 都在圆上、斜角不超过设定（折线弦比弧短一点，留 1 % 余量）
    full = [(P[0], P[1], 0.0), *pts]
    assert all(math.dist(p[:2], C) == pytest.approx(5.0, abs=1e-9) for p in full)
    assert max(_slope_deg(a, b) for a, b in itertools.pairwise(full)) <= deg * 1.01
    # 最后一整圈在底面、回到 P
    assert all(p[2] == pytest.approx(-3.0) for p in pts[-L.HELIX_SEG:])
    assert pts[-1] == (0.0, 0.0, -3.0)


def test_ramp_points_standard():
    path = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0)]     # 长 20
    pts = L.ramp_points(path, 0.0, -3.0, 2.0)
    need = 3.0 / math.tan(math.radians(2.0))
    n = math.ceil(need / 20.0)
    n += n % 2
    assert pts[-1] == (0.0, 0.0, -3.0)
    full = [(0.0, 0.0, 0.0), *pts]
    # 趟数为偶数、每趟降 Δz / n、斜角不超过设定
    turns = [p for p in pts if p[:2] == (10.0, 10.0)]
    assert len(turns) == n // 2
    assert turns[0][2] == pytest.approx(-3.0 / n)
    assert max(_slope_deg(a, b) for a, b in itertools.pairwise(full)) <= 2.0 + 1e-9
    assert L.ramp_points([(1.0, 1.0)], 0.0, -1.0, 2.0) is None


def _strip(z2=-6.0):
    """两层：第一层 Z−3 走一圈 40×10 的带子，第二层同一点下刀到 z2"""
    return [{"t": "rapid", "x": 0, "y": 0, "z": 5}, {"t": "feed", "x": 0, "y": 0, "z": -3, "f": 200},
            {"t": "feed", "x": 40, "y": 0, "z": -3, "f": 600}, {"t": "feed", "x": 40, "y": 10, "z": -3, "f": 600},
            {"t": "feed", "x": 0, "y": 10, "z": -3, "f": 600}, {"t": "rapid", "x": 0, "y": 10, "z": 5},
            {"t": "rapid", "x": 0, "y": 0, "z": 5}, {"t": "feed", "x": 0, "y": 0, "z": z2, "f": 200},
            {"t": "feed", "x": 40, "y": 0, "z": z2, "f": 600}, {"t": "rapid", "x": 40, "y": 0, "z": 5}]


def test_defaults_identity_and_validation():
    mv = _strip()
    out, info = L.relink(mv, d=10)
    assert out == mv and info["plunge"] == 0
    for kw in ({"entry": "spiral"}, {"retract": "half"}, {"ramp_deg": 0.0}, {"clear": -1.0, "feed_height": True}):
        with pytest.raises(ValueError):
            L.relink(mv, d=10, **kw)


def test_feed_height_standard():
    out, info = L.relink(_strip(), d=10, feed_height=True, clear=1.0)
    rap = [m for m in out if m["t"] == "rapid" and m["x"] == 0 and m["y"] == 0]
    # 第一层：料顶 = 毛坯顶 0 → 快速下到 0 + 1；第二层：刀下已铣到 −3 → 快速下到 −3 + 1
    assert [round(m["z"], 9) for m in rap] == [5, 1.0, 5, -2.0]
    assert info == {"plunge": 2, "helix": 0, "ramp": 0, "plunge_left": 2, "stay_down": 0, "retract_min": 0}
    # 下刀进给只走最后一段：第二层从 −2 进给到 −6
    i = next(k for k, m in enumerate(out) if m["t"] == "feed" and m["z"] == -6.0)
    assert out[i - 1]["z"] == pytest.approx(-2.0)


def test_ramp_entry_stays_on_path():
    out, info = L.relink(_strip(), d=10, entry="ramp", feed_height=True)
    assert info["ramp"] == 2 and info["plunge_left"] == 0
    # 斜线都在后面那段走刀路径（y = 0、0 ≤ x ≤ 20）上，斜角 ≤ 2°，最后回到下刀点到底
    seg = [m for m in out if m["t"] == "feed" and -6 < m["z"] < -3 - 1e-9 and m["y"] == 0]
    assert seg and all(0 <= m["x"] <= 20 + 1e-9 for m in seg)
    pts = [(m["x"], m["y"], m["z"]) for m in out if m["t"] == "feed"]
    assert max(_slope_deg(a, b) for a, b in itertools.pairwise(pts) if a[2] != b[2] and math.dist(a[:2], b[:2]) > 0) <= 2.0 + 1e-9


def _zig():
    """一层 Z−3：(0,0)→(40,0)→(40,8)→(0,8) 已铣 y −5..13；再到 (20,4) 下刀、走到 (30,4)"""
    return [{"t": "rapid", "x": 0, "y": 0, "z": 5}, {"t": "feed", "x": 0, "y": 0, "z": -3, "f": 200},
            {"t": "feed", "x": 40, "y": 0, "z": -3, "f": 600}, {"t": "feed", "x": 40, "y": 8, "z": -3, "f": 600},
            {"t": "feed", "x": 0, "y": 8, "z": -3, "f": 600}, {"t": "rapid", "x": 0, "y": 8, "z": 5},
            {"t": "rapid", "x": 20, "y": 4, "z": 5}, {"t": "feed", "x": 20, "y": 4, "z": -3, "f": 200},
            {"t": "feed", "x": 30, "y": 4, "z": -3, "f": 600}, {"t": "rapid", "x": 30, "y": 4, "z": 5}]


def test_stay_down_only_inside_cleared():
    out, info = L.relink(_zig(), d=10, stay_down=25)
    assert info["stay_down"] == 1
    k = next(i for i, m in enumerate(out) if m["t"] == "feed" and (m["x"], m["y"]) == (20, 4))
    assert out[k - 1]["t"] == "feed" and (out[k - 1]["x"], out[k - 1]["y"], out[k]["z"]) == (0, 8, -3)
    assert out[k]["f"] == 600                       # 平移按切削进给
    assert L.relink(_zig(), d=10, stay_down=10)[1]["stay_down"] == 0       # 距离 20.4 超过 10
    far = _zig()
    far[6] = {**far[6], "x": 60}
    far[7] = {**far[7], "x": 60}
    far[8] = {**far[8], "x": 70}
    assert L.relink(far, d=10, stay_down=100)[1]["stay_down"] == 0         # 平移带子经过没铣的料


def _zig_inner():
    """一层 Z−3：(−10,0)→(40,0)→(40,10)→(−10,10)→(0,5) 已铣 x −15..45、y −5..15；抬刀，到 (20,5) 下刀"""
    return [{"t": "rapid", "x": -10, "y": 0, "z": 5}, {"t": "feed", "x": -10, "y": 0, "z": -3, "f": 200},
            {"t": "feed", "x": 40, "y": 0, "z": -3, "f": 600}, {"t": "feed", "x": 40, "y": 10, "z": -3, "f": 600},
            {"t": "feed", "x": -10, "y": 10, "z": -3, "f": 600}, {"t": "feed", "x": 0, "y": 5, "z": -3, "f": 600},
            {"t": "rapid", "x": 0, "y": 5, "z": 5}, {"t": "rapid", "x": 20, "y": 5, "z": 5},
            {"t": "feed", "x": 20, "y": 5, "z": -3, "f": 200}, {"t": "feed", "x": 30, "y": 5, "z": -3, "f": 600},
            {"t": "rapid", "x": 30, "y": 5, "z": 5}]


def test_minimum_retract_standard():
    out, info = L.relink(_zig_inner(), d=10, retract="minimum", clear=1.0)
    assert info["retract_min"] == 1
    rap = [m for m in out if m["t"] == "rapid"]
    # 平移带子（半径 R + 格宽）全在已铣到 −3 的区域里：只抬到 −3 + 1
    assert [(m["x"], m["y"], m["z"]) for m in rap[1:3]] == [(0, 5, -2.0), (20, 5, -2.0)]
    far = _zig_inner()
    far[7], far[8], far[9] = {**far[7], "x": 60}, {**far[8], "x": 60}, {**far[9], "x": 70}
    out2, _ = L.relink(far, d=10, retract="minimum", clear=1.0)
    assert [m["z"] for m in out2 if m["t"] == "rapid"][1] == pytest.approx(1.0)    # 经过没铣的料：毛坯顶 0 + 1


def _square_pocket(z=-3.0, n=8):
    """60×56 的刀心区域，之字形，行距 8；下刀点在角上 (0, 0)"""
    mv = [{"t": "rapid", "x": 0, "y": 0, "z": 5}, {"t": "feed", "x": 0, "y": 0, "z": z, "f": 200}]
    for k in range(n):
        y = 8.0 * k
        xs = (0.0, 60.0) if k % 2 == 0 else (60.0, 0.0)
        if k:
            mv.append({"t": "feed", "x": xs[0], "y": y, "z": z, "f": 600})
        mv.append({"t": "feed", "x": xs[1], "y": y, "z": z, "f": 600})
    mv.append({"t": "rapid", "x": mv[-1]["x"], "y": mv[-1]["y"], "z": 5})
    return mv


def test_helix_inside_region_and_back_to_start():
    out, info = L.relink(_square_pocket(), d=10, entry="helix", feed_height=True)
    assert info["helix"] == 1 and info["ramp"] == 0
    hel = [m for m in out if m["t"] == "feed" and m["z"] > -3 + 1e-9]
    # 螺旋刀位都在刀心区域（0..60 × 0..56）里：整把刀不出型腔
    assert hel and all(0 <= m["x"] <= 60 and 0 <= m["y"] <= 56 for m in hel)
    k = next(i for i, m in enumerate(out) if m["t"] == "feed" and (m["x"], m["y"], m["z"]) == (0, 0, -3.0))
    assert out[k - 1]["z"] == pytest.approx(-3.0)     # 螺旋到底后在本层深度进给回下刀点
    # 区域太窄（带子宽 10）：螺旋放不下，自动改斜线
    _, info2 = L.relink(_strip(-3.0)[:5], d=10, entry="helix", feed_height=True)
    assert info2["helix"] == 0 and info2["ramp"] == 1


def test_stock_box_outside_is_air():
    mv = [{"t": "rapid", "x": -10, "y": 5, "z": 5}, {"t": "feed", "x": -10, "y": 5, "z": -3, "f": 200},
          {"t": "feed", "x": 50, "y": 5, "z": -3, "f": 600}, {"t": "rapid", "x": 50, "y": 5, "z": 5}]
    _, info = L.relink(mv, d=10, entry="ramp", stock_box=(0, 0, 40, 10))
    assert info["ramp"] == 0 and info["plunge_left"] == 0          # 毛坯外下刀：下面没料，不用斜线
    _, info = L.relink(mv, d=10, entry="ramp")
    assert info["ramp"] == 1                                         # 不给毛坯范围：按到处有料算


def test_link_spec_defaults_and_values():
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    op = SimpleNamespace(Label="型腔", LinkEntry="plunge", LinkRampAngle=2.0, LinkHelixDia=0.0, LinkFeedHeight=False,
                         LinkClear=1.0, LinkStayDown=0.0, LinkRetract="full", LinkLeadR=0.0)
    assert CO.link_spec(op) == {}
    assert CO.link_spec(SimpleNamespace(Label="旧")) == {}
    op2 = SimpleNamespace(**{**op.__dict__, "LinkEntry": "helix", "LinkRampAngle": 3.0, "LinkHelixDia": 8.0, "LinkFeedHeight": True,
                             "LinkClear": 0.5, "LinkStayDown": 20.0, "LinkRetract": "minimum", "LinkLeadR": 3.0})
    assert CO.link_spec(op2) == {"entry": "helix", "retract": "minimum", "ramp_deg": 3.0, "feed_height": True, "helix_d_mm": 8.0,
                                 "clear_mm": 0.5, "stay_down_mm": 20.0, "lead_r_mm": 3.0}
    for bad in ({"LinkEntry": "spiral"}, {"LinkRetract": "half"}, {"LinkRampAngle": 95.0}, {"LinkStayDown": -1.0}):
        with pytest.raises(CO.CamObjError):
            CO.link_spec(SimpleNamespace(**{**op.__dict__, **bad}))


# ---------------------------------------------------------------- FreeCAD 端到端
def _two_pockets():
    import FreeCAD
    import Part

    blk = Part.makeBox(120, 80, 30)
    shape = blk.cut(Part.makeBox(40, 30, 12, FreeCAD.Vector(10, 25, 18))).cut(Part.makeBox(40, 30, 12, FreeCAD.Vector(70, 25, 18)))
    return shape.fuse(Part.makeCylinder(6, 12, FreeCAD.Vector(30, 40, 18))).removeSplitter()


@pytest.mark.freecad
def test_freecad_pocket_linking_end_to_end():
    """双型腔件：缺省刀路不变；进给高度 + 螺旋 / 斜线 + 最小抬刀：仿真无过切、机床仿真通过、比原来快"""
    import FreeCAD
    import numpy as np

    from analysis import cam
    from analysis.cam import machines, sim
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    shape = _two_pockets()
    em = TL.get(TL.load(), "EM10")
    base = {"type": "pocket", "tool": em, "number": 1, "rpm": 4000, "feed_mm_min": 600, "plunge_mm_min": 200, "step_down_mm": 3}
    p0, stock = cam_fc.program(shape, [base])
    p1, _ = cam_fc.program(shape, [{**base, "link": {}}])
    assert p0["ops"][0]["moves"] == p1["ops"][0]["moves"]
    p2, _ = cam_fc.program(shape, [{**base, "link": {"feed_height": True, "entry": "helix", "retract": "minimum"}}])
    mv0, mv2 = p0["ops"][0]["moves"], p2["ops"][0]["moves"]
    # 不再有从毛坯顶以上一路进给扎到底的下刀
    def deep_plunges(mv):
        return sum(1 for a, b in itertools.pairwise(mv) if b["t"] == "feed" and math.dist((a["x"], a["y"]), (b["x"], b["y"])) < 1e-6
                   and a["z"] > 0 and b["z"] < -3)
    assert deep_plunges(mv0) > 10 and deep_plunges(mv2) == 0
    times = {}
    for name, prog in (("base", p0), ("link", p2)):
        r = cam.run({"mode": "program", "machine": "EX-VMC", "program": prog, "stock": stock, "post": "fanuc",
                     "machine_sim": {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}})
        assert r["status"] == "ok", r["messages"]
        p = r["data"]["programs"][0]
        assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
        times[name] = p["time"]["total_s"]
        # 仿真高度图与零件比：不低于零件表面（不过切），型腔底铣到 −12
        s = sim.simulate_mill(sim.parse(p["gcode"], machines.get("EX-VMC")), {"box": stock["box"], "top": 0.0},
                              {1: {"kind": "endmill", "d": 10.0}})
        X, Y = np.meshgrid(s["x"], s["y"], indexing="ij")
        pocket = (((X > 10) & (X < 50)) | ((X > 70) & (X < 110))) & (Y > 25) & (Y < 55) & (np.hypot(X - 30, Y - 40) > 6)
        inside = (X > 0.05) & (X < 119.95) & (Y > 0.05) & (Y < 79.95)
        assert float((s["H"] - np.where(pocket, -12.0, 0.0))[inside].min()) >= -0.02
        i, j = int(np.argmin(np.abs(s["x"] - 90))), int(np.argmin(np.abs(s["y"] - 40)))
        assert float(s["H"][i, j]) == pytest.approx(-12.0, abs=0.02)
        print(name, p["time"])
    p3, _ = cam_fc.program(shape, [{**base, "link": {"feed_height": True}}])
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": p3, "stock": stock,
                 "machine_sim": {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}})
    print("feed_height", r["data"]["programs"][0]["time"])
    assert r["data"]["programs"][0]["time"]["total_s"] < (0.85 if int(FreeCAD.Version()[0]) < 26 else 0.9) * times["base"]      # 26.3 原来的刀路抬刀已经少了一半
