"""三维开粗、残料开粗的三维部分（ADR-0167，对标清单 B1、B2）。

主流软件（Fusion 3D Adaptive、Mastercam Dynamic OptiRough、NX 型腔铣、hyperMILL 优化开粗）的三维开粗都是
“每一层求刀能到的区域 + 二维恒负荷清料”。二维清料用 FreeCAD Adaptive 的核心（libarea Adaptive2d），
本模块只做三维部分，纯 numpy、不依赖 FreeCAD：

1. ``top_map``：零件三角网格 → XY 网格上每格的零件最高点（取落在这一格里的三角形部分的最高点的上界，不只看格子中心），
   格子之间的尖峰不会漏；
2. ``cutter_map``：按刀具外形对 1 的结果做“刀形膨胀”，得到刀尖在每格最低能到多高（径向余量加在刀具半径上）；
   膨胀时多算 √2·h，保证一格里任何一点放刀都不过切——宁可多留料不能过切；
3. ``levels``：按最大层深分层，可加细分层；平面识别把朝上平面的高度加进分层；
4. ``regions``：每层“刀尖能到这一层”的格子，沿格子边界取出闭合多边形（外圈逆时针、孔顺时针）并按公差化简；
5. ``stock_top_after`` / ``rest_mask``：残料开粗时，按前面工序的走刀算每格还剩的料顶，这一层薄于“忽略薄于”的不铣；
6. ``level_moves``：每层 Adaptive2d 的结果 → 中间格式动作（螺旋下刀、层内连接）；``check_moves`` 逐点查不过切。

长度 mm。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from analysis.common import progress as _PG

NO_PART = -np.inf      # 这一格上面没有零件


@dataclass(frozen=True)
class Grid:
    """XY 网格：格子 (i, j) 的中心在 (x0 + (i + ½)h, y0 + (j + ½)h)"""

    x0: float
    y0: float
    h: float
    nx: int
    ny: int

    @classmethod
    def cover(cls, lo, hi, h: float, pad: float = 0.0) -> Grid:
        x0, y0 = float(lo[0]) - pad, float(lo[1]) - pad
        nx = max(1, math.ceil((float(hi[0]) + pad - x0) / h))
        ny = max(1, math.ceil((float(hi[1]) + pad - y0) / h))
        return cls(x0, y0, float(h), nx, ny)

    def centers(self):
        return self.x0 + (np.arange(self.nx) + 0.5) * self.h, self.y0 + (np.arange(self.ny) + 0.5) * self.h


# ---------------------------------------------------------------- 1 零件高度图
def top_map(tri, g: Grid) -> np.ndarray:
    """每格里零件的最高点（上界）。tri：(n, 3, 3)。没有零件的格子是 -inf。

    一个三角形在一格里的最高点 ≤ min(三个顶点的最高 z, 三角形所在平面在这一格四个角上的最高 z)；
    格子与三角形相不相交按“格子四个角都在某条边外侧就不相交”判断（不相交的一定判对，相交的可能多算——只会多留料）。
    """
    tri = np.asarray(tri, float)
    top = np.full((g.nx, g.ny), NO_PART)
    h = g.h
    for t in tri:
        x, y, z = t[:, 0], t[:, 1], t[:, 2]
        i0 = max(0, math.floor((x.min() - g.x0) / h))
        i1 = min(g.nx - 1, math.floor((x.max() - g.x0) / h))
        j0 = max(0, math.floor((y.min() - g.y0) / h))
        j1 = min(g.ny - 1, math.floor((y.max() - g.y0) / h))
        if i1 < i0 or j1 < j0:
            continue
        xs = g.x0 + np.arange(i0, i1 + 2) * h          # 格子角点
        ys = g.y0 + np.arange(j0, j1 + 2) * h
        X, Y = np.meshgrid(xs, ys, indexing="ij")
        inside = np.ones((i1 - i0 + 1, j1 - j0 + 1), bool)
        area2 = (x[1] - x[0]) * (y[2] - y[0]) - (x[2] - x[0]) * (y[1] - y[0])
        sgn = 1.0 if area2 >= 0 else -1.0
        if abs(area2) > 1e-14:                         # 竖直的三角形投影是一条线：只按包围盒
            for a in range(3):
                b = (a + 1) % 3
                s = sgn * ((x[b] - x[a]) * (Y - y[a]) - (y[b] - y[a]) * (X - x[a]))
                out = s < -1e-12                       # 角点在这条边外侧
                inside &= ~(out[:-1, :-1] & out[1:, :-1] & out[:-1, 1:] & out[1:, 1:])
        zmax = np.full(inside.shape, z.max())
        nvec = np.cross(t[1] - t[0], t[2] - t[0])
        if abs(nvec[2]) > 1e-9 * max(1.0, float(np.linalg.norm(nvec))):
            P = z[0] - (nvec[0] * (X - x[0]) + nvec[1] * (Y - y[0])) / nvec[2]
            corner = np.maximum.reduce([P[:-1, :-1], P[1:, :-1], P[:-1, 1:], P[1:, 1:]])
            zmax = np.minimum(zmax, corner)
        sub = top[i0:i1 + 1, j0:j1 + 1]
        np.maximum(sub, np.where(inside, zmax, NO_PART), out=sub)
    return top


# ---------------------------------------------------------------- 2 刀位高度图
COARSE_CELLS = 60      # 圆盘最大值半径超过这么多格就先缩网格（ADR-0262）


def _run_max(a: np.ndarray, w: int, axis: int = 0) -> np.ndarray:
    """沿 axis 的居中滑动最大值，窗口 2w+1（van Herk / Gil–Werman：每个元素常数次运算）"""
    if w <= 0:
        return a.copy()
    a = np.moveaxis(a, axis, 0)
    n = a.shape[0]
    k = 2 * w + 1
    m = -(-(n + 2 * w) // k) * k
    p = np.full((m,) + a.shape[1:], -np.inf)
    p[w:w + n] = a
    blk = p.reshape((m // k, k) + a.shape[1:])
    pre = np.maximum.accumulate(blk, axis=1).reshape(p.shape)
    suf = np.maximum.accumulate(blk[:, ::-1], axis=1)[:, ::-1].reshape(p.shape)
    out = np.maximum(suf[0:n], pre[k - 1:k - 1 + n])
    return np.moveaxis(out, 0, axis)


def _disc_max(top: np.ndarray, rad_cells: float, coarse: bool = False) -> np.ndarray:
    """每格取“格心距离不超过 rad_cells 格”的所有格子里的最大值：按行拆成若干段一维滑动最大。
    coarse=True 且半径超过 COARSE_CELLS 格（只给刀杆、刀柄用，ADR-0262）先按 k × k 块取最大缩小网格再算，半径加 √2 个粗格，
    结果只会偏高（多留料）。刀刃的刀位图不用：刀位区域边界成了粗格台阶，Adaptive2d 的区域多边形化简后刀心会出界、自查报过切"""
    if coarse and rad_cells > COARSE_CELLS:
        k = math.ceil(rad_cells / (COARSE_CELLS / 2))
        nx, ny = top.shape
        px, py = -(-nx // k) * k, -(-ny // k) * k
        pad = np.full((px, py), -np.inf)
        pad[:nx, :ny] = top
        crs = pad.reshape(px // k, k, py // k, k).max(axis=(1, 3))
        c = _disc_max(crs, rad_cells / k + math.sqrt(2.0), coarse=True)
        return np.repeat(np.repeat(c, k, 0), k, 1)[:nx, :ny]
    R = math.floor(rad_cells)
    out = np.full_like(top, -np.inf)
    ny = top.shape[1]
    cache: dict[int, np.ndarray] = {}
    for dy in range(-R, R + 1):
        if abs(dy) >= ny:                              # 半径比网格还宽（刀柄、小零件，ADR-0262）
            continue
        w = math.floor(math.sqrt(max(rad_cells * rad_cells - dy * dy, 0.0)))
        if w not in cache:
            cache[w] = _run_max(top, w, axis=0)
        rm = cache[w]
        if dy >= 0:
            np.maximum(out[:, :ny - dy], rm[:, dy:], out=out[:, :ny - dy])
        else:
            np.maximum(out[:, -dy:], rm[:, :ny + dy], out=out[:, -dy:])
    return out


def tool_profile(spec: dict):
    """刀具底部外形：(半径, 离刀尖的高度) 的函数 h(r)，r 超出刀具半径返回 None。spec 同 dexel.Tool.from_spec。"""
    R = float(spec["d"]) / 2
    kind = spec.get("kind", "endmill")
    if kind == "ballend":
        return R, lambda r: R - math.sqrt(max(R * R - r * r, 0.0))
    if kind == "bullnose":
        rc = float(spec["corner_r"])
        flat = R - rc
        return R, lambda r: 0.0 if r <= flat else rc - math.sqrt(max(rc * rc - (r - flat) ** 2, 0.0))
    if kind == "endmill":
        return R, lambda r: 0.0
    raise ValueError(f"三维开粗只用平底、牛鼻、球头刀，不用 {kind}")


def cutter_map(top: np.ndarray, g: Grid, spec: dict, radial: float = 0.0, axial: float = 0.0, tol: float | None = None) -> np.ndarray:
    """刀尖在每格最低能放多高（不过切零件、留够余量）。

    刀具底部外形 h(r) 分成若干环：每一环 [r_k-1, r_k] 用“半径 r_k + 径向余量 + √2·h 的圆盘最大值 − h(max(r_k-1 − √2·h, 0))”，
    取各环最大。一格里任何一点放刀，碰到的零件点所在格子离格心都不超过 半径 + √2·h，用的 h(·) 又取小了，所以只会偏高（多留料）。
    环的个数按“相邻两环高度差不超过 tol（缺省 h）”取，最多 24 环。
    """
    R, prof = tool_profile(spec)
    h = g.h
    tol = h if tol is None else float(tol)
    m = math.sqrt(2.0) * h
    rs = [0.0]
    r = 0.0
    while r < R - 1e-12:                          # 按高度差 ≤ tol 取环
        lo, hi = r, R
        if prof(R) - prof(r) > tol:
            for _ in range(40):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if prof(mid) - prof(r) <= tol else (lo, mid)
            r = max(lo, r + h)
        else:
            r = R
        rs.append(min(r, R))
        if len(rs) > 25:
            rs[-1] = R
            break
    best = np.full_like(top, -np.inf)
    for k in range(1, len(rs)):
        drop = prof(max(rs[k - 1] - m, 0.0)) if k > 1 else 0.0
        cand = _disc_max(top, (rs[k] + radial + m) / h) - drop
        np.maximum(best, cand, out=best)
    return best + axial


def holder_map(top: np.ndarray, g: Grid, parts) -> np.ndarray:
    """刀杆、刀柄避让（ADR-0262，Fusion 的 Use Shaft / Use Holder）：parts = [(离刀尖的起高, 半径, 间隙)]，
    刀尖在每格最低只能到“这一段圆柱半径 + 间隙以内零件最高点 − 起高”。各段取最大。圆柱从起高一直往上算（偏保守）"""
    m = math.sqrt(2.0) * g.h
    out = np.full_like(top, -np.inf)
    for z0, r, clr in parts:
        np.maximum(out, _disc_max(top, (float(r) + float(clr) + m) / g.h, coarse=True) - float(z0), out=out)
    return out


# ---------------------------------------------------------------- 3 分层
def flat_heights(tri, cos_tol: float = math.cos(math.radians(0.5)), min_area: float = 1.0) -> list[float]:
    """零件上朝上的平面所在高度（面积合计不小于 min_area mm²）"""
    tri = np.asarray(tri, float)
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(n, axis=1)
    ok = (ln > 1e-12) & (n[:, 2] > cos_tol * ln)
    zs = np.round(tri[ok, :, 2].mean(1), 4)
    area = ln[ok] / 2
    out = {}
    for z, a in zip(zs, area, strict=True):
        out[float(z)] = out.get(float(z), 0.0) + float(a)
    return sorted(z for z, a in out.items() if a >= min_area)


def levels(z_top: float, z_bottom: float, stepdown: float, *, flats=(), axial: float = 0.0, fine: float | None = None) -> list[float]:
    """从上往下的加工高度。最大层深 stepdown 等分（每层不超过 stepdown）；平面高度 + 轴向余量加进去；
    fine 给了就在每两层之间按 fine 补细分层（Fusion 的 Fine Stepdown）。"""
    if stepdown <= 0:
        raise ValueError("层深要大于 0")
    if z_bottom >= z_top:
        return []
    n = math.ceil((z_top - z_bottom) / stepdown - 1e-9)
    zs = {round(z_top - (z_top - z_bottom) * (i + 1) / n, 6) for i in range(n)}
    if fine and fine > 0:
        for i in range(n):
            a = z_top - (z_top - z_bottom) * i / n
            b = z_top - (z_top - z_bottom) * (i + 1) / n
            k = math.ceil((a - b) / fine - 1e-9)
            zs |= {round(a - (a - b) * q / k, 6) for q in range(1, k)}
    for f in flats:
        z = f + axial
        if z_bottom - 1e-9 <= z < z_top - 1e-9:
            zs.add(round(z, 6))
    return sorted(zs, reverse=True)


def level_order(z_top: float, z_bottom: float, stepdown: float, *, flats=(), axial: float = 0.0,
                fine: float | None = None) -> list[dict]:
    """加工顺序（ADR-0262）：主层（最大层深等分 + 平面）从上往下，每切完一个主层，再补它与上一主层之间的细分层（从上往下），
    细分层只铣台阶（Fusion 的 Fine Stepdown：主层先切到底，细分层只去掉两层之间留在斜面上的台阶）。
    → [{"z", "main": 是不是主层, "above": 这一层上面的料顶（螺旋下刀从这里起）, "below": 细分层下面那个主层}]"""
    mains = levels(z_top, z_bottom, stepdown, flats=flats, axial=axial)
    out = []
    prev = z_top
    for zb in mains:
        out.append({"z": zb, "main": True, "above": prev, "below": None})
        if fine and fine > 0 and prev - zb > fine + 1e-9:
            k = math.ceil((prev - zb) / fine - 1e-9)
            above = prev
            for q in range(1, k):
                z = round(prev - (prev - zb) * q / k, 6)
                out.append({"z": z, "main": False, "above": above, "below": zb})
                above = z
        prev = zb
    return out


# ---------------------------------------------------------------- 4 每层区域 → 多边形
def open_holes(mask: np.ndarray, w: int = 3) -> np.ndarray:
    """有料的格子里被料围住的空处（洞）各开一条宽 w 格的缝，沿 +x 通到网格边上（ADR-0262）：
    FreeCAD Adaptive2d 只认料多边形的外圈，不认洞；开了缝，洞和外面连成一片，就当成已经铣空的地方。
    缝上的料（w 格宽）不算料，刀经过旁边时照样切掉"""
    from scipy import ndimage

    m = mask.copy()
    lab, n = ndimage.label(~m)
    if n <= 1:
        return m
    edge = set(np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]])).tolist())
    for k in range(1, n + 1):
        if k in edge:
            continue
        ii, jj = np.nonzero(lab == k)
        c = int(np.argmax(ii))                     # 洞里 x 最大的那一格，往 +x 开缝
        i0, j0 = int(ii[c]), int(jj[c])
        m[i0:, max(0, j0 - w // 2):j0 + w - w // 2] = False
    return m


def level_mask(cl: np.ndarray, z: float) -> np.ndarray:
    """刀尖能下到 z 的格子"""
    return cl <= z + 1e-9


def _loops(mask: np.ndarray):
    """True 格子的并集的边界：每条有向边“左手是 True”，连成闭合环（格点坐标）。两环在一个角点相接时按左转优先拆开。"""
    nx, ny = mask.shape
    P = np.zeros((nx + 2, ny + 2), bool)
    P[1:-1, 1:-1] = mask
    edges: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def add(a, b):
        edges.setdefault(a, []).append(b)

    d = P[1:, 1:-1] & ~P[:-1, 1:-1]               # 左边空、右边有：x 方向的边界竖线，向下走（−y）让 True 在左手
    for i, j in zip(*np.nonzero(d), strict=True):
        add((i, j + 1), (i, j))
    d = ~P[1:, 1:-1] & P[:-1, 1:-1]
    for i, j in zip(*np.nonzero(d), strict=True):
        add((i, j), (i, j + 1))
    d = P[1:-1, 1:] & ~P[1:-1, :-1]               # 下边空、上边有：向 +x 走
    for i, j in zip(*np.nonzero(d), strict=True):
        add((i, j), (i + 1, j))
    d = ~P[1:-1, 1:] & P[1:-1, :-1]
    for i, j in zip(*np.nonzero(d), strict=True):
        add((i + 1, j), (i, j))
    loops = []
    while edges:
        start = next(iter(edges))
        loop = [start]
        prev = None
        cur = start
        while True:
            outs = edges[cur]
            if len(outs) == 1:
                nxt = outs.pop()
            else:                                 # 角点相接：左转优先
                dx0, dy0 = (cur[0] - prev[0], cur[1] - prev[1]) if prev else (1, 0)
                left = (-dy0, dx0)
                nxt = min(outs, key=lambda q: 0 if (q[0] - cur[0], q[1] - cur[1]) == left else 1)
                outs.remove(nxt)
            if not outs:
                del edges[cur]
            prev, cur = cur, nxt
            if cur == start:
                break
            loop.append(cur)
        loops.append(loop)
    return loops


def _simplify(pts: np.ndarray, eps: float) -> np.ndarray:
    """闭合多边形的 Douglas–Peucker 化简（偏差不超过 eps）"""
    n = len(pts)
    if n <= 4:
        return pts
    far = int(np.argmax(np.linalg.norm(pts - pts[0], axis=1)))

    def dp(a: np.ndarray) -> list[int]:
        keep = [0, len(a) - 1]
        stack = [(0, len(a) - 1)]
        while stack:
            i, j = stack.pop()
            if j <= i + 1:
                continue
            p, q = a[i], a[j]
            v = q - p
            L = float(np.hypot(*v))
            seg = a[i + 1:j] - p
            dist = np.abs(v[0] * seg[:, 1] - v[1] * seg[:, 0]) / L if L > 1e-12 else np.linalg.norm(seg, axis=1)
            k = int(np.argmax(dist))
            if dist[k] > eps:
                keep.append(i + 1 + k)
                stack += [(i, i + 1 + k), (i + 1 + k, j)]
        return sorted(set(keep))

    a = np.vstack([pts[:far + 1]])
    b = np.vstack([pts[far:], pts[:1]])
    ka = dp(a)
    kb = dp(b)
    out = [a[k] for k in ka[:-1]] + [b[k] for k in kb[:-1]]
    return np.array(out)


def polygons(mask: np.ndarray, g: Grid, eps: float | None = None) -> list[np.ndarray]:
    """格子并集的边界多边形（世界坐标，(n, 2)），外圈逆时针、孔顺时针；按 eps（缺省 h/2）化简"""
    eps = g.h / 2 if eps is None else eps
    out = []
    for lp in _loops(mask):
        p = np.array(lp, float) * g.h + np.array([g.x0, g.y0])
        p = _simplify(p, eps)
        if len(p) >= 3 and abs(signed_area(p)) > 1e-9:
            out.append(p)
    return out


# 墙边余量准到 ±tol（ADR-0291）：刀位图本身多留 √2·h；区域照旧膨胀 R − h（刀心离刀尖能到的格子边 h，Adaptive2d 偶尔越出区域一点，
# 收 h/2 时曲面上自查报过切 0.007 mm）；区域多边形化简偏差 h/8（原来 h/2）；Adaptive2d 公差照旧 0.1（改小到 h/2 时同一输入刀路每次不同，
# 0.1 时坑形件连算 4 次逐点相同），它贴边时多留约 0.03。格子 h = tol / 3.6：√2·h + 1.5 h + h/8 ≈ 0.84 tol，留 0.16 tol 给 Adaptive2d。
# 原来 h = tol/√2：方腔墙边实留 0.675（余量 0.3 + tol 0.2 多 0.175），残料开粗参考刀按“到余量”算、和实际差这一条。
# 细格子是原来的 6.5 倍格数：超过 FINE_MAX_CELLS 的大件照旧用原来的格子（内存、用时不涨），程序里注明墙边可能多留多少
GRID_DIV = 3.6
REGION_MARGIN = 1.0           # × h（细格子）
REGION_EPS = 0.125            # × h（细格子）
FINE_MAX_CELLS = 5_000_000
COARSE_DIV = math.sqrt(2.0)   # 原来的格子 h = tol/√2、区域收 h、化简 h/2、Adaptive2d 公差 0.1


def grid_h(tol: float, lo, hi, R: float, radial: float) -> tuple[float, bool]:
    """格子大小与是否细格子（ADR-0291）"""
    h = tol / GRID_DIV
    pad = 2 * R + radial + 3 * h
    n = ((float(hi[0]) - float(lo[0]) + 2 * pad) / h) * ((float(hi[1]) - float(lo[1]) + 2 * pad) / h)
    if n <= FINE_MAX_CELLS:
        return h, True
    return tol / COARSE_DIV, False


def coarse_extra(g: Grid) -> float:
    """原来格子的墙边最多多留：√2·h + 1.5 h + h/2（刀位图、区域收 h 加格边、化简）"""
    return (math.sqrt(2.0) + 2.0) * g.h


def adaptive_tol(g: Grid, fine: bool = True) -> float:
    """Adaptive2d 的公差（ADR-0291）：照旧 0.1（改小后同一输入刀路每次不同）"""
    return 0.1


def region_polys(reach: np.ndarray, g: Grid, R: float, main: bool, fine: bool = True, extra: float = 0.0) -> list[np.ndarray]:
    """刀扫过的范围（交给 Adaptive2d 内侧清料，它再收回一个刀具半径）：主层膨胀 R − h，细分层照旧 R − 2h（ADR-0262）；
    extra：再收这么多（这一层 Adaptive2d 越出区域、自查有过切时重算用，ADR-0291）"""
    eps = REGION_EPS * g.h if fine else None
    r = R - (2 * g.h if not main else (REGION_MARGIN * g.h if fine else g.h)) - extra
    return polygons(dilate(reach, g, r), g, eps=eps)


def air_entries(results, reach: np.ndarray, stock: np.ndarray, g: Grid, R: float) -> None:
    """要在料上螺旋下刀的区域：旁边有空处就从空处下（results 里记 "AirEntry"：下刀点 x, y，开始碰料的点 x, y），level_moves 从那里横着进料、走一圈铣出螺旋那么大的
    地方。FreeCAD 26.3 残料角落找不到切入点时改成在料上螺旋下刀，每次十几秒，残料清角大半时间花在下刀上。
    空处 = 刀心能到、刀底下整个没料；到螺旋中心的直线上刀心都要在能到的范围里。找不到就照旧螺旋。"""
    from scipy.ndimage import distance_transform_edt

    todo = [r for r in results if math.dist(r["HelixCenterPoint"], r["StartPoint"]) > 0.01]
    if not todo or not stock.any():
        return
    free = reach & (distance_transform_edt(~stock) * g.h > R + 2 * g.h)
    I, J = np.nonzero(free)
    if not len(I):
        return
    X, Y = g.x0 + (I + 0.5) * g.h, g.y0 + (J + 0.5) * g.h
    for reg in todo:
        cx, cy = reg["HelixCenterPoint"]
        dist = np.hypot(X - cx, Y - cy)
        for k in np.argsort(dist)[:2000:100]:
            if dist[k] > 6 * R:                                    # 太远了，横着进料不比螺旋快
                break
            t = np.linspace(0, 1, max(2, math.ceil(dist[k] / g.h) + 1))
            i = np.floor((X[k] + t * (cx - X[k]) - g.x0) / g.h).astype(int)
            j = np.floor((Y[k] + t * (cy - Y[k]) - g.y0) / g.h).astype(int)
            if reach[i, j].all():
                m = int(np.argmin(free[i, j])) if not free[i, j].all() else len(t)      # 直线上头 m 点刀下没有料
                e = t[max(m - 1, 0)]
                reg["AirEntry"] = (float(X[k]), float(Y[k]), float(X[k] + e * (cx - X[k])), float(Y[k] + e * (cy - Y[k])))
                break


def signed_area(p: np.ndarray) -> float:
    x, y = p[:, 0], p[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y))


# ---------------------------------------------------------------- 5 残料
def stock_top_after(ops, g: Grid, top0: np.ndarray) -> np.ndarray:
    """前面工序（刀轴竖直）走完后每格还剩的料顶（上界：只会多算料，残料开粗宁可多走空刀也不漏铣）。
    ops：[(刀具 spec, 动作表)]，动作是中间格式（rapid / feed 带 x、y、z；drill 带 x、y、z）。
    走刀按 h 取样，每个取样点把“半径缩小 h 的刀”底面以下的料去掉——取样点之间多留的料都在缩小的那 h 里。"""
    top = top0.copy()
    h = g.h
    for spec, moves in ops:
        try:
            R, prof = tool_profile(spec)
        except ValueError:                                  # 钻头、丝锥等：按刀具直径的平底算（钻尖下面的料不算去掉）
            R, prof = float(spec["d"]) / 2, (lambda r: 0.0)
        Rs = R - h
        if Rs <= 0:
            continue
        nr = math.ceil(Rs / h)
        di, dj = np.meshgrid(np.arange(-nr, nr + 1), np.arange(-nr, nr + 1), indexing="ij")
        rr = np.hypot(di, dj) * h
        ok = rr <= Rs
        di, dj = di[ok], dj[ok]
        drop = np.array([prof(min(r + h, R)) for r in rr[ok]])
        pts = []
        pos = None
        for mv in moves:
            if mv.get("t") in ("rapid", "feed") and mv.get("z") is not None:
                q = np.array([mv["x"], mv["y"], mv["z"]], float)
                if pos is not None:
                    n = max(1, math.ceil(np.linalg.norm(q[:2] - pos[:2]) / h))
                    s = np.linspace(0, 1, n + 1)[1:]
                    pts.append(pos + s[:, None] * (q - pos))
                else:
                    pts.append(q[None])
                pos = q
            elif mv.get("t") == "drill" and mv.get("cycle") != "back_bore":   # 背镗去的是底面的料，从上往下看不到（ADR-0293）
                pts.append(np.array([[mv["x"], mv["y"], mv["z"]]], float))
        if not pts:
            continue
        P = np.concatenate(pts)
        ci = np.floor((P[:, 0] - g.x0) / h).astype(np.int64)
        cj = np.floor((P[:, 1] - g.y0) / h).astype(np.int64)
        # 同一格里的取样点只留最低的（脚印相同、Z 低的盖住高的，结果不变）；再按块算，免得“取样点 × 脚印格”一次铺开
        # （型腔零件 50 万点 × Ø20 刀 6 万格要 229 GB，残料开粗起草时内存不够，12-05 查出）
        o = np.lexsort((P[:, 2], cj, ci))
        first = np.ones(len(o), bool)
        first[1:] = (ci[o][1:] != ci[o][:-1]) | (cj[o][1:] != cj[o][:-1])
        sel = o[first]
        ci, cj, pz = ci[sel], cj[sel], P[sel, 2]
        step = max(1, 4_000_000 // max(1, len(di)))
        for a in range(0, len(ci), step):
            b = a + step
            I = ci[a:b, None] + di[None]
            J = cj[a:b, None] + dj[None]
            Z = pz[a:b, None] + drop[None]
            m = (I >= 0) & (I < g.nx) & (J >= 0) & (J < g.ny)
            np.minimum.at(top, (I[m], J[m]), Z[m])
    return top


def ref_stock_top(cl_ref: np.ndarray, g: Grid, spec: dict, tol: float | None = None) -> np.ndarray:
    """参考刀把零件开粗到位后每格的料顶上界（ADR-0266，Fusion 2D 残料的 Tool Diameter / Corner Radius）。
    cl_ref：参考刀刀尖在每格最低能放多高（cutter_map，同本工序的余量）。参考刀在格心 p 放到 cl_ref(p)，离它 |d| 处的料顶
    不高于 cl_ref(p) + 外形(|d|)。按外形分环：第 k 环外半径 r_k，取“格心距离 r_k 以内 cl_ref 的最小值 + 外形(r_k)”，各环取最小。
    cl_ref 对格子里任何一点放刀都成立（cutter_map），刀放在格 p 里与“格 x 里那一点”同样的偏移处，两点距离就是格心距离，
    所以这一格里每一点的料顶都不超过它；外形取环的外半径，只会算高（多留料）"""
    R, prof = tool_profile(spec)
    h = g.h
    tol = h if tol is None else float(tol)
    rs = [0.0]
    r = 0.0
    while r < R - 1e-12 and len(rs) < 25:          # 相邻两环外形高差不超过 tol，最多 24 环
        nxt = R
        if prof(R) - prof(r) > tol:
            lo, hi = r, R
            for _ in range(40):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if prof(mid) - prof(r) <= tol else (lo, mid)
            nxt = max(lo, r + h)
        r = min(nxt, R)
        rs.append(r)
    out = cl_ref.copy()
    neg = -cl_ref
    for rk in rs[1:]:
        rad = rk / h
        if rad < 1:
            continue
        np.minimum(out, -_disc_max(neg, rad) + prof(rk), out=out)
    return out


def rest_mask(stock_top: np.ndarray, cl: np.ndarray, z: float, ignore: float) -> np.ndarray:
    """这一层要铣的残料：刀尖能下到 z、这一格的料顶高于 z，且料比刀尖能到的最低处厚出 ignore 以上"""
    return (cl <= z + 1e-9) & (stock_top > z + 1e-9) & (stock_top - np.maximum(cl, z) > ignore)


def dilate(mask: np.ndarray, g: Grid, r: float) -> np.ndarray:
    """格子并集按半径 r 膨胀（格心距离）"""
    if r <= 0 or not mask.any():
        return mask.copy()
    from scipy.ndimage import distance_transform_edt

    # 到最近一个格子的格心距离（欧氏距离变换，与原来逐行滑动最大同一判据，快几十倍；ADR-0291 格子变细后这里是大头）
    return distance_transform_edt(~mask) <= r / g.h + 1e-9


BOUNDARY_MODES = ("none", "box", "silhouette", "curves")
CONTAINS = ("center", "inside", "outside")
ORDERS = ("depth", "area")


def boundary_allow(top: np.ndarray, g: Grid, b: dict, R: float) -> np.ndarray:
    """三维开粗的加工边界（ADR-0273）：每格“刀心能不能放在这里”。b 同三维精加工的 spec["boundary"]（ADR-0268）：
    mode none / box / silhouette / curves、polys、contain center / inside / outside、offset_mm、avoid_polys、avoid_clear_mm。
    门槛与 ADR-0268 相同：刀心到边界的有符号距离（里面为正）≥ −偏置（刀心在边界上）/ R + 偏置（刀在里）/ −R − 偏置（刀在外）；
    避让区域整把刀不进：到避让区域的有符号距离 ≤ −(R + 避让间隙)。"""
    from analysis.cam.boundary import poly_sd

    mode = str(b.get("mode") or "none")
    contain = str(b.get("contain") or "center")
    if mode not in BOUNDARY_MODES:
        raise ValueError(f"没有这种加工边界：{mode}")
    if contain not in CONTAINS:
        raise ValueError(f"没有这种刀具位置：{contain}")
    off = float(b.get("offset_mm") or 0.0)
    clear = float(b.get("avoid_clear_mm") or 0.0)
    if clear < 0:
        raise ValueError("避让间隙不能是负的")
    xs, ys = g.centers()
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    xy = np.column_stack([X.ravel(), Y.ravel()])
    ok = np.ones(top.shape, bool)
    if mode != "none":
        t = {"center": -off, "inside": R + off, "outside": -R - off}[contain]
        if mode == "silhouette":
            from scipy.ndimage import distance_transform_edt

            part = top > NO_PART
            sd = np.where(part, distance_transform_edt(part), -distance_transform_edt(~part)) * g.h
        else:
            if mode == "box":
                part = top > NO_PART
                if not part.any():
                    raise ValueError("零件外形框：网格上没有零件")
                ii, jj = np.nonzero(part)
                x0, x1 = xs[ii.min()] - g.h / 2, xs[ii.max()] + g.h / 2
                y0, y1 = ys[jj.min()] - g.h / 2, ys[jj.max()] + g.h / 2
                polys = [np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], float)]
            else:
                polys = [np.asarray(p, float) for p in b.get("polys") or []]
                if not polys:
                    raise ValueError("加工边界选了草图，但没有封闭的线")
            sd = poly_sd(polys, xy).reshape(top.shape)
        ok &= sd >= t - 1e-12
    av = [np.asarray(p, float) for p in b.get("avoid_polys") or []]
    if av:
        ok &= poly_sd(av, xy).reshape(top.shape) <= -(R + clear) + 1e-12
    return ok


def _label(mask: np.ndarray):
    from scipy.ndimage import label

    lab, n = label(mask, structure=np.ones((3, 3), int))
    return lab, n


def area_order(levels: list[dict], g: Grid, R: float) -> list[dict]:
    """按区域排序（ADR-0273，Fusion Order by Area）：每层要铣的格子（刀扫过的范围）分连通块，每块接到前一项里与它重叠最多的块底下，
    先序遍历：上面整块铣完、往下分成几个型腔时一个型腔铣到底再去下一个。前一项没有重叠的往更前面找，都没有就是根。
    每块各出一个层（reach / stock 只留块里的格子，region 只取这块）。"""
    nodes = []                                     # (层序号, 块掩码, 父节点序号)
    groups: list[list[int]] = []
    for k, L in enumerate(levels):
        m = dilate(L["reach"], g, R)
        lab, n = _label(m)
        ids = []
        for c in range(1, n + 1):
            blk = lab == c
            parent = -1
            for grp in reversed(groups):
                best, ov = -1, 0
                for q in grp:
                    s = int((nodes[q][1] & blk).sum())
                    if s > ov:
                        best, ov = q, s
                if best >= 0:
                    parent = best
                    break
            nodes.append((k, blk, parent))
            ids.append(len(nodes) - 1)
        groups.append(ids)
    kids: dict[int, list[int]] = {}
    roots = []
    for q, (_k, _b, p) in enumerate(nodes):
        (kids.setdefault(p, []) if p >= 0 else roots).append(q)
    order: list[int] = []
    stack = list(reversed(roots))
    while stack:
        q = stack.pop()
        order.append(q)
        stack.extend(reversed(kids.get(q, [])))
    out = []
    for q in order:
        k, blk, _p = nodes[q]
        L = levels[k]
        reach = L["reach"] & blk
        if not reach.any():
            continue
        out.append({**L, "reach": reach, "to_cut": L["to_cut"] & blk, "block": blk,
                    "region": region_polys(reach, g, R, L["main"], L.get("fine", True))})
    return out


def plan(tri, stock_lo, stock_hi, spec: dict, *, stepdown: float, radial: float = 0.3, axial: float | None = None,
         tol: float = 0.1, fine: float | None = None, flat_detect: bool = True, rest_ops=None, ignore: float | None = None,
         z_bottom: float | None = None, stock_top=None, parts=None, ref_tool: dict | None = None,
         boundary: dict | None = None, order: str = "depth", stock_model=None) -> dict:
    """三维开粗（rest_ops=None）或残料开粗（rest_ops=前面工序 [(刀具 spec, 动作表)]）的分层计划：
    {"grid", "cl", "levels": [{"z", "reach": 格子, "stock": 格子, "to_cut": 这一层要铣掉的格子, "region": [多边形], "stock_poly": [多边形]}]}。
    region 是“刀扫过的范围”（刀尖能到的格子膨胀一个刀具半径，交给 Adaptive2d 做内侧清料时它再收回一个半径），
    stock_poly 是这一层有料的地方。格子大小 h = tol / 3.6：格子、区域化简带来的多留料不超过 tol（ADR-0291；格数超过 FINE_MAX_CELLS 的大件
    照旧 h = tol/√2，墙边最多多留 coarse_extra）。
    stock_top：料顶函数 fn(Grid) → 每格料顶（ADR-0258：斜放毛坯、跨方向工序之后的料，rest5x.top_fn）；给了就按料顶判有没有料，
    同残料开粗（rest_ops 照样再从上面减）。
    ref_tool：残料来源 = 参考刀（ADR-0266，刀具外形 spec）：料顶再与“参考刀同余量开粗到位”的料顶取小。
    stock_model：毛坯模型的料顶函数 fn(Grid)（ADR-0337）：整块料（不按残料的办法），每层只在料顶高于这一层的格子有料，模型外面是空气。"""
    axial = radial if axial is None else axial
    ignore = axial if ignore is None else ignore
    tri = np.asarray(tri, float)
    R = float(spec["d"]) / 2
    h, fine_grid = grid_h(tol, stock_lo, stock_hi, R, radial)
    g = Grid.cover(stock_lo, stock_hi, h, pad=2 * R + radial + 3 * h)
    top = top_map(tri, g)
    cl = cutter_map(top, g, spec, radial, axial, tol=tol)
    zb = float(stock_lo[2]) if z_bottom is None else float(z_bottom)
    if stock_model is not None and z_bottom is None:   # 毛坯模型（ADR-0337）：墙外的料也铣，最低铣到零件底面（同外轮廓，ADR-0284），零件底下的料翻面再铣
        zb = max(zb, float(tri[..., 2].min()))
    cl = np.maximum(cl, zb)
    blocked = {"cells": 0, "max_mm": 0.0}
    if parts:                                       # 刀杆、刀柄避让（ADR-0262）：刀尖最低高度再取刀杆、刀柄允许的
        cl2 = np.maximum(cl, holder_map(top, g, parts))
        xs0, ys0 = g.centers()
        ins = ((xs0[:, None] >= stock_lo[0]) & (xs0[:, None] <= stock_hi[0]) & (ys0[None, :] >= stock_lo[1]) & (ys0[None, :] <= stock_hi[1])
               & (cl < float(stock_hi[2])))
        diff = np.where(ins, cl2 - cl, 0.0)
        bad = diff > tol
        blocked = {"cells": int(bad.sum()), "max_mm": float(diff.max(initial=0.0)) if bad.any() else 0.0,
                   "area_mm2": float(bad.sum()) * g.h * g.h}
        cl = cl2
    if order not in ORDERS:
        raise ValueError(f"没有这种排序：{order}")
    allow = boundary_allow(top, g, boundary, R) if boundary else None     # 加工边界（ADR-0273）：刀心能放的格子
    flats = flat_heights(tri) if flat_detect else ()
    lv_order = level_order(float(stock_hi[2]), zb, stepdown, flats=flats, axial=axial, fine=fine)
    zs = [L["z"] for L in lv_order]
    xs, ys = g.centers()
    in_stock = ((xs[:, None] >= stock_lo[0]) & (xs[:, None] <= stock_hi[0])
                & (ys[None, :] >= stock_lo[1]) & (ys[None, :] <= stock_hi[1]))
    smt = stock_model(g) if stock_model is not None else None
    st = None
    cl_link = cl
    if rest_ops or stock_top is not None or ref_tool:
        st = stock_top(g) if stock_top is not None else np.where(in_stock, float(stock_hi[2]), -np.inf)
        if rest_ops:
            st = stock_top_after(rest_ops, g, st)
        if ref_tool:                                        # 参考刀（ADR-0266）：同本工序余量，处处到底
            cl_ref = np.maximum(cutter_map(top, g, ref_tool, radial, axial, tol=tol), zb)
            st = np.minimum(st, ref_stock_top(cl_ref, g, ref_tool, tol=tol))
        # 残料按“这把刀放在这格会碰到的料”判（ADR-0183）：刀心正下方没料、刀身旁边有料（大刀在竖角里留的月牙、墙根的一条）也算，
        # 这样上面各层就把它一层层铣掉；原来只看刀心下方，上面各层跳过，到下面一层侧刃一次刮 12 mm。刀径收一个 tol，墙上同样余量的一层不算
        # 再收 2√2·h（ADR-0266）：前面工序的料顶按“刀径收一格”算、刀位图按“刀径加 √2 格”算，两头都偏保守，墙上同样余量的一层
        # 会多出半毫米左右被当成残料，方腔残料开粗沿四面墙每层都走一圈（用时是小刀整件开粗的 95 %）
        band = tol + 2 * math.sqrt(2.0) * g.h
        st = cutter_map(st, g, spec, -band, 0.0, tol=tol)
        # 墙上比本工序余量厚不到 band 的那层前面工序留下的料不铣（上一行），可它还在：已清区域里抬 lift 的连接要按
        # “零件胖 band”判，靠墙的连接回安全高度，不然快移擦着这层料走（ADR-0291，碗形件整机仿真快移切进 0.5 mm）
        cl_link = np.maximum(cutter_map(top, g, spec, radial + band, axial + band, tol=tol), cl)
    out = []
    swept: dict = {}                                       # 主层刀扫过的范围（细分层按它扣掉已铣到更低的地方）
    for kz, z in enumerate(zs):
        _PG.tick(kz, len(zs))                          # 进度、中断（ADR-0235）
        reach = level_mask(cl, z)
        if allow is not None:
            reach &= allow
        have = (in_stock if smt is None else in_stock & (smt > z + 1e-9)) if st is None else rest_mask(st, cl, z, ignore)
        info = lv_order[kz]
        if not info["main"]:                                # 细分层只铣台阶：下面那个主层刀扫过的地方已经铣到更低（ADR-0262）
            if info["below"] not in swept:
                swept[info["below"]] = dilate(level_mask(cl, info["below"]), g, max(R - 2 * g.h, 0.0))
            have = have & ~swept[info["below"]]
        side = not info["main"] or (smt is not None and st is None)   # 毛坯模型（ADR-0337）：墙边一圈薄料刀心够不着、侧刃够得着，也算这层有料
        if not ((dilate(reach, g, R - g.h) if side else reach) & have).any():   # 细分层：刀心在斜面带外、料在刀扫过的范围里
            continue
        raw = reach & have
        sp, ctr, left = have, reach, have                    # left：实际还有料的格子（残料时 have 下面要放大一圈，不能拿来找空处）
        if st is not None:
            # 残料：刀心只放在“碰得到残料的刀心”两个刀具半径以内（ADR-0266）。原来刀心区域是整层，料多边形是残料膨胀一个刀具半径——
            # 残料多是一圈台阶，料多边形中间有洞，Adaptive2d 不认料多边形的洞（ADR-0262），把洞里已铣空的地方整片再铣一遍：
            # 碗形型腔残料开粗用了小刀整件开粗 92 % 的时间。刀心区域多边形的洞它是认的。只放宽一个半径时，窄处 Adaptive2d 找不到
            # 下刀处、整片不铣（碗形漏 2.3 mm、方腔竖角整角漏掉），两个半径不漏
            ctr = reach & dilate(raw, g, 2 * R)
            have = sp = dilate(have, g, R)
        elif not info["main"]:                              # 细分层：Adaptive2d 不认料多边形里的洞（洞会当成有料，整层再走一遍），
            sp = open_holes(have)                           # 从每个洞开一条缝通到外面，洞就成了“已铣空”的地方（ADR-0262）
            # 刀心区域不收窄：收到“离台阶料一个刀具半径以内”时有的细分层 Adaptive2d 找不到下刀处、整层不出（实测漏 0.88 mm）
        out.append({"z": z, "reach": ctr, "stock": have, "left": left, "to_cut": raw, "main": info["main"], "above": info["above"],
                    "region": region_polys(ctr, g, R, info["main"], fine_grid), "stock_poly": polygons(sp, g), "fine": fine_grid})
    if order == "area":
        out = area_order(out, g, R)
    return {"grid": g, "cl": cl, "cl_link": cl_link, "levels": out, "blocked": blocked, "fine": fine_grid}


# ---------------------------------------------------------------- 6 每层 Adaptive2d 结果 → 动作表
CUT, LINK_CLEAR, LINK_NOT_CLEAR = 0, 1, 2          # libarea AdaptiveMotionType 的取值


def _seg_below(cl, g, a, b, z: float, tol: float = 1e-6) -> bool:
    """XY 线段 a→b 在高度 z 走，途中有没有格子的刀尖最低高度高于 z（会碰到零件）"""
    n = max(1, math.ceil(math.hypot(b[0] - a[0], b[1] - a[1]) / g.h))
    s = np.linspace(0, 1, n + 1)
    x = a[0] + s * (b[0] - a[0])
    y = a[1] + s * (b[1] - a[1])
    i = np.clip(np.floor((x - g.x0) / g.h).astype(int), 0, g.nx - 1)
    j = np.clip(np.floor((y - g.y0) / g.h).astype(int), 0, g.ny - 1)
    return bool((cl[i, j] - z > tol).any())


RAMPS = ("helix", "plunge", "predrill")


def merge_holes(pts, z_top: float) -> list[tuple[float, float, float]]:
    """预钻孔点（ADR-0298）：同一 XY（取到 0.001 mm）只留最深的一个；不低于毛坯顶 z_top 的（下面没料）不要，按出现先后排"""
    d: dict = {}
    for x, y, z in pts:
        if z >= z_top - 1e-6:
            continue
        k = (round(x, 3), round(y, 3))
        if k not in d or z < d[k][2]:
            d[k] = (x, y, z) if k not in d else (d[k][0], d[k][1], z)
    return list(d.values())


def level_moves(results, z: float, z_above: float, *, safe: float, lift: float = 0.5, helix_deg: float = 2.0,
                f: float, f_plunge: float, cl=None, grid=None, ramp: str = "helix", ramp_clear: float = 0.5,
                holes: list | None = None) -> list[dict]:
    """一层的 Adaptive2d 结果（[{"HelixCenterPoint", "StartPoint", "AdaptivePaths": [(运动类型, [(x, y), …])]}]）
    → 中间格式动作。每个区域：快移到安全高度 → 螺旋下刀（从上一层高度 + 0.5 mm 起，螺旋角 helix_deg，与 Fusion 的
    Ramping Angle 同义）→ 切削；已清区域内的连接抬 lift，跨未清区域的连接回安全高度。
    给了刀尖最低高度图 cl（和格子 grid）时，抬 lift 的连接途中会碰到零件（残料开粗绕过凸台时常见）就改回安全高度（ADR-0182）。
    ramp（ADR-0273）：helix 螺旋下刀 / plunge 在起点直插；ramp_clear：从上一层上方多高开始下刀（Fusion Ramp Clearance Height）。
    ramp = predrill（ADR-0298）：同 plunge 在起点直插，并把下刀点 (x, y, z) 追加到 holes（给了的话）。"""
    if ramp not in RAMPS:
        raise ValueError(f"没有这种下刀方式：{ramp}")
    out: list[dict] = []
    for reg in results:
        c = reg["HelixCenterPoint"]
        s = reg["StartPoint"]
        r = math.hypot(s[0] - c[0], s[1] - c[1])
        z0 = z_above + ramp_clear
        air = reg.get("AirEntry") if ramp == "helix" else None
        if air:                                          # 空处按切削进给下刀、横移，碰料起慢速进到螺旋中心，走一圈（air_entries）
            a0 = math.atan2(s[1] - c[1], s[0] - c[0])
            out += [{"t": "rapid", "x": air[0], "y": air[1], "z": safe}, {"t": "rapid", "x": air[0], "y": air[1], "z": z0},
                    {"t": "feed", "x": air[0], "y": air[1], "z": z, "f": f, "entry": True},       # entry：刀路显示算下刀（ADR-0372）
                    {"t": "feed", "x": air[2], "y": air[3], "z": z, "f": f, "entry": True},
                    {"t": "feed", "x": float(c[0]), "y": float(c[1]), "z": z, "f": f_plunge, "entry": True}]
            out += [{"t": "feed", "x": c[0] + r * math.cos(a0 + 2 * math.pi * k / 36), "y": c[1] + r * math.sin(a0 + 2 * math.pi * k / 36),
                     "z": z, "f": f_plunge, "entry": True} for k in range(36)]
            out.append({"t": "feed", "x": float(s[0]), "y": float(s[1]), "z": z, "f": f_plunge, "entry": True})
        else:
            out.append({"t": "rapid", "x": float(s[0]), "y": float(s[1]), "z": safe})
        if air:
            pass
        elif r > 0.01 and ramp == "helix":
            a0 = math.atan2(s[1] - c[1], s[0] - c[0])
            per_turn = 2 * math.pi * r * math.tan(math.radians(helix_deg))
            turns = max((z0 - z) / per_turn, 1e-9)
            n = max(8, math.ceil(turns * 36))
            total = turns * 2 * math.pi
            start = a0 - total
            out.append({"t": "rapid", "x": c[0] + r * math.cos(start), "y": c[1] + r * math.sin(start), "z": safe})
            out.append({"t": "rapid", "x": c[0] + r * math.cos(start), "y": c[1] + r * math.sin(start), "z": z0})
            for k in range(1, n + 1):
                a = start + total * k / n
                out.append({"t": "feed", "x": c[0] + r * math.cos(a), "y": c[1] + r * math.sin(a),
                            "z": z0 - (z0 - z) * k / n, "f": f_plunge, "entry": True})          # 螺旋下刀：显示算下刀（ADR-0372）
            out[-1].update({"x": float(s[0]), "y": float(s[1]), "z": z})
        else:
            out.append({"t": "rapid", "x": float(s[0]), "y": float(s[1]), "z": z0})
            out.append({"t": "feed", "x": float(s[0]), "y": float(s[1]), "z": z, "f": f_plunge})
            if ramp == "predrill" and holes is not None:
                holes.append((float(s[0]), float(s[1]), float(z)))
        cz = z
        for kind, pts in reg["AdaptivePaths"]:
            kind = int(kind)
            for p in pts:
                x, y = float(p[0]), float(p[1])
                if kind == CUT:
                    if cz != z:
                        out.append({"t": "feed", "x": out[-1]["x"], "y": out[-1]["y"], "z": z, "f": f_plunge})
                        cz = z
                    out.append({"t": "feed", "x": x, "y": y, "z": z, "f": f})
                else:
                    tz = z + lift if kind == LINK_CLEAR else safe
                    if tz != safe and cl is not None and _seg_below(cl, grid, (out[-1]["x"], out[-1]["y"]), (x, y), tz):
                        tz = safe
                    if cz != tz:
                        out.append({"t": "rapid", "x": out[-1]["x"], "y": out[-1]["y"], "z": tz})
                        cz = tz
                    out.append({"t": "rapid", "x": x, "y": y, "z": tz})
        out.append({"t": "rapid", "x": out[-1]["x"], "y": out[-1]["y"], "z": safe})
    return out


def corner_feed(moves: list[dict], f: float, *, max_deg: float = 10.0, dist: float = 2.0, f_red: float, chord: float = 0.2) -> list[dict]:
    """拐角降速（ADR-0273，Fusion Feed Optimization）：切削动作（进给 = f 的 feed）连成的每一段里，每个点前后各取不短于 chord 的弦，
    两弦方向夹角超过 max_deg 就是拐角；拐角之前沿路径 dist 以内（终点落在这段里的动作整段算）进给降到 f_red，拐过以后恢复。
    下刀等其它进给不动。返回新的动作表（不改原表）。"""
    out = [dict(m) for m in moves]
    n = len(out)
    cos_t = math.cos(math.radians(max_deg))
    k = 0
    while k < n:
        if not (out[k]["t"] == "feed" and out[k].get("f") == f):
            k += 1
            continue
        a = k
        while k < n and out[k]["t"] == "feed" and out[k].get("f") == f:
            k += 1
        b = k                                            # 切削段 out[a:b]，起点是 out[a-1] 的终点
        if a == 0 or "x" not in out[a - 1]:
            continue
        P = np.array([[out[i]["x"], out[i]["y"], out[i]["z"]] for i in range(a - 1, b)], float)
        seg = np.linalg.norm(np.diff(P, axis=0), axis=1)
        s = np.concatenate([[0.0], np.cumsum(seg)])
        corners = []
        for i in range(1, len(P) - 1):
            ib = np.searchsorted(s, s[i] - chord, side="right") - 1
            ia = np.searchsorted(s, s[i] + chord, side="left")
            if ib < 0 or ia >= len(P):
                continue
            u, v = P[i] - P[ib], P[ia] - P[i]
            nu, nv = np.linalg.norm(u), np.linalg.norm(v)
            if nu < 1e-12 or nv < 1e-12:
                continue
            cu = float(u @ v) / (nu * nv)
            if cu < cos_t:
                corners.append((s[i], cu))
        if not corners:
            continue
        cs = []                                          # 弦长以内连着的几个候选点是同一个拐角，取转得最急的那点
        for sc, cu in corners:
            if cs and sc - cs[-1][2] <= chord + 1e-9:
                if cu < cs[-1][1]:
                    cs[-1] = (sc, cu, sc)
                else:
                    cs[-1] = (cs[-1][0], cs[-1][1], sc)
            else:
                cs.append((sc, cu, sc))
        cs = np.array([c[0] for c in cs])
        for j in range(1, len(P)):                       # 动作 out[a + j - 1] 的终点是 P[j]
            ahead = cs[cs >= s[j] - 1e-9]
            if len(ahead) and ahead[0] - s[j] <= dist + 1e-9:
                out[a + j - 1]["f"] = f_red
    return out


def check_moves(moves, cl: np.ndarray, g: Grid, tol: float = 1e-6) -> list[str]:
    """走刀自查：每个切削、快移点（以及两点之间按 h 取样）所在格子的刀尖最低高度都不高于这一点的高度，否则就是过切或撞刀。
    返回问题列表（空 = 通过）。"""
    bad = []
    prev = None
    for mv in moves:
        if mv["t"] not in ("feed", "rapid"):
            continue
        q = np.array([mv["x"], mv["y"], mv["z"]], float)
        p = np.array(prev if prev is not None else q, float)
        n = max(1, math.ceil(np.linalg.norm(q[:2] - p[:2]) / g.h))
        s = np.linspace(0, 1, n + 1)
        P = p + s[:, None] * (q - p)
        i = np.clip(np.floor((P[:, 0] - g.x0) / g.h).astype(int), 0, g.nx - 1)
        j = np.clip(np.floor((P[:, 1] - g.y0) / g.h).astype(int), 0, g.ny - 1)
        over = cl[i, j] - P[:, 2]
        k = int(np.argmax(over))
        if over[k] > tol:
            bad.append(f"X{P[k, 0]:.3f} Y{P[k, 1]:.3f} Z{P[k, 2]:.3f} 低于这里刀能到的最低处 {over[k]:.3f} mm")
            if len(bad) >= 5:
                break
        prev = tuple(q)
    return bad
