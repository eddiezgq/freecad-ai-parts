"""2.5 轴工序的刀路连接（ADR-0274，对标清单 A14）：进给高度、螺旋 / 沿路径斜线下刀、不抬刀连接、最小抬刀。

输入是 FreeCAD 出的、换成中间格式的动作表（程序坐标，Z0 在零件顶面），输出改了连接的动作表。纯函数：不联网、不调 LLM。
核心是本工序的已铣深度图 H（XY 网格，开始全是毛坯顶面，每段进给把刀底平面扫过的格子压到刀尖 Z），所有判断只用
“已经铣掉的”和“本层最终会铣掉的”，偏保守，不会多切。"""

from __future__ import annotations

import itertools
import math

import numpy as np

ENTRIES = ("plunge", "helix", "ramp", "profile", "predrill")   # profile：平滑轮廓斜线（ADR-0390）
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


LOOP_CLOSE = 1e-3      # 平滑轮廓斜线：本层路径回到下刀点（差不超过它）算封闭轮廓


def profile_ramp_points(loop, z0: float, z1: float, deg: float) -> list[tuple[float, float, float]] | None:
    """平滑轮廓斜线（ADR-0390，同 Fusion 的 Smooth profile ramp、Mastercam 的沿轮廓螺旋下刀）：沿封闭轮廓 loop（起点 = 终点）
    一路往前、不掉头地斜着降，圈数 n = ⌈Δz / (L·tan deg)⌉，每圈降 Δz / n（斜角不超过 deg），回到起点时正好到 z1。
    轮廓长 ≤ 0 或不封闭返回 None"""
    seg = [math.dist(a, b) for a, b in itertools.pairwise(loop)]
    L = sum(seg)
    if L <= EPS or math.dist(loop[0], loop[-1]) > LOOP_CLOSE:
        return None
    n = max(1, math.ceil((z0 - z1) / (L * math.tan(math.radians(deg))) - 1e-9))
    total, acc, pts = n * L, 0.0, []
    for _k in range(n):
        for q, sl in zip(loop[1:], seg, strict=True):
            acc += sl
            pts.append((q[0], q[1], z0 - (z0 - z1) * acc / total))
    pts[-1] = (loop[0][0], loop[0][1], z1)
    return pts


def _first_loop(path, min_len: float):
    """本层路径里第一次回到起点（差 ≤ LOOP_CLOSE）、且走过至少 min_len 的那一段 → 封闭轮廓；没有返回 None。
    型腔一圈圈的刀路：下刀那一圈就是"""
    acc = 0.0
    for k in range(1, len(path)):
        acc += math.dist(path[k - 1], path[k])
        if acc >= min_len and math.dist(path[k], path[0]) <= LOOP_CLOSE:
            return path[:k + 1]
    return None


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
    entry = "profile"（平滑轮廓斜线，ADR-0390）：本层路径是封闭轮廓时沿轮廓一路斜着降、不掉头；不封闭时照“ramp”来回斜线。
    返回 (新动作表, 计数 {plunge, helix, ramp, plunge_left, stay_down, retract_min}，预钻孔时再加 predrill、holes，
    平滑轮廓斜线时再加 profile)"""
    if entry not in ENTRIES:
        raise ValueError(f"下刀方式 {entry!r} 不认识：{' / '.join(ENTRIES)}")
    if retract not in RETRACTS:
        raise ValueError(f"抬刀方式 {retract!r} 不认识：{' / '.join(RETRACTS)}")
    if not 0 < ramp_deg < 90:
        raise ValueError("螺旋 / 斜线角要在 0–90° 之间")
    if clear < 0 or stay_down < 0 or helix_d < 0:
        raise ValueError("安全距离、不抬刀距离、螺旋直径不能是负数")
    info = {"plunge": 0, "helix": 0, "ramp": 0, "plunge_left": 0, "stay_down": 0, "retract_min": 0}
    if entry == "profile":
        info["profile"] = 0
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
            if entry == "profile":                    # 平滑轮廓斜线：本层是封闭轮廓就沿它一路降，不掉头（ADR-0390）
                loop = _first_loop(_path_after(moves, i, zb, math.inf), d / 4)
                if loop:
                    pts = profile_ramp_points(loop, z_e, zb, ramp_deg)
                    if pts is not None:
                        info["profile"] += 1
            path = _path_after(moves, i, zb, 2 * d)
            if pts is None and sum(math.dist(a, b) for a, b in itertools.pairwise(path)) >= d / 4:
                pts = ramp_points(path, z_e, zb, ramp_deg)    # 不封闭：来回斜线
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


SMOOTH_MIN_DEG = 5.0     # 拐角圆滑：转角小于它不算拐角（圆弧离散出来的小折线）
SMOOTH_MAX_DEG = 175.0   # 转角大于它（几乎掉头）不圆滑
SMOOTH_SAG = 0.005       # 圆滑圆弧离散成折线的弦高 mm


def _runs(moves):
    """同一高度上连续的进给段 → [(起点下标, 终点下标（含）)]：moves[i0] 是起点（带 x、y），moves[i0+1..i1] 是进给、两端同高"""
    out, i, n = [], 0, len(moves)
    while i < n:
        m = moves[i]
        if "x" in m and m["t"] in ("feed", "rapid"):
            j = i
            while (j + 1 < n and moves[j + 1]["t"] == "feed" and "x" in moves[j + 1]
                   and abs(float(moves[j + 1]["z"]) - float(m["z"])) < EPS):
                j += 1
            if j - i >= 2:
                out.append((i, j))
            i = max(j, i + 1)
        else:
            i += 1
    return out


def _add_cap(g: Grid, C, a, b, rr: float, s: int) -> None:
    i0, j0, c, _ = g.capsule(a, b, rr)
    if c.size:
        C[i0:i0 + c.shape[0], j0:j0 + c.shape[1]] += s * c


def _cover(g: Grid, win, segs, rr: float):
    """窗口 win = (i0, i1, j0, j1) 里，离这些线段不超过 rr 的格子"""
    i0, i1, j0, j1 = win
    msk = np.zeros((i1 - i0, j1 - j0), bool)
    for s0, s1 in segs:
        ii, jj, c, _ = g.capsule(s0, s1, rr)
        if not c.size:
            continue
        a_i, a_j = max(ii, i0), max(jj, j0)
        b_i, b_j = min(ii + c.shape[0], i1), min(jj + c.shape[1], j1)
        if b_i > a_i and b_j > a_j:
            msk[a_i - i0:b_i - i0, a_j - j0:b_j - j0] |= c[a_i - ii:b_i - ii, a_j - jj:b_j - jj]
    return msk


def smooth_corners(moves, *, d: float, r: float, h: float = 0.0) -> tuple[list[dict], dict]:
    """拐角圆滑（ADR-0389，对标清单 A14；同 Mastercam 的 Corner rounding、Fusion 的 Smoothing / 拐角圆角）：同一高度连续进给的尖拐角
    换成半径 ≤ r 的圆弧（离散成弦高 SMOOTH_SAG 的折线），降低拐角处的减速与冲击。半径按两边段长的一半封顶（不与相邻拐角打架）。

    只在不改结果的地方圆滑。用本层“刀扫过的格子计数” C 判，每个拐角逐个判、接受后更新 C：
    (a) 不过切：圆弧上刀盘（半径 R − 一格）扫过的格子都在本层本来就会铣掉的地方（C > 0）——拐角内侧是岛屿 / 零件时不圆滑；
    (b) 不留料：拐角外侧原来铣到、圆滑后铣不到的格子，要由本层别的刀路铣到——型腔最外一圈（贴壁那圈）不圆滑，里面几圈圆滑。
    返回 (新动作表, {"smoothed": 圆滑的拐角数, "kept": 判为不能圆滑的拐角数})"""
    info = {"smoothed": 0, "kept": 0}
    if r <= 0:
        return list(moves), info
    R = d / 2
    runs = _runs(moves)
    if not runs:
        return list(moves), info
    by_z: dict = {}
    for a, b in runs:
        by_z.setdefault(round(float(moves[a]["z"]), 5), []).append((a, b))
    repl: dict = {}                                  # 起点下标 → (终点下标, 新的进给动作)
    for rs in by_z.values():
        pts = [_xy(moves[k]) for a, b in rs for k in range(a, b + 1)]
        lo = (min(p[0] for p in pts) - R - 1, min(p[1] for p in pts) - R - 1)
        hi = (max(p[0] for p in pts) + R + 1, max(p[1] for p in pts) + R + 1)
        hh = h or max(0.02, min(0.05, d / 40))
        while (hi[0] - lo[0]) * (hi[1] - lo[1]) / hh ** 2 > 6e6:
            hh *= 1.5
        g = Grid(lo, hi, hh, 0.0)
        C = np.zeros(g.H.shape, np.int32)

        def add(a_, b_, s, g=g, C=C):
            _add_cap(g, C, a_, b_, R, s)

        for a, b in rs:
            for k in range(a, b):
                add(_xy(moves[k]), _xy(moves[k + 1]), 1)
        for a, b in rs:
            P = [(_xy(moves[k]), moves[k]) for k in range(a, b + 1)]
            k = 1
            while k < len(P) - 1:
                A, B, Cc = P[k - 1][0], P[k][0], P[k + 1][0]
                v1, v2 = np.subtract(B, A), np.subtract(Cc, B)
                L1, L2 = float(np.hypot(*v1)), float(np.hypot(*v2))
                if L1 < EPS or L2 < EPS:
                    k += 1
                    continue
                if "arc" in P[k][1] or "arc" in P[k + 1][1]:   # 圆弧上的点（后处理要并成 G2 / G3）不动
                    k += 1
                    continue
                u1, u2 = v1 / L1, v2 / L2
                phi = math.degrees(math.acos(float(np.clip(u1 @ u2, -1, 1))))
                if not SMOOTH_MIN_DEG <= phi <= SMOOTH_MAX_DEG:
                    k += 1
                    continue
                tn = math.tan(math.radians(phi) / 2)
                re = min(r, 0.5 * min(L1, L2) / tn)
                if re < 0.01:
                    k += 1
                    continue
                t = re * tn
                P1, P2 = np.asarray(B) - u1 * t, np.asarray(B) + u2 * t
                sg = 1.0 if u1[0] * u2[1] - u1[1] * u2[0] > 0 else -1.0
                O = P1 + sg * np.array([-u1[1], u1[0]]) * re
                a0 = math.atan2(P1[1] - O[1], P1[0] - O[0])
                sweep = sg * math.radians(phi)
                nseg = max(2, math.ceil(abs(sweep) / (2 * math.acos(max(-1.0, 1 - SMOOTH_SAG / re)))))
                arc = [tuple(O + re * np.array([math.cos(a0 + sweep * q / nseg), math.sin(a0 + sweep * q / nseg)]))
                       for q in range(nseg + 1)]
                arc[0], arc[-1] = tuple(P1), tuple(P2)
                # 判 (a)(b)：窗口里算
                i0, i1, j0, j1 = g._window(min(A[0], Cc[0], B[0]), min(A[1], Cc[1], B[1]), max(A[0], Cc[0], B[0]),
                                           max(A[1], Cc[1], B[1]), R + 2 * g.h)
                if i1 <= i0 or j1 <= j0:
                    k += 1
                    continue

                win = (i0, i1, j0, j1)

                def cover(segs, rr, g=g, win=win):
                    return _cover(g, win, segs, rr)

                arc_segs = list(itertools.pairwise(arc))
                cw = C[i0:i1, j0:j1]
                new_in = cover(arc_segs, max(R - g.h, 0.0))
                ok = bool((cw[new_in] > 0).all())
                if ok:
                    old_in = cover([(A, B), (B, Cc)], max(R - g.h, 0.0))
                    old_cnt = cover([(A, B)], R).astype(np.int32) + cover([(B, Cc)], R).astype(np.int32)
                    keep = cover([(A, tuple(P1)), (tuple(P2), Cc)] + arc_segs, R)
                    other = cw - old_cnt
                    lost = old_in & ~keep & (other <= 0)
                    ok = not lost.any()
                if not ok:
                    info["kept"] += 1
                    k += 1
                    continue
                add(A, B, -1)
                add(B, Cc, -1)
                add(A, tuple(P1), 1)
                add(tuple(P2), Cc, 1)
                for s0, s1 in arc_segs:
                    add(s0, s1, 1)
                tmpl = {**P[k][1], "arc": {"cx": float(O[0]), "cy": float(O[1]), "cw": sg < 0}}   # 后处理并成 G2 / G3
                newp = [(tuple(arc[0]), {kk: vv for kk, vv in P[k][1].items() if kk != "arc"})] + [(tuple(p), tmpl) for p in arc[1:]]
                P[k:k + 1] = newp
                info["smoothed"] += 1
                k += len(newp)
            out = [P[0][1]]
            for p, m in P[1:]:
                out.append({**m, "x": float(p[0]), "y": float(p[1])})
            repl[a] = (b, out)
    res, i = [], 0
    while i < len(moves):
        if i in repl:
            b, seg = repl[i]
            res += seg
            i = b + 1
        else:
            res.append(moves[i])
            i += 1
    return res, info
