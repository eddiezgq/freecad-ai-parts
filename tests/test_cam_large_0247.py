"""ADR-0247：大模型、长刀路的性能——三维精加工刀路按公差抽稀、等残高推圈抽稀、比对用一次减去全部扫掠的快路。"""

from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from analysis import cam
from analysis.cam import finish3d as F3
from analysis.cam import machines
from analysis.cam import replay as R

VMC = machines.get("EX-VMC")


def _seg_dist(P, A, B):
    ab = B - A
    L2 = max(float(ab @ ab), 1e-24)
    t = np.clip(((P - A) @ ab) / L2, 0.0, 1.0)
    return np.linalg.norm(P - (A + t[:, None] * ab), axis=1)


def _check_thinned(Q, keep, eps):
    """每个去掉的点离它两侧保留点连线不超过 eps"""
    idx = np.nonzero(keep)[0]
    for a, b in itertools.pairwise(idx):
        if b - a > 1:
            assert _seg_dist(Q[a + 1:b], Q[a], Q[b]).max() <= eps + 1e-12


def test_thin_keep_basic():
    t = np.linspace(0, 1, 101)
    line = np.column_stack([t * 10, t * 5, -t])                     # 直线：只留首尾
    k = F3.thin_keep(line, np.zeros(101, int), 0.001)
    assert np.nonzero(k)[0].tolist() == [0, 100]
    a = np.linspace(0, 2 * math.pi, 400)
    circ = np.column_stack([20 * np.cos(a), 20 * np.sin(a), np.zeros_like(a)])     # 闭环（首尾同点）
    both = np.vstack([line, circ])
    lid = np.r_[np.zeros(101, int), np.ones(400, int)]
    k = F3.thin_keep(both, lid, 0.005)
    assert k[0] and k[100] and k[101] and k[-1]                       # 每条折线首尾都留
    _check_thinned(circ, k[101:], 0.005)
    n_c = int(k[101:].sum())
    assert 20 < n_c < 400                                            # 弦高 0.005、R20：约 2π / (2·√(2·0.005/20)) ≈ 70 段
    _check_thinned(line, k[:101], 0.005)


def _bumps():
    """起伏曲面网格：z = −10 + 2·sin(x/7)·cos(y/5)"""
    xs, ys = np.linspace(0, 60, 121), np.linspace(0, 40, 81)
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    Z = -10 + 2 * np.sin(X / 7) * np.cos(Y / 5)
    P = np.stack([X, Y, Z], -1)
    a, b, c, d = P[:-1, :-1], P[1:, :-1], P[1:, 1:], P[:-1, 1:]
    return np.concatenate([np.stack([a, b, c], -2).reshape(-1, 3, 3), np.stack([a, c, d], -2).reshape(-1, 3, 3)])


def test_parallel_thinned_still_within_tolerance():
    mesh = F3.Mesh(_bumps())
    c = F3.Cutter.from_spec({"kind": "ballend", "d": 6})
    tol = 0.01
    dense = F3.parallel(mesh, c, (2, 2), (58, 38), stepover=1.0, tol=tol, floor=-20)
    paths = F3.thin_paths(dense, tol)
    n0, n = sum(len(p) for p in dense), sum(len(p) for p in paths)
    assert len(paths) == len(dense) and n < 0.6 * n0
    for p, q in zip(paths, dense, strict=True):
        assert np.allclose(p[0], q[0]) and np.allclose(p[-1], q[-1])     # 首尾不动
    for p in paths:                                                  # 每段 1/4、1/2、3/4 处的真刀位离连线不超过 tol
        for f in (0.25, 0.5, 0.75):
            mids = p[:-1, :2] + f * (p[1:, :2] - p[:-1, :2])
            z = np.maximum(F3.drop(mesh, c, mids)["z"], -20)
            assert np.abs(z - (p[:-1, 2] + f * (p[1:, 2] - p[:-1, 2]))).max() <= tol + 1e-9
    assert not F3.check(mesh, c, paths[5], tol, floor=-20)            # 过切检查照样通过


def test_scallop_stepover_after_thinning():
    mesh = F3.Mesh(_bumps())
    c = F3.Cutter.from_spec({"kind": "ballend", "d": 6})
    res = F3.scallop(mesh, c, (5, 5), (55, 35), tol=0.01, cusp=0.005, floor=-20, max_passes=6)
    rings = F3.thin_paths(res["paths"], 0.01)
    assert len(rings) >= 4 and sum(map(len, rings)) < 0.6 * sum(map(len, res["paths"]))
    so = res["stepover"]
    # 抽稀后相邻两圈：内圈各点到外圈的三维距离 ≈ 行距（误差 2 % 内，取中位数）
    for out_, in_ in itertools.pairwise(rings[:4]):
        d = F3._dist3(in_, out_[:-1], out_[1:], 3 * so)
        d = d[np.isfinite(d)]
        assert abs(float(np.median(d)) - so) <= 0.02 * so


def test_final_stock_fast_path_matches_replay():
    setup = {"mode": "mill", "machine": "EX-VMC", "stock": {"box": [0, 0, 100, 60], "height": 40},
             "features": [{"type": "pocket", "rect": [20, 15, 80, 45], "corner_r": 6, "depth": 8, "tool_d": 10},
                          {"type": "holes", "points": [[10, 10], [90, 50]], "d": 8.5, "depth": 15}],
             "machine_sim": {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120},
                                                                      "2": {"tool": "DR8.5", "length_mm": 140}}}}
    r = cam.run(setup)
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][0]
    fast = R.Replay(p["gcode"], VMC, p["replay_in"], h=0.5).final_stock()
    slow = R.Replay(p["gcode"], VMC, p["replay_in"], h=0.5).stock_after(10 ** 9)
    for k in range(3):
        for A_, B_ in ((fast.S[k], slow.S[k]), (fast.E[k], slow.E[k])):
            a = np.nan_to_num(np.sort(np.nan_to_num(A_, nan=np.inf), -1), posinf=0.0)
            b = np.nan_to_num(np.sort(np.nan_to_num(B_, nan=np.inf), -1), posinf=0.0)
            kk = max(a.shape[-1], b.shape[-1])
            a = np.pad(a, ((0, 0), (0, 0), (0, kk - a.shape[-1])))
            b = np.pad(b, ((0, 0), (0, 0), (0, kk - b.shape[-1])))
            assert np.allclose(a, b, atol=1e-6)
        assert fast.volume() == pytest.approx(slow.volume(), rel=1e-9)
