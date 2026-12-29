"""四边形网格 → 处处相切的光滑曲面片（细则-F22，ADR-0362）。

每个四边形一张张量积 Bézier 曲面。规则点（四条棱相交）周围就是双三次 B 样条，本来就光滑；
不规则点（三条、五条棱相交）周围按常规拼法只是“差不多相切”，折角 10°–25°：这种折痕是应力奇异线，网格越密应力越高，永远不收敛
（12-28 预研：第三层网格仍不收敛）。这里把不规则点周围的曲面升到 DEGREE 次，在“沿棱严格相切”的线性约束下取离原曲面最近的一组控制点。
"""

from __future__ import annotations

from math import comb

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as sl

DEGREE = 5                                       # 不规则点周围曲面的次数
CORNER = ((0, 0), (1, 0), (1, 1), (0, 1))        # 四边形的角 k 在参数方形上的位置


class PatchFailed(ValueError):
    pass


class Quads:
    """封闭、可定向的四边形网格。f 每行四个点号，逆时针（从外面看）"""

    def __init__(self, f: np.ndarray, count: int):
        self.f, self.n = np.asarray(f, int), int(count)
        self.valence = np.bincount(self.f.ravel(), minlength=self.n)
        self.edge = {}
        for i, r in enumerate(self.f.tolist()):
            if len(set(r)) < 4:
                raise PatchFailed("四边形网格里混进了三角形")
            for k in range(4):
                e = (r[k], r[(k + 1) % 4])
                if e in self.edge:
                    raise PatchFailed("四边形网格有一条棱被用了两次")
                self.edge[e] = (i, k)
        if any((b, a) not in self.edge for a, b in self.edge):
            raise PatchFailed("四边形网格没有封闭")
        if self.valence.min() < 3:
            raise PatchFailed("四边形网格有只连两条棱的点")

    def inner(self) -> sp.csr_matrix:
        """顶点 → 每个四边形四个角旁边的内控制点（4·面号 + 角号）"""
        f, m = self.f, len(self.f)
        rows, cols, w = [], [], []
        for k in range(4):
            a, n = f[:, k], self.valence[f[:, k]].astype(float)
            for x, c in ((a, n), (f[:, (k + 1) % 4], 2.0), (f[:, (k + 3) % 4], 2.0), (f[:, (k + 2) % 4], 1.0)):
                rows.append(np.arange(m) * 4 + k)
                cols.append(x)
                w.append(np.broadcast_to(c / (n + 5), m))
        return sp.csr_matrix((np.concatenate(w), (np.concatenate(rows), np.concatenate(cols))), (4 * m, self.n))

    def limit(self) -> sp.csr_matrix:
        """顶点 → 曲面上对应的角点"""
        a = self.f.ravel()
        return sp.csr_matrix((1.0 / self.valence[a], (a, np.arange(len(a)))), (self.n, len(a))) @ self.inner()


def fit(quads: Quads, target: np.ndarray, times: int = 15) -> np.ndarray:
    """顶点的控制位置：让曲面的角点正好落在 target 上"""
    limit, c = quads.limit(), target.copy()
    for _ in range(times):
        c += target - limit @ c
    return c


def cubic(quads: Quads, c: np.ndarray) -> np.ndarray:
    """双三次片的控制点 (面, 4, 4, 3)"""
    b, corner, f = quads.inner() @ c, quads.limit() @ c, quads.f
    out = np.zeros((len(f), 4, 4, 3))
    for i, r in enumerate(f.tolist()):
        for k in range(4):
            p0, p1 = 3 * np.array(CORNER[k]), 3 * np.array(CORNER[(k + 1) % 4])
            e = (p1 - p0) // 3
            out[i][tuple(p0)] = corner[r[k]]
            out[i][tuple(1 + np.array(CORNER[k]))] = b[4 * i + k]
            j, m = quads.edge[(r[(k + 1) % 4], r[k])]
            out[i][tuple(p0 + e)] = (b[4 * i + k] + b[4 * j + (m + 1) % 4]) / 2
            out[i][tuple(p1 - e)] = (b[4 * i + (k + 1) % 4] + b[4 * j + m]) / 2
    return out


def _elevation(p: int, q: int) -> np.ndarray:
    """p 次 Bernstein 系数 → q 次"""
    return np.array([[comb(p, j) * comb(q - p, i - j) / comb(q, i) if 0 <= i - j <= q - p else 0.0 for j in range(p + 1)] for i in range(q + 1)])


def _product(a: np.ndarray, q: int) -> np.ndarray:
    """乘以系数为 a 的多项式：q 次 → q + len(a) - 1 次"""
    p = len(a) - 1
    out = np.zeros((p + q + 1, q + 1))
    for i in range(p + 1):
        for j in range(q + 1):
            out[i + j, j] += a[i] * comb(p, i) * comb(q, j) / comb(p + q, i + j)
    return out


def raise_degree(cubics: np.ndarray, d: int = DEGREE) -> np.ndarray:
    E = _elevation(3, d)
    return np.einsum("ia,jb,nabk->nijk", E, E, cubics)


def _line(k: int, d: int, depth: int) -> np.ndarray:
    """四边形第 k 条棱（从角 k 到角 k+1）往里第 depth 排控制点的编号 (i, j)"""
    p0, p1 = d * np.array(CORNER[k]), d * np.array(CORNER[(k + 1) % 4])
    along = (p1 - p0) // d
    into = np.array([-along[1], along[0]])
    return p0 + np.outer(np.arange(d + 1), along) + depth * into


def tangent(quads: Quads, cubics: np.ndarray, d: int = DEGREE, fair: float = 1e-3) -> tuple[np.ndarray, np.ndarray]:
    """不规则点周围严格相切。返回（要升次的面号, 它们的控制点 (m, d+1, d+1, 3)）；没有不规则点就是空的。

    沿一条棱 E(v)，两侧曲面 P、Q 的横向导数满足 ∂P + ∂Q = γ(v)·E′(v)，三个向量就共面，两侧切平面相同。
    γ 在 n 条棱相交的点取 2·cos(2π/n)，规则点取 0，中间按二次过渡（到规则点那头连导数也是 0，与外圈接得上）。γ 定了，约束就是线性的"""
    odd = quads.valence != 4
    faces = np.nonzero(odd[quads.f].any(1))[0]
    if not len(faces):
        return faces, np.zeros((0, d + 1, d + 1, 3))
    row = {int(f): k for k, f in enumerate(faces)}
    start = raise_degree(cubics[faces], d)
    N = d + 1
    # 同一条棱两侧共用控制点：编成同一个号
    num = np.arange(len(faces) * N * N)

    def root(a):
        while num[a] != a:
            a = num[a]
        return a

    def ids(f, k, depth):
        ij = _line(k, d, depth)
        return row[f] * N * N + ij[:, 0] * N + ij[:, 1]
    fixed = np.zeros(len(num), bool)
    seams = []
    for (a, b), (i, k) in quads.edge.items():
        j, m = quads.edge[(b, a)]
        if a < b and i in row and j in row:
            for x, y in zip(ids(i, k, 0), ids(j, m, 0)[::-1]):
                x, y = root(x), root(y)
                num[max(x, y)] = min(x, y)
            if odd[a] or odd[b]:
                seams.append((a, b, i, k, j, m))
        if not (odd[a] or odd[b]) and i in row:                     # 这条棱两侧本来就相切：棱上和往里一排不动
            fixed[ids(i, k, 0)] = fixed[ids(i, k, 1)] = True
    num = np.array([root(a) for a in range(len(num))])
    held = np.zeros(len(num), bool)
    np.logical_or.at(held, num, fixed)
    free = np.nonzero((num == np.arange(len(num))) & ~held)[0]
    col = np.full(len(num), -1)
    col[free] = np.arange(len(free))
    flat = start.reshape(-1, 3)
    rows, cols, vals, rhs = [], [], [], []

    def add(coef: dict) -> None:
        """Σ 系数·控制点 = 0，写成对“改动量”的方程"""
        r = np.zeros(3)
        for g, w in coef.items():
            r -= w * flat[g]
            if col[g] >= 0:
                rows.append(len(rhs))
                cols.append(col[g])
                vals.append(w)
        rhs.append(r)
    for a, b, i, k, j, m in seams:
        g0, g1 = (2 * np.cos(2 * np.pi / quads.valence[x]) for x in (a, b))
        # γ = g0·(1−v)² − g1·v²（b 点那头棱的方向反过来）
        slope = _product(np.array([g0, 0.0, -g1]), d - 1) @ (np.eye(d, d + 1, 1) - np.eye(d, d + 1))
        up = _elevation(d, d + 1)
        E, P, Q = num[ids(i, k, 0)], num[ids(i, k, 1)], num[ids(j, m, 1)[::-1]]
        for r in range(d + 2):
            coef: dict = {}
            for s in range(d + 1):
                for g, w in ((P[s], up[r, s]), (Q[s], up[r, s]), (E[s], -2 * up[r, s] - slope[r, s])):
                    if w:
                        coef[int(g)] = coef.get(int(g), 0.0) + w
            add(coef)
    C, h = sp.csr_matrix((vals, (rows, cols)), (len(rhs), len(free))), np.array(rhs)
    # 改动尽量小，而且改动本身要平缓：控制点的二阶差分
    g = num[np.arange(len(num))].reshape(-1, N, N)
    trip = np.concatenate([np.stack([g[:, :-2], g[:, 1:-1], g[:, 2:]], -1).reshape(-1, 3), np.stack([g[:, :, :-2], g[:, :, 1:-1], g[:, :, 2:]], -1).reshape(-1, 3)])
    D = sp.csr_matrix((np.tile([1.0, -2.0, 1.0], len(trip)), (np.repeat(np.arange(len(trip)), 3), trip.ravel())), (len(trip), len(num)))[:, free]
    A = D.T @ D + fair * sp.eye(len(free))
    eps = 1e-10
    K = sp.bmat([[A, C.T], [C, -eps * sp.eye(C.shape[0])]], format="csc")
    x = sl.splu(K).solve(np.vstack([np.zeros((len(free), 3)), h]))[: len(free)]
    left = np.abs(C @ x - h).max() if len(h) else 0.0
    if not np.isfinite(x).all() or left > 1e-4:
        raise PatchFailed(f"不规则点周围做不到相切（剩 {left:.2g} mm）")
    move = np.zeros((len(num), 3))
    move[free] = x
    return faces, (flat + move[num]).reshape(len(faces), N, N, 3)


def value(P: np.ndarray, u: np.ndarray, v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """每片在（u, v）处的点和单位法向：P (面, d+1, d+1, 3)，u、v (点)。返回 (面, 点, 3) 两组"""
    d = P.shape[1] - 1

    def bern(t, q):
        return np.stack([comb(q, k) * t**k * (1 - t) ** (q - k) for k in range(q + 1)], -1)
    B, C, S, R = bern(u, d), bern(v, d), bern(u, d - 1), bern(v, d - 1)
    x = np.einsum("pa,pb,nabk->npk", B, C, P)
    du = d * np.einsum("pa,pb,nabk->npk", S, C, np.diff(P, axis=1))
    dv = d * np.einsum("pa,pb,nabk->npk", B, R, np.diff(P, axis=2))
    n = np.cross(du, dv)
    return x, n / np.maximum(np.linalg.norm(n, axis=2), 1e-30)[..., None]


def sharpest(P: np.ndarray, n: int = 9) -> tuple[np.ndarray, np.ndarray]:
    """每片曲面最尖处的曲率半径（mm）和那一点。压扁的四边形会让曲面打结：半径小到微米，网格划不动"""
    u, v = (a.ravel() for a in np.meshgrid(np.linspace(0.01, 0.99, n), np.linspace(0.01, 0.99, n)))
    d = P.shape[1] - 1

    def bern(t, q):
        return np.stack([comb(q, k) * t**k * (1 - t) ** (q - k) for k in range(q + 1)], -1)
    B, S = ({x: bern(a, d - x) for x in (0, 1, 2)} for a in (u, v))

    def der(a, b):
        D = P
        for _ in range(a):
            D = np.diff(D, axis=1)
        for _ in range(b):
            D = np.diff(D, axis=2)
        w = 1.0
        for k in range(a):
            w *= d - k
        for k in range(b):
            w *= d - k
        return w * np.einsum("pa,pb,nabk->npk", B[a], S[b], D)
    xu, xv = der(1, 0), der(0, 1)
    n_ = np.cross(xu, xv)
    J = np.maximum(np.linalg.norm(n_, axis=2), 1e-12)
    n_ /= J[..., None]
    E, F, G = (xu**2).sum(2), (xu * xv).sum(2), (xv**2).sum(2)
    L, M, N = ((der(*k) * n_).sum(2) for k in ((2, 0), (1, 1), (0, 2)))
    H, K = (E * N - 2 * F * M + G * L) / (2 * J**2), (L * N - M * M) / J**2
    k = np.abs(H) + np.sqrt(np.maximum(H * H - K, 0))
    m = k.argmax(1)
    row = np.arange(len(P))
    return 1 / np.maximum(k[row, m], 1e-12), value(P, u, v)[0][row, m]


def folds(quads: Quads, nets: list[np.ndarray], samples: int = 7) -> tuple[np.ndarray, np.ndarray]:
    """每条棱两侧法向的最大夹角（度）和它在哪（棱上那一点）"""
    t = np.linspace(0, 1, samples)
    N = {}
    for d in {len(x) for x in nets}:
        who = [i for i, x in enumerate(nets) if len(x) == d]
        P = np.stack([nets[i] for i in who])
        for k in range(4):
            a, b = np.array(CORNER[k]), np.array(CORNER[(k + 1) % 4])
            uv = a + np.outer(t, b - a)
            x, n = value(P, uv[:, 0], uv[:, 1])
            for r, i in enumerate(who):
                N[(i, k)] = x[r], n[r]
    ang, at = [], []
    for (a, b), (i, k) in quads.edge.items():
        if a < b:
            x, n = N[(i, k)]
            other = N[quads.edge[(b, a)]][1][::-1]
            c = np.degrees(2 * np.arcsin(np.clip(np.linalg.norm(n - other, axis=1) / 2, 0, 1)))
            m = int(c.argmax())
            ang.append(c[m])
            at.append(x[m])
    return np.array(ang), np.array(at)
