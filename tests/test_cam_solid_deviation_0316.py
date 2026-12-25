"""色差画在三维实体上（ADR-0316，对标清单 F2）：侧面孔、倒扣的过切 / 残留在色差里看得到，大小按到零件三角网格的精确距离。"""

from __future__ import annotations

import math

import numpy as np

from analysis.cam import dexel as DX
from analysis.cam import replay as R
from tests.verification import record, record_verdict

TOL = 0.02


def _block(rv: float, rs: float):
    """60×40×30 的块：竖直孔 R rv 深 10（中心 X20 Y20），沿 X 的侧孔 R rs 深 15（Y20 Z10）"""
    dx = DX.Dexel.box((0, 0, 0), (60, 40, 30), 0.5, pad=6)
    dx.cut(DX.Tool.from_spec({"kind": "endmill", "d": 2 * rv, "L": 40}), (20, 20, 20), (20, 20, 20.0001))
    dx.cut(DX.Tool.from_spec({"kind": "endmill", "d": 2 * rs, "L": 40}), (65, 20, 10), (45, 20, 10), w=(1, 0, 0))
    return dx


def _quad(a, b, c, d):
    return [(a, b, c), (a, c, d)]


def _hole(axis: str, c0: float, c1: float, a0: float, a1: float, r: float, n: int = 256):
    """孔壁（a0..a1）加孔底圆盘（在 a0），轴沿 z（中心 (c0, c1) = (x, y)）或 x（中心 (c0, c1) = (y, z)）"""
    th = np.linspace(0.0, 2 * math.pi, n + 1)

    def p(t, s):
        u, v = c0 + r * math.cos(t), c1 + r * math.sin(t)
        return (u, v, s) if axis == "z" else (s, u, v)

    out = []
    for i in range(n):
        out += _quad(p(th[i], a0), p(th[i + 1], a0), p(th[i + 1], a1), p(th[i], a1))
        ctr = (c0, c1, a0) if axis == "z" else (a0, c0, c1)
        out.append((ctr, p(th[i], a0), p(th[i + 1], a0)))
    return out


def _part_tris():
    """零件（两孔都是 R5）的三角网格：块的六个面（大三角形，盖住孔口不影响孔壁中段）+ 两个孔的孔壁与孔底"""
    t = []
    for z in (0, 30):
        t += _quad((0, 0, z), (60, 0, z), (60, 40, z), (0, 40, z))
    for x in (0, 60):
        t += _quad((x, 0, 0), (x, 40, 0), (x, 40, 30), (x, 0, 30))
    for y in (0, 40):
        t += _quad((0, y, 0), (60, y, 0), (60, y, 30), (0, y, 30))
    t += _hole("z", 20, 20, 20, 30, 5.0) + _hole("x", 20, 10, 45, 60, 5.0)
    return np.array(t, float)


def _regions(V, T):
    c = V[T].mean(1)
    rs = np.hypot(c[:, 1] - 20, c[:, 2] - 10)
    rv = np.hypot(c[:, 0] - 20, c[:, 1] - 20)
    side = (c[:, 0] > 47) & (c[:, 0] < 58) & (rs < 6)
    vert = (c[:, 2] > 21) & (c[:, 2] < 29) & (rv < 6)
    top = (c[:, 2] > 29.9) & (rv > 8) & (rs > 8)
    return side, vert, top


def test_solid_deviation_side_hole_leftover_and_overcut():
    """零件两孔 R5；毛坯竖孔铣成 R5.1（过切 0.1），侧孔只铣到 R4.9（残留 0.1）：
    三维实体上侧孔孔壁读 +0.1、竖孔孔壁读 −0.1（差 ≤ 0.003，零件孔壁 256 边形自身弦高 0.0002），顶面读 0"""
    part, st = _block(5.0, 5.0), _block(5.1, 4.9)
    tris = _part_tris()
    c = DX.compare(st, part, TOL, tris=tris)
    V, T, dev = R.solid_deviation(st, c["points"], tris, TOL)
    assert len(dev) == len(T) and len(T)
    side, vert, top = _regions(V, T)
    assert side.sum() > 1000 and vert.sum() > 1000 and top.sum() > 1000
    e_side = float(np.abs(dev[side] - 0.1).max())
    e_vert = float(np.abs(dev[vert] + 0.1).max())
    assert e_side <= 0.003 and e_vert <= 0.003
    assert float(np.abs(dev[top]).max()) < 1e-9
    # 只用采样点距离（不给三角网格）侧孔孔壁会读大：这就是要按精确距离重算的原因
    _v0, t0, dev0 = R.solid_deviation(st, DX.compare(st, part, TOL)["points"], None, TOL)
    s0, _, _ = _regions(_v0, t0)
    assert float(np.percentile(dev0[s0], 99)) > 0.15
    record(("色差画在三维实体上：侧孔孔壁残留 0.1（三向 dexel，h 0.5）", "solid deviation view: side-hole wall leftover 0.1 (tri-dexel, h 0.5)"),
           0.1 + e_side, 0.1, tol=0.003, rel=False, unit="mm", formula="R5 − R4.9")
    record(("色差画在三维实体上：竖孔孔壁过切 0.1", "solid deviation view: vertical-hole wall overcut 0.1"),
           -0.1 - e_vert, -0.1, tol=0.003, rel=False, unit="mm", formula="R5 − R5.1")


def test_nearest_triangle_distance_matches_brute_force():
    """局部搜索的精确距离与逐对算完全一样：细长条、大三角形、小三角形混在一起，点在近处、远处"""
    rng = np.random.default_rng(316)
    small = rng.uniform(0, 20, (300, 1, 3)) + rng.normal(0, 0.3, (300, 3, 3))
    sliver = np.stack([np.zeros((40, 3)), np.zeros((40, 3)), np.zeros((40, 3))], 1) + rng.uniform(0, 20, (40, 1, 3))
    sliver[:, 1, 0] += 15.0
    sliver[:, 2, 1] += 0.05
    big = np.array(_quad((-30, -30, 5), (50, -30, 5), (50, 50, 5), (-30, 50, 5)), float)
    tris = np.concatenate([small, sliver, big])
    p = np.concatenate([rng.uniform(-5, 25, (3000, 3)), rng.uniform(-60, 80, (200, 3))])
    a = DX.nearest_triangle_distance(p, tris)
    b = DX.point_triangle_distance(p, tris)
    assert float(np.abs(a - b).max()) < 1e-9
    assert DX.nearest_triangle_distance(np.zeros((0, 3)), tris).shape == (0,)
    assert np.isinf(DX.nearest_triangle_distance(p[:3], np.zeros((0, 3, 3)))).all()
    record_verdict(("局部搜索的点到三角网格精确距离与逐对计算一致", "local exact point-to-mesh distance equals brute force"), True, True)


def test_solid_deviation_empty_and_stride():
    st = DX.Dexel((0, 0, 0), (10, 10, 10), 1.0)
    V, T, dev = R.solid_deviation(st, {"p": np.zeros((0, 3)), "dev": np.zeros(0)})
    assert T.shape == (0, 3) and dev.shape == (0,)
    part, st = _block(5.0, 5.0), _block(5.1, 4.9)
    tris = _part_tris()
    c = DX.compare(st, part, TOL, tris=tris)
    V, T, dev = R.solid_deviation(st, c["points"], tris, TOL, stride=2)
    side, vert, _top = _regions(V, T)
    assert float(np.abs(dev[side] - 0.1).max()) <= 0.003 and float(np.abs(dev[vert] + 0.1).max()) <= 0.003
