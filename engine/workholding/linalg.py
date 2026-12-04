"""F1 用到的小型线性代数（ADR-0164 第 3a 节）：行最简形、秩、零空间、正交化。纯 Python，矩阵最多几十行 6 列。

TOL 是数值容差（判“是否为零”），不是工程数值。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

TOL = 1e-9
Vec = tuple[float, ...]


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def norm(a: Sequence[float]) -> float:
    return math.sqrt(dot(a, a))


def cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return tuple(x - y for x, y in zip(a, b, strict=True))


def add(a: Sequence[float], b: Sequence[float]) -> Vec:
    return tuple(x + y for x, y in zip(a, b, strict=True))


def scale(a: Sequence[float], k: float) -> Vec:
    return tuple(x * k for x in a)


def unit(a: Sequence[float]) -> Vec:
    n = norm(a)
    if n <= TOL:
        raise ValueError("零向量没有方向")
    return scale(a, 1.0 / n)


def rref(rows: Sequence[Sequence[float]], tol: float = TOL) -> tuple[list[list[float]], list[int]]:
    """行最简形（部分主元）；返回 (矩阵, 主元列)。主元阈值 tol × max(最大元素, 1)：
    F1 的矩阵已按 L 归一，元素不大于 1，所以实际是绝对阈值 1e-9（数值零）；“接近退化”另由 smallest_singular 判"""
    a = [list(map(float, r)) for r in rows]
    if not a:
        return a, []
    m, n = len(a), len(a[0])
    big = max((abs(x) for r in a for x in r), default=0.0)
    eps = tol * max(big, 1.0)
    pivots: list[int] = []
    r = 0
    for c in range(n):
        if r >= m:
            break
        p = max(range(r, m), key=lambda i: abs(a[i][c]))
        if abs(a[p][c]) <= eps:
            for i in range(r, m):
                a[i][c] = 0.0
            continue
        a[r], a[p] = a[p], a[r]
        piv = a[r][c]
        a[r] = [x / piv for x in a[r]]
        for i in range(m):
            if i != r and a[i][c] != 0.0:
                f = a[i][c]
                a[i] = [x - f * y for x, y in zip(a[i], a[r], strict=True)]
        pivots.append(c)
        r += 1
    return a, pivots


def rank(rows: Sequence[Sequence[float]], tol: float = TOL) -> int:
    return len(rref(rows, tol)[1])


def nullspace(rows: Sequence[Sequence[float]], n: int, tol: float = TOL) -> list[Vec]:
    """{x : A x = 0} 的一组基（n 是列数；A 可为空）"""
    if not rows:
        return [tuple(1.0 if i == j else 0.0 for i in range(n)) for j in range(n)]
    r, piv = rref(rows, tol)
    free = [c for c in range(n) if c not in piv]
    out = []
    for f in free:
        x = [0.0] * n
        x[f] = 1.0
        for i, p in enumerate(piv):
            x[p] = -r[i][f]
        out.append(tuple(x))
    return out


def transpose(rows: Sequence[Sequence[float]]) -> list[list[float]]:
    return [list(c) for c in zip(*rows, strict=True)]


def orthonormal(vectors: Sequence[Sequence[float]], tol: float = 1e-7) -> list[Vec]:
    """Gram–Schmidt；丢掉与前面线性相关的"""
    out: list[Vec] = []
    for v in vectors:
        w = tuple(v)
        for q in out:
            w = sub(w, scale(q, dot(w, q)))
        if norm(w) > tol:
            out.append(unit(w))
    return out


def residual(v: Sequence[float], basis: Sequence[Vec]) -> float:
    """v 去掉在一组正交单位基上的投影后剩下的长度"""
    w = tuple(v)
    for q in basis:
        w = sub(w, scale(q, dot(w, q)))
    return norm(w)


def sym_eigenvalues(a: Sequence[Sequence[float]], sweeps: int = 100) -> list[float]:
    """对称矩阵的特征值（循环 Jacobi 法），从小到大"""
    m = [list(map(float, r)) for r in a]
    n = len(m)
    for _ in range(sweeps):
        off = sum(m[i][j] ** 2 for i in range(n) for j in range(n) if i != j)
        if off <= 1e-30:
            break
        for p in range(n - 1):
            for q in range(p + 1, n):
                if abs(m[p][q]) <= 1e-300:
                    continue
                theta = (m[q][q] - m[p][p]) / (2.0 * m[p][q])
                t = math.copysign(1.0, theta) / (abs(theta) + math.sqrt(theta * theta + 1.0))
                c = 1.0 / math.sqrt(t * t + 1.0)
                s = t * c
                for k in range(n):
                    mkp, mkq = m[k][p], m[k][q]
                    m[k][p], m[k][q] = c * mkp - s * mkq, s * mkp + c * mkq
                for k in range(n):
                    mpk, mqk = m[p][k], m[q][k]
                    m[p][k], m[q][k] = c * mpk - s * mqk, s * mpk + c * mqk
    return sorted(m[i][i] for i in range(n))


def smallest_singular(rows: Sequence[Sequence[float]]) -> float:
    """矩阵最小奇异值（列满秩时）：AᵀA 最小特征值开方"""
    n = len(rows[0])
    ata = [[sum(r[i] * r[j] for r in rows) for j in range(n)] for i in range(n)]
    return math.sqrt(max(0.0, sym_eigenvalues(ata)[0]))


def solve(rows: Sequence[Sequence[float]], rhs: Sequence[Sequence[float]]) -> list[list[float]]:
    """解 A·X = B（A 方阵，B 每行对应 A 的一行、可多列）：列主元高斯消去。A 奇异时报错。"""
    n = len(rows)
    if any(len(r) != n for r in rows) or len(rhs) != n:
        raise ValueError("solve：A 要是方阵，B 的行数与 A 相同")
    k = len(rhs[0]) if n else 0
    m = [list(map(float, r)) + list(map(float, b)) for r, b in zip(rows, rhs, strict=True)]
    big = max((abs(x) for r in rows for x in r), default=0.0) or 1.0
    for c in range(n):
        p = max(range(c, n), key=lambda i: abs(m[i][c]))
        if abs(m[p][c]) <= TOL * big:
            raise ValueError("solve：矩阵奇异")
        m[c], m[p] = m[p], m[c]
        piv = m[c][c]
        m[c] = [x / piv for x in m[c]]
        for i in range(n):
            if i != c and m[i][c] != 0.0:
                f = m[i][c]
                m[i] = [a - f * b for a, b in zip(m[i], m[c], strict=True)]
    return [r[n:n + k] for r in m]
