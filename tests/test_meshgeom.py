"""engine/meshgeom：外包长方体组、表面取点、网格最小距离（ADR-0164 第 13.1 节第 5 条）。"""

import itertools
import math

import numpy as np
import pytest

from engine import meshgeom as G


def box_mesh(lo, hi):
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    V = np.array([[(hi if (i >> k) & 1 else lo)[k] for k in range(3)] for i in range(8)])
    F = []
    for axis in range(3):
        for side in (0, 1):
            q = [i for i in range(8) if ((i >> axis) & 1) == side]
            a, b, c, d = sorted(q)
            F += [[a, b, d], [a, d, c]]
    return V, np.array(F)


def sphere_mesh(center, r, n=24):
    """经纬剖分的球面；返回网格和弦高（真实球面离网格的最大距离）。"""
    V = [[0, 0, r], [0, 0, -r]]
    for i in range(1, n):
        th = math.pi * i / n
        for j in range(2 * n):
            ph = math.pi * j / n
            V.append([r * math.sin(th) * math.cos(ph), r * math.sin(th) * math.sin(ph), r * math.cos(th)])
    F = []

    def ring(i, j):
        return 2 + (i - 1) * 2 * n + (j % (2 * n))

    for j in range(2 * n):
        F.append([0, ring(1, j), ring(1, j + 1)])
        F.append([1, ring(n - 1, j + 1), ring(n - 1, j)])
        for i in range(1, n - 1):
            F += [[ring(i, j), ring(i + 1, j), ring(i + 1, j + 1)], [ring(i, j), ring(i + 1, j + 1), ring(i, j + 1)]]
    V = np.array(V) + np.asarray(center, float)
    sag = r * (1 - math.cos(math.pi / n))  # 一个单元对角方向的弦高上界取 π/n
    return V, np.array(F), sag


def brute(VA, FA, VB, FB):
    TA, TB = VA[FA], VB[FB]
    I, J = np.meshgrid(range(len(TA)), range(len(TB)), indexing="ij")
    return float(G.tri_tri_distance(TA[I.ravel()], TB[J.ravel()]).min())


def test_two_boxes_face_gap():
    A = box_mesh((0, 0, 0), (1, 1, 1))
    B = box_mesh((3, 0.2, 0.2), (4, 0.8, 0.8))
    d, pair = G.min_distance(*A, *B, cutoff_mm=5)
    assert d == pytest.approx(2.0) and pair is not None


def test_edge_to_edge_gap():
    A = box_mesh((0, 0, 0), (1, 1, 1))
    B = box_mesh((2, 2, -1), (3, 3, 2))  # 最近的是两条竖棱，距离 √2
    assert G.min_distance(*A, *B, cutoff_mm=5)[0] == pytest.approx(math.sqrt(2))


def test_overlap_is_zero_and_beyond_cutoff_is_inf():
    A = box_mesh((0, 0, 0), (1, 1, 1))
    assert G.min_distance(*A, *box_mesh((0.5, 0.5, 0.5), (2, 2, 2)), cutoff_mm=1)[0] == 0.0
    assert G.min_distance(*A, *box_mesh((5, 0, 0), (6, 1, 1)), cutoff_mm=1) == (math.inf, None)


def test_matches_brute_force_on_random_meshes():
    rng = np.random.default_rng(3)
    for _ in range(5):
        VA, FA, _ = sphere_mesh(rng.uniform(-1, 1, 3), 1.0, n=6)
        VB, FB, _ = sphere_mesh(rng.uniform(1.5, 3, 3), 0.7, n=5)
        assert G.min_distance(VA, FA, VB, FB, cutoff_mm=100)[0] == pytest.approx(brute(VA, FA, VB, FB), abs=1e-9)


def test_sphere_distance_within_chord_error():
    """网格距离与解析距离之差不超过两边弦高之和。"""
    VA, FA, sa = sphere_mesh((0, 0, 0), 10, n=24)
    VB, FB, sb = sphere_mesh((25, 3, -4), 6, n=20)
    exact = math.dist((0, 0, 0), (25, 3, -4)) - 16
    d = G.min_distance(VA, FA, VB, FB, cutoff_mm=20)[0]
    assert abs(d - exact) <= sa + sb + 1e-9


def test_contains():
    V, F = box_mesh((0, 0, 0), (2, 2, 2))
    assert G.contains(V, F, (1, 1, 1)) and not G.contains(V, F, (3, 1, 1))


def test_box_cover_contains_10k_surface_points():
    V, F, sag = sphere_mesh((5, -2, 1), 20, n=30)
    boxes = G.box_cover(V, F, cell_mm=4, pad_mm=sag)
    P = G.sample_surface(V, F, 10_000, seed=1)
    assert G.points_in_boxes(P, boxes).all()
    # 真实球面上的点（离网格不超过弦高）也全在里面
    rng = np.random.default_rng(2)
    u = rng.normal(size=(10_000, 3))
    Q = np.array([5, -2, 1]) + 20 * u / np.linalg.norm(u, axis=1)[:, None]
    assert G.points_in_boxes(Q, boxes).all()
    # 不是整个包围盒：球心附近是空的
    assert not G.points_in_boxes([[5, -2, 1]], boxes).any()


def test_box_cover_is_tight_to_one_cell():
    V, F = box_mesh((0, 0, 0), (10, 10, 10))
    boxes = G.box_cover(V, F, cell_mm=1, pad_mm=1e-6)
    lo, hi = boxes[:, 0].min(axis=0), boxes[:, 1].max(axis=0)
    assert np.all(lo >= -1e-5) and np.all(hi <= 11 + 1e-5)
    assert G.points_in_boxes(V, boxes).all()          # 顶点恰在单元边界上也包住
    for p in itertools.product((-0.5, 11.5), repeat=3):
        assert not G.points_in_boxes([p], boxes).any()


def test_bad_input():
    A = box_mesh((0, 0, 0), (1, 1, 1))
    for cell, pad in ((0, 0.1), (1, 0), (float("nan"), 0.1), (1, float("inf"))):
        with pytest.raises(ValueError):
            G.box_cover(*A, cell_mm=cell, pad_mm=pad)
    with pytest.raises(ValueError, match="单元太小"):
        G.box_cover(*box_mesh((0, 0, 0), (200, 200, 200)), cell_mm=0.05, pad_mm=0.01)
    # 空网格、面积为零的网格不能当作“离得远”
    empty = (np.zeros((0, 3)), np.zeros((0, 3), dtype=int))
    flat = (np.array([[0, 0, 0], [1, 0, 0], [2, 0, 0]]), np.array([[0, 1, 2]]))
    for B in (empty, flat):
        with pytest.raises(ValueError):
            G.min_distance(*A, *B, cutoff_mm=5)
    for cut in (float("nan"), float("inf"), 0, -1):
        with pytest.raises(ValueError):
            G.min_distance(*A, *box_mesh((3, 0, 0), (4, 1, 1)), cutoff_mm=cut)
    with pytest.raises(ValueError):
        G.areas([[0, 0, 0]], [[0, 1, 2]])


def test_seg_seg_with_degenerate_segment():
    """第二条线段退化成点：点 (5,1,0) 到线段 (0,0,0)–(10,0,0) 的距离是 1。"""
    p = lambda *x: np.array([x], dtype=float)
    assert G._seg_seg(p(0, 0, 0), p(10, 0, 0), p(5, 1, 0), p(5, 1, 0))[0] == pytest.approx(1.0)
    assert G._seg_seg(p(5, 1, 0), p(5, 1, 0), p(0, 0, 0), p(10, 0, 0))[0] == pytest.approx(1.0)
    assert G._seg_seg(p(0, 0, 0), p(10, 0, 0), p(0, 2, 0), p(10, 2, 0))[0] == pytest.approx(2.0)  # 平行
