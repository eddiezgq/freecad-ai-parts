"""整机仿真提速（ADR-0172）：运动学缓存与不缓存逐位相同；快移方式没写时，第二遍（各轴独立走法）只查快移段，结论与两遍都全查相同。"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.cam import kinematics as K
from analysis.cam import machine_sim as MS
from analysis.cam import machines, sim
from tests.test_cam_machine_motion_0161 import CRASH, _mach

# 刀先快移狗腿（直线不撞、折线撞凸台），再用 G01 从压块里切过（两种快移走法都撞）
PROG = ("G21 G17 G90 G94\nT1 M06\nS3000 M03\nG00 X80.0 Y0 Z40.0\nG00 X0 Y0 Z-10.0\nG00 Z40.0\n"
        "G00 X90.0 Y40.0\nG00 Z-5.0\nG01 X50.0 F500\nG00 Z40.0\nM30\n")
CFG = {"work_offset_mm": [0, 0, 150], "fixtures": [{"id": "boss", "name": "凸台", "box_mm": [30, -10, -30, 45, 10, 0]},
                                                   {"id": "blk", "name": "压块", "box_mm": [60, 30, -30, 70, 50, 0]}],
       "tools": {"1": {"tool": "EM10", "length_mm": 100}}, "clearance_mm": 1.0}


@pytest.mark.parametrize("mid", ["EX-VMC", "EX-5AX-AC", "EX-5AX-BC", "HAAS-VF-2"])
def test_kinematics_cache_is_bitwise_identical(mid):
    m = machines.get(mid)["model"]
    rng = np.random.default_rng(7)
    rot = any(a["type"] == "rotary" for a in m["axes"])
    cases = []
    for _ in range(60):
        tip = rng.uniform(-60, 60, 3)
        ax = np.array([0.0, 0.0, 1.0])
        if rot:
            ax = rng.normal(size=3)
            ax[2] = abs(ax[2]) + 1.0
            ax = ax / np.linalg.norm(ax)
        cases.append((tip, ax, float(rng.choice([80.0, 100.0]))))

    def solve():
        out = []
        pref = {}
        for tip, ax, L in cases + cases:               # 第二轮同样的输入走缓存
            try:
                pref = K.inverse(m, tip, ax, L, prefer=pref)
                out.append(("ok", tuple(sorted((k, float(v).hex()) for k, v in pref.items()))))
            except K.KinematicsError as exc:
                out.append(("err", str(exc)))
        return out

    plain = solve()
    with K.cached():
        hot = solve()
    assert plain == hot
    assert K._CACHE is None                           # 出了 cached() 就关掉


def test_rapid_only_second_pass_gives_same_verdicts(monkeypatch):
    """快移方式没写：狗腿那一段报“未知：取决于快移方式”，G01 切进压块那一段照样报错误——与第二遍也全查的结论逐条相同"""
    m = _mach(mode="unknown")
    parsed = sim.parse(PROG, m)
    fast = MS.run(m["model"], parsed, CFG, None, PROG)
    orig = MS._run

    def full(*a, rapid_only=False, **k):              # 老办法：第二遍也全查
        return orig(*a, **k)
    monkeypatch.setattr(MS, "_run", full)
    slow = MS.run(m["model"], parsed, CFG, None, PROG)
    assert fast["checks"] == slow["checks"]
    assert fast["status"] == slow["status"] == "error"
    assert any(c["level"] == "error" and "压块" in c["text"] for c in fast["checks"])
    assert any(c["level"] == "unknown" and "取决于快移方式" in c["text"] for c in fast["checks"])
    assert fast["evals"] < slow["evals"]


def test_crash_program_unchanged():
    """书 ex03_3 (d)（只有快移）：三种快移方式的结论照旧"""
    want = {"linear": "pass", "dogleg": "error", "unknown": "unknown"}
    for mode, st in want.items():
        m = _mach(mode=mode)
        cfg = {**CFG, "fixtures": CFG["fixtures"][:1]}
        r = MS.run(m["model"], sim.parse(CRASH, m), cfg, None, CRASH)
        assert r["status"] == st, (mode, r["checks"])
