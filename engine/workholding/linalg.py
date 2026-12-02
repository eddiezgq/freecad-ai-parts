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
    """行最简形（部分主元）；返回 (矩阵, 主元列)。tol 相对于矩阵最大元素"""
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
