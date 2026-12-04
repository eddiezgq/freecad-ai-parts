"""M49 P1 包 G：仿真量法（书 6 章②、11 章①）——铣削按刀位接触角量切宽（稳态取中位数、尖峰取最大并记位置），
车削切深按垂直于走刀方向的厚度量（45° 处不再跳变）。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis import cam
from analysis.cam import machines, sim
from tests.test_cam_mill_q3b import VMC, _prog, _slot
from tests.verification import record


@pytest.mark.parametrize("ae", [1.0, 2.5])
def test_engagement_angle_on_side_cut(ae):
    """先开 Ø10 槽，再沿槽壁偏 ae 走一刀：中位接触角 = arccos(1 − ae/R)；槽尾半圆处接触角变大，最大值与位置记下（原来整段中位数看不见）"""
    side = [{"t": "rapid", "x": 30, "y": 30 + ae, "z": 5}, {"t": "feed", "x": 30, "y": 30 + ae, "z": -3, "f": 200},
            {"t": "feed", "x": 70, "y": 30 + ae, "z": -3, "f": 600}, {"t": "rapid", "x": 70, "y": 30 + ae, "z": 5}]
    parsed = sim.parse(cam.post.post(_prog(_slot(3) + side), VMC), VMC)
    sim.simulate_mill(parsed, {"box": [0, 0, 100, 60], "top": 0.0}, {1: {"kind": "endmill", "d": 10.0}}, h=0.05)
    m = [x for x in parsed["moves"] if x.get("ae") is not None][-1]
    phi = math.degrees(math.acos(1 - ae / 5.0))
    got = float(sorted(m["_phis"])[len(m["_phis"]) // 2])
    record((f"侧铣 ae = {ae:g} 的接触角（中位）", f"side milling ae = {ae:g}: engagement angle (median)"), got, phi, tol=1.5,
           unit="°", formula="φ = arccos(1 − ae/R)")
    assert got == pytest.approx(phi, abs=1.5)
    assert m["phi_max"] > phi + 10 and m["phi_at"][0] > 60            # 槽尾半圆：接触角的尖峰在段尾
    assert m["ae_peak"] > m["ae"]


def test_turning_depth_of_cut_continuous_at_45_degrees():
    """书 6 章②：45° 锥面再车一刀、垂直切深 1 mm：量出 ≈ 1（原来 45° 处按纵向走刀算半径方向厚度，记 1.41；更陡时跳到轴向宽度）"""
    lathe = machines.get("EX-LATHE")
    s2 = 1 / math.sqrt(2)
    g = (f"G21 G18 G90 G40\nG99 T0101\nG97 S500 M03\nG00 X42. Z2.\nG00 X40. Z0.\nG01 X20. Z-10. F0.2\nG00 X42.\n"
         f"G00 Z{2 - s2:.4f}\nG00 X{40 - 2 * s2:.4f} Z{-s2:.4f}\nG01 X{20 - 2 * s2:.4f} Z{-10 - s2:.4f} F0.2\nG00 X42.\nM30\n")
    p = sim.parse(g, lathe)
    sim.simulate_turn(p, {"d": 40.0, "z_right": 0.0, "z_left": -60.0}, {1: {"kind": "turn"}}, h=0.01)
    ap = [m["ap"] for m in p["moves"] if m.get("ap")][-1]
    record(("45° 锥面垂直切深 1 mm 的仿真量值", "45° cone, 1 mm normal depth of cut: simulated"), ap, 1.0, tol=0.05, unit="mm",
           formula="ap = Σ removed·h · |uz| / Lz")
    assert ap == pytest.approx(1.0, abs=0.05)


def test_overtravel_reports_worst_amount():
    """书 27 章③：超程原来只报第一个越界采样点（安全高度 Z+5 处超 45 mm）；现在加报全程最多超多少——型腔底 Z−8 处多 13 mm，共 58 mm"""
    from tests import test_cam_machine_sim as MS

    p = MS._run({**MS.MILL, "machine_sim": {**MS.OK, "work_offset_mm": [0, 0, 0], "tools": {"1": {"tool": "EM10", "length_mm": 50}}}})
    msg = next(e for e in MS._errors(p) if "机床走不到" in e)
    assert "超出行程" in msg and "Z 轴全程最多超程 58.000 mm" in msg


def _exact_phis(moves, R, z_floor, step, use):
    """精确几何的接触角（不用网格）：刀位前半圆周（半径 R·(1 + 1e-4)、0.5° 一点）上的点，若与此前所有到底（z = z_floor）走刀的
    线段距离都大于 R，就还有料；侧壁从来不切，算有料。只算 use 里的段（与仿真统计同一批：到底、切到半层以上深的平走段），每段去掉起点"""
    th = np.radians(np.arange(720) * 0.5)
    done = []                                       # 已走过的到底线段 [x0, y0, x1, y1]
    out = []
    for i, (t, a, b) in enumerate(moves):
        a, b = np.asarray(a, float), np.asarray(b, float)
        floor = abs(a[2] - z_floor) < 1e-6 and abs(b[2] - z_floor) < 1e-6
        if i in use and math.hypot(*(b[:2] - a[:2])) >= step * 2:
            fwd = (b[:2] - a[:2]) / math.hypot(*(b[:2] - a[:2]))
            ring = np.stack([np.cos(th), np.sin(th)], 1)
            ring = ring[ring @ fwd >= -1e-9] * R * (1 + 1e-4)
            segs = np.asarray(done) if done else np.zeros((0, 4))
            for p in sim._seg_points(a[:2], b[:2], step)[1:]:
                q = ring + p
                near = segs[(np.minimum(segs[:, 0], segs[:, 2]) < p[0] + 2 * R) & (np.maximum(segs[:, 0], segs[:, 2]) > p[0] - 2 * R)
                            & (np.minimum(segs[:, 1], segs[:, 3]) < p[1] + 2 * R) & (np.maximum(segs[:, 1], segs[:, 3]) > p[1] - 2 * R)]
                cut = np.zeros(len(q), bool)
                if len(near):
                    s0, d = near[:, :2], near[:, 2:] - near[:, :2]
                    dd = np.maximum((d ** 2).sum(1), 1e-18)
                    u = np.clip(((q[:, None, :] - s0[None]) * d[None]).sum(2) / dd[None], 0.0, 1.0)
                    dist2 = ((q[:, None, :] - s0[None] - u[..., None] * d[None]) ** 2).sum(2)
                    cut = (dist2 <= R * R).any(1)
                out.append(360.0 * float((~cut).sum()) / 720)
                done.append([*(p - fwd * step), *p])  # 刀位一个个走过去：这一步扫过的也算切掉
        if t == "f" and floor:
            done.append([a[0], a[1], b[0], b[1]])
    return np.asarray(out)


def test_engagement_angle_matches_exact_geometry_on_freecad_adaptive():
    """书 11 章①：FreeCAD 1.0.2 自适应开粗（设定切宽 2 mm，接触角 53.1°）的真实刀路，仿真量出的接触角各分位（中位、90 %、95 %、99 %、最大）
    与不用网格的精确几何算法相差不超过 2°；精确算法也算出 99 % 分位超过设定 + 5°——拐角的接触角确实超了，提示“切宽没保持住”是真的"""
    import json
    from pathlib import Path

    fx = json.loads((Path(__file__).parent / "fixtures/cam-sim/freecad_adaptive_path.json").read_text(encoding="utf-8"))
    h, R = fx["h"], fx["tool_d"] / 2
    mv = [{"t": "rapid" if t == "r" else "feed", "a": tuple(a), "b": tuple(b), "line": i, "tool": 1, "f": 1000.0}
          for i, (t, a, b) in enumerate(fx["moves"])]
    sim.simulate_mill({"moves": mv}, {"box": (0, 0, 100, 60), "top": 0.0}, {1: {"kind": "endmill", "d": 2 * R}}, h=h)
    z_floor = min(m["b"][2] for m in mv if m["t"] == "feed")
    flat = [m for m in mv if m.get("_phis") is not None and abs(m["a"][2] - z_floor) < 1e-6 and abs(m["b"][2] - z_floor) < 1e-6]
    ap_top = max(m["ap"] for m in flat)
    use = [m for m in flat if m["ap"] >= 0.5 * ap_top]                  # 同 cam.adaptive_width：螺旋下刀到底那一圈不算
    got = np.concatenate([m["_phis"] for m in use])
    ref = _exact_phis(fx["moves"], R, z_floor, h / 2, {m["line"] for m in use})
    qs = (50, 90, 95, 99, 100)
    g, r = [float(np.percentile(got, q)) for q in qs], [float(np.percentile(ref, q)) for q in qs]
    worst = max(abs(x - y) for x, y in zip(g, r, strict=True))
    record(("FreeCAD 自适应开粗接触角：仿真与精确几何（各分位最大差）", "FreeCAD adaptive engagement angle: simulation vs exact geometry (worst percentile)"),
           worst, 0.0, tol=2.0, unit="°", formula="percentiles 50/90/95/99/100 of φ; exact: ring points farther than R from all earlier floor-level path")
    assert worst <= 2.0, (g, r)
    phi_set = math.degrees(math.acos(1 - 2.0 / R))
    assert r[3] > phi_set + cam.ADAPTIVE_PHI_TOL                      # 精确几何也超：提示是真的
