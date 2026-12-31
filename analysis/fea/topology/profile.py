"""等截面的优化结果 → 直线和圆弧组成的截面 → 拉伸成实体（细则-F22，ADR-0362）。

轮廓分成一段段直线、圆弧，段与段之间处处相切（折角是应力奇异点），偏差不超过限值，段数尽量少。
原零件的边（外框、孔）照原样保留，不拟合。结果同时给出草图要用的数据：每一圈的直线、圆弧、整圆，圆心和半径。
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from scipy.interpolate import RectBivariateSpline
from scipy.optimize import least_squares

FIT = (0.05, 0.035, 0.025, 0.018)    # 拟合限差 ÷ 最小壁厚：从松到紧，直到各项都过
DEVIATE_MAX = 0.10                   # 与优化形状的最大偏差 ÷ 最小壁厚
RADIUS_MIN = 0.20                    # 圆弧半径 ÷ 最小壁厚：再尖应力就不收敛
EDGE_MIN = 0.03                      # 最短的边 ÷ 最小壁厚
OVER = 0.25                          # 开口的一段两头各伸出零件多少（÷ 最小壁厚），求交时由零件的边切齐


class ProfileFailed(ValueError):
    pass


def frame(ax: int) -> tuple[int, int]:
    """截面里的两个坐标轴（u, v）：u × v = 拉伸方向"""
    return ((ax + 1) % 3, (ax + 2) % 3)


def prismatic(faces: dict, bbox, ax: int) -> str | None:
    """零件本身沿 ax 是不是等截面。不是就返回原因"""
    lo, hi = bbox[ax], bbox[ax + 3]
    for f in faces.values():
        if f["kind"] == "plane":
            c = abs(f["normal"][ax])
            if c > 1 - 1e-6 and min(abs(f["center"][ax] - lo), abs(f["center"][ax] - hi)) < 1e-3:
                continue
            if c < 1e-6 and abs(f["bbox"][ax] - lo) < 1e-3 and abs(f["bbox"][ax + 3] - hi) < 1e-3:
                continue
        elif f["kind"] == "cylinder" and abs(abs(f["axis"][ax]) - 1) < 1e-6 and abs(f["bbox"][ax] - lo) < 1e-3 and abs(f["bbox"][ax + 3] - hi) < 1e-3:
            continue
        return f"原零件的面 {f['id']} 不是沿{'xyz'[ax]} 方向一拉到底的"
    return None


class Section:
    """光滑场沿拉伸方向的平均：截面上的二维场"""

    def __init__(self, field, bbox, ax: int, many: int = 9):
        a, b = frame(ax)
        self.ax, self.iso = ax, field.iso
        u, v = (field.base[k] + field.step[k] * np.arange(field.v.shape[k]) for k in (a, b))
        x = np.zeros((len(u) * len(v), 3))
        x[:, a], x[:, b] = (g.ravel() for g in np.meshgrid(u, v, indexing="ij"))
        w = np.zeros(len(x))
        for t in (np.arange(many) + 0.5) / many:
            x[:, ax] = bbox[ax] + t * (bbox[ax + 3] - bbox[ax])
            w += field.value(x) / many
        w = w.reshape(len(u), len(v))
        w[[0, -1]] = w[:, [0, -1]] = 0.0                           # 最外一圈清零：轮廓才闭合
        self.f = RectBivariateSpline(u, v, w)
        self.u, self.v = u, v

    def value(self, p):
        return self.f.ev(p[:, 0], p[:, 1])

    def off(self, p):
        """离轮廓多远（mm，里面为正）"""
        g = np.hypot(self.f.ev(p[:, 0], p[:, 1], dx=1), self.f.ev(p[:, 0], p[:, 1], dy=1))
        return (self.value(p) - self.iso) / np.maximum(g, 1e-3)

    def outlines(self, h: float) -> list[np.ndarray]:
        """等值线，每条首尾相接，材料在左手边"""
        u = np.arange(self.u[0], self.u[-1], h)
        v = np.arange(self.v[0], self.v[-1], h)
        w = self.f(u, v) - self.iso
        w[[0, -1]] = w[:, [0, -1]] = -1.0
        w[w == 0] = 1e-12
        nxt: dict = {}

        def cut(i, j, k, m):
            """格点 (i, j)、(k, m) 之间的过零点；键与方向无关"""
            t = w[i, j] / (w[i, j] - w[k, m])
            return (min((i, j), (k, m)), max((i, j), (k, m))), (u[i] + t * (u[k] - u[i]), v[j] + t * (v[m] - v[j]))
        at = {}
        on = w > 0
        mixed = on[:-1, :-1].astype(int) + on[1:, :-1] + on[1:, 1:] + on[:-1, 1:]
        for i, j in np.argwhere((mixed > 0) & (mixed < 4)):
            c = [(i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)]                    # 逆时针
            s = [on[x] for x in c]
            leave = [k for k in range(4) if s[k] and not s[(k + 1) % 4]]             # 走出材料的那条边
            enter = [k for k in range(4) if not s[k] and s[(k + 1) % 4]]
            if len(leave) == 2 and w[i:i + 2, j:j + 2].mean() > 0:                   # 鞍点：中间算材料，两块连着
                enter = enter[::-1] if (enter[0] - leave[0]) % 4 == 3 else enter
                pairs = [(k, next(e for e in enter if (e - k) % 4 == 1)) for k in leave]
            else:
                pairs = [(k, next(e for e in sorted(enter, key=lambda e: -((e - k) % 4)))) for k in leave] if len(leave) == 2 else [(leave[0], enter[0])]
            for a, b in pairs:
                ka, pa = cut(*c[a], *c[(a + 1) % 4])
                kb, pb = cut(*c[b], *c[(b + 1) % 4])
                at[ka], at[kb] = pa, pb
                nxt[ka] = kb
        out = []
        while nxt:
            k0 = next(iter(nxt))
            ring, k = [], k0
            while k in nxt:
                ring.append(at[k])
                k = nxt.pop(k)
            p = np.array(ring)
            if k == k0 and len(p) > 7:
                out.append(p if self.off(_left(p, h))[0] > 0 else p[::-1])
        return out


def _left(p, h):
    d = p[1] - p[0]
    return (p[:2].mean(0) + 0.3 * h * np.array([-d[1], d[0]]) / max(np.linalg.norm(d), 1e-12))[None]


def _along(p, h, closed):
    q = np.vstack([p, p[:1]]) if closed else p
    s = np.r_[0, np.cumsum(np.linalg.norm(np.diff(q, axis=0), axis=1))]
    n = max(8, round(s[-1] / h))
    t = np.linspace(0, s[-1], n + 1)
    return np.c_[np.interp(t, s, q[:, 0]), np.interp(t, s, q[:, 1])]


def _span(p, tol):
    """首尾固定的一段：能不能用一条直线或圆弧代替。返回（最大偏差, 曲率）"""
    d = p[-1] - p[0]
    L = float(np.hypot(*d))
    if L < 1e-9:
        return math.inf, 0.0
    t, n = d / L, np.array([-d[1], d[0]]) / L
    u, w = (p - p[0]) @ t, (p - p[0]) @ n
    e = float(np.abs(w).max())
    if e <= 0.5 * tol or len(p) < 4:                               # 直线要更贴：弧凑合成直线，接头就得硬拐
        return e, 0.0
    y, x = u * u - u * L + w * w, 2 * w
    h = float(x @ y / (x @ x))
    r = math.hypot(L / 2, h)
    if np.ptp(np.unwrap(np.arctan2(w - h, u - L / 2))) > 5.5:      # 快绕满一圈
        return math.inf, 0.0
    e = float(np.abs(np.hypot(u - L / 2, w - h) - r).max())
    turn = np.unwrap(np.arctan2(w - h, u - L / 2))
    return e, math.copysign(1 / r, turn[-1] - turn[0])


def _split(p, tol):
    """段数最少的分法（动态规划）。p 首尾就是这一段的首尾（闭合的首尾是同一点）"""
    n = len(p)
    cost, back = [0.0] + [math.inf] * (n - 1), [None] * n
    for j in range(1, n):
        for i in range(j - 1, -1, -1):
            e, k = _span(p[i:j + 1], tol)
            if e > 3 * tol and j - i > 12:
                break
            if e <= tol and cost[i] + 1 + 0.01 * e / tol < cost[j]:
                cost[j], back[j] = cost[i] + 1 + 0.01 * e / tol, (i, k)
    out, j = [], n - 1
    while j:
        i, k = back[j]
        out.append((i, j, k))
        j = i
    return out[::-1]


def _walk(x0, y0, th, L, K, m=9):
    """从一点出发，一段段直线、圆弧相切地走下去。返回（每段 m+1 个点, 各接头和方向）"""
    s = np.linspace(0, 1, m + 1)
    pts, joints = [], [(x0, y0, th)]
    for a, k in zip(L, K):
        half = k * a * s / 2
        r = a * s * np.sinc(half / math.pi)
        pts.append(np.c_[x0 + r * np.cos(th + half), y0 + r * np.sin(th + half)])
        x0, y0 = pts[-1][-1]
        th = th + k * a
        joints.append((x0, y0, th))
    return pts, joints


def _fit(section: Section, p, closed, tol, rmin):
    """相切的直线、圆弧链贴到等值线上。返回（长度, 曲率, 起点和方向, 最大偏差）"""
    if closed:                                                      # 起点放哪儿段数最少：试四处
        best = None
        for k in range(0, len(p) - 1, max(1, (len(p) - 1) // 4)):
            q = np.vstack([p[k:-1], p[:k + 1]])
            c = _split(q, tol)
            if best is None or len(c) < len(best[1]):
                best = q, c
        p, cuts = best
    else:
        cuts = _split(p, tol)
    L, K, turn = [], [], []
    for i, j, k in cuts:
        c = float(np.hypot(*(p[j] - p[i])))
        L.append(2 / abs(k) * math.asin(min(1, c * abs(k) / 2)) if k else c)
        K.append(k)
        if k and np.sum(np.hypot(*np.diff(p[i:j + 1], axis=0).T)) > math.pi / abs(k):
            L[-1] = 2 * math.pi / abs(k) - L[-1]                   # 优弧
        d = p[j] - p[i]
        turn.append((math.atan2(d[1], d[0]) - k * L[-1] / 2, math.atan2(d[1], d[0]) + k * L[-1] / 2))
    n, l2, k2, aim = len(L), [], [], []
    for a in range(n):
        l2.append(L[a])
        k2.append(K[a])
        aim.append((p[(cuts[a][0] + cuts[a][1]) // 2], p[cuts[a][1]]))
        b = (a + 1) % n
        if K[a] == 0 and K[b] == 0 and (closed or b):               # 直线接直线：中间补一段圆弧
            t = (turn[b][0] - turn[a][1] + math.pi) % (2 * math.pi) - math.pi
            r = max(rmin * 1.2, 0.5)
            l2.append(max(abs(t) * r, 0.2 * r))
            k2.append(math.copysign(1 / r, t))
            aim.append(None)
    l3, k3, heading = _aim(p[0], np.array(l2), np.array(k2), turn[0][0], aim, rmin)
    return _refine(section, p, closed, l3, k3, heading, tol, rmin)


def _aim(p0, L, K, heading, aim, rmin):
    """起步：让每段的中点、终点对准分段时的点。一段接一段地走，误差一路累积，弧转得多时后面会偏到几十毫米外，贴轮廓那一步就拉不回来了"""
    bend = np.nonzero(K)[0]
    n = len(L)
    lo = np.r_[-np.inf, np.full(n, 0.15 * rmin), np.full(len(bend), -1.0)]
    hi = np.r_[np.inf, np.full(n, np.inf), np.full(len(bend), 1.0)]
    x0 = np.clip(np.r_[heading, L, K[bend] * rmin], lo + 1e-9, hi - 1e-9)

    def parts(x):
        k = np.zeros(n)
        k[bend] = x[1 + n:] / rmin
        return x[1:1 + n], k

    def miss(x):
        pts, _j = _walk(*p0, x[0], *parts(x), 2)
        return np.r_[np.concatenate([np.r_[0.3 * (q[1] - t[0]), q[2] - t[1]] for q, t in zip(pts, aim) if t is not None]), 0.02 * (x - x0)]
    x = least_squares(miss, x0, bounds=(lo, hi), x_scale="jac", max_nfev=60).x
    return *parts(x), x[0]


def _refine(section, p, closed, L, K, heading, tol, rmin):
    """在相切的前提下调每段的长度、曲率；再看能不能更简单，偏差不超限就采用：
    - 弯得看不出来的圆弧（矢高不到限差的六成）改成直线；
    - 相邻两段同向的圆弧并成一段：半径差不多的两段弧接在一起，人改其中一个半径，草图就接不上了"""
    got = _solve(section, p, closed, L, K, heading, rmin)
    most = max(got[3], 1.5 * tol)

    def better(l, k, th=None):
        try:
            again = _solve(section, p, closed, l, k, got[2][2] if th is None else th, rmin)
        except ProfileFailed:
            return None
        return again if again[3] <= most else None
    l, k = got[0], got[1]
    flat = (k != 0) & (l * l * np.abs(k) / 8 < 0.6 * tol)
    if flat.any() and (~flat & (k != 0)).any():
        got = better(l, np.where(flat, 0.0, k)) or got
    got = _merge(got, better, closed)
    if closed and len(got[0]) > 2 and got[1][0] * got[1][-1] > 0:      # 起点正好把一段弧切成了两半：换到下一个接头当起点，再并一次
        _pts, joints = _walk(*got[2], got[0], got[1], 2)
        x, y, th = joints[1]
        q = np.roll(p[:-1], -int(np.argmin(np.hypot(*(p[:-1] - (x, y)).T))), 0)
        p = np.vstack([[x, y], q[1:], [x, y]])
        got = _merge((np.roll(got[0], -1), np.roll(got[1], -1), np.array([x, y, th]), got[3]), better, closed)
    for _ in range(4):                                              # 从贴好的地方再贴：起步值留下的那点拉力（_solve 里的 0.003）就没了
        try:
            again = _solve(section, p, closed, got[0], got[1], got[2][2], rmin)
        except ProfileFailed:
            break
        if again[3] > max(got[3], 1e-3 * rmin):
            break
        done = np.abs(1 / np.where(again[1], again[1], 1) - 1 / np.where(got[1], got[1], 1)).max() < 0.01
        got = again
        if done:
            break
    return got


def _merge(got, better, closed):
    """相邻同向的圆弧，半径最接近的先并，直到再并就超限"""
    tried = set()
    while True:
        l, k = got[0], got[1]
        n = len(l)
        pairs = [(max(abs(k[a] / k[b]), abs(k[b] / k[a])), a, b) for a, b in ((a, (a + 1) % n) for a in range(n if closed and n > 3 else n - 1)) if k[a] * k[b] > 0]
        pairs = [x for x in sorted(pairs) if (round(float(k[x[1]]), 6), round(float(k[x[2]]), 6)) not in tried]
        if not pairs:
            return got
        for _r, a, b in pairs:
            tried.add((round(float(k[a]), 6), round(float(k[b]), 6)))
            if b == 0 or closed and n < 3 or abs(l[a] * k[a] + l[b] * k[b]) > 1.5 * math.pi:      # 首尾两段：起点挪不动，不并；整圆至少留两段
                continue
            l2, k2 = l.copy(), k.copy()
            l2[a], k2[a] = l[a] + l[b], (l[a] * k[a] + l[b] * k[b]) / (l[a] + l[b])
            new = better(np.delete(l2, b), np.delete(k2, b), got[2][2])
            if new:
                got = new
                break
        else:
            return got


def _solve(section, p, closed, L, K, heading, rmin):
    bend = np.nonzero(K)[0]
    x0 = np.r_[p[0], heading, L, K[bend] * rmin]
    lo = np.r_[-np.inf, -np.inf, -np.inf, np.full(len(L), 0.15 * rmin), np.full(len(bend), -1.0)]
    hi = np.r_[np.inf, np.inf, np.inf, np.full(len(L), np.inf), np.full(len(bend), 1.0)]
    x0 = np.clip(x0, lo + 1e-9, hi - 1e-9)
    full = 2 * math.pi * np.sign(np.sum((p[:-1, 0] - p[0, 0]) * (p[1:, 1] - p[0, 1]) - (p[1:, 0] - p[0, 0]) * (p[:-1, 1] - p[0, 1]))) if closed else 0.0
    goal = p[-1]

    def unpack(x):
        k = np.zeros(len(L))
        k[bend] = x[3 + len(L):] / rmin
        return x[3:3 + len(L)], k

    def ends(x, joints):
        a, b = joints[0], joints[-1]
        return np.array([b[0] - a[0], b[1] - a[1], (b[2] - a[2] - full) * rmin])

    def miss(x):
        l, k = unpack(x)
        pts, joints = _walk(*x[:3], l, k)
        d = np.clip(section.off(np.concatenate(pts)), -2, 2)
        hold = 0.02 * (x[:2] - p[0]) if closed else np.r_[0.3 * (x[:2] - p[0]), 0.3 * (np.array(joints[-1][:2]) - goal)]
        return np.r_[d, hold, 0.003 * (x[3:] - x0[3:]), 1e3 * ends(x, joints) if closed else []]
    r = least_squares(miss, x0, bounds=(lo, hi), x_scale="jac", max_nfev=80)
    x = r.x
    if closed:                                                      # 首尾严丝合缝：最小改动的牛顿迭代
        for _ in range(8):
            c = ends(x, _walk(*x[:3], *unpack(x))[1])
            if np.abs(c).max() < 1e-11:
                break
            J = np.empty((3, len(x)))
            for i in range(len(x)):
                y = x.copy()
                y[i] += 1e-7
                J[:, i] = (ends(y, _walk(*y[:3], *unpack(y))[1]) - c) / 1e-7
            x = x - np.linalg.pinv(J) @ c
    l, k = unpack(x)
    if (l <= 0).any():
        raise ProfileFailed("轮廓拟合没有收敛")
    pts, _j = _walk(*x[:3], l, k, 24)
    return l, k, x[:3], float(np.abs(section.off(np.concatenate(pts))).max())


def _runs(p, inside):
    """闭合轮廓按在不在零件里切成几段；全在里面返回 None"""
    if inside.all():
        return None
    k = int(np.argmin(inside))                                      # 从外面的一点开始数
    q, on = np.roll(p, -k, 0), np.roll(inside, -k)
    out, i = [], 0
    while i < len(q):
        j = i
        while j < len(q) and on[j] == on[i]:
            j += 1
        out.append((bool(on[i]), q[i:j]))
        i = j
    return out


def _region(gmsh, section, part_face: int, at: float, min_size: float, tol: float) -> tuple[int, float]:
    """截面：拟合好的轮廓围成的面 ∩ 原零件的端面。返回（面号, 最大偏差）"""
    occ, ax = gmsh.model.occ, section.ax
    a, b = frame(ax)

    def P(x, y):
        q = [0.0, 0.0, 0.0]
        q[a], q[b], q[ax] = float(x), float(y), at
        return occ.addPoint(*q)

    def inside(p):
        x = np.empty((len(p), 3))
        x[:, a], x[:, b], x[:, ax] = p[:, 0], p[:, 1], at
        return np.array([gmsh.model.isInside(2, part_face, r) > 0 for r in x.tolist()])
    rmin, over, worst = RADIUS_MIN * min_size, OVER * min_size, 0.0
    plus, minus = [], []
    for ring in section.outlines(0.05 * min_size):
        area = 0.5 * float(np.sum(ring[:, 0] * np.roll(ring[:, 1], -1) - np.roll(ring[:, 0], -1) * ring[:, 1]))
        q = _along(ring, 0.1 * min_size, True)[:-1]
        on = inside(q)
        first, lines, last = None, [], None

        def go(x, y, lines=lines):
            nonlocal first, last
            t = P(x, y)
            if first is None:
                first = t
            else:
                lines.append(occ.addLine(last, t))
            last = t

        def chain(l, k, start, lines=lines, shut=False):
            nonlocal first, last
            _pts, j = _walk(*start, l, k, 2)
            tags = [P(x, y) for x, y, _t in (j[:-1] if shut else j)]
            if shut:
                tags.append(tags[0])
            if last is not None:
                lines.append(occ.addLine(last, tags[0]))
            if first is None:
                first = tags[0]
            for i, (m, kk) in enumerate(zip(l, k)):
                if kk == 0:
                    lines.append(occ.addLine(tags[i], tags[i + 1]))
                else:
                    x, y, th = j[i]
                    c = (x - math.sin(th) / kk, y + math.cos(th) / kk)
                    if m * abs(kk) > 0.95 * math.pi:                # 大半圈：分两段，圆弧才定得准
                        mid = _walk(x, y, th, [m / 2], [kk], 2)[1][-1]
                        w, o = P(*mid[:2]), P(*c)
                        lines += [occ.addCircleArc(tags[i], o, w), occ.addCircleArc(w, o, tags[i + 1])]
                    else:
                        lines.append(occ.addCircleArc(tags[i], P(*c), tags[i + 1]))
            last = tags[-1]
        runs = _runs(q, on)
        if runs is None:
            l, k, start, e = _fit(section, np.vstack([q, q[:1]]), True, tol, rmin)
            worst = max(worst, e)
            chain(l, k, start, shut=True)
        else:
            for m, (is_in, r) in enumerate(runs):
                if not is_in:
                    keep = r
                    # 离里面那一段的伸出头太近的外面的点不要：连线会绞在一起
                    for other in (runs[m - 1][1][-1], runs[(m + 1) % len(runs)][1][0]):
                        keep = keep[np.hypot(*(keep - other).T) > 1.6 * over]
                    for x, y in keep:
                        go(x, y)
                    continue
                before, after = runs[m - 1][1][-6:], runs[(m + 1) % len(runs)][1][:6]
                near = [w[np.hypot(*(w - r[i]).T) <= 1.3 * over] for w, i in ((before, 0), (after, -1))]
                body = np.vstack([near[0], r, near[1]])
                if len(body) < 4:
                    for x, y in body:
                        go(x, y)
                    continue
                l, k, start, e = _fit(section, _along(body, 0.1 * min_size, False), False, tol, rmin)
                worst = max(worst, e)
                chain(l, k, start)
            lines.append(occ.addLine(last, first))
        (plus if area > 0 else minus).append((2, occ.addPlaneSurface([occ.addCurveLoop(lines)])))
    if not plus:
        raise ProfileFailed("截面上没有留下材料")
    body = plus
    if len(plus) > 1:
        body, _ = occ.fuse(plus[:1], plus[1:])
    if minus:
        body, _ = occ.cut(body, minus)
    got, _ = occ.intersect(body, occ.copy([(2, part_face)]))
    got = [g for g in got if g[0] == 2]
    if not got:
        raise ProfileFailed("截面与零件没有交到一起")
    if len(got) > 1:
        size = {g: occ.getMass(*g) for g in got}
        main = max(size, key=size.get)
        if sum(size.values()) - size[main] > 0.01 * size[main]:
            raise ProfileFailed(f"截面断成 {len(got)} 块")
        occ.remove([g for g in got if g != main], recursive=True)
        got = [main]
    return got[0][1], worst


def _edges(gmsh, face: int, ax: int) -> list[list[dict]]:
    """截面每一圈的边：直线、圆弧、整圆，首尾相接。第一圈是外圈。接着的两段若在同一条直线或同一个圆上就并成一段"""
    occ = gmsh.model.occ
    a, b = frame(ax)
    _w, loops = occ.getCurveLoops(face)
    out = []
    for tags in loops:
        one = []
        for t in tags:
            lo, hi = gmsh.model.getParametrizationBounds(1, t)
            s = np.array(gmsh.model.getValue(1, t, list(np.linspace(lo[0], hi[0], 5)))).reshape(-1, 3)[:, [a, b]]
            kind = gmsh.model.getType(1, t)
            if kind == "Line":
                one.append({"kind": "line", "p": s})
            elif kind == "Circle":
                p, q, r = s[0], s[1], s[2]
                A = 2 * np.array([q - p, r - p])
                c = np.linalg.solve(A, [q @ q - p @ p, r @ r - p @ p])
                one.append({"kind": "arc", "p": s, "c": c, "r": float(np.hypot(*(p - c)))})
            else:
                raise ProfileFailed(f"截面上有一条边不是直线或圆弧（{kind}）")
        for i in range(len(one)):                                   # 首尾接起来
            n = one[(i + 1) % len(one)]["p"]
            if len(one) > 1 and min(np.hypot(*(one[i]["p"][-1] - n[j])) for j in (0, -1)) > min(np.hypot(*(one[i]["p"][0] - n[j])) for j in (0, -1)):
                one[i]["p"] = one[i]["p"][::-1]
        k = 0
        while len(one) > 1 and k < len(one):
            e, n = one[k], one[(k + 1) % len(one)]
            same = e["kind"] == n["kind"] and (
                (abs(_cross(e["p"][-1] - e["p"][0], n["p"][-1] - n["p"][0])) < 1e-6 * np.hypot(*(e["p"][-1] - e["p"][0])) * np.hypot(*(n["p"][-1] - n["p"][0])) + 1e-12)
                if e["kind"] == "line" else np.hypot(*(e["c"] - n["c"])) < 1e-6 and abs(e["r"] - n["r"]) < 1e-6)
            if same:
                e["p"] = np.vstack([e["p"], n["p"][1:]])
                one.pop((k + 1) % len(one))
                k = max(0, k - 1)
            else:
                k += 1
        ring = []
        for e in one:
            p = e["p"]
            if e["kind"] == "line":
                ring.append({"kind": "line", "start": p[0].tolist(), "end": p[-1].tolist()})
            elif len(one) == 1 or np.hypot(*(p[0] - p[-1])) < 1e-7:
                ring.append({"kind": "circle", "center": e["c"].tolist(), "radius_mm": e["r"]})
            else:
                w = np.unwrap(np.arctan2(*(p - e["c"]).T[::-1]))
                ring.append({"kind": "arc", "start": p[0].tolist(), "end": p[-1].tolist(), "center": e["c"].tolist(), "radius_mm": e["r"], "ccw": bool(w[-1] > w[0]),
                             "mid": p[len(p) // 2].tolist()})
        out.append(ring)
    return sorted(out, key=lambda r: -_extent(r))


def _face(gmsh, rings, ax: int, at: float) -> int:
    """照草图的那几段重新建截面：一段弧就是一条边（求交时大半圈的弧切成了两半，直接拉伸会比草图多出面，FreeCAD 里对不上号）"""
    occ = gmsh.model.occ
    a, b = frame(ax)

    def P(p):
        q = [0.0, 0.0, 0.0]
        q[a], q[b], q[ax] = float(p[0]), float(p[1]), at
        return q
    unit = [[float(k == i) for k in range(3)] for i in range(3)]
    loops = []
    for ring in rings:
        tags = [] if ring[0]["kind"] == "circle" else [occ.addPoint(*P(e["start"])) for e in ring]
        edges = []
        for i, e in enumerate(ring):
            c = P(e["center"]) if e["kind"] != "line" else None
            if e["kind"] == "circle":
                edges.append(occ.addCircle(*c, e["radius_mm"], zAxis=unit[ax], xAxis=unit[a]))
                continue
            u, v = tags[i], tags[(i + 1) % len(ring)]
            if e["kind"] == "line":
                edges.append(occ.addLine(u, v))
                continue
            w = [math.atan2(e[k][1] - e["center"][1], e[k][0] - e["center"][0]) for k in (("start", "end") if e["ccw"] else ("end", "start"))]
            turn = (w[1] - w[0]) % (2 * math.pi)
            if turn < 0.95 * math.pi:
                edges.append(occ.addCircleArc(u, occ.addPoint(*c), v))
            else:
                edges.append(occ.addCircle(*c, e["radius_mm"], angle1=w[0], angle2=w[0] + turn, zAxis=unit[ax], xAxis=unit[a]))
        loops.append((2, occ.addPlaneSurface([occ.addCurveLoop(edges)])))
    if len(loops) == 1:                                             # 孔一个个减掉：直接把几圈交给一个平面时，外圈走向相反孔就成了加上去的
        return loops[0][1]
    got, _ = occ.cut(loops[:1], loops[1:])
    if len(got) != 1:
        raise ProfileFailed("截面被孔切成了几块")
    return got[0][1]


def _cross(a, b):
    return float(a[0] * b[1] - a[1] * b[0])


def _extent(ring) -> float:
    if ring[0]["kind"] == "circle":
        return 2 * ring[0]["radius_mm"]
    p = np.array([e["start"] for e in ring] + [e.get("mid", e["end"]) for e in ring])
    return float(np.hypot(*np.ptp(p, axis=0)))


def build(model: dict, field, min_size: float, ax: int, out: str | Path) -> dict:
    """等截面实体写到 out。返回 {volume_mm3, facets, solids, shortest_mm, deviation_max_mm, sketch}"""
    import tempfile

    from analysis.fea.geometry import _LOCK, _gmsh, load_step

    why = prismatic(model["faces"], model["bbox"], ax)
    if why:
        raise ProfileFailed(why)
    section, box, last = Section(field, model["bbox"], ax), model["bbox"], ""
    for share in FIT:
        with _LOCK, tempfile.TemporaryDirectory() as tmp:
            gmsh = _gmsh()
            load_step(gmsh, model["step_path"], tmp)
            occ = gmsh.model.occ
            flat = {t: gmsh.model.getBoundingBox(2, t) for _, t in gmsh.model.getEntities(2)}
            end = [t for t, q in flat.items() if abs(q[ax] - box[ax]) < 1e-3 and abs(q[ax + 3] - box[ax]) < 1e-3]
            if len(end) != 1:
                raise ProfileFailed(f"原零件的端面有 {len(end)} 块")
            try:
                face, dev = _region(gmsh, section, end[0], box[ax], min_size, share * min_size)
                occ.synchronize()
                rings = _edges(gmsh, face, ax)
                short = min(math.dist(e["start"], e["end"]) for r in rings for e in r if e["kind"] != "circle") if any(e["kind"] != "circle" for r in rings for e in r) else math.inf
                if dev > DEVIATE_MAX * min_size:
                    raise ProfileFailed(f"轮廓与优化形状差 {dev:.2f} mm")
                if short < EDGE_MIN * min_size:
                    raise ProfileFailed(f"轮廓上最短的一段只有 {short:.3f} mm")
            except ProfileFailed as e:
                last = str(e)
                continue
            except Exception as e:  # noqa: BLE001 — 几何内核的错误五花八门：记下原因，换个限差再来
                last = f"几何内核出错：{str(e)[:120]}"
                continue
            long = box[ax + 3] - box[ax]
            d = [0.0, 0.0, 0.0]
            d[ax] = long
            area = occ.getMass(2, face)
            try:
                face = _face(gmsh, rings, ax, box[ax])
            except Exception as e:  # noqa: BLE001 — 几何内核的错误五花八门
                last = f"几何内核出错：{str(e)[:120]}"
                continue
            if abs(occ.getMass(2, face) / area - 1) > 1e-6:
                last = "照草图重建的截面和求交得到的不一样"
                continue
            vol = [g for g in occ.extrude([(2, face)], *d) if g[0] == 3]
            others = [g for g in occ.getEntities(3) if g not in vol]
            occ.remove(others, recursive=True)
            occ.synchronize()
            for dim in (2, 1, 0):                                   # 拟合用的线、点留在模型里会跟着写进 STEP
                loose = [g for g in occ.getEntities(dim) if not len(gmsh.model.getAdjacencies(*g)[0])]
                occ.remove(loose)
                occ.synchronize()
            v = sum(abs(occ.getMass(*g)) for g in vol)
            n = len(gmsh.model.getEntities(2))
            gmsh.write(str(out))
            back = load_step(gmsh, out, tmp)
            again = sum(abs(gmsh.model.occ.getMass(*g)) for g in back)
            faces = len(gmsh.model.getEntities(2))
        if len(back) != 1 or abs(again / v - 1) > 1e-6 or faces != 2 + sum(len(r) for r in rings):
            last = "写出的 STEP 读回来不是完整的实体"
            continue
        a, b = frame(ax)
        return {"volume_mm3": float(v), "facets": n, "solids": 1, "shortest_mm": float(short), "deviation_max_mm": round(dev, 3), "tolerance_mm": round(share * min_size, 3),
                "sketch": {"axis": "xyz"[ax], "u": "xyz"[a], "v": "xyz"[b], "at_mm": float(box[ax]), "length_mm": float(long), "rings": rings}}
    raise ProfileFailed(last)
