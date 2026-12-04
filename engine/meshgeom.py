"""三角网格上的几何（ADR-0164 第 13.1 节第 5 条）：外包长方体组、表面取点、两个网格的最小距离。纯函数，只用 numpy。

为什么不用布尔运算：问渠机壳的实体过不了布尔前的严格检查（第 13.0 节），布尔结果不可信；三角网格只要面片在，
算距离、算包络都不受影响。网格是曲面的近似：FreeCAD（OCC）按弦高 δ 剖分，δ 是近似控制量、不是严格上限，
而且各面分开剖分，面与面之间可能有细缝。所以“只多不少”的外包外扩、网格距离的余量都取 CHORD_FACTOR × δ
（ADR-0164 第 13.1 节补记），并用实测核对（tests/test_partreq_freecad.py）。

约定：顶点 V 为 (n, 3) 浮点数组（mm），三角形 F 为 (m, 3) 整数数组（顶点序号）。
"""

from __future__ import annotations

import math

import numpy as np

EPS = 1e-12  # 数值容差（判退化），不是工程数值
CHORD_FACTOR = 2.0   # 弦高 δ 不是严格上限：外扩、距离余量取 2δ（数值安全系数，不是工程数值）
MAX_CELLS = 2_000_000  # 外包单元数上限：超过就报错，让人放大单元，不悄悄算到卡死


def _arr(V, F, need_area: bool = False):
    V = np.asarray(V, dtype=float).reshape(-1, 3)
    F = np.asarray(F, dtype=np.int64).reshape(-1, 3)
    if need_area and not len(F):
        raise ValueError("网格是空的（剖分失败？）：不能当作“离得远”")
    if len(F) and (F.min() < 0 or F.max() >= len(V)):
        raise ValueError("三角形引用了不存在的顶点")
    if not np.all(np.isfinite(V)):
        raise ValueError("顶点坐标不是有限数")
    if need_area:
        a, b, c = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
        if not 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() > 0:
            raise ValueError("网格面积为零（剖分失败？）：不能当作“离得远”")
    return V, F


def areas(V, F) -> np.ndarray:
    V, F = _arr(V, F)
    a, b, c = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    return 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)


def sample_surface(V, F, n: int, seed: int = 0) -> np.ndarray:
    """按面积均匀地在网格表面取 n 个点（固定种子，结果可重复）。"""
    V, F = _arr(V, F)
    w = areas(V, F)
    if w.sum() <= 0:
        raise ValueError("网格面积为零")
    rng = np.random.default_rng(seed)
    t = rng.choice(len(F), size=n, p=w / w.sum())
    r1, r2 = rng.random(n), rng.random(n)
    s = np.sqrt(r1)
    a, b, c = V[F[t, 0]], V[F[t, 1]], V[F[t, 2]]
    return (1 - s)[:, None] * a + (s * (1 - r2))[:, None] * b + (s * r2)[:, None] * c


def _split(tri: np.ndarray, max_edge: float) -> np.ndarray:
    """把边长超过 max_edge 的三角形按最长边对半分，直到都不超过（只用于标记网格单元）。"""
    out = []
    todo = tri
    while len(todo):
        e = np.stack([np.linalg.norm(todo[:, 1] - todo[:, 0], axis=1), np.linalg.norm(todo[:, 2] - todo[:, 1], axis=1),
                      np.linalg.norm(todo[:, 0] - todo[:, 2], axis=1)], axis=1)
        big = e.max(axis=1) > max_edge
        out.append(todo[~big])
        t = todo[big]
        if not len(t):
            break
        k = e[big].argmax(axis=1)
        # 把最长边换到 (0,1) 位置
        idx = np.stack([k, (k + 1) % 3, (k + 2) % 3], axis=1)
        t = np.take_along_axis(t, idx[:, :, None], axis=1)
        m = 0.5 * (t[:, 0] + t[:, 1])
        todo = np.concatenate([np.stack([t[:, 0], m, t[:, 2]], axis=1), np.stack([m, t[:, 1], t[:, 2]], axis=1)])
    return np.concatenate(out) if out else tri[:0]


def box_cover(V, F, cell_mm: float, pad_mm: float) -> np.ndarray:
    """“只多不少”的外包长方体组：表面经过的网格单元全标上，合并成长方体，每个再外扩 pad_mm。

    返回 (k, 2, 3)：每个长方体的最小角、最大角。pad_mm 要大于零，取 CHORD_FACTOR × 剖分弦高。
    只包表面一层（壁厚小于单元时自然填满）；完全包在零件里面的空间不算——夹具零件不会穿过表面进到里面而不碰表面。
    """
    if not (math.isfinite(cell_mm) and cell_mm > 0 and math.isfinite(pad_mm) and pad_mm > 0):
        raise ValueError("单元边长、外扩都要是大于零的有限数（外扩为零时浮点舍入会让表面点落在边界外）")
    V, F = _arr(V, F, need_area=True)
    lo = V.min(axis=0)
    n_est = float(np.prod(np.floor(np.ptp(V, axis=0) / cell_mm) + 2))
    tri_cells = float((areas(V, F) / (cell_mm * cell_mm)).sum()) * 4 + len(F)
    if min(n_est, tri_cells) > MAX_CELLS:
        raise ValueError(f"单元太小：约 {min(n_est, tri_cells):.0f} 个单元，超过上限 {MAX_CELLS}，请放大单元边长")
    tri = _split(V[F], cell_mm * 0.5)
    tmin = np.floor((tri.min(axis=1) - lo) / cell_mm).astype(np.int64)
    tmax = np.floor((tri.max(axis=1) - lo) / cell_mm).astype(np.int64)
    cells = set()
    # 分半后的三角形包围盒最多跨 2 个单元/轴
    for dx in (0, 1):
        for dy in (0, 1):
            for dz in (0, 1):
                c = tmin + np.array([dx, dy, dz])
                ok = np.all(c <= tmax, axis=1)
                cells.update(map(tuple, c[ok].tolist()))
    boxes = _merge(cells)
    out = np.empty((len(boxes), 2, 3))
    for i, (a, b) in enumerate(boxes):
        out[i, 0] = lo + np.array(a) * cell_mm - pad_mm
        out[i, 1] = lo + (np.array(b) + 1) * cell_mm + pad_mm
    return out


def _merge(cells: set) -> list[tuple[tuple[int, int, int], tuple[int, int, int]]]:
    """把标记的单元合并成长方体：先沿 x 连成段，相同的段沿 y 合并，再沿 z 合并。只合并完全相同的范围，不多包。"""
    rows: dict[tuple[int, int], list[int]] = {}
    for x, y, z in cells:                       # 先按 (y, z) 分组一次（不再每组扫全部单元）
        rows.setdefault((y, z), []).append(x)
    runs: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for (y, z), xs in rows.items():
        xs.sort()
        seg, start = [], xs[0]
        for a, b in zip(xs, xs[1:] + [None], strict=True):
            if b != a + 1:
                seg.append((start, a))
                start = b
        runs[(y, z)] = seg
    # 沿 y 合并：同一 z、同一 x 段、y 连续
    slabs: dict[tuple[int, int, int], list[tuple[int, int]]] = {}  # (x0, x1, z) -> [(y0, y1)]
    for (y, z), segs in runs.items():
        for x0, x1 in segs:
            slabs.setdefault((x0, x1, z), []).append(y)
    rects: dict[tuple[int, int, int, int], list[int]] = {}  # (x0, x1, y0, y1) -> [z]
    for (x0, x1, z), ys in slabs.items():
        ys.sort()
        start = ys[0]
        for a, b in zip(ys, ys[1:] + [None], strict=True):
            if b != a + 1:
                rects.setdefault((x0, x1, start, a), []).append(z)
                start = b
    boxes = []
    for (x0, x1, y0, y1), zs in rects.items():
        zs.sort()
        start = zs[0]
        for a, b in zip(zs, zs[1:] + [None], strict=True):
            if b != a + 1:
                boxes.append(((x0, y0, start), (x1, y1, a)))
                start = b
    return boxes


def points_in_boxes(P, boxes) -> np.ndarray:
    """每个点是否落在至少一个长方体里（含边界）。"""
    P = np.asarray(P, dtype=float).reshape(-1, 3)
    B = np.asarray(boxes, dtype=float).reshape(-1, 2, 3)
    inside = np.zeros(len(P), dtype=bool)
    for i in range(0, len(B), 256):
        b = B[i:i + 256]
        m = np.all((P[:, None, :] >= b[None, :, 0]) & (P[:, None, :] <= b[None, :, 1]), axis=2)
        inside |= m.any(axis=1)
    return inside


# ---------- 最小距离 ----------

def _closest_on_tri(p, a, b, c):
    """点到三角形最近点（Ericson《实时碰撞检测》5.1.5，向量化）。"""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = np.einsum("ij,ij->i", ab, ap), np.einsum("ij,ij->i", ac, ap)
    bp = p - b
    d3, d4 = np.einsum("ij,ij->i", ab, bp), np.einsum("ij,ij->i", ac, bp)
    cp = p - c
    d5, d6 = np.einsum("ij,ij->i", ab, cp), np.einsum("ij,ij->i", ac, cp)
    va = d3 * d6 - d5 * d4
    vb = d5 * d2 - d1 * d6
    vc = d1 * d4 - d3 * d2
    res = np.empty_like(p)
    done = np.zeros(len(p), dtype=bool)

    def put(mask, val):
        nonlocal done
        m = mask & ~done
        res[m] = val[m] if val.ndim == 2 else val
        done |= m

    put((d1 <= 0) & (d2 <= 0), a)
    put((d3 >= 0) & (d4 <= d3), b)
    with np.errstate(divide="ignore", invalid="ignore"):
        v = d1 / (d1 - d3)
        put((vc <= 0) & (d1 >= 0) & (d3 <= 0), a + v[:, None] * ab)
        put((d6 >= 0) & (d5 <= d6), c)
        w = d2 / (d2 - d6)
        put((vb <= 0) & (d2 >= 0) & (d6 <= 0), a + w[:, None] * ac)
        w2 = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        put((va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0), b + w2[:, None] * (c - b))
        denom = va + vb + vc
        v2, w3 = vb / denom, vc / denom
        put(np.ones(len(p), dtype=bool), a + v2[:, None] * ab + w3[:, None] * ac)
    return res


def _seg_seg(p1, q1, p2, q2):
    """两线段间最短距离（Ericson 5.1.9，向量化）。"""
    d1, d2, r = q1 - p1, q2 - p2, p1 - p2
    a = np.einsum("ij,ij->i", d1, d1)
    e = np.einsum("ij,ij->i", d2, d2)
    f = np.einsum("ij,ij->i", d2, r)
    c = np.einsum("ij,ij->i", d1, r)
    b = np.einsum("ij,ij->i", d1, d2)
    denom = a * e - b * b
    with np.errstate(divide="ignore", invalid="ignore"):
        s = np.where(denom > EPS, np.clip((b * f - c * e) / denom, 0, 1), 0.0)
        s = np.where(a <= EPS, 0.0, s)
        t = np.where(e > EPS, (b * s + f) / e, 0.0)
        # 第二条线段退化成点（e≈0）：t = 0，s 取第一条线段上离这点最近的参数
        s = np.where((e <= EPS) & (a > EPS), np.clip(-c / a, 0, 1), s)
        s = np.where(t < 0, np.where(a > EPS, np.clip(-c / a, 0, 1), 0.0), s)
        s = np.where(t > 1, np.where(a > EPS, np.clip((b - c) / a, 0, 1), 0.0), s)
        t = np.clip(t, 0, 1)
    c1 = p1 + s[:, None] * d1
    c2 = p2 + t[:, None] * d2
    return np.linalg.norm(c1 - c2, axis=1)


def _seg_hits_tri(p, q, a, b, c):
    """线段是否穿过三角形（Möller–Trumbore，含边界），用于判两三角形相交（距离为零）。"""
    d = q - p
    e1, e2 = b - a, c - a
    h = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, h)
    ok = np.abs(det) > EPS
    with np.errstate(divide="ignore", invalid="ignore"):
        inv = np.where(ok, 1.0 / det, 0.0)
        s = p - a
        u = inv * np.einsum("ij,ij->i", s, h)
        qv = np.cross(s, e1)
        v = inv * np.einsum("ij,ij->i", d, qv)
        t = inv * np.einsum("ij,ij->i", e2, qv)
    return ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t >= 0) & (t <= 1)


def tri_tri_distance(A: np.ndarray, B: np.ndarray) -> np.ndarray:
    """成对三角形 A[i]、B[i]（各 (k,3,3)）的最短距离；相交为 0。"""
    k = len(A)
    best = np.full(k, np.inf)
    for i in range(3):
        best = np.fmin(best, np.linalg.norm(A[:, i] - _closest_on_tri(A[:, i], B[:, 0], B[:, 1], B[:, 2]), axis=1))
        best = np.fmin(best, np.linalg.norm(B[:, i] - _closest_on_tri(B[:, i], A[:, 0], A[:, 1], A[:, 2]), axis=1))
    hit = np.zeros(k, dtype=bool)
    for i in range(3):
        j = (i + 1) % 3
        for m in range(3):
            n = (m + 1) % 3
            best = np.fmin(best, _seg_seg(A[:, i], A[:, j], B[:, m], B[:, n]))
        hit |= _seg_hits_tri(A[:, i], A[:, j], B[:, 0], B[:, 1], B[:, 2])
        hit |= _seg_hits_tri(B[:, i], B[:, j], A[:, 0], A[:, 1], A[:, 2])
    return np.where(hit, 0.0, best)


def contains(V, F, p) -> bool:
    """点是否在封闭网格里面（沿三个斜方向射线数穿越次数，取多数）。网格要整体剖分（面与面共用边上的点），
    各面分开剖分时面间的细缝会让结果不可靠。"""
    V, F = _arr(V, F, need_area=True)
    p = np.asarray(p, dtype=float)
    a, b, c = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    far = 10 * (np.ptp(V, axis=0).max() + np.abs(p - V.mean(axis=0)).max() + 1)
    votes = 0
    for d in ((0.5773, 0.5774, 0.5775), (-0.6, 0.2, 0.7746), (0.31, -0.81, 0.4975)):
        q = p + far * np.asarray(d)
        n = _seg_hits_tri(np.broadcast_to(p, a.shape), np.broadcast_to(q, a.shape), a, b, c).sum()
        votes += int(n % 2)
    return votes >= 2


def min_distance(VA, FA, VB, FB, cutoff_mm: float) -> tuple[float, tuple[int, int] | None]:
    """两个网格的最小距离（不超过 cutoff_mm 时精确到网格；超过时返回 (inf, None)，表示“不小于 cutoff_mm”）。

    粗筛：B 的三角形包围盒外扩 cutoff_mm 放进均匀格子，A 的三角形只和同格的比。返回 (距离, (A 三角形号, B 三角形号))。
    一个完全包在另一个里面（不碰表面）的情况，用 `contains` 另查。
    """
    if not (isinstance(cutoff_mm, (int, float)) and math.isfinite(cutoff_mm) and cutoff_mm > 0):
        raise ValueError("cutoff_mm 要是大于零的有限数")
    VA, FA = _arr(VA, FA, need_area=True)
    VB, FB = _arr(VB, FB, need_area=True)
    TA, TB = VA[FA], VB[FB]
    # 从小范围开始找，找不到再加倍：范围大时粗筛会把几乎所有三角形对都放进来
    size = float(np.median(np.ptp(np.concatenate([TA, TB]), axis=1).max(axis=1)))
    c = min(cutoff_mm, max(size, 1e-6))
    while True:
        d, arg = _min_distance_within(TA, TB, VA, VB, c)
        if arg is not None or c >= cutoff_mm:
            return (d, arg) if d <= cutoff_mm else (float("inf"), None)
        c = min(2 * c, cutoff_mm)


def _min_distance_within(TA, TB, VA, VB, cutoff_mm: float) -> tuple[float, tuple[int, int] | None]:
    amin, amax = TA.min(axis=1), TA.max(axis=1)
    bmin, bmax = TB.min(axis=1), TB.max(axis=1)
    order = np.lexsort((TA.mean(axis=1)[:, 2], TA.mean(axis=1)[:, 1], TA.mean(axis=1)[:, 0]))
    found = []
    for s in range(0, len(order), 256):
        ia = order[s:s + 256]
        cmin, cmax = amin[ia].min(axis=0), amax[ia].max(axis=0)
        gap = np.maximum(0, np.maximum(bmin - cmax, cmin - bmax))
        jb = np.nonzero(np.einsum("ij,ij->i", gap, gap) <= cutoff_mm ** 2)[0]
        if not len(jb):
            continue
        g = np.maximum(0, np.maximum(bmin[jb][None] - amax[ia][:, None], amin[ia][:, None] - bmax[jb][None]))
        i2, j2 = np.nonzero(np.einsum("ijk,ijk->ij", g, g) <= cutoff_mm ** 2)
        found.append(np.stack([ia[i2], jb[j2]], axis=1))
    if not found or not sum(len(f) for f in found):
        return float("inf"), None
    P = np.concatenate(found)
    best, arg = np.inf, None
    for s in range(0, len(P), 20000):
        q = P[s:s + 20000]
        d = tri_tri_distance(TA[q[:, 0]], TB[q[:, 1]])
        k = int(d.argmin())
        if d[k] < best:
            best, arg = float(d[k]), (int(q[k, 0]), int(q[k, 1]))
    return (best, arg) if best <= cutoff_mm else (float("inf"), None)
