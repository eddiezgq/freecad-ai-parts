"""小型线性规划（ADR-0164 第 3b 节）：两阶段单纯形法，Bland 规则防循环。纯 Python，变量几百个、约束十几个够用。

    最大化 cᵀx，约束 A x = b，x ≥ 0
返回 LPResult(status, x, value)，status ∈ {"optimal", "infeasible", "unbounded"}。EPS 是数值容差，不是工程数值；
每行先按最大系数归一，容差是相对每行的。列的尺度要由调用者归一（F3 已按夹紧力和载荷的最大值归一）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

EPS = 1e-9
MAX_ITER = 20000


@dataclass
class LPResult:
    status: str
    x: list[float] = field(default_factory=list)
    value: float = 0.0


def _pivot(t: list[list[float]], r: int, c: int) -> None:
    p = t[r][c]
    t[r] = [v / p for v in t[r]]
    for i, row in enumerate(t):
        if i != r and row[c] != 0.0:
            f = row[c]
            t[i] = [a - f * b for a, b in zip(row, t[r], strict=True)]


def _simplex(t: list[list[float]], basis: list[int], cost: Sequence[float], ncols: int) -> str:
    """在表 t（每行 [B⁻¹A | B⁻¹b]）上最大化 cost·x；只在前 ncols 列里选进基列"""
    for _ in range(MAX_ITER):
        rc = [cost[j] - sum(cost[basis[i]] * t[i][j] for i in range(len(t))) for j in range(ncols)]
        enter = next((j for j in range(ncols) if rc[j] > EPS and j not in basis), None)
        if enter is None:
            return "optimal"
        best, leave = None, None
        for i, row in enumerate(t):
            if row[enter] > EPS:
                ratio = row[-1] / row[enter]
                if best is None or ratio < best - EPS or (abs(ratio - best) <= EPS and basis[i] < basis[leave]):
                    best, leave = ratio, i
        if leave is None:
            return "unbounded"
        _pivot(t, leave, enter)
        basis[leave] = enter
    raise RuntimeError("单纯形法迭代次数超限")


def maximize(c: Sequence[float], a_eq: Sequence[Sequence[float]], b_eq: Sequence[float]) -> LPResult:
    m, n = len(a_eq), len(c)
    t = []
    for i, (row, b) in enumerate(zip(a_eq, b_eq, strict=True)):
        row, b = list(map(float, row)), float(b)
        k = max(abs(v) for v in row) if row else 0.0      # 每行按最大系数归一：容差对各行的尺度一致
        if k > 0:
            row, b = [v / k for v in row], b / k
        if b < 0:
            row, b = [-v for v in row], -b
        t.append(row + [1.0 if k == i else 0.0 for k in range(m)] + [b])
    basis = [n + i for i in range(m)]
    # 第一阶段：最小化人工变量之和
    phase1 = [0.0] * n + [-1.0] * m
    _simplex(t, basis, phase1, n + m)
    if sum(t[i][-1] for i in range(m) if basis[i] >= n) > 1e-7:
        return LPResult("infeasible")
    # 把留在基里的人工变量换出去；换不出的行是多余的，删掉
    keep = []
    for i in range(len(t)):
        if basis[i] >= n:
            j = max(range(n), key=lambda j: abs(t[i][j]))          # 取绝对值最大的元做主元，数值稳
            if abs(t[i][j]) <= EPS:
                continue
            _pivot(t, i, j)
            basis[i] = j
        keep.append(i)
    t = [t[i][:n] + [t[i][-1]] for i in keep]
    basis = [basis[i] for i in keep]
    status = _simplex(t, basis, list(map(float, c)), n)
    if status == "unbounded":
        return LPResult("unbounded")
    x = [0.0] * n
    for i, j in enumerate(basis):
        x[j] = t[i][-1]
    return LPResult("optimal", x, sum(ci * xi for ci, xi in zip(c, x, strict=True)))
