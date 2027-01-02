"""ADR-0385：程序时间估算把回转轴快移算进去（五轴快移取直线轴与回转轴中较慢的；只转回转轴的定位段也计时）。
修之前：回转轴转动不计时（C 转 90° 的段 0 s、带回转的快移只按直线轴算），三项都红；修之后绿。"""

from __future__ import annotations

import pytest

from analysis.cam import machines, sim

MACH = "EX-5AX-AC"     # A 快移 5400 °/min，C 快移 10800 °/min，直线轴 30000 mm/min


def _t(g):
    m = machines.get(MACH)
    return sim.timing(sim.parse(g, m), m)


HEAD = "O0001\nG90 G17 G21 G54\nT1 M6\nS3000 M3\nG43.4 H01\nG00 X0 Y0 Z50 A0 C0\n"


def test_rtcp_rotary_only_rapid():
    """刀尖跟随下只转 C 90°：90 / 10800 × 60 = 0.5 s"""
    a = _t(HEAD + "M30\n")["rapid_s"]
    b = _t(HEAD + "G00 C90\nM30\n")["rapid_s"]
    assert b - a == pytest.approx(0.5, abs=1e-6)


def test_rtcp_rapid_takes_slower_axis():
    """X 走 10 mm（0.02 s）同时 A 转 30°（30 / 5400 × 60 = 0.333 s）：取较慢的 0.333 s；A、C 同时转取最慢的轴"""
    a = _t(HEAD + "M30\n")["rapid_s"]
    b = _t(HEAD + "G00 X10 A30\nM30\n")["rapid_s"]
    assert b - a == pytest.approx(30 / 5400 * 60, abs=1e-6)
    c = _t(HEAD + "G00 A30 C180\nM30\n")["rapid_s"]
    assert c - a == pytest.approx(max(30 / 5400, 180 / 10800) * 60, abs=1e-6)


def test_four_axis_index_rapid():
    """四轴立加分度（ADR-0375）：只转 A 90° 的 G00 也计时，按机床 A 轴快移"""
    m = machines.get("EX-VMC4A")
    ra = next(a["rapid"] for a in m["model"]["axes"] if a["id"] == "A")
    g0 = "O0001\nG90 G17 G21 G54\nT1 M6\nS3000 M3\nG43 H01 Z50\nG00 X0 Y0\n"
    a = sim.timing(sim.parse(g0 + "M30\n", m), m)["rapid_s"]
    b = sim.timing(sim.parse(g0 + "G00 A90\nM30\n", m), m)["rapid_s"]
    assert b - a == pytest.approx(90 / ra * 60, abs=1e-6)
