"""色差的数值色标与点选读数（ADR-0317，对标清单 F2）：7 档分段色标、每档占表面积的比例、点一个面读偏差。"""

from __future__ import annotations

import math

import numpy as np

from analysis.cam import dexel as DX
from analysis.cam import replay as R
from tests.test_cam_solid_deviation_0316 import TOL, _block, _part_tris
from tests.verification import record, record_verdict


def test_band_index_edges():
    """边界 = 公差 × 1 / 2 / 5；恰在边界上算较轻那一档"""
    t = 0.01
    d = [-0.06, -0.05, -0.03, -0.02, -0.015, -0.01, 0.0, 0.01, 0.015, 0.02, 0.03, 0.05, 0.06]
    assert R.dev_band_index(d, t).tolist() == [0, 1, 1, 2, 2, 3, 3, 3, 4, 4, 5, 5, 6]
    e = R.dev_band_edges(t)
    assert len(e) == 8 and e[0] == -math.inf and e[-1] == math.inf
    assert e[1:-1] == [-0.05, -0.02, -0.01, 0.01, 0.02, 0.05]
    assert len(R.DEV_BAND_COLORS) == 7


def test_band_stats_area_weighted():
    """两个三角形面积 1 和 3：比例按面积算，不按个数算"""
    V = np.array([(0, 0, 0), (1, 0, 0), (0, 2, 0), (10, 0, 0), (13, 0, 0), (10, 2, 0)], float)
    T = np.array([(0, 1, 2), (3, 4, 5)])
    f = R.dev_band_stats(V, T, [0.0, 0.5], 0.01)
    assert f[3] == 0.25 and f[6] == 0.75 and abs(f.sum() - 1) < 1e-12
    assert R.dev_band_stats(V, np.zeros((0, 3), int), [], 0.01).tolist() == [0.0] * 7


def _view():
    part, st = _block(5.0, 5.0), _block(5.1, 4.9)
    tris = _part_tris()
    c = DX.compare(st, part, TOL, tris=tris)
    return R.solid_deviation(st, c["points"], tris, TOL)


def test_band_stats_side_hole_block():
    """标准块：侧孔孔壁（R4.9 × 15，残留 0.1）、竖孔孔壁（R5.1 × 10，过切 0.1）占表面积的比例与解析面积对上（±10 %）；
    换色标公差只改分档：公差 0.03 时 0.1 落在 2–5 倍那一档"""
    V, T, dev = _view()
    total = 2 * (60 * 40 + 60 * 30 + 40 * 30) + 2 * math.pi * 5.1 * 10 + 2 * math.pi * 4.9 * 15
    side, vert = 2 * math.pi * 4.9 * 15 / total, 2 * math.pi * 5.1 * 10 / total
    f = R.dev_band_stats(V, T, dev, 0.01)
    assert abs(f.sum() - 1) < 1e-9
    assert abs(f[6] - side) <= 0.1 * side and abs(f[0] - vert) <= 0.1 * vert
    g = R.dev_band_stats(V, T, dev, 0.03)
    assert abs(g[5] - f[6]) < 0.002 and abs(g[1] - f[0]) < 0.002 and g[6] < 0.002 and g[0] < 0.002
    record(("色差色标：侧孔孔壁残留占表面积比例（解析 2π·4.9·15 / 总面积）", "deviation scale: side-hole leftover share of surface area"),
           float(f[6]), side, tol=0.1, rel=True, unit="", formula="2π·4.9·15 / A")


def test_pick_face_reads_wall_deviation():
    """点孔壁读到那个面的偏差：侧孔孔壁 +0.1、竖孔孔壁 −0.1（差 ≤ 0.003），顶面 0；离毛坯很远的点距离大；
    与逐个三角形算最近的距离完全一致"""
    V, T, dev = _view()
    i, d = R.pick_face(V, T, (52.0, 20.0 + 4.9, 10.0))
    assert d < 0.3 and abs(dev[i] - 0.1) <= 0.003
    j, d2 = R.pick_face(V, T, (20.0 + 5.1, 20.0, 25.0))
    assert d2 < 0.3 and abs(dev[j] + 0.1) <= 0.003
    k, _ = R.pick_face(V, T, (45.0, 35.0, 30.0))
    assert abs(dev[k]) < 1e-9
    _, far = R.pick_face(V, T, (200.0, 200.0, 200.0))
    assert far > 100
    tri = V[T]
    rng = np.random.default_rng(317)
    for q in rng.uniform((-1, -1, -1), (61, 41, 31), (40, 3)):
        _ii, dd = R.pick_face(V, T, q)
        full = DX._pt_tri(q[None, None, :], tri[:, 0], tri[:, 1], tri[:, 2])[0]
        assert abs(dd - float(full.min())) < 1e-9
    assert R.pick_face(V, np.zeros((0, 3), int), (0, 0, 0)) == (-1, math.inf)
    record_verdict(("色差点选：点侧孔孔壁读 +0.1、竖孔孔壁读 −0.1", "deviation pick: side-hole wall reads +0.1, vertical wall −0.1"), True, True)
