"""ADR-0361：同 Y / 同 X 的竖直切削折线拟合成 G18 / G19 圆弧（对标清单 B12）"""

from __future__ import annotations

import copy
import math
import re

import numpy as np
import pytest

from analysis import cam
from analysis.cam import arcfit, posttrial, rs274, sim
from tests.verification import record, record_verdict

R, C = 20.0, (60.0, 45.0, -18.0)


def _rows(plane, n=7):
    """拱顶：7 行，每行是半径 20 的真圆弧（20°–160°，每 1° 一个点），xz = 沿 X 走（同 Y）、yz = 沿 Y 走（同 X），往复"""
    mv = []
    for k, v in enumerate(np.linspace(-12, 12, n)):
        t = np.linspace(math.radians(160), math.radians(20), 141)
        if k % 2:
            t = t[::-1]
        u, z = C[0 if plane == "xz" else 1] + R * np.cos(t), C[2] + R * np.sin(t)
        pts = [(a, C[1] + v, b) if plane == "xz" else (C[0] + v, a, b) for a, b in zip(u, z, strict=True)]
        mv += [{"t": "rapid", "x": pts[0][0], "y": pts[0][1], "z": 30.0},
               {"t": "feed", "x": pts[0][0], "y": pts[0][1], "z": pts[0][2], "f": 300.0}]
        mv += [{"t": "feed", "x": p[0], "y": p[1], "z": p[2], "f": 1500.0} for p in pts[1:]]
        mv += [{"t": "rapid", "x": pts[-1][0], "y": pts[-1][1], "z": 30.0}]
    return mv


def _prog(plane):
    p = copy.deepcopy(posttrial.mill_program())
    p["ops"] = [{"tool": {"n": 1, "d": 10.0, "kind": "endmill"}, "spindle": {"rpm": 6000}, "safe": 30.0, "title": "拱顶", "moves": _rows(plane)}]
    return p


def _run(plane, pid):
    return cam.run({**posttrial.mill_job(pid), "program": _prog(plane)})["data"]["programs"][0]


def _ok(r):
    errs = [c["text"] for c in r["checks"] if c["level"] == "error"]
    assert r["release"] is not None and not errs, errs
    return r["release"]["text"]


def _arcs(t):
    return [x for x in t.splitlines() if re.match(r"(N\d+ )?G0?[23] ", x)]


# ---- 拟合 ----

@pytest.mark.parametrize("plane", ["xz", "yz"])
def test_fit_vertical_rows(plane):
    """每行拟成一段圆弧，平面、圆心、转向对：G18 在 (Z, X) 里看、G19 在 (Y, Z) 里看，第一行（u 增大、过拱顶）分别是 G03 / G02；
    不开 planes 时不出平面圆弧"""
    mv = _rows(plane)
    out = arcfit.fit(mv, planes=True)
    arcs = [m for m in out if m["t"] == "arc"]
    assert len(arcs) == 7 and all(m["plane"] == plane for m in arcs)
    for m in arcs:
        assert abs(m["c" + ("x" if plane == "xz" else "y")] - C[0 if plane == "xz" else 1]) < 1e-6 and abs(m["cz"] - C[2]) < 1e-6
    assert arcs[0]["cw"] is (plane == "yz") and arcs[1]["cw"] is (plane == "xz")
    assert not [m for m in arcfit.fit(mv) if m["t"] == "arc"]


def test_fit_skips_wandering_rows():
    """Y 不恒定（斜着走）的折线不当 G18 拟合"""
    mv = _rows("xz")
    for i, m in enumerate(mv):
        if m["t"] == "feed" and m.get("f") == 1500.0:
            m["y"] += 1e-3 * (i % 3)
    assert not [m for m in arcfit.fit(mv, planes=True) if m.get("plane") == "xz"]


# ---- 正式程序 ----

@pytest.mark.parametrize("plane,g", [("xz", "G18"), ("yz", "G19")])
def test_fanuc_release_planes(plane, g):
    """FANUC：每行一段 G02 / G03（G18：X Z I K；G19：Y Z J K），前面写平面、后面回 G17；程序比照写直线的海德汉短 90 % 以上；
    仿真刀心点离理想圆 ≤ 0.002 mm"""
    t = _ok(_run(plane, "fanuc"))
    arcs = _arcs(t)
    assert len(arcs) == 7, arcs
    words = ("X", "Z", "I", "K") if plane == "xz" else ("Y", "Z", "J", "K")
    assert all(all(re.search(rf"\b{w}-?\d", x) for w in words) for x in arcs)
    lines = t.splitlines()
    for i, x in enumerate(lines):
        if x in arcs:                                  # 每行一段：前一行就是换平面，后面有回 G17
            assert lines[i - 1] == g and "G17" in lines[i + 1:i + 4], lines[i - 1:i + 4]
    assert t.count(g) == 7 and t.count("G17") >= 7
    plain = _ok(_run(plane, "heidenhain"))
    assert not _arcs(plain) and len(lines) < 0.1 * len(plain.splitlines())
    mach = cam.machines.get("EX-VMC")
    g_sim = cam._sim_gcode(_prog(plane), mach, {"post": "fanuc"})
    worst = 0.0
    for m in sim.parse(g_sim, mach)["moves"]:
        if m.get("arc"):
            x, y, z = m["b"]
            u = x if plane == "xz" else y
            worst = max(worst, abs(math.hypot(u - C[0 if plane == "xz" else 1], z - C[2]) - R))
    record((f"{g} 圆弧仿真刀心离理想圆最大偏差 mm（R20 拱顶）", f"{g} arc simulation max deviation from ideal circle mm (R20 arch)"),
           worst, 0.0, tol=0.002, rel=False)
    assert worst <= 0.002


@pytest.mark.parametrize("plane", ["xz", "yz"])
def test_siemens_release_planes(plane):
    """西门子 G2 / G3 带 K：回读不再把圆弧的 K 当车螺纹导程（修之前回读出 F−6.84，正式程序不输出）"""
    t = _ok(_run(plane, "siemens"))
    arcs = _arcs(t)
    assert len(arcs) == 7 and all(re.match(r"(N\d+ )?G[23] ", x) and " K" in x for x in arcs)
    record_verdict((f"西门子 {'G18' if plane == 'xz' else 'G19'} 圆弧回读与仿真一致", f"Siemens {'G18' if plane == 'xz' else 'G19'} arc readback matches simulation"),
                   "pass", "pass")


@pytest.mark.parametrize("pid", ["heidenhain", "okuma-osp-mill"])
def test_other_controls_keep_lines(pid):
    t = _ok(_run("xz", pid))
    assert not _arcs(t) and "G18" not in t


@pytest.mark.parametrize("plane", ["xz", "yz"])
def test_rs274_independent(plane):
    """LinuxCNC 的 rs274 独立解释正式程序：终点、圆弧转向（扫过的那段）都与自家回读一致"""
    if rs274.find() is None:
        pytest.skip("没有 rs274（scripts/fetch_rs274.sh）")
    t = _ok(_run(plane, "fanuc"))
    res = rs274.compare(t, False, cam.machines.get("EX-VMC"))
    assert res["ok"], res.get("why")
    record((f"rs274 独立解释 {'G18' if plane == 'xz' else 'G19'} 圆弧程序最大偏差 mm", f"rs274 independent {'G18' if plane == 'xz' else 'G19'} arc program max deviation mm"),
           res["max_dev_mm"], 0.0, tol=0.001, rel=False)
