"""2.5 轴工序与按链铣轮廓的加工边界和避让区（ADR-0342，对标清单 H3）

输入是中间格式的动作表（程序坐标，Z0 在零件顶面；rapid / feed，圆弧已离散成直线），按边界和避让区裁掉安全高度以下不该去的部分，
断开处抬刀越过再直插接上。边界规则同三维（ADR-0268）：刀心在边界上 / 整把刀在里面 / 刀刃可压到外面；避让区整把刀（+ 间隙）不进去。
ADR-0345：避让区截断处可以在切削深度沿等距线绕过去（刀盘不出本工序这一层原刀路扫过的范围）；Region.blocked 给刀路连接查直线平移会不会碰避让区。
纯函数：不联网、不调用大模型。
"""
from __future__ import annotations

import math

import numpy as np

from analysis.cam.boundary import poly_sd

CONTAINS = ("center", "inside", "outside")
MODES = ("none", "box", "curves")
APPROACH_MM = 1.0       # 断开后快移降到毛坯顶面以上这么高，再按下刀进给直插（ADR-0342 决策 3）
LINKS = ("lift", "around")   # 碰到避让区：抬刀越过 / 绕过去（ADR-0345）
AROUND_K = 4            # 绕行等距线往外让的次数（ADR-0345 决策 2）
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

    def blocked(self, a, b) -> bool:
        """XY 线段 a→b 离任一避让区不到“刀具半径 + 避让间隙”（ADR-0345 决策 4：刀路连接不能从这里低空平移）"""
        if not self.avoid:
            return False
        a, b = np.asarray(a, float)[:2], np.asarray(b, float)[:2]
        step = min(0.5, max(self.R / 4, 0.01))
        n = max(1, math.ceil(float(np.hypot(*(b - a))) / step))
        P = a[None] + np.linspace(0.0, 1.0, n + 1)[:, None] * (b - a)[None]
        return bool((poly_sd(self.avoid, P) > -(self.R + self.clear) + 1e-9).any())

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

def _segs(polys):
    S = []
    for q in polys:
        q = np.asarray(q, float)
        if len(q) >= 2 and np.allclose(q[0], q[-1]):
            q = q[:-1]
        if len(q) >= 3:
            S.append(np.column_stack([q, np.roll(q, -1, axis=0)]))
    S = np.concatenate(S)
    a, d = S[:, :2], S[:, 2:] - S[:, :2]
    return a, d, np.maximum((d * d).sum(1), 1e-30)


def _nearest(sg, p):
    """点 p 到避让区各边的最近点 (距离, 最近点)"""
    a, d, L2 = sg
    w = p[None] - a
    t = np.clip((w * d).sum(1) / L2, 0.0, 1.0)
    q = a + t[:, None] * d
    e = np.hypot(*(p[None] - q).T)
    i = int(np.argmin(e))
    return float(e[i]), q[i]


class _Cleared:
    """本工序每一层自己的切削范围（ADR-0345 决策 2）：原刀路（裁之前）这一层水平进给扫过的区域（离刀路 ≤ R），按线段精确算距离；
    线段按格子（边长 ≥ R）登记，查询只看附近格子；只在要绕的那一层登记"""

    def __init__(self, R: float, tol: float):
        self.R, self.tol = float(R), float(tol)
        self.c = max(self.R + tol, 1.0)
        self.layers: dict = {}
        n = max(8, math.ceil(math.pi / math.acos(max(-1.0, 1 - tol / 2 / self.R))))
        rings = [np.zeros((1, 2))]
        for f in (1 / 3, 2 / 3, 1.0):
            m = max(8, math.ceil(n * f))
            th = np.linspace(0, 2 * math.pi, m, endpoint=False)
            rings.append(f * self.R * np.column_stack([np.cos(th), np.sin(th)]))
        self.disc = np.vstack(rings)                 # 刀盘上的检查点（相对刀心）

    def update(self, out, z: float):
        k = round(z, 5)
        if k not in self.layers:
            self.layers[k] = {"a": [], "b": [], "cells": {}, "i": 1}
        L = self.layers[k]
        for i in range(max(L["i"], 1), len(out)):
            a, b = out[i - 1], out[i]
            if b.get("t") == "feed" and "x" in a and "x" in b and abs(float(a["z"]) - z) < EPS and abs(float(b["z"]) - z) < EPS:
                pa, pb = np.array([float(a["x"]), float(a["y"])]), np.array([float(b["x"]), float(b["y"])])
                n = max(1, math.ceil(float(np.hypot(*(pb - pa))) / self.c))
                for j in range(n):
                    qa, qb = pa + (pb - pa) * (j / n), pa + (pb - pa) * ((j + 1) / n)
                    idx = len(L["a"])
                    L["a"].append(qa)
                    L["b"].append(qb)
                    m = (qa + qb) / 2
                    L["cells"].setdefault((math.floor(m[0] / self.c), math.floor(m[1] / self.c)), []).append(idx)
        L["i"] = len(out)
        L["A"], L["B"] = (np.array(L["a"]), np.array(L["b"])) if L["a"] else (np.zeros((0, 2)), np.zeros((0, 2)))
        return L

    def covered(self, L, P) -> bool:
        """刀心在 P 各点时刀盘每个检查点离这一层刀路都不超过 R + 公差/2"""
        A, B = L["A"], L["B"]
        if not len(A):
            return False
        lim = self.R + self.tol / 2
        for p in P:
            ci, cj = math.floor(p[0] / self.c), math.floor(p[1] / self.c)
            idx = [i for di in (-2, -1, 0, 1, 2) for dj in (-2, -1, 0, 1, 2) for i in L["cells"].get((ci + di, cj + dj), ())]
            if not idx:
                return False
            a, d = A[idx], B[idx] - A[idx]
            L2 = np.maximum((d * d).sum(1), 1e-30)
            Q = p[None] + self.disc
            w = Q[:, None, :] - a[None]
            t = np.clip((w * d[None]).sum(2) / L2[None], 0.0, 1.0)
            e = w - t[..., None] * d[None]
            if (np.sqrt((e * e).sum(2)).min(1) > lim).any():
                return False
        return True


def _trace(sg, E, S, dist: float, hs: float, sign: int, Lmax: float):
    """沿“离避让区距离 = dist”的等距线从 E 对面走到 S 对面：返回点列（不含 E、S）和长度；走不到返回 None"""
    def proj(p):
        e, q = _nearest(sg, p)
        if e < EPS:
            return None, None
        g = (p - q) / e
        return q + dist * g, g

    p, g = proj(E)
    tgt, _ = proj(S)
    if p is None or tgt is None:
        return None
    pts, L = [p], 0.0
    while L <= Lmax:
        if np.hypot(*(p - tgt)) <= hs * 1.01:
            pts.append(tgt)
            return pts, L + float(np.hypot(*(p - tgt)))
        p2, g2 = proj(p + hs * sign * np.array([-g[1], g[0]]))
        if p2 is None:
            return None
        dl = float(np.hypot(*(p2 - p)))
        if dl < hs * 1e-3:                         # 卡住
            return None
        L += dl
        p, g = p2, g2
        pts.append(p)
    return None


def _dense(P, ds: float):
    out = [P[0]]
    for i in range(len(P) - 1):
        a, b = P[i], P[i + 1]
        n = max(1, math.ceil(float(np.hypot(*(b - a))) / ds))
        out += [a + (b - a) * (j / n) for j in range(1, n + 1)]
    return np.array(out)


def detour(E, S, reg: Region, cl: _Cleared, msk, *, tol: float = 0.01, step: float = 0.5):
    """避让区截断处绕过去（ADR-0345 决策 2）：返回 XY 点列（含 E、S）或 None（照旧抬刀）"""
    if not reg.avoid:
        return None
    sg = _segs(reg.avoid)
    d0 = reg.R + reg.clear
    for P in (E, S):
        e, _ = _nearest(sg, P)
        if abs(e - d0) > tol or poly_sd(reg.avoid, P[None])[0] > 0:
            return None
    per = sum(float(np.hypot(*np.diff(np.vstack([q, q[:1]]), axis=0).T).sum()) for q in (np.asarray(x, float) for x in reg.avoid))
    dlt = reg.R / 4
    ds = min(step, math.sqrt(4 * reg.R * tol))         # 两个检查位置之间刀盘边的弦高 ≤ 公差/2
    for k in range(AROUND_K + 1):
        dist = d0 + tol / 4 + k * dlt
        hs = min(step, math.sqrt(2 * dist * tol))
        Lmax = 1.5 * (per + 2 * math.pi * dist) + 10.0
        cand = [c for c in (_trace(sg, E, S, dist, hs, s, Lmax) for s in (1, -1)) if c]
        for pts, _L in sorted(cand, key=lambda c: c[1]):
            path = np.vstack([E[None], np.array(pts), S[None]])
            D = _dense(path, ds)
            if reg.ok(D).all() and cl.covered(msk, D):
                return path
    return None


def clip_moves(moves, reg: Region, *, top: float = 0.0, safe: float | None = None, plunge_f=None,
               tol: float = 0.01, step: float | None = None, link: str = "lift") -> tuple[list[dict], dict]:
    """按边界、避让区裁动作表。返回 (新动作表, {"cuts": 断开几处, "detours": 绕过几处})。safe 缺省 = 快移最高点。
    link = "around"：避让区截断处能绕就在切削深度绕过去（ADR-0345），否则抬刀越过"""
    if link not in LINKS:
        raise ValueError(f"碰到避让区的接法 {link!r} 不认识：{' / '.join(LINKS)}")
    if not reg.active or not moves:
        return list(moves), {"cuts": 0, "detours": 0}
    if safe is None:
        safe = max((float(m["z"]) for m in moves if m.get("t") == "rapid"), default=5.0)
    step = step or min(0.5, max(reg.R / 4, 4 * tol))
    out: list[dict] = []
    cur = None            # 输出里刀的位置
    prev = None           # 原刀路里刀的位置
    broken = False
    cuts = 0
    detours = 0
    cl = _Cleared(reg.R, tol) if link == "around" and reg.avoid else None

    def relink_(S, typ, f):
        nonlocal cur, detours
        if (cl is not None and cur is not None and typ == "feed" and abs(float(cur[2]) - float(S[2])) < EPS
                and float(S[2]) < safe - EPS):
            msk = cl.update(moves, float(S[2]))
            path = detour(cur[:2], S[:2], reg, cl, msk, tol=tol, step=step)
            if path is not None:
                for q in path[1:]:
                    out.append({"t": "feed", "x": float(q[0]), "y": float(q[1]), "z": float(S[2]), "f": f, "detour": True})
                cur = S
                detours += 1
                return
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
                        relink_(S, typ, m.get("f"))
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
    return out, {"cuts": cuts, "detours": detours}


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
