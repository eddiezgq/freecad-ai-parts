"""水平面上的小几何（ADR-0260 S5 第七步）：凸包、面积、压紧区域收到支承范围内、支承三角形盖不盖得住压紧面。纯函数。"""

from __future__ import annotations

import math

EPS = 1e-6


def area(poly) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, [*poly[1:], poly[0]], strict=True))) / 2


def _hull(pts):
    pts = sorted(set(pts))
    if len(pts) < 3:
        return pts

    def cross2(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lo, up = [], []
    for p in pts:
        while len(lo) >= 2 and cross2(lo[-2], lo[-1], p) <= 0:
            lo.pop()
        lo.append(p)
    for p in reversed(pts):
        while len(up) >= 2 and cross2(up[-2], up[-1], p) <= 0:
            up.pop()
        up.append(p)
    return lo[:-1] + up[:-1]


def clip_to_supports(poly, supports, margin: float):
    """压紧区域落在支承范围内（ADR-0260 S5 第七步）：多边形 poly（水平面 xy）与支承点 xy 的凸包向里缩 margin 后的交
    （Sutherland–Hodgman，裁剪多边形是凸的）。支承点不到 3 个、凸包退化或缩没了、交为空，返回 None"""
    h = _hull([(round(q[0], 9), round(q[1], 9)) for q in supports])
    if len(h) < 3 or area(h) <= EPS:
        return None
    if h[0] == h[-1]:
        h = h[:-1]
    if sum(h[i][0] * h[i - 1][1] - h[i - 1][0] * h[i][1] for i in range(len(h))) > 0:
        h = h[::-1]                                      # 统一成逆时针
    cx, cy = sum(q[0] for q in h) / len(h), sum(q[1] for q in h) / len(h)
    lines = []                                           # 每条边向里平移 margin：(点, 方向)
    for i in range(len(h)):
        a, b = h[i], h[(i + 1) % len(h)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy)
        if n <= EPS:
            continue
        nx, ny = -dy / n, dx / n                         # 逆时针时左手边是里面
        if (cx - a[0]) * nx + (cy - a[1]) * ny < 0:
            nx, ny = -nx, -ny
        lines.append(((a[0] + nx * margin, a[1] + ny * margin), (dx, dy), (nx, ny)))
    out = [(q[0], q[1]) for q in poly]
    for p0, _d, nrm in lines:
        def side(q, p0=p0, nrm=nrm):
            return (q[0] - p0[0]) * nrm[0] + (q[1] - p0[1]) * nrm[1]
        nxt = []
        for i in range(len(out)):
            a, b = out[i - 1], out[i]
            sa, sb = side(a), side(b)
            if sb >= 0:
                if sa < 0:
                    t = sa / (sa - sb)
                    nxt.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
                nxt.append(b)
            elif sa >= 0:
                t = sa / (sa - sb)
                nxt.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
        out = nxt
        if len(out) < 3:
            return None
    return tuple(out) if area(out) > EPS else None



def covers(supports, cover, margin: float) -> bool:
    """支承点（xy）围成的范围向里缩 margin 后，和 cover 里任何一块压紧面（xy 多边形）有交"""
    return any(clip_to_supports(c, supports, margin) is not None for c in cover)


def inside_supports(pt, supports, margin: float) -> bool:
    """点 pt（xy）在支承点凸包向里缩 margin 的范围内（ADR-0260 S5 第十三步）。支承点不到 3 个或凸包退化：不算在内"""
    h = _hull([(round(q[0], 9), round(q[1], 9)) for q in supports])
    if len(h) < 3 or area(h) <= EPS:
        return False
    n = len(h)
    for k in range(n):                                   # _hull 逆时针：每条边内侧距离都不小于 margin
        a, b = h[k], h[(k + 1) % n]
        ex, ey = b[0] - a[0], b[1] - a[1]
        L = math.hypot(ex, ey)
        if L <= EPS or (ex * (pt[1] - a[1]) - ey * (pt[0] - a[0])) / L < margin - EPS:
            return False
    return True
