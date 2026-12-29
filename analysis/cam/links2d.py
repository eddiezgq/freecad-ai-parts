"""2.5 轴工序的刀路连接（ADR-0274，对标清单 A14）：进给高度、螺旋 / 沿路径斜线下刀、不抬刀连接、最小抬刀。

输入是 FreeCAD 出的、换成中间格式的动作表（程序坐标，Z0 在零件顶面），输出改了连接的动作表。纯函数：不联网、不调 LLM。
核心是本工序的已铣深度图 H（XY 网格，开始全是毛坯顶面，每段进给把刀底平面扫过的格子压到刀尖 Z），所有判断只用
“已经铣掉的”和“本层最终会铣掉的”，偏保守，不会多切。"""

from __future__ import annotations

import itertools
import math

import numpy as np

ENTRIES = ("plunge", "helix", "ramp", "predrill")
RETRACTS = ("full", "minimum")
EPS = 1e-6
HELIX_SEG = 36          # 螺旋每圈分几段


def _xy(m):
    return (float(m["x"]), float(m["y"]))


def _is_plunge(pv, m) -> bool:
    return (m["t"] == "feed" and pv is not None and "x" in pv and math.dist(_xy(pv), _xy(m)) < EPS
            and float(m["z"]) < float(pv["z"]) - EPS)


class Grid:
    """XY 网格：格心 (x0 + (i + ½)h, y0 + (j + ½)h)；H = 已铣深度（刀尖 Z），开始 = top"""

    def __init__(self, lo, hi, h: float, top: float, box=None):
        self.h = float(h)
        self.x0, self.y0 = float(lo[0]), float(lo[1])
        self.nx = max(1, math.ceil((hi[0] - lo[0]) / h))
        self.ny = max(1, math.ceil((hi[1] - lo[1]) / h))
        self.H = np.full((self.nx, self.ny), float(top))
        self.top = float(top)
        self.box = box
        if box is not None:                     # 毛坯外没有料：格心在毛坯外的格子 H = −∞
            xs = self.x0 + (np.arange(self.nx) + 0.5) * h
            ys = self.y0 + (np.arange(self.ny) + 0.5) * h
            X, Y = np.meshgrid(xs, ys, indexing="ij")
            self.H[(X < box[0]) | (X > box[2]) | (Y < box[1]) | (Y > box[3])] = -np.inf

    def _window(self, xa, ya, xb, yb, r):
        h = self.h
        i0 = max(0, math.floor((min(xa, xb) - r - self.x0) / h))
        i1 = min(self.nx, math.ceil((max(xa, xb) + r - self.x0) / h) + 1)
        j0 = max(0, math.floor((min(ya, yb) - r - self.y0) / h))
        j1 = min(self.ny, math.ceil((max(ya, yb) + r - self.y0) / h) + 1)
        return i0, i1, j0, j1

    def capsule(self, a, b, r):
        """离线段 ab 不超过 r 的格子：(i0, j0, 布尔块)；网格外的部分返回 outside=True"""
        i0, i1, j0, j1 = self._window(a[0], a[1], b[0], b[1], r)
        out = (min(a[0], b[0]) - r < self.x0 or max(a[0], b[0]) + r > self.x0 + self.nx * self.h
               or min(a[1], b[1]) - r < self.y0 or max(a[1], b[1]) + r > self.y0 + self.ny * self.h)
        if i1 <= i0 or j1 <= j0:
            return i0, j0, np.zeros((0, 0), bool), out
        xs = self.x0 + (np.arange(i0, i1) + 0.5) * self.h
        ys = self.y0 + (np.arange(j0, j1) + 0.5) * self.h
        X, Y = np.meshgrid(xs, ys, indexing="ij")
        dx, dy = b[0] - a[0], b[1] - a[1]
        L2 = dx * dx + dy * dy
        t = np.zeros_like(X) if L2 < 1e-18 else np.clip(((X - a[0]) * dx + (Y - a[1]) * dy) / L2, 0.0, 1.0)
        d = np.hypot(X - (a[0] + t * dx), Y - (a[1] + t * dy))
        return i0, j0, d <= r, out

    def cut(self, a, b, z: float, r: float) -> None:
        if r <= 0:
            return
        i0, j0, msk, _ = self.capsule(a, b, r)
        if msk.size:
            blk = self.H[i0:i0 + msk.shape[0], j0:j0 + msk.shape[1]]
            blk[msk] = np.minimum(blk[msk], z)

    def top_under(self, a, b, r: float) -> float:
        """带子（离 ab 不超过 r）里料的最高处；伸出网格按毛坯顶面算"""
        i0, j0, msk, out = self.capsule(a, b, r)
        v = float(self.H[i0:i0 + msk.shape[0], j0:j0 + msk.shape[1]][msk].max()) if msk.any() else -np.inf
        return max(v, self.top) if out and self.box is None else v


def _layer_masks(moves, g: Grid, r_in: float) -> dict:
    """每个进给深度：本层所有进给（两端同高）扫过的格子（半径 r_in）"""
    out: dict = {}
    pv = None
    for m in moves:
        if m["t"] == "feed" and pv is not None and "x" in pv and abs(float(m["z"]) - float(pv["z"])) < EPS and r_in > 0:
            k = round(float(m["z"]), 5)
            msk = out.setdefault(k, np.zeros_like(g.H, bool))
            i0, j0, c, _ = g.capsule(_xy(pv), _xy(m), r_in)
            if c.size:
                msk[i0:i0 + c.shape[0], j0:j0 + c.shape[1]] |= c
        pv = m
    return out


def _inside(g: Grid, msk, c, r: float) -> bool:
    """圆盘（圆心 c、半径 r）里每个格子都在 msk 里；伸出网格算不在"""
    i0, j0, d, out = g.capsule(c, c, r)
    if out or not d.any():
        return False
    return bool(msk[i0:i0 + d.shape[0], j0:j0 + d.shape[1]][d].all())


def helix_points(P, C, z0: float, z1: float, deg: float, cw: bool = False) -> list[tuple[float, float, float]]:
    """过 P、圆心 C 的螺旋（不含起点）：从 z0 降到 z1，整数圈 N = ⌈Δz / (2π·r·tan deg)⌉、每圈降 Δz / N（斜角不超过 deg），
    回到 P 时正好到底；再在 z1 平走一整圈回到 P，铣平中间的锥形余料"""
    r = math.dist(P, C)
    a0 = math.atan2(P[1] - C[1], P[0] - C[0])
    pitch = 2 * math.pi * r * math.tan(math.radians(deg))
    N = max(1, math.ceil((z0 - z1) / pitch - 1e-9))
    sgn = -1.0 if cw else 1.0
    pts = []
    for i in range(1, (N + 1) * HELIX_SEG + 1):
        a = a0 + sgn * 2 * math.pi * i / HELIX_SEG
        z = z0 + (z1 - z0) * min(1.0, i / (N * HELIX_SEG))
        pts.append((C[0] + r * math.cos(a), C[1] + r * math.sin(a), z))
    pts[-1] = (P[0], P[1], z1)
    return pts


def ramp_points(path, z0: float, z1: float, deg: float) -> list[tuple[float, float, float]] | None:
    """沿 path（从下刀点起的 XY 折线）来回斜线：往返趟数取偶数、每趟降深相同、斜角不超过 deg，最后回到 path[0]、到 z1。
    path 太短（总长 ≤ 0）返回 None"""
    seg = [math.dist(a, b) for a, b in itertools.pairwise(path)]
    L = sum(seg)
    if L <= EPS:
        return None
    need = (z0 - z1) / math.tan(math.radians(deg))
    n = max(2, math.ceil(need / L - 1e-9))
    n += n % 2
    dz = (z0 - z1) / n
    fwd = list(path[1:])
    back = list(reversed(path[:-1]))
    pts, z = [], z0
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    for k in range(n):
        pts_k = fwd if k % 2 == 0 else back
        s_of = cum[1:] if k % 2 == 0 else (L - cum[:-1])[::-1]
        for (x, y), s in zip(pts_k, s_of):
            pts.append((x, y, z - dz * s / L))
        z -= dz
    pts[-1] = (path[0][0], path[0][1], z1)
    return pts


def _path_after(moves, i: int, z: float, L: float) -> list[tuple[float, float]]:
    """moves[i] 是下刀（到 z）：从下刀点起，后面同一层连续进给的 XY 折线，截到长度 L"""
    pts = [_xy(moves[i])]
    acc = 0.0
    for m in moves[i + 1:]:
        if m["t"] != "feed" or abs(float(m["z"]) - z) > EPS:
            break
        q = _xy(m)
        d = math.dist(pts[-1], q)
        if d < EPS:
            continue
        if acc + d >= L:
            t = (L - acc) / d
            pts.append((pts[-1][0] + t * (q[0] - pts[-1][0]), pts[-1][1] + t * (q[1] - pts[-1][1])))
            return pts
        pts.append(q)
        acc += d
    return pts


def _next_dir(moves, i: int):
    P = _xy(moves[i])
    for m in moves[i + 1:]:
        if m["t"] != "feed":
            break
        q = _xy(m)
        d = math.dist(P, q)
        if d > EPS:
            return ((q[0] - P[0]) / d, (q[1] - P[1]) / d)
    return (1.0, 0.0)


def _next_feed(moves, i: int, default):
    for m in moves[i + 1:]:
        if m["t"] == "feed" and m.get("f"):
            return m["f"]
    return default


def _helix_site(g: Grid, msk, full, edt, P, hd: float, R: float):
    """找螺旋圆心：螺旋扫过的圆盘（半径 hd/2 + R + h）全在本层区域 msk（按 R − h 收缩）里、离下刀点 P 最近；从圆上离 P
    最近的点 P' 在本层深度直线进给到 P，这一段扫过的带子（半径 R）要在 full（本层进给扫过的格子，按格心判）里——
    P 本身多在区域边上，收缩后的区域放不下它。找不到返回 None"""
    rr = hd / 2 + R + g.h
    ok = edt >= rr + g.h
    if not ok.any():
        return None
    ii, jj = np.nonzero(ok)
    xs = g.x0 + (ii + 0.5) * g.h
    ys = g.y0 + (jj + 0.5) * g.h
    order = np.argsort(np.hypot(xs - P[0], ys - P[1]))
    for k in order[:64]:
        C = (float(xs[k]), float(ys[k]))
        dd = math.dist(C, P)
        u = ((P[0] - C[0]) / dd, (P[1] - C[1]) / dd) if dd > EPS else (1.0, 0.0)
        Pp = (C[0] + u[0] * hd / 2, C[1] + u[1] * hd / 2)
        if not _inside(g, msk, C, rr):
            continue
        i0, j0, cap, out = g.capsule(Pp, P, R)
        if out or not full[i0:i0 + cap.shape[0], j0:j0 + cap.shape[1]][cap].all():
            continue
        return C, Pp
    return None


def relink(moves, *, d: float, corner_r: float = 0.0, top: float = 0.0, entry: str = "plunge", ramp_deg: float = 2.0,
           helix_d: float = 0.0, feed_height: bool = False, clear: float = 1.0, stay_down: float = 0.0,
           retract: str = "full", stock_box=None, blocked=None) -> tuple[list[dict], dict]:
    """改连接。d = 刀径，corner_r = 刀尖圆角（已铣深度只按平底部分 R − corner_r 算），top = 毛坯顶面（程序 Z），
    stock_box = 毛坯 XY 范围 (x0, y0, x1, y1)（外面没有料；不给按到处都有料算）。
    blocked(a, b) = XY 线段 a→b 碰不碰避让区（ADR-0345 决策 4）：碰的那一处不走不抬刀、不用最小抬刀，照常抬到安全高度。
    entry = "predrill"（预钻孔，ADR-0297）：刀盘下面还有料的下刀照原样直插，下刀点记成预钻孔，info["holes"] = [(x, y, 本处最深的下刀 z)]
    （同一 XY 只记一个，取最深的），由调用方在本工序前加钻孔。
    返回 (新动作表, 计数 {plunge, helix, ramp, plunge_left, stay_down, retract_min}，预钻孔时再加 predrill、holes)"""
    if entry not in ENTRIES:
        raise ValueError(f"下刀方式 {entry!r} 不认识：{' / '.join(ENTRIES)}")
    if retract not in RETRACTS:
        raise ValueError(f"抬刀方式 {retract!r} 不认识：{' / '.join(RETRACTS)}")
    if not 0 < ramp_deg < 90:
        raise ValueError("螺旋 / 斜线角要在 0–90° 之间")
    if clear < 0 or stay_down < 0 or helix_d < 0:
        raise ValueError("安全距离、不抬刀距离、螺旋直径不能是负数")
    info = {"plunge": 0, "helix": 0, "ramp": 0, "plunge_left": 0, "stay_down": 0, "retract_min": 0}
    if entry == "predrill":
        info.update(predrill=0, holes=[])
    holes: dict = {}                                 # 预钻孔：(x, y) 取 0.001 → [x, y, 最深 z]
    if entry == "plunge" and not feed_height and stay_down <= 0 and retract == "full":
        return list(moves), info
    R = d / 2
    rf = max(0.0, R - corner_r)
    h = min(0.2, d / 20)
    xy = [(float(m["x"]), float(m["y"])) for m in moves if "x" in m]
    if not xy:
        return list(moves), info
    pad = R + max(helix_d, d) + 4 * h
    lo = (min(p[0] for p in xy) - pad, min(p[1] for p in xy) - pad)
    hi = (max(p[0] for p in xy) + pad, max(p[1] for p in xy) + pad)
    g = Grid(lo, hi, h, top, stock_box)
    masks = _layer_masks(moves, g, rf - h) if entry == "helix" else {}
    fulls = _layer_masks(moves, g, rf) if entry == "helix" else {}
    edts: dict = {}
    out: list[dict] = []
    last_feed = None                                 # 最近一段进给的终点（链接的起点）
    i, n = 0, len(moves)

    def emit(m):
        nonlocal last_feed
        if m["t"] == "feed" and out and "x" in out[-1]:
            a, b = out[-1], m
            g.cut(_xy(a), _xy(b), max(float(a["z"]), float(b["z"])), rf)
            last_feed = m
        out.append(m)

    while i < n:
        m = moves[i]
        # 一串快移后接下刀：先看能不能不抬刀、最小抬刀
        if m["t"] == "rapid" and last_feed is not None and out and out[-1] is last_feed:
            j = i
            while j < n and moves[j]["t"] == "rapid":
                j += 1
            if j < n and _is_plunge(moves[j - 1], moves[j]):
                E, P, zb = _xy(last_feed), _xy(moves[j]), float(moves[j]["z"])
                ze = float(last_feed["z"])
                hit = blocked is not None and blocked(E, P)
                if (stay_down > 0 and not hit and math.dist(E, P) <= stay_down + EPS and abs(ze - zb) < EPS
                        and g.top_under(E, P, R) <= zb + EPS):
                    emit({"t": "feed", "x": P[0], "y": P[1], "z": zb, "f": _next_feed(moves, j, moves[j].get("f"))})
                    info["stay_down"] += 1
                    i = j + 1
                    continue
                if retract == "minimum" and not hit:
                    z_run = max(float(x["z"]) for x in moves[i:j])
                    zl = min(z_run, max(g.top_under(E, P, R + h) + clear, ze))
                    if zl < z_run - EPS:
                        if zl > ze + EPS:
                            out.append({"t": "rapid", "x": E[0], "y": E[1], "z": zl})
                        out.append({"t": "rapid", "x": P[0], "y": P[1], "z": max(zl, ze)})
                        info["retract_min"] += 1
                        i = j
                        continue
        if _is_plunge(out[-1] if out else None, m) and (entry != "plunge" or feed_height):
            pv = out[-1]
            P, za, zb, fp = _xy(m), float(pv["z"]), float(m["z"]), m.get("f")
            mat = g.top_under(P, P, R)
            info["plunge"] += 1
            z_s = za
            if feed_height:
                z_s = min(za, max(mat, zb) + clear)
                if z_s < za - EPS:
                    out.append({"t": "rapid", "x": P[0], "y": P[1], "z": z_s})
            if entry == "predrill" and mat > zb + EPS:     # 下面有料：钻好的孔里直插（ADR-0297）
                emit({**m})
                k = (round(P[0], 3), round(P[1], 3))
                if k in holes:
                    holes[k][2] = min(holes[k][2], zb)
                else:
                    holes[k] = [P[0], P[1], zb]
                info["predrill"] += 1
                i += 1
                continue
            if entry in ("plunge", "predrill") or mat <= zb + EPS:
                emit({**m})
                if mat > zb + EPS:
                    info["plunge_left"] += 1
                i += 1
                continue
            f_cut = _next_feed(moves, i, fp)          # 螺旋、斜线按切削进给（走的主要是水平方向）
            site = None
            if entry == "helix" and round(zb, 5) in masks:
                from scipy import ndimage

                key = round(zb, 5)
                msk = masks[key]
                if key not in edts:
                    edts[key] = ndimage.distance_transform_edt(msk) * h
                for hd in ((helix_d,) if helix_d > 0 else (d, d / 2)):
                    site = _helix_site(g, msk, fulls[key], edts[key], P, hd, R)
                    if site:
                        break
            if site:
                C, Pp = site
                z_t = min(za, max(g.top_under(P, Pp, R), g.top_under(C, C, hd / 2 + R), zb) + clear)
                if abs(z_t - float(out[-1]["z"])) > EPS:
                    out.append({"t": "rapid", "x": P[0], "y": P[1], "z": z_t})
                if math.dist(P, Pp) > EPS:
                    out.append({"t": "rapid", "x": Pp[0], "y": Pp[1], "z": z_t})
                for x, y, z in helix_points(Pp, C, z_t, zb, ramp_deg):
                    emit({"t": "feed", "x": x, "y": y, "z": z, "f": f_cut, "entry": True})
                if math.dist(P, Pp) > EPS:
                    emit({"t": "feed", "x": P[0], "y": P[1], "z": zb, "f": f_cut, "entry": True})
                info["helix"] += 1
                i += 1
                continue
            z_e = min(z_s, mat + clear)
            if z_e < z_s - EPS:
                emit({"t": "feed", "x": P[0], "y": P[1], "z": z_e, "f": fp})
            pts = None
            path = _path_after(moves, i, zb, 2 * d)
            if sum(math.dist(a, b) for a, b in itertools.pairwise(path)) >= d / 4:
                pts = ramp_points(path, z_e, zb, ramp_deg)
                info["ramp"] += 1
            if pts is None:
                emit({**m})
                info["plunge_left"] += 1
            else:
                for x, y, z in pts:
                    emit({"t": "feed", "x": x, "y": y, "z": z, "f": f_cut, "entry": True})
            i += 1
            continue
        emit(m)
        i += 1
    if entry == "predrill":
        info["holes"] = [tuple(v) for v in holes.values()]
    return out, info
