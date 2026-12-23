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
NEG_RHS = 1e-9          # 右端项比 −NEG_RHS × max(1, 表里右端项最大绝对值) 还负就不是舍入误差（ADR-0218 S11：比值按 max(右端, 0) 只吞舍入误差）
#                         另加平手规则自己带来的量（ADR-0260 S7）：比值差 EPS 以内按平手、取编号小的，取中的那行比值比最小的大 δ 时，
#                         最小那行的右端项就变成 −δ × 该行系数；每步把 δ × 最大系数累加进允许量；允许过的负右端项那行再当主元时，按主元系数放大的量也算（_slack）。不改算出来的数

try:                     # 有 numpy 时同一算法（同样的进基、出基规则）按数组算，快一个量级（ADR-0218 S9：一道工序上千个工况）
    import numpy as _np
except ImportError:      # pragma: no cover
    _np = None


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


def _slack(delta: float, rhs_r: float, piv: float, cmax: float) -> float:
    """一次换基让右端项最多再负多少：平手差值 delta × 该列最大系数 cmax；主元行右端项本来就是（允许过的）小负数时，
    换基后主元行是 rhs_r / piv、别的行加上它的 cmax 倍"""
    return delta * cmax + max(-rhs_r, 0.0) / abs(piv) * max(1.0, cmax)


def _simplex(t: list[list[float]], basis: list[int], cost: Sequence[float], ncols: int, tie: list[float] | None = None) -> str:
    """在表 t（每行 [B⁻¹A | B⁻¹b]）上最大化 cost·x；只在前 ncols 列里选进基列。
    tie 是平手规则累计的允许量（见 NEG_RHS），两个阶段传同一个 [0.0]，第一阶段留下的第二阶段接着算"""
    tie = [0.0] if tie is None else tie
    for _ in range(MAX_ITER):
        neg = NEG_RHS * max(1.0, max((abs(row[-1]) for row in t), default=0.0)) + tie[0]
        rc = [cost[j] - sum(cost[basis[i]] * t[i][j] for i in range(len(t))) for j in range(ncols)]
        enter = next((j for j in range(ncols) if rc[j] > EPS and j not in basis), None)
        if enter is None:
            return "optimal"
        best, leave, low = None, None, float("inf")
        for i, row in enumerate(t):
            if row[enter] > EPS:
                if row[-1] < -neg:
                    raise RuntimeError(f"单纯形表右端项为负 {row[-1]:.3g}：不是舍入误差")
                ratio = max(row[-1], 0.0) / row[enter]      # 舍入出来的极小负右端项按 0：否则比值为负、Bland 规则也会循环（ADR-0218 S11）
                low = min(low, ratio)
                if best is None or ratio < best - EPS or (abs(ratio - best) <= EPS and basis[i] < basis[leave]):
                    best, leave = ratio, i
        if leave is None:
            return "unbounded"
        tie[0] += _slack(best - low, t[leave][-1], t[leave][enter], max(abs(row[enter]) for row in t))
        _pivot(t, leave, enter)
        basis[leave] = enter
    raise RuntimeError("单纯形法迭代次数超限")


def _pivot_np(t, r: int, c: int) -> None:
    t[r] /= t[r, c]
    f = t[:, c].copy()
    f[r] = 0.0
    nz = f != 0.0
    if nz.any():
        t[nz] -= _np.outer(f[nz], t[r])


def _simplex_np(t, basis: list[int], cost, ncols: int, tie: list[float] | None = None) -> str:
    """同 _simplex（Bland 规则），表是 numpy 数组"""
    cost = _np.asarray(cost, dtype=float)
    tie = [0.0] if tie is None else tie
    for _ in range(MAX_ITER):
        rc = cost[:ncols] - cost[basis] @ t[:, :ncols]
        inb = set(basis)
        enter = next((int(j) for j in _np.flatnonzero(rc > EPS) if int(j) not in inb), None)
        if enter is None:
            return "optimal"
        best, leave, low = None, None, float("inf")
        col, rhs = t[:, enter], t[:, -1]
        neg = NEG_RHS * max(1.0, float(_np.abs(rhs).max()) if rhs.size else 0.0) + tie[0]
        for i in _np.flatnonzero(col > EPS):
            if rhs[i] < -neg:
                raise RuntimeError(f"单纯形表右端项为负 {rhs[i]:.3g}：不是舍入误差")
            ratio = max(rhs[i], 0.0) / col[i]           # 同 _simplex：极小负右端项按 0
            low = min(low, ratio)
            if best is None or ratio < best - EPS or (abs(ratio - best) <= EPS and basis[i] < basis[leave]):
                best, leave = ratio, int(i)
        if leave is None:
            return "unbounded"
        tie[0] += _slack(float(best - low), float(rhs[leave]), float(col[leave]), float(_np.abs(col).max()))
        _pivot_np(t, leave, enter)
        basis[leave] = enter
    raise RuntimeError("单纯形法迭代次数超限")


def maximize(c: Sequence[float], a_eq: Sequence[Sequence[float]], b_eq: Sequence[float]) -> LPResult:
    if _np is not None:
        return _maximize_np(c, a_eq, b_eq)
    return _maximize_py(c, a_eq, b_eq)


def maximize_many(cs: Sequence[Sequence[float]], a_eq: Sequence[Sequence[float]], b_eq: Sequence[float]) -> list[LPResult]:
    """同一组约束、多个目标：第一阶段（找可行基）只做一次，第二阶段各目标从同一张表的拷贝起算。
    第一阶段与目标无关，所以每个结果与逐个调用 maximize 完全一样（同样的进基、出基规则，逐位相同）"""
    if _np is None or not cs:
        return [maximize(c, a_eq, b_eq) for c in cs]
    n = len(cs[0])
    t, basis, tie = _phase1_np(a_eq, b_eq, n)
    if t is None:
        return [LPResult("infeasible") for _ in cs]
    return [_phase2_np(t.copy(), list(basis), c, n, list(tie)) for c in cs]


def _phase1_np(a_eq, b_eq, n: int):
    m = len(a_eq)
    t = _np.zeros((m, n + m + 1))
    for i, (row, b) in enumerate(zip(a_eq, b_eq, strict=True)):
        r = _np.asarray(row, dtype=float)
        b = float(b)
        k = float(_np.abs(r).max()) if r.size else 0.0
        if k > 0:
            r, b = r / k, b / k
        if b < 0:
            r, b = -r, -b
        t[i, :n], t[i, n + i], t[i, -1] = r, 1.0, b
    basis = [n + i for i in range(m)]
    tie = [0.0]
    _simplex_np(t, basis, [0.0] * n + [-1.0] * m, n + m, tie)
    if sum(t[i, -1] for i in range(m) if basis[i] >= n) > 1e-7:
        return None, None, None
    keep = []
    for i in range(m):
        if basis[i] >= n:
            j = int(_np.argmax(_np.abs(t[i, :n])))
            if abs(t[i, j]) <= EPS:
                continue
            tie[0] += _slack(0.0, -abs(float(t[i, -1])), float(t[i, j]), float(_np.abs(t[:, j]).max()))   # 人工变量剩的余量（第一阶段认作 0）
            _pivot_np(t, i, j)
            basis[i] = j
        keep.append(i)
    t = _np.hstack([t[keep, :n], t[keep, -1:]])
    return t, [basis[i] for i in keep], tie


def _phase2_np(t, basis: list[int], c, n: int, tie: list[float]) -> LPResult:
    if _simplex_np(t, basis, list(map(float, c)), n, tie) == "unbounded":
        return LPResult("unbounded")
    x = [0.0] * n
    for i, j in enumerate(basis):
        x[j] = float(t[i, -1])
    return LPResult("optimal", x, sum(ci * xi for ci, xi in zip(c, x, strict=True)))


def _maximize_np(c, a_eq, b_eq) -> LPResult:
    n = len(c)
    t, basis, tie = _phase1_np(a_eq, b_eq, n)
    if t is None:
        return LPResult("infeasible")
    return _phase2_np(t, basis, c, n, tie)


def _maximize_py(c: Sequence[float], a_eq: Sequence[Sequence[float]], b_eq: Sequence[float]) -> LPResult:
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
    tie = [0.0]
    _simplex(t, basis, phase1, n + m, tie)
    if sum(t[i][-1] for i in range(m) if basis[i] >= n) > 1e-7:
        return LPResult("infeasible")
    # 把留在基里的人工变量换出去；换不出的行是多余的，删掉
    keep = []
    for i in range(len(t)):
        if basis[i] >= n:
            j = max(range(n), key=lambda j: abs(t[i][j]))          # 取绝对值最大的元做主元，数值稳
            if abs(t[i][j]) <= EPS:
                continue
            tie[0] += _slack(0.0, -abs(t[i][-1]), t[i][j], max(abs(row[j]) for row in t))
            _pivot(t, i, j)
            basis[i] = j
        keep.append(i)
    t = [t[i][:n] + [t[i][-1]] for i in keep]
    basis = [basis[i] for i in keep]
    status = _simplex(t, basis, list(map(float, c)), n, tie)
    if status == "unbounded":
        return LPResult("unbounded")
    x = [0.0] * n
    for i, j in enumerate(basis):
        x[j] = t[i][-1]
    return LPResult("optimal", x, sum(ci * xi for ci, xi in zip(c, x, strict=True)))
