"""V 刻（ADR-0241，对标清单 A11）：封闭轮廓 → 中轴线刀路，V 形刀越深线越宽，正好刻满笔画、转角刻尖。

纯函数：不联网、不调用 LLM。做法：边界按间距 s 加密，取这些点的 Voronoi 图；留下两端都在轮廓里面、
两侧生成点不是边界上相邻点、且在边上张角不小于 MIN_ANGLE 的边（中轴线）；顶点到边界的距离 r 按到边界线段的精确距离算，
刻深 = (r − 刀尖半径) / tan(半锥角)，截到最大刻深。
"""

from __future__ import annotations

import math

import numpy as np

from analysis.cam.paths import CamError

MIN_ANGLE = 25.0    # 度：内角大于 180° − 25° 的转角（曲线离散出来的折点）不长中轴线分支，免得 V 刻沿着这些“刺”多走


def _loops(loops):
    out = []
    for lp in loops:
        a = np.asarray([(float(p[0]), float(p[1])) for p in lp], dtype=float)
        if len(a) >= 2 and np.hypot(*(a[0] - a[-1])) < 1e-9:
            a = a[:-1]
        if len(a) < 3:
            raise CamError("V 刻：轮廓至少要 3 个点，且要封闭")
        out.append(a)
    if not out:
        raise CamError("V 刻：没有封闭轮廓")
    return out


def _segments(loops):
    a = np.concatenate([lp for lp in loops])
    b = np.concatenate([np.roll(lp, -1, axis=0) for lp in loops])
    return a, b


def _densify(loops, s):
    """边界加密：每条边按不超过 s 的间距取点；返回 (点, 点所在的边号, 点在第几个轮廓, 点在本轮廓里的序号, 各轮廓点数)"""
    pts, seg, loop_id, idx, counts = [], [], [], [], []
    k = 0
    for li, lp in enumerate(loops):
        n0 = len(pts)
        for i in range(len(lp)):
            p, q = lp[i], lp[(i + 1) % len(lp)]
            m = max(1, math.ceil(float(np.hypot(*(q - p))) / s))
            for j in range(m):
                pts.append(p + (q - p) * j / m)
                seg.append(k)
            k += 1
        counts.append(len(pts) - n0)
        loop_id += [li] * (len(pts) - n0)
        idx += list(range(len(pts) - n0))
    return np.asarray(pts), np.asarray(seg), np.asarray(loop_id), np.asarray(idx), counts


def inside(pts, loops):
    """偶奇规则：点在轮廓（外圈 + 内孔）里面"""
    pts = np.atleast_2d(pts)
    x, y = pts[:, 0][:, None], pts[:, 1][:, None]
    a, b = _segments(loops)
    ax, ay, bx, by = a[:, 0], a[:, 1], b[:, 0], b[:, 1]
    cross = ((ay > y) != (by > y))
    with np.errstate(divide="ignore", invalid="ignore"):
        xi = ax + (y - ay) * (bx - ax) / (by - ay)
    return (cross & (x < xi)).sum(axis=1) % 2 == 1


def boundary_dist(pts, loops, tree=None, samples=None, seg_of=None, k=6):
    """点到边界的精确距离（到最近几条边界线段的距离取最小）"""
    a, b = _segments(loops)
    pts = np.atleast_2d(pts)
    if tree is None:
        d = []
        for p in pts:
            d.append(_seg_dist(p, a, b).min())
        return np.asarray(d)
    kk = min(k, len(samples))
    _dd, ii = tree.query(pts, k=kk)
    ii = np.atleast_2d(ii)
    out = np.empty(len(pts))
    nseg = len(a)
    for r, (p, row) in enumerate(zip(pts, ii, strict=True)):
        cand = np.unique(np.concatenate([seg_of[row], (seg_of[row] - 1) % nseg]))
        out[r] = _seg_dist(p, a[cand], b[cand]).min()
    return out


def _seg_dist(p, a, b):
    ab = b - a
    L2 = (ab * ab).sum(axis=1)
    t = np.clip(((p - a) * ab).sum(axis=1) / np.where(L2 > 0, L2, 1.0), 0.0, 1.0)
    c = a + ab * t[:, None]
    return np.hypot(*(p - c).T)


def _chain(edges):
    """无向边 → 折线（顶点号表）：从度不为 2 的点出发走到底，剩下的是闭环"""
    adj: dict[int, list[int]] = {}
    for u, v in edges:
        adj.setdefault(u, []).append(v)
        adj.setdefault(v, []).append(u)
    used = set()

    def key(u, v):
        return (u, v) if u < v else (v, u)

    lines = []
    for start in [u for u in adj if len(adj[u]) != 2] + list(adj):
        for nb in adj[start]:
            if key(start, nb) in used:
                continue
            line, prev, cur = [start], start, nb
            used.add(key(prev, cur))
            while True:
                line.append(cur)
                if len(adj[cur]) != 2:
                    break
                nxt = adj[cur][0] if adj[cur][0] != prev else adj[cur][1]
                if key(cur, nxt) in used:
                    break
                used.add(key(cur, nxt))
                prev, cur = cur, nxt
            lines.append(line)
    return lines


def _rdp(pts, tol):
    """Douglas–Peucker（xyz 一起），保留首尾"""
    pts = np.asarray(pts)
    if len(pts) < 3:
        return pts
    keep = np.zeros(len(pts), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a, b = pts[i], pts[j]
        ab = b - a
        L2 = float(ab @ ab)
        q = pts[i + 1:j] - a
        if L2 > 0:
            t = np.clip(q @ ab / L2, 0, 1)
            d = np.linalg.norm(q - np.outer(t, ab), axis=1)
        else:
            d = np.linalg.norm(q, axis=1)
        m = int(np.argmax(d))
        if d[m] > tol:
            keep[i + 1 + m] = True
            stack += [(i, i + 1 + m), (i + 1 + m, j)]
    return pts[keep]


def medial(loops, s=0.05):
    """封闭轮廓（外圈 + 内孔，偶奇规则）→ 中轴线：[(折线 [(x, y), …], 各点到边界距离 [r, …]), …]"""
    from scipy.spatial import Voronoi, cKDTree

    loops = _loops(loops)
    P, seg_of, loop_id, idx, counts = _densify(loops, s)
    if len(P) < 4:
        raise CamError("V 刻：轮廓太小")
    vor = Voronoi(P)
    V = vor.vertices
    ins = inside(V, loops) if len(V) else np.zeros(0, bool)
    tree = cKDTree(P)
    edges = []
    for (g1, g2), (v1, v2) in zip(vor.ridge_points, vor.ridge_vertices, strict=True):
        if v1 < 0 or v2 < 0 or not (ins[v1] and ins[v2]):
            continue
        if loop_id[g1] == loop_id[g2]:                       # 同一圈上隔得近的两个生成点：边界附近的“毛”，不是中轴线
            n = counts[loop_id[g1]]
            di = abs(int(idx[g1]) - int(idx[g2]))
            if min(di, n - di) <= 2:
                continue
        m = (V[v1] + V[v2]) / 2                              # 两个生成点在边中点处张的角：小于 MIN_ANGLE 的是近乎平直的转角伸出的“刺”
        a, b = P[g1] - m, P[g2] - m
        cos = float(a @ b) / max(float(np.hypot(*a) * np.hypot(*b)), 1e-300)
        if cos > math.cos(math.radians(MIN_ANGLE)):
            continue
        edges.append((v1, v2))
    if not edges:
        raise CamError("V 刻：找不到中轴线（轮廓太小或不封闭）")
    used = sorted({v for e in edges for v in e})
    r = dict(zip(used, boundary_dist(V[used], loops, tree, P, seg_of), strict=True))
    out = []
    for line in _chain(edges):
        out.append(([tuple(V[v]) for v in line], [float(r[v]) for v in line]))
    return out


def vcarve(loops, depth, half_angle_deg, tip_d=0.0, z_surface=0.0, s=None):
    """V 刻：返回 (曲线 [(x, y, 表面 z, 刻到 z), …] 表, 说明)。刻深 = (r − 刀尖半径)/tan(半锥角)，截到 depth"""
    if depth <= 0:
        raise CamError("V 刻：刻深要大于 0")
    lps = _loops(loops)
    span = max(float(np.ptp(np.concatenate(lps)[:, 1])), float(np.ptp(np.concatenate(lps)[:, 0])))
    s = float(s) if s else min(0.05, max(span / 2000, 0.005))
    tn = math.tan(math.radians(half_angle_deg))
    r0 = tip_d / 2
    polys, cut = [], False
    for line, rs in medial(lps, s):
        pts = []
        for (x, y), r in zip(line, rs, strict=True):
            d = max(0.0, r - r0) / tn
            if d > depth + 1e-9:
                cut = True
                d = depth
            pts.append((x, y, z_surface - d))
        pts = _rdp(pts, min(0.01, s / 2))
        polys.append([(float(x), float(y), float(z_surface), float(z)) for x, y, z in pts])
    note = f"V 刻：{half_angle_deg * 2:g}° V 形刀，最大刻深 {depth:g}"
    if cut:
        note += f"；笔画宽于 {2 * (r0 + depth * tn):.3f} 的地方只刻到最大刻深，刻不满"
    return polys, note
