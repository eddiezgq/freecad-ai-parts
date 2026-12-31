"""ADR-0369：流线按三维行距排线（对标清单 B9；Mastercam Flowline、NX Streamline 的行距都按曲面上的实际距离）"""

from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.verification import record


def _gaps(pts_at, params):
    out = []
    for b, c in itertools.pairwise(params):
        a, d = np.asarray(pts_at(b), float), np.asarray(pts_at(c), float)
        m = ~(np.isnan(a).any(axis=1) | np.isnan(d).any(axis=1))
        out.append(float(np.linalg.norm(a[m] - d[m], axis=1).max()))
    return out


ST = np.linspace(0.0, 1.0, 33)


def test_uniform_strip_same_as_before():
    """参数均匀的平面带（宽 60、行距 2）：31 条，相邻都正好 2 —— 与原来按长度 ÷ 行距均分一样"""
    def pts(b):
        return np.column_stack([80 * ST, np.full_like(ST, 60 * b), np.zeros_like(ST)])

    p = F.step_params(pts, 0.0, 1.0, 2.0)
    assert len(p) == 31
    assert max(abs(g - 2.0) for g in _gaps(pts, p)) < 1e-6


def test_nonuniform_parameter_never_wider_than_stepover():
    """参数不均匀（y = 60·√b，b 小处走得极快）：
    原来的均分（条数 = 60 ÷ 2）第一档宽 10.95 —— 残留高度大大超标；按三维行距排线：每档 ≤ 行距，除最后一档外都 ≈ 行距"""
    so = 2.0

    def pts(b):
        return np.column_stack([80 * ST, np.full_like(ST, 60 * math.sqrt(b)), np.zeros_like(ST)])

    old = [i / 30 for i in range(31)]
    assert max(_gaps(pts, old)) > 5 * so                       # 原来的做法：最宽一档是行距的 5 倍多
    p = F.step_params(pts, 0.0, 1.0, so)
    g = _gaps(pts, p)
    record(("流线：参数不均匀的面上最宽一档 − 行距", "flowline: widest gap minus stepover on a non-uniformly parameterised face"),
           max(g) - so, 0.0, tol=1e-6, rel=False, unit="mm", formula="y = 60·√b，行距 2")
    assert max(g) <= so + 1e-6
    assert min(g[:-1]) >= so - 1e-6                            # 不偏密（最后一档落在边上，可以窄）
    assert len(p) == 31


def test_curved_nonuniform_and_trimmed():
    """弯曲面（R30 圆柱，圆心角 = π·b²）+ 一半取样点在修剪范围外（NaN）：按留下的点量，档宽 ≤ 行距；
    行距 ≤ 0 或首尾相同不出错"""
    so = 1.5

    def pts(b):
        th = math.pi * b * b
        p = np.column_stack([60 * ST, np.full_like(ST, 30 * math.sin(th)), np.full_like(ST, 30 * math.cos(th))])
        p[ST > 0.5] = np.nan
        return p

    p = F.step_params(pts, 0.0, 1.0, so)
    g = _gaps(pts, p)
    assert max(g) <= so + 1e-6
    assert min(g[:-1]) >= so - 1e-6
    assert F.step_params(pts, 0.3, 0.3, so) == [0.3]
    assert F.step_params(pts, 0.0, 1.0, 0.0) == [0.0, 1.0]


def _ruled():
    """参数不均匀的直纹面：两条 B 样条（Y = 0 与 Y = 40，X 0 → 60、Z = 10 + 4·sin(X/10)），
    插值时把第 i 个点的参数定成 (i/n)²——X 对参数是 √ 关系，起头走得极快"""
    import FreeCAD as App
    import Part

    n = 24

    def curve(y):
        pts = [App.Vector(60 * i / n, y, 10 + 4 * math.sin(6 * i / n)) for i in range(n + 1)]
        c = Part.BSplineCurve()
        c.interpolate(Points=pts, Parameters=[(i / n) ** 2 for i in range(n + 1)])
        return c.toShape()

    return Part.Shell([Part.makeRuledSurface(curve(0.0), curve(40.0)).Faces[0]])


@pytest.mark.freecad
def test_fc_flow_curves_nonuniform_ruled_surface():
    """沿 v 走（直纹线，沿 Y）、沿 X 排行：相邻两条在 X 上的距离 ≤ 行距（三维距离 ≥ X 上的距离）；
    原来按参数均分时第一档 X 宽 10 多（修之前红）；最窄一档（最后一档除外）不小于行距的 0.85（坡度 ≤ 22°，没有白白加密）"""
    from freecad_addon.fc import cam_finish3d as C

    sh = _ruled()
    so = 2.0
    cv = C.flow_curves(sh, ["Face1"], so, "v")
    xs = sorted(float(np.mean(np.array(c)[:, 0])) for c in cv)
    d = np.diff(xs)
    record(("流线：参数不均匀直纹面上相邻两条最宽 X 间距 − 行距", "flowline: widest X spacing minus stepover on a non-uniform ruled face"),
           max(0.0, float(d.max()) - so), 0.0, tol=1e-3, rel=False, unit="mm")
    assert d.max() <= so + 1e-3, d.max()
    assert d[:-1].min() >= 0.85 * so, d.min()
    assert abs(xs[0]) < 1e-6 and abs(xs[-1] - 60) < 1e-6
    a, b = np.array(cv[0]), np.array(cv[1])
    assert (a[-1, 1] - a[0, 1]) * (b[-1, 1] - b[0, 1]) < 0       # 往复
