"""气动、液压夹紧的数表（ADR-0164 第 9 节）：夹紧力表、液压支撑承载表的核对与插值。纯函数。

夹紧力表每行 [压力 MPa, 臂长 mm, 夹紧力 N]（块式缸、直压缸臂长写 0）；承载表每行 [压力 MPa, 承载力 N]。
插值：先在同一压力的各行之间按臂长线性插值，再在相邻两个压力之间线性插值。落在表外（压力或臂长超出表的范围）返回 None，
不外推——调用者据此判 unknown。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence

EPS = 1e-9


def check_table(rows, columns: int, what: str) -> list[tuple[float, ...]]:
    """核对数表：至少两行，每行 columns 个有限数，压力、力为正，臂长不小于 0，同一工况不重复。返回整理好的行"""
    if not isinstance(rows, (list, tuple)) or len(rows) < 2:
        raise ValueError(f"{what}至少要两行")
    out = []
    for r in rows:
        if not isinstance(r, (list, tuple)) or len(r) != columns:
            raise ValueError(f"{what}每行要 {columns} 个数")
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in r):
            raise ValueError(f"{what}里有不是有限数的格子")
        r = tuple(float(x) for x in r)
        if r[0] <= 0 or r[-1] <= 0:
            raise ValueError(f"{what}的压力、力要为正")
        if columns == 3 and r[1] < 0:
            raise ValueError(f"{what}的臂长不小于 0")
        out.append(r)
    keys = [r[:-1] for r in out]
    if len(set(keys)) != len(keys):
        raise ValueError(f"{what}有重复的工况（同一组压力、臂长写了两行）" if columns == 3
                         else f"{what}有重复的工况（同一压力写了两行）")
    return sorted(out)


def _lerp(x: float, pts: Sequence[tuple[float, float]]) -> float | None:
    """pts 按 x 排好；x 在范围内时线性插值，范围外 None"""
    if not pts or x < pts[0][0] - EPS or x > pts[-1][0] + EPS:
        return None
    for (x0, y0), (x1, y1) in itertools.pairwise(pts):
        if x0 - EPS <= x <= x1 + EPS:
            return y0 if x1 - x0 <= EPS else y0 + (y1 - y0) * (min(max(x, x0), x1) - x0) / (x1 - x0)
    return pts[0][1] if abs(x - pts[0][0]) <= EPS else None


def _by_pressure(rows) -> list[tuple[float, list]]:
    groups: dict[float, list] = {}
    for r in rows:
        groups.setdefault(float(r[0]), []).append(tuple(map(float, r[1:])))
    return sorted((p, sorted(v)) for p, v in groups.items())


def clamping_force(rows, pressure_mpa: float, arm_mm: float = 0.0) -> float | None:
    """夹紧力表 → 给定压力、臂长下的夹紧力 N；表外 None"""
    if not (math.isfinite(pressure_mpa) and math.isfinite(arm_mm)):
        return None
    groups = _by_pressure(rows)

    def at(i: int) -> float | None:
        return _lerp(arm_mm, groups[i][1])
    return _between(groups, pressure_mpa, at)


def support_load(rows, pressure_mpa: float) -> float | None:
    """承载表 → 给定压力下的承载力 N；表外 None"""
    if not math.isfinite(pressure_mpa):
        return None
    return _lerp(pressure_mpa, sorted((float(r[0]), float(r[1])) for r in rows))


def _between(groups, p: float, at) -> float | None:
    ps = [g[0] for g in groups]
    if not ps or p < ps[0] - EPS or p > ps[-1] + EPS:
        return None
    for i, pi in enumerate(ps):
        if abs(p - pi) <= EPS:
            return at(i)
    k = next(i for i in range(1, len(ps)) if ps[i] > p)
    lo, hi = at(k - 1), at(k)
    if lo is None or hi is None:
        return None
    return lo + (hi - lo) * (p - ps[k - 1]) / (ps[k] - ps[k - 1])


def admissible(rows, x: float) -> float | None:
    """允许值表（如 [臂长, 最高压力]）：表里的点照原值；两点之间取两端里小的那个——厂商曲线多半下凹，
    直线插值会高过曲线、放得太宽，取小的偏安全；表外 None"""
    if not math.isfinite(x):
        return None
    pts = sorted((float(r[0]), float(r[1])) for r in rows)
    if not pts or x < pts[0][0] - EPS or x > pts[-1][0] + EPS:
        return None
    for px, py in pts:
        if abs(x - px) <= EPS:
            return py
    for (x0, y0), (x1, y1) in itertools.pairwise(pts):
        if x0 < x < x1:
            return min(y0, y1)
    return None
