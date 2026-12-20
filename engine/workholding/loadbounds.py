"""F8 接触力的上下界（ADR-0164 第 12 节十之 1，最小—最大载荷法：DeMeter, J. Eng. Ind. 116(4):500–507, 1994）。

夹具一般是静不定的：刚体模型分不出每个定位点、支承点到底受多大力。这里不猜分法，而是求“零件保持平衡时这一点法向力的
最小值和最大值”——任何满足平衡、只推不拉、切向力在摩擦锥内的接触力组合，这一点的法向力都落在 [下界, 上界] 里。
用法：上界也不超限 → 一定不超（pass）；下界都超限 → 一定超（fail）；跨在中间 → 取决于刚度（unknown，交 F9）。

与 F3（clamping.py）同一套刚体、库仑摩擦模型，区别两处：
- 摩擦锥用**外接** 8 棱锥（包住摩擦锥，μ 放大 1/cos(π/8)），可行集只会比真实的大，算出的上界只偏大、下界只偏小，
  上面的 pass / fail 才可靠（F3 用内接棱锥，是为了“夹得住”偏安全，方向正好相反）；
- 载荷不放大（按实际大小），不加液压支撑的承载上限（上限正是要核的量）。
夹紧点的法向力等于给定夹紧力，不是变量；没有上界（有一组大小未知、自身平衡的接触力，如相对的两个定位点）照实返回 None；
线性规划无解（零件在这些接触力下保持不了平衡）返回 None，由 F3 判“夹不住”。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from engine.workholding.clamping import EDGES, Clamp, LoadCase, Support, _edges, _wrench
from engine.workholding.linalg import norm, scale, sub
from engine.workholding.lp import maximize_many

OUTER = 1.0 / math.cos(math.pi / EDGES)          # 内接棱锥的 μ 乘这个数就成外接棱锥


@dataclass(frozen=True)
class Bound:
    """一个接触点法向力的界（N）。hi 为 None：刚体模型给不出上界"""

    lo: float
    hi: float | None


def outer_mu(mu: float) -> float:
    return mu * OUTER


def contact_bounds(supports: Sequence[Support], clamps: Sequence[Clamp], case: LoadCase) -> dict[str, Bound] | None:
    """各定位点、支承点法向力的界；无解返回 None。夹紧点的法向力就是给定的夹紧力，不在返回里。
    调用者保证摩擦系数、夹紧力都已给齐（F3 已查过）"""
    names = [s.contact.name for s in supports]
    if len(set(names)) != len(names):
        raise ValueError("接触点重名：界按名字返回，重名会互相覆盖")
    pts = [s.contact.point for s in supports] + [cl.contact.point for cl in clamps]
    if not supports:
        return {}
    c = scale(tuple(sum(p[i] for p in pts) for i in range(3)), 1.0 / len(pts))
    L = max([norm(sub(p, c)) for p in pts] + [1.0])
    fref = max([cl.force_n for cl in clamps] + [norm(ld.force) for ld in case.loads] + [1.0])
    cols: list[list[float]] = []
    for s in supports:
        cols += [_wrench(e, s.contact.point, c, L) for e in _edges(s.contact, outer_mu(s.friction.mu))]
    clamp_cols: list[range] = []
    for cl in clamps:
        start = len(cols)
        cols += [_wrench(e, cl.contact.point, c, L) for e in _edges(cl.contact, outer_mu(cl.friction.mu))]
        clamp_cols.append(range(start, len(cols)))
    w = [0.0] * 6
    for ld in case.loads:
        w = [a + b for a, b in zip(w, _wrench(scale(ld.force, 1.0 / fref), ld.point, c, L), strict=True)]
    n = len(cols)
    a_eq = [[col[i] for col in cols] for i in range(6)]
    b_eq = [-v for v in w]
    for cl, rng in zip(clamps, clamp_cols, strict=True):
        a_eq.append([1.0 if j in rng else 0.0 for j in range(n)])       # 每条棱的法向分量都是 1
        b_eq.append(cl.force_n / fref)
    out: dict[str, Bound] = {}
    objs = []
    for k in range(len(supports)):
        sel = [1.0 if k * EDGES <= j < (k + 1) * EDGES else 0.0 for j in range(n)]
        objs += [sel, [-v for v in sel]]
    res = maximize_many(objs, a_eq, b_eq)              # 约束相同，第一阶段只做一次（结果与逐个求逐位相同）
    for k, s in enumerate(supports):
        hi, lo = res[2 * k], res[2 * k + 1]
        if hi.status == "infeasible":
            return None
        lo_n = max(0.0, -lo.value * fref) if lo.status == "optimal" else 0.0
        out[s.contact.name] = Bound(lo_n, hi.value * fref if hi.status == "optimal" else None)
    return out


def worst_bounds(supports: Sequence[Support], clamps: Sequence[Clamp],
                 cases: Sequence[LoadCase]) -> tuple[dict[str, Bound], list[str]]:
    """所有工况取最不利：上界取各工况最大（有一个工况没上界就没上界），下界取各工况最大。
    第二个返回值：无解的工况名（归 F3 判，这些工况不参与界）"""
    out: dict[str, Bound] = {}
    bad: list[str] = []
    for cs in cases:
        b = contact_bounds(supports, clamps, cs)
        if b is None:
            bad.append(cs.name)
            continue
        for name, x in b.items():
            if name not in out:
                out[name] = x
                continue
            y = out[name]
            hi = None if x.hi is None or y.hi is None else max(x.hi, y.hi)
            out[name] = Bound(max(x.lo, y.lo), hi)
    return out, bad


def lateral_upper(clamp: Clamp) -> float:
    """夹紧点切向力（压臂、钳口受的侧向力）的上界：库仑摩擦下切向力不超过 μ × 法向力，法向力就是给定的夹紧力"""
    return clamp.friction.mu * clamp.force_n

