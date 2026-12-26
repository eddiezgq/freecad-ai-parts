"""2.5 轴工序与按链铣轮廓的加工边界和避让区（ADR-0342，对标清单 H3）

输入是中间格式的动作表（程序坐标，Z0 在零件顶面；rapid / feed，圆弧已离散成直线），按边界和避让区裁掉安全高度以下不该去的部分，
断开处抬刀越过再直插接上。边界规则同三维（ADR-0268）：刀心在边界上 / 整把刀在里面 / 刀刃可压到外面；避让区整把刀（+ 间隙）不进去。
纯函数：不联网、不调用大模型。
"""
from __future__ import annotations

import math

import numpy as np

from analysis.cam.boundary import poly_sd

CONTAINS = ("center", "inside", "outside")
MODES = ("none", "box", "curves")
APPROACH_MM = 1.0       # 断开后快移降到毛坯顶面以上这么高，再按下刀进给直插（ADR-0342 决策 3）
EPS = 1e-6


class Region:
    """R：刀具半径；polys：加工边界多边形（空 = 不限）；avoid：避让区多边形"""

    def __init__(self, R: float, *, polys=(), avoid=(), contain: str = "center", offset: float = 0.0, clear: float = 0.0):
        if contain not in CONTAINS:
            raise ValueError(f"没有这种刀具位置：{contain}")
        self.R = float(R)
        self.polys = [np.asarray(p, float) for p in polys or []]
        self.avoid = [np.asarray(p, float) for p in avoid or []]
        self.contain = contain
        self.offset = float(offset)
        self.clear = float(clear)

    @property
    def active(self) -> bool:
        return bool(self.polys or self.avoid)

    def threshold(self) -> float:
        """刀心到边界的有符号距离（里面为正）至少要这么多，同 ADR-0268"""
        return {"center": -self.offset, "inside": self.R + self.offset, "outside": -self.R - self.offset}[self.contain]

    def ok(self, xy) -> np.ndarray:
        P = np.asarray(xy, float).reshape(-1, 2)
        keep = np.ones(len(P), bool)
        if self.polys:
            keep &= poly_sd(self.polys, P) >= self.threshold() - 1e-9
        if self.avoid:
            keep &= poly_sd(self.avoid, P) <= -(self.R + self.clear) + 1e-9
        return keep


def _pt(m):
    return np.array([float(m["x"]), float(m["y"]), float(m["z"])])


def _intervals(p0, p1, reg: Region, safe: float, step: float, tol: float) -> list[tuple[float, float]]:
    """一段直线 p0→p1 上要留的参数区间 [t0, t1]（安全高度以上的点一律留）"""
    d = math.hypot(*(p1[:2] - p0[:2]))
    n = max(1, math.ceil(d / step))
    t = np.linspace(0.0, 1.0, n + 1)

    def ok(tt):
        tt = np.atleast_1d(tt)
        P = p0[None] + tt[:, None] * (p1 - p0)[None]
        return (P[:, 2] >= safe - EPS) | reg.ok(P[:, :2])

    k = ok(t)
    if k.all():
        return [(0.0, 1.0)]
    if not k.any() and n == 1:
        return []
    tr = np.nonzero(k[:-1] != k[1:])[0]
    a, b = t[tr].copy(), t[tr + 1].copy()          # a 在 tr 一侧、b 在另一侧
    keep_a = k[tr]
    while d > 0 and ((b - a) * d > tol / 4).any():
        mid = (a + b) / 2
        km = ok(mid)
        same = km == keep_a
        a = np.where(same, mid, a)
        b = np.where(same, b, mid)
    cut = np.where(keep_a, a, b)                  # 分界点取留的一侧
    out, start = [], 0.0 if k[0] else None
    for c, ka in zip(cut, keep_a):
        if ka:                                     # 留 → 不留：区间结束
            out.append((start, float(c)))
            start = None
        else:                                      # 不留 → 留：区间开始
            start = float(c)
    if start is not None:
        out.append((start, 1.0))
    return [(s, e) for s, e in out if (e - s) * max(d, abs(p1[2] - p0[2])) > EPS or (s == 0.0 and e == 1.0)]


def clip_moves(moves, reg: Region, *, top: float = 0.0, safe: float | None = None, plunge_f=None,
               tol: float = 0.01, step: float | None = None) -> tuple[list[dict], dict]:
    """按边界、避让区裁动作表。返回 (新动作表, {"cuts": 断开几处})。safe 缺省 = 快移最高点"""
    if not reg.active or not moves:
        return list(moves), {"cuts": 0}
    if safe is None:
        safe = max((float(m["z"]) for m in moves if m.get("t") == "rapid"), default=5.0)
    step = step or min(0.5, max(reg.R / 4, 4 * tol))
    out: list[dict] = []
    cur = None            # 输出里刀的位置
    prev = None           # 原刀路里刀的位置
    broken = False
    cuts = 0

    def link(S, typ, f):
        nonlocal cur
        if cur is not None and float(cur[2]) < safe - EPS:
            out.append({"t": "rapid", "x": float(cur[0]), "y": float(cur[1]), "z": float(safe)})
        out.append({"t": "rapid", "x": float(S[0]), "y": float(S[1]), "z": float(safe)})
        za = float(top) + APPROACH_MM
        if typ == "rapid" or S[2] >= za - EPS:
            if S[2] < safe - EPS:
                out.append({"t": "rapid", "x": float(S[0]), "y": float(S[1]), "z": float(S[2])})
        else:
            if za < safe - EPS:
                out.append({"t": "rapid", "x": float(S[0]), "y": float(S[1]), "z": za})
            out.append({"t": "feed", "x": float(S[0]), "y": float(S[1]), "z": float(S[2]), "f": plunge_f if plunge_f else f})
        cur = S

    for m in moves:
        typ = m.get("t")
        if typ not in ("rapid", "feed") or "x" not in m:
            p = _pt(m) if "x" in m else None
            if p is None or reg.ok(p[None, :2])[0]:
                out.append(m)
            continue
        p1 = _pt(m)
        if prev is None:
            if p1[2] >= safe - EPS or reg.ok(p1[None, :2])[0]:
                out.append(m)
                cur = p1
            else:
                broken = True
            prev = p1
            continue
        iv = _intervals(prev, p1, reg, safe, step, tol)
        if iv == [(0.0, 1.0)] and not broken:
            out.append(m)
            cur = p1
        else:
            for s, e in iv:
                S = prev + s * (p1 - prev)
                E = prev + e * (p1 - prev)
                if s > 0.0 and not broken:
                    cuts += 1
                if broken or s > 0.0:
                    if cur is None or np.linalg.norm(S - cur) > EPS:
                        link(S, typ, m.get("f"))
                    broken = False
                q = {**m, "x": float(E[0]), "y": float(E[1]), "z": float(E[2])}
                out.append(q)
                cur = E
                if e < 1.0:
                    broken = True
                    cuts += 1
            if not iv:
                if not broken:
                    cuts += 1
                broken = True
        prev = p1
    return out, {"cuts": cuts}


def has_cut(moves) -> bool:
    """还有没有切削进给（裁完后判断是不是全被裁掉了）"""
    pz = None
    for m in moves:
        if m.get("t") == "feed" and pz is not None and "x" in m:
            return True
        if "x" in m:
            pz = m["z"]
    return False


def box_poly(lo, hi) -> list[list[float]]:
    """零件 XY 外形框 → 多边形"""
    return [[lo[0], lo[1]], [hi[0], lo[1]], [hi[0], hi[1]], [lo[0], hi[1]]]
