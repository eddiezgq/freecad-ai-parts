"""ADR-0390：平滑轮廓斜线下刀（对标清单 A14）。修之前下刀方式没有 profile（relink 报“不认识”、连接设置报错），全红；修之后绿。"""

from __future__ import annotations

import itertools
import math

import pytest

from analysis.cam import links2d as L


def _ring(a, z, start=True):
    pts = [(0, -a), (a, -a), (a, a), (-a, a), (-a, -a), (0, -a)]
    head = [{"t": "rapid", "x": 0.0, "y": -a, "z": 5.0}, {"t": "feed", "x": 0.0, "y": -a, "z": z, "f": 100}] if start else \
        [{"t": "feed", "x": 0.0, "y": -a, "z": z, "f": 500}]
    return head + [{"t": "feed", "x": float(x), "y": float(y), "z": z, "f": 500} for x, y in pts[1:]]


def test_profile_ramp_points_standard():
    """边长 20 的方框（周长 80）从 0 降到 −6、2°：圈数 ⌈6 / (80·tan2°)⌉ = 3，每圈降 2；一路沿轮廓同向走、不掉头，
    斜角不超过 2°，回到起点正好 −6"""
    loop = [(0, -10), (10, -10), (10, 10), (-10, 10), (-10, -10), (0, -10)]
    pts = L.profile_ramp_points(loop, 0.0, -6.0, 2.0)
    n = math.ceil(6 / (80 * math.tan(math.radians(2))))
    assert n == 3 and len(pts) == 5 * n
    assert pts[-1] == (0, -10, -6.0)
    full = [(0, -10, 0.0)] + pts
    for (a, b) in itertools.pairwise(full):
        dxy = math.dist(a[:2], b[:2])
        assert b[2] <= a[2] + 1e-12 and (a[2] - b[2]) <= dxy * math.tan(math.radians(2)) + 1e-9
    assert [p[:2] for p in pts[:5]] == [tuple(map(float, q)) for q in loop[1:]] or [p[:2] for p in pts[:5]] == loop[1:]
    assert pts[4][2] == pytest.approx(-2.0) and pts[9][2] == pytest.approx(-4.0)
    assert L.profile_ramp_points([(0, 0), (10, 0)], 0, -1, 2) is None          # 不封闭


def test_relink_profile_vs_ramp():
    """两圈方框型腔（刀 Ø10）：profile 沿下刀那一圈一路降（不掉头），ramp 来回；不封闭的路径 profile 改来回斜线"""
    mv = _ring(10, -3) + _ring(15, -3, start=False)
    out, info = L.relink(mv, d=10, top=0.0, entry="profile", ramp_deg=2.0)
    assert info["profile"] == 1 and info["ramp"] == 0 and info["plunge_left"] == 0
    ent = [m for m in out if m.get("entry")]
    dirs = [(b["x"] - a["x"], b["y"] - a["y"]) for a, b in itertools.pairwise(ent)]
    for u, v in itertools.pairwise(dirs):                                       # 相邻两段不掉头（转角 ≤ 90°）
        assert u[0] * v[0] + u[1] * v[1] >= -1e-9
    assert ent[-1]["z"] == pytest.approx(-3.0) and (ent[-1]["x"], ent[-1]["y"]) == (0.0, -10.0)
    _o2, i2 = L.relink(mv, d=10, top=0.0, entry="ramp", ramp_deg=2.0)
    assert i2["ramp"] == 1
    opn = [{"t": "rapid", "x": 0.0, "y": 0.0, "z": 5.0}, {"t": "feed", "x": 0.0, "y": 0.0, "z": -2.0, "f": 100},
           {"t": "feed", "x": 40.0, "y": 0.0, "z": -2.0, "f": 500}]
    _o3, i3 = L.relink(opn, d=10, top=0.0, entry="profile", ramp_deg=2.0)
    assert i3["profile"] == 0 and i3["ramp"] == 1


def test_link_spec_profile():
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    assert CO.link_spec(SimpleNamespace(Label="型腔", LinkEntry="profile")) == {"entry": "profile"}


@pytest.mark.freecad
def test_freecad_pocket_profile_ramp():
    """双型腔件（ADR-0274 同一件）：平滑轮廓斜线下刀——有料的下刀处没有直插（10 处沿轮廓、10 处来回斜线），仿真不过切、型腔铣到底，机床仿真通过"""
    import numpy as np

    from analysis import cam
    from analysis.cam import machines, sim
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from tests.test_cam_links2d_0274 import _two_pockets

    shape = _two_pockets()
    em = TL.get(TL.load(), "EM10")
    base = {"type": "pocket", "tool": em, "number": 1, "rpm": 4000, "feed_mm_min": 600, "plunge_mm_min": 200, "step_down_mm": 3}
    p0, _ = cam_fc.program(shape, [base])
    _out, info = L.relink(p0["ops"][0]["moves"], d=10, top=0.0, entry="profile")
    assert info["profile"] == 10 and info["ramp"] == 10 and info["plunge_left"] == 0   # 下刀那圈封闭的 10 处沿轮廓降，其余来回斜线
    p, stock = cam_fc.program(shape, [{**base, "link": {"entry": "profile"}}])
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": p, "stock": stock, "post": "fanuc",
                 "machine_sim": {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}})
    q = r["data"]["programs"][0]
    assert q["release"] is not None, [c["text"] for c in q["checks"] if c["level"] == "error"]
    s = sim.simulate_mill(sim.parse(q["gcode"], machines.get("EX-VMC")), {"box": stock["box"], "top": 0.0}, {1: {"kind": "endmill", "d": 10.0}})
    X, Y = np.meshgrid(s["x"], s["y"], indexing="ij")
    pocket = (((X > 10) & (X < 50)) | ((X > 70) & (X < 110))) & (Y > 25) & (Y < 55) & (np.hypot(X - 30, Y - 40) > 6)
    inside = (X > 0.05) & (X < 119.95) & (Y > 0.05) & (Y < 79.95)
    assert float((s["H"] - np.where(pocket, -12.0, 0.0))[inside].min()) >= -0.02
    i, j = int(np.argmin(np.abs(s["x"] - 90))), int(np.argmin(np.abs(s["y"] - 40)))
    assert float(s["H"][i, j]) == pytest.approx(-12.0, abs=0.02)
