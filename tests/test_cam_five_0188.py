"""ADR-0188（书 22 章⑥）：五轴曲面平底 / 圆鼻刀、刀轴策略、刀杆按真圆柱查、刀杆碰剩余材料。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.cam import dexel as D
from analysis.cam import fiveaxis as FA
from tests.verification import record


def _torus_lower(R, rc, tip, w, ys, x=0.0):
    """圆鼻刀（刀尖 tip、刀轴 w）在 x 处、各 y 上的最低点高度（取样刀面）"""
    th = np.radians(np.linspace(0, 360, 721))
    ph = np.radians(np.linspace(-90, 0, 91))
    # 局部标架
    a = np.array([1.0, 0, 0]) - w * w[0]
    a = a / np.linalg.norm(a)
    b = np.cross(w, a)
    pts = []
    for t in th:
        e = math.cos(t) * a + math.sin(t) * b
        for p in ph:                                           # 圆角
            pts.append(tip + (R - rc + rc * math.cos(p)) * e + (rc + rc * math.sin(p)) * w)
        for r in np.linspace(0, R - rc, 20):                   # 刀底
            pts.append(tip + r * e)
    P = np.array(pts)
    out = []
    for y in ys:
        m = (np.abs(P[:, 1] - y) < 0.05) & (np.abs(P[:, 0] - x) < 2.0)
        out.append(P[m, 2].min())
    return np.array(out)


def test_bull_lead_on_plane_cusp_matches_formula():
    """书 22 章⑥ 验收①：平面上 Ø10 R1 圆鼻刀前倾 5°、沿 X 走，刀位按接触点算（刀面最低点正好在平面上）；
    垂直走刀方向的有效半径 rc + (R − rc)/sin λ = 46.9，行距 s 的残高 R_eff − √(R_eff² − (s/2)²) 与取样刀面量的一致"""
    R, rc, lead = 5.0, 1.0, 5.0
    c = np.array([[float(x), 0.0, 0.0] for x in range(5)])
    n = np.tile([0.0, 0.0, 1.0], (5, 1))
    tips, axes = FA.torus_surface(c, n, R, rc, lead=lead)
    tip, w = tips[2], axes[2]
    low = _torus_lower(R, rc, tip, w, [0.0], x=c[2][0])
    assert low[0] == pytest.approx(0.0, abs=2e-3)               # 不啃进平面、贴着
    reff = FA.torus_eff_radius(R, rc, lead)
    s = 3.0
    want = reff - math.sqrt(reff * reff - (s / 2) ** 2)
    y = np.linspace(-s / 2, s / 2, 7)
    prof = _torus_lower(R, rc, tip, w, y, x=c[2][0]) - low[0]   # 一刀的截面
    got = float(prof[0])                                        # 离开 s/2 处高出多少 = 两刀之间的残高
    record(("圆鼻刀前倾 5° 平面残高", "bull nose 5° lead cusp on a plane"), got, want, tol=0.1 * want, unit="mm",
           formula="R_eff = rc + (R − rc)/sin λ")
    assert got == pytest.approx(want, rel=0.1)


def test_strategy_toward_point_passes_through_it():
    """书 22 章⑥ 验收②：刀轴指向点——每个刀轴所在直线都过该点；背离点方向相反；指向线时过线上的点"""
    C = np.array([[10.0, 0, 0], [0, 10, 0], [-7, -3, 2]])
    Q = np.array([0.0, 0.0, 50.0])
    A = FA.strategy_axes(C, "toward_point", point=Q)
    for c, a in zip(C, A):
        d = Q - c
        assert np.linalg.norm(np.cross(d, a)) < 1e-9 and float(d @ a) > 0
    assert np.allclose(FA.strategy_axes(C, "away_point", point=Q), -A)
    L = FA.strategy_axes(C, "toward_line", line=([0, 0, 50], [1, 0, 0]))
    for c, a in zip(C, L):
        q = np.array([c[0], 0.0, 50.0])
        assert np.linalg.norm(np.cross(q - c, a)) < 1e-9
    with pytest.raises(FA.FiveAxisError):
        FA.strategy_axes(C, "toward_point", point=C[0])


def test_shank_clear_never_overreports():
    """书 22 章⑥ 验收③：刀杆（半径 5）旁边一个点正好落在两个取样点中间、离圆柱面 0.01——沿轴线连续找最近处，量出 0.01
    （原来只看取样点，量出约 0.17，把将碰的报成离得远）"""
    r = 5.0
    parts = [(0.0, 40.0, r, 0.0)]
    n = max(2, math.ceil(40.0 / max(r / 2, 0.5)) + 1)
    step = 40.0 / (n - 1)
    P = np.array([r + 0.01, 0.0, step / 2])
    dist = lambda pts: np.linalg.norm(np.asarray(pts) - P, axis=1)
    got = FA.shank_clear(np.zeros(3), np.array([0.0, 0.0, 1.0]), parts, dist, 0.0)
    assert got == pytest.approx(0.01, abs=1e-6)
    old = math.hypot(r + 0.01, step / 2) - r
    assert old > 0.1


def test_dexel_probe_finds_shank_in_material():
    """刀杆碰剩余材料（书 22 章⑥ ④）：dexel.probe 查刀杆（刃长 10 以上）停在某处与材料重叠多少，不改毛坯"""
    dx = D.Dexel.box([0, 0, -20], [50, 50, 0], 0.5)
    shank = D.Tool([(10.0, 50.0, 5.0, 5.0)])
    v0 = dx.volume()
    assert dx.probe(shank, [25, 25, -5]) == 0.0
    assert dx.probe(shank, [25, 25, -12]) > 1.0
    assert dx.probe(shank, [70, 25, -12]) == 0.0
    assert dx.volume() == v0
