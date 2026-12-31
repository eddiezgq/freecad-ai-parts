"""ADR-0373：车削圆弧输出（对标清单 B12）——车削轮廓上的圆角、圆弧写成 G02 / G03 X Z I K（I 是半径值的圆心增量），
仿真用的程序与正式程序同一个拟合，回读逐段一致。
修之前：车削程序只有 G00 / G01 / G32，圆角是几十段短直线（test_fillet_part_posts_arcs、test_siemens_manual_example 红）；
大隈车床代码表没有 G02 / G03（大隈正式程序不出，红）。修之后绿。"""

from __future__ import annotations

import itertools
import math
import re

import pytest

from analysis import cam
from analysis.cam import arcfit as A
from analysis.cam import machines, postproc
from analysis.cam.post import num
from tests.verification import record

N = 28                                         # 圆角 R5 按弦高 ≈ 0.002 mm 取点（同 cam_doc._section_segments）
FILLET = [(round(20 + 5 * math.sin(t * math.pi / 2 / N), 4), round(2 * (15 - 5 * math.cos(t * math.pi / 2 / N)), 4)) for t in range(N + 1)]
SETUP = {"mode": "turn", "machine": "EX-LATHE", "profile": [(0, 20), (20, 20)] + FILLET[1:] + [(50, 30)], "stock_d_mm": 34,
         "machine_sim": {"tools": {str(i): {"tool": "TR-CNMG"} for i in range(1, 7)}}}


def _quarter(r0=10.0, R=4.0, n=32):
    """(Z, 直径) 折线：Z 从 0 往负走，凹圆角圆心 (Z −0, 半径 r0 + R)，从底部顺时针转到最左（Z −R）"""
    mv = []
    for k in range(1, n + 1):
        a = -math.pi / 2 - k * (math.pi / 2) / n
        mv.append({"t": "feed", "x": 2 * (r0 + R + R * math.sin(a)), "z": R * math.cos(a), "f": 0.15})
    return mv


def test_fit_quarter_fillet_arc_and_radial_bound():
    """凹圆角折线 → 一段 G02 圆弧（圆心、半径对）；近乎竖直的一段照写直线；圆弧沿半径离折线 ≤ LATHE_RTOL_MM"""
    run = _quarter()
    moves = [{"t": "rapid", "x": 20.0, "z": 2.0}, {"t": "feed", "x": 20.0, "z": 0.0, "f": 0.15}] + run
    out, idx = A._fit_lathe(moves, 0.002, set())
    arcs = [m for m in out if m["t"] == "arc"]
    assert len(arcs) == 1 and arcs[0]["cw"] is True                       # Z 向右、半径向上看：底部 → 左边是顺时针 = G02
    a = arcs[0]
    assert abs(a["cz"]) < 1e-6 and abs(a["cr"] - 14.0) < 1e-6
    assert out[-1]["t"] == "feed" and out[-1] is run[-1]                  # 最后近乎竖直的几段照写直线
    assert idx[len(moves)] == len(out)
    # 圆弧覆盖的那几段：每个 Z 上圆弧与折线的半径差
    k = next(i for i, m in enumerate(run) if m is not None and abs(m["z"] - a["z"]) < 1e-12 and abs(m["x"] - a["x"]) < 1e-12)
    pts = [(0.0, 10.0)] + [(m["z"], m["x"] / 2) for m in run[:k + 1]]
    worst = 0.0
    for (z0, r0), (z1, r1) in itertools.pairwise(pts):
        for s in (0.25, 0.5, 0.75):
            z, rl = z0 + (z1 - z0) * s, r0 + (r1 - r0) * s
            ra = a["cr"] - math.sqrt(max(4.0 ** 2 - (z - a["cz"]) ** 2, 0.0))
            worst = max(worst, abs(ra - rl))
    assert worst <= A.LATHE_RTOL_MM + 1e-9


def test_cycle_indices_follow_fit():
    """固定循环展开的段不拟合，循环的下标跟着改"""
    pre = [{"t": "rapid", "x": 20.0, "z": 2.0}, {"t": "feed", "x": 20.0, "z": 0.0, "f": 0.15}]
    cyc_moves = [{"t": "feed", "x": 30.0 - i, "z": -i * 1.0, "f": 0.3} for i in range(5)]
    q = _quarter()
    moves = pre + q + [{"t": "rapid", "x": 40.0, "z": 2.0}] + cyc_moves
    i0 = len(pre) + len(q) + 1
    op = {"tool": {"n": 1}, "spindle": {"rpm": 500}, "moves": moves, "cycles": [{"type": "G71", "i0": i0, "i1": i0 + 5}]}
    out = A.apply_lathe({"ops": [op]}, 0.002)["ops"][0]
    c = out["cycles"][0]
    assert out["moves"][c["i0"]:c["i1"]] == cyc_moves


def test_siemens_manual_example():
    """SINUMERIK 840D sl 编程手册 12/2019 车削例 2：起点 X40 Z−25，G3 … I−3.335 K−29.25，圆心绝对值写 I=AC(33.33) K=AC(−54.25)——
    增量 I 是半径值（33.33 / 2 − 40 / 2）。手册例子的终点不严格在圆上，这里终点取同一个圆上 Z −75 那一点"""
    cr, cz = 33.33 / 2, -54.25
    R = math.hypot(20.0 - cr, -25.0 - cz)
    x1 = round(2 * (cr + math.sqrt(R * R - (-75.0 - cz) ** 2)), 3)
    mv = {"t": "arc", "x": x1, "z": -75.0, "cz": cz, "cr": cr, "cw": False}
    i, k = A.lathe_ik(mv, (40.0, -25.0), num)
    assert abs(float(i) + 3.335) <= 0.001 and abs(float(k) + 29.25) <= 0.001
    record(("车削圆弧 I（半径值增量）：西门子 840D sl 编程手册车削例 2", "turning arc I (radius increment): SINUMERIK 840D sl manual turning example 2"),
           float(i), -3.335, tol=0.001, rel=False, unit="mm", formula="I = 33.33/2 − 40/2")


def test_ik_on_grid_and_radius_consistent():
    """写出来的 I K 落在 0.001 网格上，回读的圆心到写出来的起点、终点半径差 ≤ 0.002（sim.ARC_TOL_MM）"""
    cases = [(14.2013, -20.7991, 4.2013, -1.5679, -3.0)]                 # 圆心 (半径, Z)、圆弧半径、起点角、终点角
    cases += [(6.1234, -3.0007, 3.9017, 0.3, 2.6), (25.0, -10.0, 12.3456, -2.9, -0.4)]
    for cr, cz, R, a0, a1 in cases:
        x0, z0 = round(2 * (cr + R * math.sin(a0)), 3), round(cz + R * math.cos(a0), 3)
        x1, z1 = round(2 * (cr + R * math.sin(a1)), 3), round(cz + R * math.cos(a1), 3)
        mv = {"x": x1, "z": z1, "cz": cz, "cr": cr}
        i, k = A.lathe_ik(mv, (x0, z0), num)
        assert re.fullmatch(r"-?\d+\.\d{1,3}", i) and re.fullmatch(r"-?\d+\.\d{1,3}", k)
        ci, ck = float(x0) / 2 + float(i), z0 + float(k)
        assert abs(math.hypot(ci - x0 / 2, ck - z0) - math.hypot(ci - x1 / 2, ck - z1)) <= 0.002


@pytest.mark.parametrize("ctl,arcs", [("fanuc", True), ("siemens", True), ("okuma-osp-lathe", True), ("haas-lathe", True),
                                      ("num-flexium", False)])
def test_fillet_part_posts_arcs(ctl, arcs):
    """带 R5 圆角的轴：精车轮廓的圆角写成圆弧（发格、NUM 的圆弧写法没做，照写直线）；仿真用的程序、正式程序回读逐段一致；不报过切"""
    r = cam.run({**SETUP, "post": ctl})
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][1]                                      # 圆角在第二次装夹（左端）
    rel = p["release"]
    assert rel, [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert not any("过切" in c["text"] for c in p["checks"])
    sim_arcs = [ln for ln in p["gcode"].splitlines() if ln.startswith(("G02", "G03"))]
    g = ("G2 ", "G3 ") if ctl == "siemens" else ("G02", "G03")
    rel_arcs = [ln for ln in rel["text"].splitlines() if ln.startswith(g) and " I" in ln and " K" in ln]
    assert bool(sim_arcs) == arcs and bool(rel_arcs) == arcs
    back = postproc.to_fanuc(rel["text"], ctl, True)
    assert cam._same_path(p["gcode"], back, machines.get("EX-LATHE"))
    if arcs:
        fin = p["gcode"].split("精车轮廓")[1].splitlines()
        n_lines = sum(1 for ln in fin if ln.startswith(("X", "Z", "G01")))
        assert n_lines <= 10                                          # 原来圆角是 28 段短直线
        i, k = (float(re.search(rf"\b{a}([-\d.]+)", sim_arcs[-1]).group(1)) for a in ("I", "K"))
        assert abs(math.hypot(i, k) - 4.2) <= 0.002                  # 刀尖圆弧补偿后的圆角：R5 − rε 0.8
        if ctl == "fanuc":
            record(("车削圆弧：R5 圆角精车（刀尖 R0.8 补偿）写成 G02，圆弧半径", "turning arcs: R5 fillet finish (nose R0.8 compensated) posted as G02, arc radius"),
                   math.hypot(i, k), 4.2, tol=0.002, rel=False, unit="mm", formula="R − rε = 5 − 0.8")
