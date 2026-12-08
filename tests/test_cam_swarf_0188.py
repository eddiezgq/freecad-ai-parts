"""ADR-0188（书 21 章②⑤）：侧刃铣两点贴合、锥度立铣刀。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis import cam
from analysis.cam import dexel as D
from analysis.cam import fiveaxis as FA
from tests.verification import record, record_verdict


def _twisted(n=41, twist=30.0, h=20.0):
    """扭曲直纹面：底边沿 X（y = 0、z = 0），顶边（z = h）绕 Z 转 twist"""
    x = np.linspace(-30.0, 30.0, n)
    b = np.c_[x, np.zeros(n), np.zeros(n)]
    th = math.radians(twist)
    t = np.c_[x * math.cos(th), x * math.sin(th), np.full(n, h)]
    return b, t


def test_two_point_beats_single_point_on_twisted_surface():
    """书 21 章② 验收：两端导线扭 30° 的直纹面，Ø10 圆柱刀——两点贴合（直纹线 0.2、0.8 两处各偏一个半径）的最大偏差
    （过切、剩料取大）比单点偏置小；逐个刀位取偏差小的（swarf_best）都选两点"""
    b, t = _twisted()
    R = 5.0
    t1, a1 = FA.swarf(b, t, R)
    t2, a2 = FA.swarf_two_point(b, t, R)
    c1 = FA.swarf_check(b, t, t1, a1, R, skip=2)
    c2 = FA.swarf_check(b, t, t2, a2, R, skip=2)
    e1, e2 = max(c1["overcut_mm"], c1["leftover_mm"]), max(c2["overcut_mm"], c2["leftover_mm"])
    record(("扭曲直纹面两点贴合 / 单点偏置最大偏差", "two-point / single-point max deviation on a twisted ruled surface"), e2 / e1, 0.64,
           tol=0.36, unit="", formula="< 1")
    assert e2 < e1
    best = FA.swarf_best(b, t, R)
    assert best["two_point"].all()


def test_two_point_equals_single_on_developable():
    """可展面（圆锥台）上法向沿直纹线不变：两点贴合与单点偏置是同一个刀位，swarf_best 照旧取单点（例子 3 不变）"""
    n = 61
    th = np.radians(np.linspace(0.0, 360.0, n))
    b = np.c_[75 * np.cos(th), 75 * np.sin(th), np.full(n, -15.0)]
    rt = 75 - 15 * math.tan(math.radians(15))
    t = np.c_[rt * np.cos(th), rt * np.sin(th), np.zeros(n)]
    t1, a1 = FA.swarf(b, t, 5.0, below=1.0)
    t2, a2 = FA.swarf_two_point(b, t, 5.0, below=1.0)
    assert np.abs(a1 - a2).max() < 1e-9 and np.abs(t1 - t2).max() < 1e-9
    best = FA.swarf_best(b, t, 5.0, below=1.0)
    assert not best["two_point"].any() and np.allclose(best["tips"], t1)


def test_taper_tool_on_draft_wall_is_vertical():
    """书 21 章⑤ 验收：拔模 5° 的斜壁（往上外倾），半锥角 5° 的锥度刀——刀轴竖直，刀尖圆心离壁底 r₀，逐条直纹线偏差 < 0.001"""
    a = 5.0
    y = np.linspace(-20, 20, 21)
    b = np.c_[np.full(21, 10.0), y, np.zeros(21)]
    t = np.c_[np.full(21, 10.0 + 20 * math.tan(math.radians(a))), y, np.full(21, 20.0)]
    tips, axes = FA.swarf_taper(b, t, 3.0, a, side=-1)
    assert np.abs(axes - [0, 0, 1]).max() < 1e-12
    assert np.abs(tips[:, 0] - 7.0).max() < 1e-12 and np.abs(tips[:, 2]).max() < 1e-12
    err = FA.ruling_errors(b, t, tips, axes, 3.0, a)
    record(("锥度刀贴拔模壁的偏差", "taper tool on a draft wall deviation"), float(np.abs(err).max()), 0.0, tol=1e-3, unit="mm",
           formula="半锥角 = 拔模角")
    assert np.abs(err).max() < 1e-3
    tc, ac = FA.swarf_taper(b, t, 3.0, 0.0, side=-1)             # α = 0 与圆柱刀的 swarf 相同
    tc0, ac0 = FA.swarf(b, t, 3.0, side=-1)
    assert np.allclose(tc, tc0) and np.allclose(ac, ac0)


def test_taper_dexel_shape():
    """dexel 锥度刀：刀尖平面半径 d/2，刃长处半径 d/2 + L·tan α；带刀尖圆角时刃长处半径不变、刀尖处收进"""
    T = D.Tool.from_spec({"kind": "taper", "d": 6, "half_angle": 5, "L": 20})
    assert T.frusta == [(0.0, 20.0, 3.0, pytest.approx(3 + 20 * math.tan(math.radians(5))))]
    Tc = D.Tool.from_spec({"kind": "taper", "d": 6, "half_angle": 5, "L": 20, "corner_r": 0.5})
    assert Tc.radius == pytest.approx(T.radius) and Tc.frusta[0][2] < 3.0


def test_taper_swarf_program_runs():
    """斜放圆锥面（半锥角 15°）用半锥角 5° 的锥度刀侧刃一圈：刀轴比锥面母线多偏 5°，程序模式整条链出程序（dexel 按锥度刀切）"""
    n = 120
    th = np.radians(np.linspace(0.0, 360.0, n + 1))
    rb, H, half = 40.0, 12.0, 15.0
    rt = rb - H * math.tan(math.radians(half))
    b = np.c_[rb * np.cos(th), rb * np.sin(th), np.full(n + 1, -H)]
    t = np.c_[rt * np.cos(th), rt * np.sin(th), np.zeros(n + 1)]
    tips, axes = FA.swarf_taper(b, t, 3.0, 5.0, below=1.0)
    ang = math.degrees(math.acos(float(np.clip(axes[0] @ FA._unit(t[0] - b[0]), -1, 1))))
    assert ang == pytest.approx(5.0, abs=1e-9)

    def out(p_, k=30.0):
        u = np.array([p_[0], p_[1], 0.0]) / math.hypot(p_[0], p_[1])
        return np.add(p_, k * u)
    a0, ae = out(tips[0]), out(tips[-1])
    mv = [{"t": "rapid", "x": a0[0], "y": a0[1], "z": 20.0, "axis": list(axes[0])},
          {"t": "rapid", "x": a0[0], "y": a0[1], "z": a0[2], "axis": list(axes[0])}]
    mv += [{"t": "feed", "x": p_[0], "y": p_[1], "z": p_[2], "axis": list(w), "f": 600.0} for p_, w in zip(tips, axes)]
    mv += [{"t": "feed", "x": ae[0], "y": ae[1], "z": ae[2], "axis": list(axes[-1]), "f": 600.0},
           {"t": "rapid", "x": ae[0], "y": ae[1], "z": 20.0, "axis": list(axes[-1])}]
    prog = {"number": 7103, "title": "锥度刀侧刃", "ops": [{"tool": {"n": 1, "d": 6.0, "kind": "taper", "half_angle": 5.0, "L": 25.0},
                                                       "spindle": {"rpm": 8000}, "safe": 20.0, "title": "锥面", "simul5": True, "moves": mv}]}
    r = cam.run({"mode": "program", "machine": "EX-5AX-AC", "program": prog, "stock": {"box": [-46, -46, 46, 46], "height": 20},
                 "post": "fanuc", "machine_sim": {"work_offset_mm": [0, 0, 100], "tools": {"1": {"tool": "EM6", "length_mm": 120}}}})
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][0]
    assert p["sim"]["removed_mm3"] > 0
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    record_verdict(("锥度立铣刀侧刃铣整条链出程序", "taper endmill swarf milling runs the whole chain"), "pass", "pass")
