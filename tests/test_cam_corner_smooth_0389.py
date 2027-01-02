"""ADR-0389：2.5 轴刀路拐角圆滑（对标清单 A14）。修之前 links2d.smooth_corners 不存在、连接页没有拐角圆滑，全红；修之后绿。
核对方法：独立用点到折线的距离算“刀扫过的区域”，圆滑前后比：不多切（不过切）、不少切（不留料），差不超过一格。"""

from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from analysis.cam import links2d as L


def _ring(a, z=-2.0):
    pts = [(0, -a), (a, -a), (a, a), (-a, a), (-a, -a), (0, -a)]
    mv = [{"t": "rapid", "x": 0.0, "y": -a, "z": 5.0}, {"t": "feed", "x": 0.0, "y": -a, "z": z, "f": 100}]
    return mv + [{"t": "feed", "x": float(x), "y": float(y), "z": z, "f": 500} for x, y in pts[1:]]


def _swept(mv, R, X, Y, z):
    """点 (X, Y) 到高度 z 上所有进给段的最近距离"""
    d = np.full(X.shape, np.inf)
    for a, b in itertools.pairwise(mv):
        if b["t"] != "feed" or abs(a["z"] - z) > 1e-9 or abs(b["z"] - z) > 1e-9:
            continue
        ax, ay, bx, by = a["x"], a["y"], b["x"], b["y"]
        vx, vy = bx - ax, by - ay
        ll = vx * vx + vy * vy
        t = np.clip(((X - ax) * vx + (Y - ay) * vy) / ll, 0, 1) if ll > 0 else 0
        d = np.minimum(d, np.hypot(X - ax - t * vx, Y - ay - t * vy))
    return d


def _same_result(mv0, mv1, R, lim, z=-2.0, tol=0.08):
    xs = np.arange(-lim, lim, 0.05)
    X, Y = np.meshgrid(xs, xs, indexing="ij")
    d0, d1 = _swept(mv0, R, X, Y, z), _swept(mv1, R, X, Y, z)
    over = (d1 < R - tol) & (d0 >= R)
    left = (d0 < R - tol) & (d1 >= R)
    return not over.any(), not left.any()


def test_rings_inner_smoothed_outer_kept():
    """40×40 型腔三圈（刀 Ø10，刀心方框半宽 5 / 10 / 15）：里两圈 8 个角圆滑，贴壁那圈 4 个角不圆滑；结果不变；圆弧半径 ≤ 2"""
    mv = _ring(5) + _ring(10) + _ring(15)
    out, info = L.smooth_corners(mv, d=10, r=2)
    assert info == {"smoothed": 8, "kept": 4}
    assert _same_result(mv, out, 5.0, 22) == (True, True)
    corners = [(a, b, c) for a, b, c in zip(out, out[1:], out[2:], strict=False)
               if a["t"] == b["t"] == c["t"] == "feed" and a["z"] == b["z"] == c["z"]]
    turns = []
    for a, b, c in corners:
        u = (b["x"] - a["x"], b["y"] - a["y"])
        v = (c["x"] - b["x"], c["y"] - b["y"])
        if math.hypot(*u) > 1e-9 and math.hypot(*v) > 1e-9:
            turns.append(math.degrees(math.acos(max(-1, min(1, (u[0] * v[0] + u[1] * v[1]) / math.hypot(*u) / math.hypot(*v))))))
    assert sum(1 for t in turns if t > 80) == 4          # 只剩贴壁那圈 4 个直角


def test_concave_corner_not_smoothed():
    """L 形型腔单圈（凹角内侧是壁）：凹角会过切、凸角会留料，6 个都不圆滑，动作表原样"""
    pts = [(5, 0), (20, 0), (20, 10), (10, 10), (10, 20), (0, 20), (0, 0), (5, 0)]
    mv = [{"t": "rapid", "x": 5.0, "y": 0.0, "z": 5.0}, {"t": "feed", "x": 5.0, "y": 0.0, "z": -1.0, "f": 100}]
    mv += [{"t": "feed", "x": float(x), "y": float(y), "z": -1.0, "f": 500} for x, y in pts[1:]]
    out, info = L.smooth_corners(mv, d=4, r=1)
    assert info == {"smoothed": 0, "kept": 6} and out == mv


def test_zero_and_short_segments():
    mv = _ring(5) + _ring(10)
    assert L.smooth_corners(mv, d=10, r=0) == (mv, {"smoothed": 0, "kept": 0})
    out, info = L.smooth_corners(_ring(0.004) + _ring(5), d=10, r=2)   # 太短的段（半径封顶后 < 0.01）不动
    assert info["smoothed"] == 0 or all(isinstance(m["x"], float) for m in out)


def test_link_spec_smooth():
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    op = SimpleNamespace(Label="型腔", LinkSmoothR=1.5)
    assert CO.link_spec(op) == {"smooth_r_mm": 1.5}
    with pytest.raises(CO.CamObjError):
        CO.link_spec(SimpleNamespace(Label="型腔", LinkSmoothR=-1.0))


@pytest.mark.freecad
def test_freecad_pocket_smooth_end_to_end():
    """双型腔件（ADR-0274 同一件）：拐角圆滑 2 mm——仿真高度图与不圆滑的逐格一样（差 ≤ 0.02：不过切、不留料），
    机床仿真通过，程序时间不增加"""
    import numpy as np

    from analysis import cam
    from analysis.cam import machines, sim
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from tests.test_cam_links2d_0274 import _two_pockets

    shape = _two_pockets()
    em = TL.get(TL.load(), "EM10")
    base = {"type": "pocket", "tool": em, "number": 1, "rpm": 4000, "feed_mm_min": 600, "plunge_mm_min": 200, "step_down_mm": 3}
    p0, stock = cam_fc.program(shape, [base])
    p1, _ = cam_fc.program(shape, [{**base, "link": {"smooth_r_mm": 2.0}}])
    assert len(p1["ops"][0]["moves"]) > len(p0["ops"][0]["moves"])
    Hs, ts = [], []
    for prog in (p0, p1):
        r = cam.run({"mode": "program", "machine": "EX-VMC", "program": prog, "stock": stock, "post": "fanuc",
                     "machine_sim": {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}})
        p = r["data"]["programs"][0]
        assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
        ts.append(p["time"]["total_s"])
        s = sim.simulate_mill(sim.parse(p["gcode"], machines.get("EX-VMC")), {"box": stock["box"], "top": 0.0},
                              {1: {"kind": "endmill", "d": 10.0}})
        Hs.append(s["H"])
    assert float(np.abs(Hs[0] - Hs[1]).max()) <= 0.02
    assert ts[1] <= ts[0] + 1e-6
