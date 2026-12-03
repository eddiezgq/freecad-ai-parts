"""问渠CAM 三维精加工测速（ADR-0169 第 5 条）：100 × 80 mm 模具零件、公差 0.01 mm、φ6 球头，各道精加工各跑一次，打印用时。

用法：python tools/cam_finish3d_bench.py [公差，缺省 0.01]
不进 CI（机器快慢不一，计时测试会时好时坏）；结果写进 ADR-0169 末节。
"""

from __future__ import annotations

import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from analysis.cam import finish3d as F  # noqa: E402


def heightfield(f, lo, hi, n):
    xs = np.linspace(lo[0], hi[0], n + 1)
    ys = np.linspace(lo[1], hi[1], n + 1)
    X, Y = np.meshgrid(xs, ys)
    Z = f(X, Y)
    a = np.stack([X[:-1, :-1], Y[:-1, :-1], Z[:-1, :-1]], -1).reshape(-1, 3)
    b = np.stack([X[:-1, 1:], Y[:-1, 1:], Z[:-1, 1:]], -1).reshape(-1, 3)
    c = np.stack([X[1:, 1:], Y[1:, 1:], Z[1:, 1:]], -1).reshape(-1, 3)
    d = np.stack([X[1:, :-1], Y[1:, :-1], Z[1:, :-1]], -1).reshape(-1, 3)
    return np.concatenate([np.stack([a, b, c], 1), np.stack([a, c, d], 1)])


def mold(X, Y):
    """两个凸包一个凹坑（与 tests/test_cam_finish3d.py 的模具相同）"""
    return (8 * np.exp(-((X - 25) ** 2 + (Y - 40) ** 2) / 120) + 6 * np.exp(-((X - 70) ** 2 + (Y - 30) ** 2) / 80)
            - 7 * np.exp(-((X - 55) ** 2 + (Y - 60) ** 2) / 60))


def blocks():
    """清根用：100 × 80 平板上立两个方块（有内凹角）"""
    def box(x0, x1, y0, y1, z1):
        P = [(x0, y0, 0), (x1, y0, 0), (x1, y1, 0), (x0, y1, 0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
        fc = [(4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
        return [[P[a], P[b], P[c]] for a, b, c in fc]
    T = [[(0, 0, 0), (100, 0, 0), (100, 80, 0)], [(0, 0, 0), (100, 80, 0), (0, 80, 0)]]
    return np.array(T + box(20, 45, 20, 60, 15) + box(60, 85, 15, 40, 10), float)


def main(tol: float) -> None:
    ball = F.Cutter.from_spec({"kind": "ballend", "d": 6})
    big = F.Cutter.from_spec({"kind": "ballend", "d": 12})
    M = F.Mesh(heightfield(mold, (0, 0), (100, 80), 100))
    lo, hi = M.bounds()
    fl = float(lo[2])
    B = F.Mesh(blocks())
    blo, bhi = B.bounds()
    runs = [
        ("平行", lambda: F.parallel(M, ball, lo[:2], hi[:2], stepover=F.cusp_stepover(ball, 0.005), tol=tol, floor=fl)),
        ("陡缓分区", lambda: (lambda r: r["steep"] + r["shallow"])(
            F.steep_shallow(M, ball, lo[:2], hi[:2], tol=tol, cusp=0.005, floor=fl))),
        ("等残高", lambda: F.scallop(M, ball, lo[:2], hi[:2], tol=tol, cusp=0.005, floor=fl)["paths"]),
        ("三维残料精加工（参考刀 φ12 球头）", lambda: (lambda r: r["steep"] + r["shallow"])(
            F.rest_finish(M, big, ball, lo[:2], hi[:2], tol=tol, cusp=0.005, floor=fl))),
        ("清根（平板上两个方块）", lambda: F.pencil(B, ball, blo[:2], bhi[:2], tol=tol, floor=0.0)),
    ]
    print(f"公差 {tol} mm，φ6 球头，CPU 核数 {os.cpu_count()}")
    for name, fn in runs:
        t = time.time()
        paths = fn()
        n = sum(len(p) for p in paths)
        print(f"{name}：{time.time() - t:6.1f} s  刀路 {len(paths)} 条、{n} 点")


if __name__ == "__main__":
    main(float(sys.argv[1]) if len(sys.argv) > 1 else 0.01)
