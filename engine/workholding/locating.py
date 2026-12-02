"""F1 定位确定（ADR-0164 第 3a 节）：接触点的定位矩阵满秩，六个自由度才被唯一约束。

每个接触一行 [n, (r − c) × n / L]（c 为接触点形心，L 为接触点到形心的最大距离），对“运动旋量” x = [v_c, ω·L]
（v_c 是形心处的速度）有：行 · x = 接触点处速度在法向的分量。所以
- 秩 6：没有一个运动能保持所有接触不动——定位确定；
- 零空间：保持所有接触的运动，即没约束住的自由度；
- 左零空间（行之间的线性关系）：重复约束同一自由度的点组，即过定位。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from engine.result import FAIL, PASS, UNKNOWN, WARN, CheckResult, Finding
from engine.workholding.contacts import Contact
from engine.workholding.linalg import (
    TOL,
    Vec,
    add,
    cross,
    dot,
    norm,
    nullspace,
    orthonormal,
    rank,
    residual,
    scale,
    smallest_singular,
    sub,
    transpose,
)

CHECK = "locating_determinacy"
ROBUST = "locating_error_gain"
AXES = {(1.0, 0.0, 0.0): "x", (0.0, 1.0, 0.0): "y", (0.0, 0.0, 1.0): "z"}


@dataclass(frozen=True)
class Motion:
    """刚体运动：零件上 r 点的速度 = v + ω × r（世界坐标）"""

    v: Vec
    w: Vec

    @staticmethod
    def translation(direction: Sequence[float]) -> Motion:
        return Motion(tuple(float(x) for x in direction), (0.0, 0.0, 0.0))

    @staticmethod
    def rotation(axis: Sequence[float], through: Sequence[float] = (0.0, 0.0, 0.0)) -> Motion:
        a = tuple(float(x) for x in axis)
        p = tuple(float(x) for x in through)
        return Motion(cross(p, a), a)           # v = −ω × p = p × ω

    def describe(self) -> str:
        wn = norm(self.w)
        if wn <= 1e-7:
            return f"沿 {_direction(self.v)} 方向移动"
        point = scale(cross(self.w, self.v), 1.0 / wn**2)          # 轴上离原点最近的点
        pitch = dot(self.w, self.v) / wn**2
        axis = _direction(self.w)
        if abs(pitch) <= 1e-7:
            return f"绕过点 {_point(point)}、{axis} 方向的轴转动"
        return f"绕过点 {_point(point)}、{axis} 方向的轴作螺旋运动（每弧度前进 {pitch:.4g} mm）"


@dataclass
class Locating:
    """F1 的结果"""

    result: CheckResult
    rank: int
    count: int
    free: list[Motion] = field(default_factory=list)              # 没约束住的运动（一组基）
    free_not_allowed: list[Motion] = field(default_factory=list)   # 其中工序不允许的
    redundant: list[list[str]] = field(default_factory=list)       # 重复约束的点组
    error_gain: float | None = None                                # 定位误差放大倍数（秩 6 时才有）
    robustness: CheckResult | None = None                          # 误差放大倍数对上限的判定

    @property
    def status(self) -> str:
        return self.result.status


def _direction(a: Vec) -> str:
    u = scale(a, 1.0 / norm(a))
    first = next(x for x in u if abs(x) > 1e-9)
    if first < 0:
        u = scale(u, -1.0)
    for ax, name in AXES.items():
        if norm(sub(u, ax)) <= 1e-7:
            return name
    return "(" + ", ".join(f"{_clean(x):.4g}" for x in u) + ")"


def _clean(x: float) -> float:
    x = round(x, 6)
    return 0.0 if x == 0 else x


def _point(p: Vec) -> str:
    return "(" + ", ".join(f"{_clean(x):g}" for x in p) + ")"


def _frame(contacts: Sequence[Contact]) -> tuple[Vec, float]:
    c = scale(tuple(sum(k.point[i] for k in contacts) for i in range(3)), 1.0 / len(contacts))
    L = max(norm(sub(k.point, c)) for k in contacts)
    return c, (L if L > TOL else 1.0)


def _row(k: Contact, c: Vec, L: float) -> list[float]:
    return [*k.normal, *scale(cross(sub(k.point, c), k.normal), 1.0 / L)]


def _to_x(m: Motion, c: Vec, L: float) -> Vec:
    return (*add(m.v, cross(m.w, c)), *scale(m.w, L))


def _from_x(x: Sequence[float], c: Vec, L: float) -> Motion:
    w = scale(tuple(x[3:]), 1.0 / L)
    v = sub(tuple(x[:3]), cross(w, c))
    if norm(w) * L <= 1e-4 * norm(x):                               # 转动部分在零件尺度上不到移动的万分之一：按移动说
        w = (0.0, 0.0, 0.0)
        v = tuple(x[:3])
    k = norm(w) if norm(w) > 0 else norm(v)                         # 转动的按 |ω| = 1、移动的按 |v| = 1 归一，再去掉舍入尾数
    return Motion(tuple(_clean(t / k) for t in v), tuple(_clean(t / k) for t in w))


def _nice_basis(null: list[Vec], c: Vec, L: float) -> list[Motion]:
    """零空间的一组基，尽量取成“沿坐标轴移动”“绕过形心的坐标轴转动”，说得清楚"""
    q = orthonormal(null)
    picked: list[Vec] = []
    for m in [Motion.translation(a) for a in AXES] + [Motion.rotation(a, c) for a in AXES]:
        x = _to_x(m, c, L)
        if residual(x, q) <= 1e-7 * norm(x) and residual(x, orthonormal(picked)) > 1e-7 * norm(x):
            picked.append(x)
    rest = orthonormal([*picked, *q])[len(picked):]
    return [_from_x(x, c, L) for x in [*picked, *rest]]


def _groups(rows: list[list[float]], names: list[str]) -> list[list[str]]:
    """左零空间各基向量的非零分量所在的点；有共同点的组并成一组"""
    left = nullspace(transpose(rows), len(rows))
    sets = [{i for i, t in enumerate(v) if abs(t) > 1e-7} for v in left]
    merged: list[set[int]] = []
    for s in sets:
        hit = [g for g in merged if g & s]
        for g in hit:
            merged.remove(g)
            s |= g
        merged.append(s)
    return [[names[i] for i in sorted(g)] for g in sorted(merged, key=min)]


def check_locating(contacts: Sequence[Contact], allowed_free: Sequence[Motion] = (),
                   max_error_gain: float | None = None) -> Locating:
    """F1：接触点能否把零件唯一定住。allowed_free 是工序允许不约束的运动（如铣通槽时沿槽方向移动），不给就是都不允许。

    秩 6 时另算定位误差放大倍数 = 1 / 定位矩阵最小奇异值：接触点沿法向各偏 1 mm（合起来的长度）时，零件
    在形心处的位移与“转角 × L”合起来最多偏多少 mm。三个底面点接近共线这类“数学上满秩、实际上定不住”的布局，
    这个倍数会很大。上限 max_error_gain 由人或企业给，程序不猜；没给时 robustness 判 unknown 并报出倍数。"""
    res = CheckResult(CHECK)
    if not contacts:
        res.findings.append(Finding(FAIL, "没有定位点：六个自由度一个也没约束"))
        return Locating(res, 0, 0)
    names = [k.name for k in contacts]
    if len(set(names)) != len(names):
        raise ValueError("接触点名称有重复")
    c, L = _frame(contacts)
    rows = [_row(k, c, L) for k in contacts]
    r, m = rank(rows), len(contacts)
    out = Locating(res, r, m)
    if r < 6:
        out.free = _nice_basis(nullspace(rows, 6), c, L)
        allowed = orthonormal([_to_x(a, c, L) for a in allowed_free])
        bad = [f for f in out.free if residual(_to_x(f, c, L), allowed) > 1e-7 * max(1.0, norm(_to_x(f, c, L)))]
        out.free_not_allowed = bad
        text = "；".join(f.describe() for f in out.free)
        if bad:
            res.findings.append(Finding(FAIL, f"欠定位：{m} 个点只约束了 {r} 个自由度，零件还能{text}"))
        else:
            res.findings.append(Finding(PASS, f"不完全定位：{m} 个点约束了 {r} 个自由度，没约束的（{text}）工序允许"))
    if m > r:
        out.redundant = _groups(rows, names)
        groups = "；".join("、".join(g) for g in out.redundant)
        res.findings.append(Finding(WARN, f"过定位：多出 {m - r} 个点，这些点重复约束同一组自由度：{groups}"
                                          "（只有这些定位面经过精加工、不引起干涉时才可接受）", ports=names))
    if r == 6 and m == 6:
        res.findings.append(Finding(PASS, "完全定位：6 个点约束了全部 6 个自由度"))
    elif r == 6 and m > 6:
        res.findings.append(Finding(PASS, f"六个自由度都约束住了（{m} 个点）"))
    if r == 6:
        if max_error_gain is not None and not (math.isfinite(max_error_gain) and max_error_gain > 0):
            raise ValueError("定位误差放大倍数的上限要为正的有限数")
        out.error_gain = 1.0 / smallest_singular(rows)
        rob = CheckResult(ROBUST)
        g = out.error_gain
        if max_error_gain is None:
            rob.findings.append(Finding(UNKNOWN, f"定位误差放大 {g:.3g} 倍；上限没给，判不了", measured=g))
        elif g > max_error_gain:
            rob.findings.append(Finding(FAIL, f"定位误差放大 {g:.3g} 倍，超过上限 {max_error_gain:g} 倍：定位点布置太集中或接近退化",
                                        measured=g, limit=float(max_error_gain)))
        else:
            rob.findings.append(Finding(PASS, f"定位误差放大 {g:.3g} 倍（上限 {max_error_gain:g} 倍）",
                                        measured=g, limit=float(max_error_gain)))
        out.robustness = rob
    return out


