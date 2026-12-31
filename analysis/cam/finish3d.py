"""三维精加工内核（ADR-0168，对标清单 B3–B8）：精确刀位（drop-cutter）、沿线加密、过切自查、等高、平行。

刀具（平底、牛鼻、球头）写成“离刀轴 r 处刀刃比刀尖高 h(r)”，h 在 [0, R] 上递增且凸。刀尖放在 XY = p 时，
最低能放的高度 = 零件上所有点 q 的 ``q.z − h(|q.xy − p|)`` 的最大值（|q.xy − p| ≤ R）。三角网格上只需查：

1. 边（含顶点）：沿边 ``z(t) − h(d(t))`` 在可行段（d ≤ R）上是凹函数，最大值在驻点（夹到可行段内）——
   球头有闭式解，平底是线性取端点，牛鼻用黄金分割；
2. 面内：斜面上最大值在最陡上升方向、离刀轴 r* 处，h'(r*) = tanθ；该点落在三角形内才算。

两类取最大就是精确解，不是采样近似。同时给出接触点和那里的零件面法向（陡缓分区、清根要用）。

纯 numpy，不依赖 FreeCAD；长度 mm；z 与输入三角形同一坐标。
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

import numpy as np

from analysis.common import progress as _PG

NO_PART = -np.inf          # 刀下面没有零件
_GOLD = (math.sqrt(5.0) - 1.0) / 2.0


# ---------------------------------------------------------------- 刀具
@dataclass(frozen=True)
class Cutter:
    """R：半径；rc：刀尖圆角半径（平底 0、球头 = R）"""

    R: float
    rc: float

    @classmethod
    def from_spec(cls, spec: dict, radial: float = 0.0) -> Cutter:
        """spec 同 rough3d.tool_profile：{"kind": endmill|bullnose|ballend, "d", "corner_r"}；径向余量加在 R 和 rc 上"""
        R = float(spec["d"]) / 2
        k = spec.get("kind", "endmill")
        if k == "ballend":
            rc = R
        elif k == "bullnose":
            rc = float(spec["corner_r"])
        elif k == "endmill":
            rc = 0.0
        else:
            raise ValueError(f"三维精加工只用平底、牛鼻、球头刀，不用 {k}")
        if not 0 <= rc <= R or R <= 0:
            raise ValueError(f"刀具尺寸不对：半径 {R}、圆角 {rc}")
        s = float(radial)
        return cls(R + s, rc + s)

    @property
    def flat(self) -> float:
        return self.R - self.rc

    def h(self, r):
        """离刀轴 r 处刀刃比刀尖高多少（r ≤ R）"""
        r = np.asarray(r, float)
        if self.rc <= 0:
            return np.zeros_like(r)
        u = np.minimum(np.maximum(r - self.flat, 0.0), self.rc)      # 同 np.clip，少一层包装（ADR-0169）
        return self.rc - np.sqrt(np.maximum(self.rc * self.rc - u * u, 0.0))

    def slope_angle(self, r):
        """离刀轴 r 处刀刃与水平面的夹角（弧度）；平底刀的外角按 90°"""
        r = np.asarray(r, float)
        if self.rc <= 0:
            return np.where(r >= self.R - 1e-9, math.pi / 2, 0.0)
        u = np.clip(r - self.flat, 0.0, self.rc)
        return np.arcsin(np.clip(u / self.rc, 0.0, 1.0))

    def r_star(self, theta):
        """斜面（与水平面夹角 θ）上接触点离刀轴的距离"""
        theta = np.asarray(theta, float)
        if self.rc <= 0:
            return np.where(theta > 1e-12, self.R, 0.0)
        return self.flat + self.rc * np.sin(theta)


# ---------------------------------------------------------------- 网格分桶
class Mesh:
    """三角网格 + XY 分桶（每桶列出与它“外扩 R”相交的三角形）"""

    def __init__(self, tri, cell: float = 1.5):
        T = np.asarray(tri, float).reshape(-1, 3, 3)
        e1, e2 = T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]
        n = np.cross(e1, e2)
        ln = np.linalg.norm(n, axis=1)
        keep = ln > 1e-14
        self.T, n, ln = T[keep], n[keep], ln[keep]
        self.n = n / ln[:, None]
        self.lo = self.T.min(axis=1)
        self.hi = self.T.max(axis=1)
        self.cell = float(cell)
        self.zmin = float(self.lo[:, 2].min()) if len(self.T) else 0.0
        self.zmax = float(self.hi[:, 2].max()) if len(self.T) else 0.0
        # 边：每个三角形三条（重复的不去，简单）
        a = self.T
        b = np.roll(self.T, -1, axis=1)
        self.ea = a.reshape(-1, 3)
        self.eu = (b - a).reshape(-1, 3)
        # 顶点去重：tv[k, i] 是三角形 k 第 i 个顶点在 self.V 里的序号
        self.V, inv = np.unique(np.round(self.T.reshape(-1, 3), 9), axis=0, return_inverse=True)
        self.tv = inv.reshape(-1, 3)
        self._index: dict[float, tuple] = {}             # 刀半径 R → 桶索引（ADR-0169 第 1 条）
        self._buckets: dict[tuple[float, int, int], tuple] = {}

    def _bucket_index(self, R: float):
        """桶 → 候选三角形表（按 R 缓存）。三角形外框外扩 R 后覆盖的桶都登记它；查桶时再按原条件精筛，候选集合与全表扫描相同。"""
        idx = self._index.get(R)
        if idx is None:
            cs = self.cell
            x0 = np.floor((self.lo[:, 0] - R) / cs).astype(np.int64) - 1
            x1 = np.floor((self.hi[:, 0] + R) / cs).astype(np.int64)
            y0 = np.floor((self.lo[:, 1] - R) / cs).astype(np.int64) - 1
            y1 = np.floor((self.hi[:, 1] + R) / cs).astype(np.int64)
            nx, ny = x1 - x0 + 1, y1 - y0 + 1
            cnt = nx * ny
            tri = np.repeat(np.arange(len(self.T)), cnt)
            k = np.arange(int(cnt.sum())) - np.repeat(np.cumsum(cnt) - cnt, cnt)
            bx = np.repeat(x0, cnt) + k // np.repeat(ny, cnt)
            by = np.repeat(y0, cnt) + k % np.repeat(ny, cnt)
            key = bx * 1_000_003 + by
            o = np.lexsort((tri, key))
            key, tri = key[o], tri[o]
            uk, st = np.unique(key, return_index=True)
            idx = (uk, np.r_[st, len(key)], tri)
            self._index[R] = idx
        return idx

    def bucket(self, R: float, ix: int, iy: int):
        """桶 (ix, iy) 的候选三角形序号、去重顶点、每个顶点所在的一条边（全局边序号）（drop 用；按 R 缓存）"""
        kk = (R, ix, iy)
        b = self._buckets.get(kk)
        if b is not None:
            return b
        uk, st, tri = self._bucket_index(R)
        j = int(np.searchsorted(uk, ix * 1_000_003 + iy))
        if j < len(uk) and uk[j] == ix * 1_000_003 + iy:
            cand = tri[st[j]:st[j + 1]]
        else:
            cand = tri[:0]
        cs = self.cell
        bx, by = ix * cs, iy * cs
        lo, hi = self.lo[cand], self.hi[cand]
        sel = cand[(lo[:, 0] <= bx + cs + R) & (hi[:, 0] >= bx - R) & (lo[:, 1] <= by + cs + R) & (hi[:, 1] >= by - R)]
        tvs = self.tv[sel].ravel()
        vsel, first = np.unique(tvs, return_index=True)
        b = (sel, vsel, 3 * sel[first // 3] + first % 3)            # 第三项：每个顶点所在的一条边（全局序号）
        if len(self._buckets) > 400_000:
            self._buckets.clear()
        self._buckets[kk] = b
        return b

    def bounds(self):
        return self.lo.min(axis=0), self.hi.max(axis=0)


# ---------------------------------------------------------------- 刀位
def _edges_drop(P, ea, eu, c: Cutter):
    """逐对：点 P (q,2) 与边 (起点 ea (q,3)、向量 eu (q,3)) → 最高刀尖 z 与边上参数 t（不可行的 -inf）"""
    R = c.R
    A = ea[:, :2] - P
    U = eu[:, :2]
    UU = (U * U).sum(-1)
    AU = (A * U).sum(-1)
    AA = (A * A).sum(-1)
    uz = eu[:, 2]
    vert = UU < 1e-18
    UUs = np.where(vert, 1.0, UU)
    disc = AU * AU - UUs * (AA - R * R)
    sq = np.sqrt(np.maximum(disc, 0.0))
    lo = np.where(vert, 0.0, np.maximum((-AU - sq) / UUs, 0.0))
    hi = np.where(vert, 1.0, np.minimum((-AU + sq) / UUs, 1.0))
    ok = np.where(vert, AA <= R * R, (disc >= 0) & (lo <= hi))

    def f(tt):
        d = np.sqrt(np.maximum(AA + 2 * tt * AU + tt * tt * UU, 0.0))
        return ea[:, 2] + tt * uz - c.h(np.minimum(d, R))

    if c.rc <= 0:                                       # 平底：z 线性，取高的一端
        t = np.where(uz >= 0, hi, lo)
    elif c.flat <= 1e-12:                               # 球头：闭式驻点
        e2 = np.maximum(AA - AU * AU / UUs, 0.0)
        ul = np.sqrt(UUs + uz * uz)
        s = uz * np.sqrt(np.maximum(R * R - e2, 0.0)) / (np.sqrt(UUs) * ul)
        t = np.where(vert, np.where(uz >= 0, 1.0, 0.0), s - AU / UUs)
        t = np.clip(t, lo, hi)
    else:                                               # 牛鼻：凹函数，黄金分割
        a_, b_ = lo.copy(), np.maximum(hi, lo)
        x1 = b_ - _GOLD * (b_ - a_)
        x2 = a_ + _GOLD * (b_ - a_)
        f1, f2 = f(x1), f(x2)
        for _ in range(22):                             # 区间缩到 0.618^22 ≈ 2.6e-5；最大值附近函数平，高度误差是它的平方级
            left = f1 < f2                              # 最大值在 [x1, b]
            a_ = np.where(left, x1, a_)
            b_ = np.where(left, b_, x2)
            xn = np.where(left, a_ + _GOLD * (b_ - a_), b_ - _GOLD * (b_ - a_))
            fn = f(xn)
            x1, x2, f1, f2 = (np.where(left, x2, xn), np.where(left, xn, x1),
                              np.where(left, f2, fn), np.where(left, fn, f1))
        cand = np.stack([np.clip(0.5 * (a_ + b_), lo, hi), lo, hi])
        val = np.stack([f(x) for x in cand])
        t = np.take_along_axis(cand, val.argmax(0)[None], 0)[0]
    d = np.sqrt(np.maximum(AA + 2 * t * AU + t * t * UU, 0.0))
    z = np.where(ok & (d <= R * (1 + 1e-12) + 1e-12), f(t), -np.inf)
    return z, t


def _facets_pairs(P, T, n, c: Cutter):
    """逐对：点 P (q,2) 与三角形 T (q,3,3)、法向 n (q,3) → 面内接触的刀尖 z（不在三角形内 -inf）、接触点。
    与原来的“点 × 三角形”外积算法逐位相同，只是不展开成矩阵。"""
    nz = n[:, 2]
    nxy = np.hypot(n[:, 0], n[:, 1])
    up = nz > 1e-9
    theta = np.arctan2(nxy, np.where(up, nz, 1.0))
    rs = c.r_star(theta)
    big = nxy > 1e-15
    nxs = np.where(big, nxy, 1.0)
    dirx = np.where(big, -n[:, 0] / nxs, 0.0)
    diry = np.where(big, -n[:, 1] / nxs, 0.0)
    cx = P[:, 0] + rs * dirx
    cy = P[:, 1] + rs * diry
    x0, y0 = T[:, 0, 0], T[:, 0, 1]
    x1, y1 = T[:, 1, 0], T[:, 1, 1]
    x2, y2 = T[:, 2, 0], T[:, 2, 1]
    den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    dens = np.where(np.abs(den) > 1e-18, den, 1.0)
    l0 = ((y1 - y2) * (cx - x2) + (x2 - x1) * (cy - y2)) / dens
    l1 = ((y2 - y0) * (cx - x2) + (x0 - x2) * (cy - y2)) / dens
    l2 = 1.0 - l0 - l1
    eps = 1e-12
    inside = (l0 >= -eps) & (l1 >= -eps) & (l2 >= -eps) & (np.abs(den) > 1e-18) & up
    zc = l0 * T[:, 0, 2] + l1 * T[:, 1, 2] + l2 * T[:, 2, 2]
    z = zc - c.h(rs)
    return np.where(inside, z, -np.inf), cx, cy, zc


def _seg_argmax(v, starts, cnt):
    """按段（各段连续、长度 cnt > 0）取最大值和段内第一个最大值的位置（与 argmax 的取法一致）"""
    mx = np.maximum.reduceat(v, starts)
    seg = np.repeat(np.arange(len(starts)), cnt)
    pos = np.where(v == mx[seg], np.arange(len(v)), len(v))
    return mx, np.minimum.reduceat(pos, starts)


def _run_spans(work, spans) -> None:
    """分块并行（ADR-0169 第 4 条）：numpy 的大数组运算会放开 GIL，用线程（FreeCAD 里也能用，不另起进程）；块少时不开线程"""
    if len(spans) < 4:
        for k, sp in enumerate(spans):
            _PG.tick(k, len(spans))                      # 进度、中断（ADR-0235）：只在调用的线程上报
            work(sp)
        return
    import os
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=max(1, min(os.cpu_count() or 1, 16))) as ex:
        futs = [ex.submit(work, sp) for sp in spans]
        try:
            for k, f in enumerate(futs):
                f.result()
                _PG.tick(k + 1, len(futs))
        except BaseException:
            for f in futs:                               # 取消了（或出错）：没开始的块不再算
                f.cancel()
            raise


def _drop_flat(mesh: Mesh, c: Cutter, P, ix, iy, order, starts, z, cc, nrm, kind, chunk: int) -> None:
    """drop 的主体：每个点与它所在桶的候选逐对排成一维，分块算完，结果写进 z、cc、nrm、kind"""
    R = c.R
    N = len(P)
    first_pt = order[starts]
    inv = np.empty(N, np.int64)
    inv[order] = np.repeat(np.arange(len(starts)), np.diff(np.r_[starts, N]))
    bl = [mesh.bucket(R, int(ix[f]), int(iy[f])) for f in first_pt]
    nt_b = np.array([len(b[0]) for b in bl], np.int64)
    nv_b = np.array([len(b[1]) for b in bl], np.int64)
    selcat = np.concatenate([b[0] for b in bl])
    vcat = np.concatenate([b[1] for b in bl])
    vecat = np.concatenate([b[2] for b in bl])
    off_t = np.cumsum(nt_b) - nt_b
    off_v = np.cumsum(nv_b) - nv_b
    nt, nv = nt_b[inv], nv_b[inv]
    pts = np.nonzero(nt > 0)[0]                         # 桶里没有三角形的点保持“没有零件”
    lo, hi, V_all = mesh.lo, mesh.hi, mesh.V
    cum = np.cumsum(nt[pts] + nv[pts])
    spans = []
    b0 = 0
    while b0 < len(pts):
        b1 = max(int(np.searchsorted(cum, (cum[b0 - 1] if b0 else 0) + chunk // 4, side="right")), b0 + 1)
        spans.append((b0, b1))
        b0 = b1

    def work(span):
        ii = pts[span[0]:span[1]]
        q = len(ii)
        r = np.arange(q)
        Pc = P[ii]
        bk = inv[ii]
        # 顶点（下界）
        cv = nv[ii]
        st_v = np.cumsum(cv) - cv
        pv = np.repeat(off_v[bk] - st_v, cv) + np.arange(int(cv.sum()))
        Vp = V_all[vcat[pv]]
        rv = np.repeat(r, cv)
        dv = np.hypot(Vp[:, 0] - Pc[rv, 0], Vp[:, 1] - Pc[rv, 1])
        va = np.where(dv <= R, Vp[:, 2] - c.h(np.minimum(dv, R)), -np.inf)
        bze, kv = _seg_argmax(va, st_v, cv)
        je = vecat[pv[kv]]
        te = np.zeros(q)
        # 三角形上界
        ct = nt[ii]
        st_t = np.cumsum(ct) - ct
        tri = selcat[np.repeat(off_t[bk] - st_t, ct) + np.arange(int(ct.sum()))]
        rt = np.repeat(r, ct)
        Px, Py = Pc[rt, 0], Pc[rt, 1]
        gx = np.maximum(np.maximum(lo[tri, 0] - Px, Px - hi[tri, 0]), 0.0)
        gy = np.maximum(np.maximum(lo[tri, 1] - Py, Py - hi[tri, 1]), 0.0)
        gd = np.hypot(gx, gy)
        ub = np.where(gd <= R, hi[tri, 2] - c.h(np.minimum(gd, R)), -np.inf)
        # 面内：只算上界够得着下界的
        sv = np.nonzero(ub >= bze[rt] - 1e-9)[0]
        pi, pt = rt[sv], tri[sv]
        zf, cxp, cyp, zcp = _facets_pairs(Pc[pi], mesh.T[pt], mesh.n[pt], c)
        cnt = np.bincount(pi, minlength=q)
        st = np.cumsum(cnt) - cnt
        bzf, kf = _seg_argmax(zf, st, cnt)
        jf = pt[kf]
        # 边
        lb = np.maximum(bzf, bze)
        ke = np.nonzero(ub[sv] > lb[pi] + 1e-12)[0]
        if len(ke):
            pe_i = np.repeat(pi[ke], 3)
            pk = (3 * pt[ke][:, None] + np.arange(3)[None]).ravel()
            ze_p, te_p = _edges_drop(Pc[pe_i], mesh.ea[pk], mesh.eu[pk], c)
            seg0 = np.nonzero(np.r_[True, pe_i[1:] != pe_i[:-1]])[0]       # pe_i 按点升序、连续成段
            _, qq = _seg_argmax(ze_p, seg0, np.diff(np.r_[seg0, len(pe_i)]))
            better = ze_p[qq] > bze[pe_i[qq]]
            rows = pe_i[qq][better]
            bze[rows] = ze_p[qq][better]
            je[rows] = pk[qq][better]
            te[rows] = te_p[qq][better]
        face = bzf >= bze
        best = np.where(face, bzf, bze)
        z[ii] = best
        hit = np.isfinite(best)
        kind[ii] = np.where(hit, np.where(face, 1, 2), 0)
        pe = mesh.ea[je] + te[:, None] * mesh.eu[je]
        pf = np.stack([cxp[kf], cyp[kf], zcp[kf]], 1)
        cc[ii] = np.where(face[:, None], pf, pe)
        w = pe[:, :2] - Pc
        rr = np.hypot(w[:, 0], w[:, 1])
        wn = np.where(rr[:, None] > 1e-12, w / np.where(rr > 1e-12, rr, 1.0)[:, None], 0.0)
        phi = c.slope_angle(np.minimum(rr, R))
        ne = np.stack([-wn[:, 0] * np.sin(phi), -wn[:, 1] * np.sin(phi), np.cos(phi)], 1)
        ne[rr <= 1e-12] = (0.0, 0.0, 1.0)
        nrm[ii] = np.where(face[:, None], mesh.n[jf], ne)

    _run_spans(work, spans)


def drop(mesh: Mesh, c: Cutter, xy, *, chunk: int = 2_000_000) -> dict:
    """精确刀位。xy：(N,2) → {"z": (N,) 刀尖高度（没有零件 -inf）, "cc": (N,3) 接触点, "normal": (N,3) 零件面法向,
    "kind": (N,) 0 没有零件 / 1 面内 / 2 边或顶点}

    ADR-0169：桶的候选三角形查索引（Mesh.bucket，按刀半径缓存）；每个点与本桶候选逐对排成一维一起算（不按桶循环）；
    先算顶点下界，三角形上界不到下界的连面内接触也不算（面内刀位不会高过上界）。候选集合、比较顺序与原来相同，结果逐位相同。"""
    P = np.asarray(xy, float).reshape(-1, 2)
    N = len(P)
    z = np.full(N, NO_PART)
    cc = np.full((N, 3), np.nan)
    nrm = np.zeros((N, 3))
    nrm[:, 2] = 1.0
    kind = np.zeros(N, np.int8)
    if not N or not len(mesh.T):
        return {"z": z, "cc": cc, "normal": nrm, "kind": kind}
    cs = mesh.cell
    ix = np.floor(P[:, 0] / cs).astype(np.int64)
    iy = np.floor(P[:, 1] / cs).astype(np.int64)
    key = ix * 1_000_003 + iy
    order = np.argsort(key, kind="stable")
    _, starts = np.unique(key[order], return_index=True)
    _drop_flat(mesh, c, P, ix, iy, order, starts, z, cc, nrm, kind, chunk)
    miss = kind == 0                                    # 刀下没有零件：接触点、法向没有意义，统一成“无、朝上”
    cc[miss] = np.nan
    nrm[miss] = (0.0, 0.0, 1.0)
    return {"z": z, "cc": cc, "normal": nrm, "kind": kind}


def slope_deg(normal) -> np.ndarray:
    """零件面与水平面的夹角（度）"""
    n = np.asarray(normal, float)
    return np.degrees(np.arctan2(np.hypot(n[..., 0], n[..., 1]), n[..., 2]))


# ---------------------------------------------------------------- 沿线加密
def refine(mesh: Mesh, c: Cutter, pts, tol: float, *, floor: float, max_rounds: int = 24) -> np.ndarray:
    """一条 XY 折线 → 每点放上精确刀位 (M,3)，按 tol 加密（见 refine_many）"""
    return refine_many(mesh, c, [pts], tol, floor=floor, max_rounds=max_rounds)[0]


def refine_many(mesh: Mesh, c: Cutter, lines, tol: float, *, floor: float, max_rounds: int = 24) -> list[np.ndarray]:
    """多条 XY 折线一起加密（一次算一批刀位，快）。每段在 1/3、2/3 处查真刀位与连线的竖直差，
    超过 tol/2 就在差得最多的那一处插点，直到处处满足。起始点间距不宜超过刀具半径的一半。没有零件处用 floor。"""
    if not lines:
        return []
    P = np.vstack([np.asarray(L, float).reshape(-1, 2) for L in lines])
    lid = np.concatenate([np.full(len(L), i) for i, L in enumerate(lines)])
    z = np.maximum(drop(mesh, c, P)["z"], floor)
    todo = np.ones(max(len(P) - 1, 0), bool)          # 第 i 段（点 i 到 i+1）还没查过
    for _ in range(max_rounds):
        same = lid[1:] == lid[:-1]
        long_ = np.hypot(*(P[1:] - P[:-1]).T) > 2e-4
        segs = np.nonzero(same & long_ & todo)[0]
        if not len(segs):
            break
        a, b = P[segs], P[segs + 1]
        za, zb = z[segs], z[segs + 1]
        q = np.vstack([a + (b - a) / 3, a + 2 * (b - a) / 3])
        zq = np.maximum(drop(mesh, c, q)["z"], floor)
        k = len(segs)
        dev = np.abs(zq - np.concatenate([za + (zb - za) / 3, za + 2 * (zb - za) / 3])).reshape(2, k)
        worst = dev.argmax(0)
        bad = dev.max(0) > tol / 2
        todo[:] = False
        if not bad.any():
            break
        ins = segs[bad]
        pick = worst[bad] * k + np.nonzero(bad)[0]
        P = np.insert(P, ins + 1, q[pick], axis=0)
        z = np.insert(z, ins + 1, zq[pick])
        lid = np.insert(lid, ins + 1, lid[ins])
        todo = np.insert(todo, ins + 1, True)          # 插点后：原段 ins 变成两段，两段都要再查
        todo[ins + np.arange(len(ins))] = True
    Q = np.column_stack([P, z])
    cut = np.nonzero(lid[1:] != lid[:-1])[0] + 1
    return np.split(Q, cut)


def thin_paths(paths, tol: float) -> list[np.ndarray]:
    """出刀路前去掉多余的点（ADR-0247）：refine_many 按 tol 加密（离真刀位 ≤ tol/2）之后，抽稀到离加密点 ≤ tol/2，
    合起来离真刀位不超过 tol——与原来的公差承诺相同。闭环、首尾点保留"""
    paths = [np.asarray(p, float) for p in paths if len(p)]
    if not paths:
        return []
    Q = np.vstack(paths)
    lid = np.concatenate([np.full(len(p), i) for i, p in enumerate(paths)])
    k = thin_keep(Q, lid, tol / 2)
    Qk, lk = Q[k], lid[k]
    return np.split(Qk, np.nonzero(lk[1:] != lk[:-1])[0] + 1)


def thin_keep(Q: np.ndarray, lid: np.ndarray, eps: float) -> np.ndarray:
    """道格拉斯–普克（Douglas–Peucker）抽稀，多条折线一起、成批算（ADR-0247）：每条折线保留首尾，
    中间的点离“相邻两个保留点的连线”（三维距离）都不超过 eps 才去掉。Q (n,3)，lid 每点属于哪条折线。返回保留与否 (n,)"""
    n = len(Q)
    keep = np.zeros(n, bool)
    if n == 0:
        return keep
    first = np.r_[True, lid[1:] != lid[:-1]]
    last = np.r_[lid[1:] != lid[:-1], True]
    keep |= first | last
    s, e = np.nonzero(first)[0], np.nonzero(last)[0]
    while True:
        act = e - s > 1
        s, e = s[act], e[act]
        if not len(s):
            break
        cnt = e - s - 1
        off = np.cumsum(cnt) - cnt
        idx = np.repeat(s - off, cnt) + np.arange(int(cnt.sum())) + 1
        seg = np.repeat(np.arange(len(s)), cnt)
        a, b = Q[s][seg], Q[e][seg]
        ab = b - a
        L2 = (ab * ab).sum(-1)
        t = np.where(L2 > 1e-24, np.clip(((Q[idx] - a) * ab).sum(-1) / np.where(L2 > 1e-24, L2, 1.0), 0.0, 1.0), 0.0)
        d = np.sqrt(((Q[idx] - (a + t[:, None] * ab)) ** 2).sum(-1))
        dmax = np.maximum.reduceat(d, off)
        bad = dmax > eps
        if not bad.any():
            break
        # 每段里离得最远的点：先按段内最大值找位置（同值取第一个）
        is_max = d == np.repeat(dmax, cnt)
        pos = np.full(len(s), -1)
        cand = np.nonzero(is_max)[0]
        rev = cand[::-1]
        pos[seg[rev]] = idx[rev]
        m = pos[bad]
        keep[m] = True
        s, e = np.r_[s[bad], m], np.r_[m, e[bad]]
    return keep


def check(mesh: Mesh, c: Cutter, path, tol: float, *, step: float = 0.2, floor: float = -np.inf) -> list[str]:
    """刀路自查（path：一条 (M,3) 或多条的列表）：每段按 step 抽点，刀路比真刀位低超过 tol、
    而且水平往哪边挪 tol 都放不下刀的（真切进零件超过 tol），报出来（最多 5 处）。"""
    out: list[str] = []
    paths = [path] if isinstance(path, np.ndarray) else list(path)
    pts = []
    for Q in paths:
        Q = np.asarray(Q, float).reshape(-1, 3)
        if not len(Q):
            continue
        pts.append(Q[:1])
        if len(Q) > 1:
            L = np.hypot(*(Q[1:, :2] - Q[:-1, :2]).T)
            k = np.maximum(1, np.ceil(L / step).astype(int))
            seg = np.repeat(np.arange(len(L)), k)
            t = (np.arange(k.sum()) - np.repeat(np.cumsum(k) - k, k) + 1) / np.repeat(k, k)
            pts.append(Q[seg] + t[:, None] * (Q[seg + 1] - Q[seg]))
    if not pts:
        return out
    S = np.vstack(pts)
    zc = np.maximum(drop(mesh, c, S[:, :2])["z"], floor)
    over = zc - S[:, 2]
    sus = np.nonzero(over > tol)[0]
    if not len(sus):
        return out
    # 再看能不能在 tol 以内挪开：水平 8 个方向各挪 tol，有一处刀能放下就不算切进去（陡壁、悬边上竖直差会把很小的水平偏差放大）
    Ss = S[sus]
    ang = np.arange(8) * (math.pi / 4)
    off = tol * np.column_stack([np.cos(ang), np.sin(ang)])
    Q = (Ss[:, None, :2] + off[None]).reshape(-1, 2)
    zo = np.maximum(drop(mesh, c, Q)["z"], floor).reshape(len(sus), 8)
    free = (zo <= Ss[:, 2:3] + 1e-9).any(1)
    pen = np.where(free, 0.0, over[sus])
    for j in np.nonzero(pen > tol)[0][:5]:
        x, y, zz = S[sus[j]]
        out.append(f"X{x:.3f} Y{y:.3f} Z{zz:.3f} 比刀能到的最低处低 {pen[j]:.3f} mm")
    return out


# ---------------------------------------------------------------- 刀位网格
@dataclass(frozen=True)
class NodeGrid:
    """网格结点 (i, j) 在 (x0 + j·h, y0 + i·h)，i 是行（y），j 是列（x）"""

    x0: float
    y0: float
    h: float
    nx: int
    ny: int

    @classmethod
    def cover(cls, lo, hi, h: float, pad: float) -> NodeGrid:
        x0, y0 = float(lo[0]) - pad, float(lo[1]) - pad
        nx = math.ceil((float(hi[0]) + pad - x0) / h) + 1
        ny = math.ceil((float(hi[1]) + pad - y0) / h) + 1
        return cls(x0, y0, float(h), nx, ny)

    def nodes(self) -> np.ndarray:
        X, Y = np.meshgrid(self.x0 + np.arange(self.nx) * self.h, self.y0 + np.arange(self.ny) * self.h)
        return np.column_stack([X.ravel(), Y.ravel()])


def cl_grid(mesh: Mesh, c: Cutter, g: NodeGrid) -> dict:
    """网格结点上的精确刀位（同 drop，数组形状 (ny, nx)）"""
    d = drop(mesh, c, g.nodes())
    return {"z": d["z"].reshape(g.ny, g.nx), "normal": d["normal"].reshape(g.ny, g.nx, 3),
            "cc": d["cc"].reshape(g.ny, g.nx, 3), "kind": d["kind"].reshape(g.ny, g.nx)}


# ---------------------------------------------------------------- 等高
# 四个角：0 左下 (i,j)、1 右下 (i,j+1)、2 右上 (i+1,j+1)、3 左上 (i+1,j)；边 k 连角 k 与角 k+1
_CORNER = ((0, 0), (0, 1), (1, 1), (1, 0))


def _cell_segments(above: tuple[bool, bool, bool, bool], center_above: bool):
    """一格里等值线的段：[(边a, 边b, 参考角)]，参考角是这一段“隔开”的那个角"""
    segs = []
    k = sum(above)
    if k in (0, 4):
        return segs
    if k in (1, 3):
        odd = above.index(k == 1)                        # 唯一与众不同的角
        segs.append(((odd - 1) % 4, odd, odd))
        return segs
    if above[0] == above[2]:                             # 鞍点
        group = (0, 2) if above[0] == center_above else (1, 3)
        # 中心与 group 里的角同侧 → 隔开另外两个角
        for corner in ((1, 3) if group == (0, 2) else (0, 2)):
            segs.append(((corner - 1) % 4, corner, corner))
        return segs
    # 相邻两个角在上：切开另外两条边
    a = [i for i in range(4) if above[i]]
    if a == [0, 3]:
        segs.append((0, 2, 0))
    else:
        first = a[0]
        segs.append(((first - 1) % 4, (first + 1) % 4, first))
    return segs


def waterline(mesh: Mesh, c: Cutter, cl: dict, g: NodeGrid, z: float, tol: float) -> list[np.ndarray]:
    """刀尖在高度 z 的等高刀路：闭环列表，每个 (M,3)，顺铣（零件在刀路右手边，主轴正转）。
    网格上找等值线，每个交点沿网格边二分到真刀位 = z（误差 < tol/4）。"""
    return waterlines(mesh, c, cl, g, [z], tol)[0]


def waterlines(mesh: Mesh, c: Cutter, cl: dict, g: NodeGrid, zs, tol: float) -> list[list[np.ndarray]]:
    """多层等高一起算（各层交点的二分放在一批里算刀位，快）：返回每层的闭环列表"""
    tops = [_wl_topology(cl, float(z)) for z in zs]
    lo_l, hi_l, tz = [], [], []
    for z, (_nxt, ends, A) in zip(zs, tops, strict=True):
        if not ends:
            continue
        eids = list(ends.keys())
        na = np.array([ends[e][0] for e in eids], float)     # (i, j)
        nb = np.array([ends[e][1] for e in eids], float)
        va = A[na[:, 0].astype(int), na[:, 1].astype(int)]
        lo_l.append(np.where(va[:, None], nb, na))           # 在下（刀能到 z 以下）的一端
        hi_l.append(np.where(va[:, None], na, nb))
        tz.append(np.full(len(eids), float(z)))
    out: list[list[np.ndarray]] = [[] for _ in zs]
    if not lo_l:
        return out
    lo_, hi_, tz_ = np.vstack(lo_l), np.vstack(hi_l), np.concatenate(tz)
    Z = cl["z"]
    f_lo = Z[lo_[:, 0].astype(int), lo_[:, 1].astype(int)] - tz_      # < 0（刀能到 z 以下）
    f_hi = Z[hi_[:, 0].astype(int), hi_[:, 1].astype(int)] - tz_      # ≥ 0
    # 试位法（Illinois）加保护：刀位面光滑时几步就到；没有零件的一端（-inf）退回二分。
    # 停的条件：能到的一侧离 z 不到 tol/4（竖直），或者区间短于 tol/4（水平）——两者都保证留下的料不超过 tol/4，且不过切。
    act = np.ones(len(tz_), bool)
    side = np.zeros(len(tz_), np.int8)
    w_lo, w_hi = f_lo.copy(), f_hi.copy()                # 插值用的权（Illinois 会减半），停的条件用真值 f_lo
    for _ in range(40):
        w = np.hypot(*(hi_ - lo_).T) * g.h
        act &= (w > tol / 4) & (-f_lo > tol / 4)
        if not act.any():
            break
        ii = np.nonzero(act)[0]
        fl_, fh_ = w_lo[ii], w_hi[ii]
        fin = np.isfinite(fl_) & np.isfinite(fh_) & (fh_ - fl_ > 1e-15)
        tt = np.where(fin, -fl_ / np.where(fin, fh_ - fl_, 1.0), 0.5)
        tt = np.clip(tt, 0.05, 0.95)
        mid = lo_[ii] + tt[:, None] * (hi_[ii] - lo_[ii])
        xy = np.column_stack([g.x0 + mid[:, 1] * g.h, g.y0 + mid[:, 0] * g.h])
        fm = drop(mesh, c, xy)["z"] - tz_[ii]
        up = fm >= 0
        hi_[ii[up]], f_hi[ii[up]], w_hi[ii[up]] = mid[up], fm[up], fm[up]
        lo_[ii[~up]], f_lo[ii[~up]], w_lo[ii[~up]] = mid[~up], fm[~up], fm[~up]
        # Illinois：同一侧连着换两次，另一侧的值减半，防止一边不动
        rep_hi = up & (side[ii] == 1)
        rep_lo = ~up & (side[ii] == -1)
        w_lo[ii[rep_hi]] *= 0.5
        w_hi[ii[rep_lo]] *= 0.5
        side[ii] = np.where(up, 1, -1)
    pos = np.column_stack([g.x0 + lo_[:, 1] * g.h, g.y0 + lo_[:, 0] * g.h])   # 取刀能到的那一侧（不碰零件）
    k = 0
    for li, (z, (nxt, ends, _A)) in enumerate(zip(zs, tops, strict=True)):
        if not ends:
            continue
        pt = dict(zip(ends.keys(), map(tuple, pos[k:k + len(ends)]), strict=True))
        k += len(ends)
        out[li] = _wl_chain(nxt, pt, float(z))
    return out


def _wl_chain(nxt: dict, pt: dict, z: float) -> list[np.ndarray]:
    loops = []
    seen: set[int] = set()
    for start in list(nxt):
        if start in seen:
            continue
        cur, ring = start, []
        while cur not in seen and cur in nxt:
            seen.add(cur)
            ring.append(pt[cur])
            cur = nxt[cur]
        if len(ring) >= 3:
            ring.append(ring[0])
            arr = np.array(ring)
            loops.append(np.column_stack([arr, np.full(len(arr), z)]))
    return loops


# 一格四个角上下（4 位）× 中心上下 → 这一格的段（最多两段，-1 补齐）；由 _cell_segments 生成
_SEG_TABLE = np.full((16, 2, 2, 3), -1, np.int64)
for _m in range(16):
    for _ce in (0, 1):
        for _k, _sg in enumerate(_cell_segments(tuple(bool(_m >> _b & 1) for _b in range(4)), bool(_ce))):
            _SEG_TABLE[_m, _ce, _k] = _sg


def _wl_topology(cl: dict, z: float):
    """等值线拓扑：(nxt 边→下一条边, ends 边→两端结点, A 结点在不在 z 以上)
    ADR-0169：按格向量化（查表 _SEG_TABLE）；字典的插入顺序、取值与逐格循环的写法相同。"""
    Z = cl["z"]
    A = Z >= z
    ny, nx = Z.shape
    if not A.any() or A.all():
        return {}, {}, A
    sq = A[:-1, :-1].astype(np.int8) + A[:-1, 1:] + A[1:, 1:] + A[1:, :-1]
    cells = np.argwhere((sq > 0) & (sq < 4))
    ci, cj = cells[:, 0], cells[:, 1]
    corner = np.array(_CORNER)
    ab = np.stack([A[ci + di, cj + dj] for di, dj in _CORNER], 1)                 # (K,4)
    # 中心：四角里有限值的平均（与逐个相加再除的写法相同）
    ssum = np.zeros(len(cells))
    cnt = np.zeros(len(cells))
    for di, dj in _CORNER:
        v = Z[ci + di, cj + dj]
        f = np.isfinite(v)
        ssum = np.where(f, ssum + np.where(f, v, 0.0), ssum)
        cnt += f
    with np.errstate(invalid="ignore", divide="ignore"):
        center = np.where(cnt > 0, ssum / np.where(cnt > 0, cnt, 1.0), -np.inf) >= z
    mask = (ab * (1 << np.arange(4))).sum(1)
    segs = _SEG_TABLE[mask, center.astype(np.int64)]                             # (K,2,3)
    has = segs[:, :, 0] >= 0
    k_i, s_i = np.nonzero(has)                                                    # 按格、再按段的顺序
    ea, eb, ref = segs[k_i, s_i, 0], segs[k_i, s_i, 1], segs[k_i, s_i, 2]
    i, j = ci[k_i], cj[k_i]
    H0 = ny * nx

    def edge_id(e):
        return np.select([e == 0, e == 1, e == 2], [i * nx + j, H0 + i * nx + j + 1, (i + 1) * nx + j], H0 + i * nx + j)

    def nodes(e):
        a_, b_ = corner[e], corner[(e + 1) % 4]
        return np.stack([i + a_[:, 0], j + a_[:, 1], i + b_[:, 0], j + b_[:, 1]], 1)

    ida, idb = edge_id(ea), edge_id(eb)
    na, nb = nodes(ea), nodes(eb)
    # 方向：参考角在上（零件）→ 参考角在右手边；在下 → 左手边（端点取边中点）
    pa = np.stack([(na[:, 1] + na[:, 3]) / 2, (na[:, 0] + na[:, 2]) / 2], 1)
    pb = np.stack([(nb[:, 1] + nb[:, 3]) / 2, (nb[:, 0] + nb[:, 2]) / 2], 1)
    rc = np.stack([j + corner[ref][:, 1], i + corner[ref][:, 0]], 1).astype(float)
    cross = (pb[:, 0] - pa[:, 0]) * (rc[:, 1] - pa[:, 1]) - (pb[:, 1] - pa[:, 1]) * (rc[:, 0] - pa[:, 0])
    right = cross < 0
    swap = right != ab[k_i, ref]
    # ends：按出现先后（每段先 a 后 b），同一条边取第一次出现时的结点顺序
    ids = np.column_stack([ida, idb]).ravel()
    nd = np.stack([na, nb], 1).reshape(-1, 4)
    _, first = np.unique(ids, return_index=True)
    first.sort()
    ends = {int(e): ((int(q[0]), int(q[1])), (int(q[2]), int(q[3]))) for e, q in zip(ids[first], nd[first], strict=True)}
    src = np.where(swap, idb, ida)
    dst = np.where(swap, ida, idb)
    nxt = dict(zip(src.tolist(), dst.tolist(), strict=True))
    return nxt, ends, A


def waterline_grid_step(c: Cutter, tol: float, cap: float = 0.5) -> float:
    """等高网格步长：弦高 ≤ tol（刀位等值线的曲率半径不小于刀具半径）"""
    return min(cap, 0.5 * math.sqrt(8.0 * c.R * tol))


# ---------------------------------------------------------------- 平行
def parallel(mesh: Mesh, c: Cutter, lo, hi, *, stepover: float, angle_deg: float | None = None, tol: float = 0.01,
             floor: float | None = None, keep=None) -> list[np.ndarray]:
    """平行刀路：按角度排直线（缺省沿 XY 范围的长边），每条沿线加密到 tol；往复（相邻两条方向相反）。
    keep(xy) → bool 数组：只保留为 True 的点连成的段。返回折线列表 (M,3)。"""
    lo = np.asarray(lo, float)[:2]
    hi = np.asarray(hi, float)[:2]
    if angle_deg is None:
        angle_deg = 0.0 if hi[0] - lo[0] >= hi[1] - lo[1] else 90.0
    a = math.radians(angle_deg)
    d = np.array([math.cos(a), math.sin(a)])
    nrm = np.array([-d[1], d[0]])
    corners = np.array([[lo[0], lo[1]], [hi[0], lo[1]], [hi[0], hi[1]], [lo[0], hi[1]]])
    s_d = corners @ d
    s_n = corners @ nrm
    fl = mesh.zmin if floor is None else float(floor)
    ds = min(0.5, c.R / 2)
    out: list[np.ndarray] = []
    todo: list[tuple[int, list]] = []
    k = 0
    for off in np.arange(s_n.min(), s_n.max() + 1e-9, stepover):
        n_pts = max(2, math.ceil((s_d.max() - s_d.min()) / ds) + 1)
        s = np.linspace(s_d.min(), s_d.max(), n_pts)
        P = s[:, None] * d[None] + off * nrm[None]
        inb = (P[:, 0] >= lo[0] - 1e-9) & (P[:, 0] <= hi[0] + 1e-9) & (P[:, 1] >= lo[1] - 1e-9) & (P[:, 1] <= hi[1] + 1e-9)
        if keep is not None:
            inb &= np.asarray(keep(P), bool)
        if not inb.any():
            continue
        # 连续为 True 的段
        idx = np.nonzero(inb)[0]
        cuts = np.nonzero(np.diff(idx) > 1)[0]
        parts = [P[part] for part in np.split(idx, cuts + 1) if len(part) >= 2]
        if parts:
            todo.append((k, parts))
            k += 1
    flat = [p for _, parts in todo for p in parts]
    done = iter(refine_many(mesh, c, flat, tol, floor=fl))
    for kk, parts in todo:
        for _ in parts:
            Q = next(done)
            out.append(Q if kk % 2 == 0 else Q[::-1])
    return out


def parallel_finish(mesh: Mesh, c: Cutter, lo, hi, *, stepover: float, angle_deg: float | None = None, tol: float = 0.01,
                    floor: float | None = None, keep=None, slope_from: float = 0.0, slope_to: float = 90.0,
                    direction: str = "both", cross: bool = False, updown: str = "both") -> list[np.ndarray]:
    """平行精加工（ADR-0263，对标清单 B3，对照 Fusion Parallel）：问渠自己的精确刀位（drop），不用 OCL。
    - updown：both = 都切，down = 只下坡、up = 只上坡（ADR-0358，对照 Mastercam Raster 的 Descend / Ascend）：
      每行在 Z 拐点处拆开，每段调成往下 / 往上走，平的段按 direction；
    - angle_deg：行的方向（Pass Direction，缺省沿 XY 范围的长边）；
    - slope_from / slope_to：只铣接触点处面坡度在这个范围里的地方（Slope，0° 水平、90° 竖直），段在范围外的地方断开；
    - direction：both = 往复（Both Ways），one_way = 都沿行的方向（One Way），other_way = 都反过来（Other Way）；
    - cross：再加一组转 90° 的行（Add Perpendicular Passes）。"""
    if not 0.0 <= slope_from < slope_to <= 90.0:
        raise ValueError(f"坡度范围要 0° ≤ 起 < 止 ≤ 90°，现在是 {slope_from}° ~ {slope_to}°")
    if direction not in ("both", "one_way", "other_way"):
        raise ValueError(f"走刀方向只有 both、one_way、other_way，不是 {direction}")
    if updown not in ("both", "down", "up"):
        raise ValueError(f"上下坡只有 both、down、up，不是 {updown}")
    lo2, hi2 = np.asarray(lo, float)[:2], np.asarray(hi, float)[:2]
    if angle_deg is None:
        angle_deg = 0.0 if hi2[0] - lo2[0] >= hi2[1] - lo2[1] else 90.0
    out: list[np.ndarray] = []
    for ang in ([float(angle_deg)] + ([float(angle_deg) + 90.0] if cross else [])):
        d = np.array([math.cos(math.radians(ang)), math.sin(math.radians(ang))])
        paths = parallel(mesh, c, lo, hi, stepover=stepover, angle_deg=ang, tol=tol, floor=floor, keep=keep)
        if slope_from > 0.0 or slope_to < 90.0:
            cut = []
            for P in paths:
                dr = drop(mesh, c, P[:, :2])
                sl, hit = slope_deg(dr["normal"]), dr["kind"] > 0
                ok = ~hit | ((sl >= slope_from - 1e-9) & (sl <= slope_to + 1e-9))
                ok &= hit if slope_from > 0.0 else True             # 起始坡度大于 0：刀下没零件的地方（平地外）也不走
                cut += _split_by(P, ok, False)
            paths = cut
        if direction != "both":
            want = 1.0 if direction == "one_way" else -1.0
            paths = [P if float((P[-1, :2] - P[0, :2]) @ d) * want >= 0 else P[::-1] for P in paths]
        if updown != "both":                                  # 只下坡 / 只上坡（ADR-0358 第 2 条）
            paths = [R_ for P in paths for R_ in _split_updown(P, updown)]
        out += paths
    return out


def depth_layers(paths: list[np.ndarray], n: int, step: float) -> list[np.ndarray]:
    """多层（ADR-0358 第 1 条，对照 Fusion Multiple Depths 的 Order by Depth）：第 k 层 = 最终刀路整体抬高 k × 层深（k = n−1 … 1），
    最后一层是最终刀路；同一层铣完再下一层。只往上抬，不会过切"""
    n = int(n)
    if n <= 1:
        return list(paths)
    if n > 50:
        raise ValueError(f"多层最多 50 层，现在是 {n}")
    if not step > 0.0:
        raise ValueError("多层要写层深（> 0 mm）")
    out: list[np.ndarray] = []
    for k in range(n - 1, -1, -1):
        for P in paths:
            Q = np.array(P, float, copy=True)
            Q[:, 2] += k * float(step)
            out.append(Q)
    return out


def contour_finish(mesh: Mesh, c: Cutter, lo, hi, *, tol: float = 0.01, cusp: float = 0.005, stepover: float | None = None,
                   stepdown: float | None = None, floor: float | None = None, slope_from: float = 0.0, slope_to: float = 90.0,
                   add_cuts: bool = True, flats: bool = True, flat_levels: bool = True, min_stepdown: float | None = None,
                   direction: str = "climb", region=None, contain=None) -> dict:
    """等高精加工（ADR-0264，对标清单 B4，对照 Fusion Contour、Mastercam Waterline 的 Add cuts、NX 深度轮廓的“在层间切削”）：
    问渠自己的等高（`waterlines`，精确刀位），不用 OCL。
    - stepdown：层深（缺省 = 行距，行距按残留高度 `cusp_stepover`）；
    - slope_from / slope_to：只铣接触点处面坡度在这个范围里的地方（0° 水平、90° 竖直），环在范围外断开；
    - add_cuts：缓处加层（Fusion 的 Machine Shallow Areas）——相邻两层沿面的距离 ≈ 层深 / sin θ，超过行距的地方在两层中间
      加半层（只留在需要的地方），最多加到层深 / 16（或 min_stepdown，Fusion 的 Minimum Shallow Stepdown）；
    - flat_levels：平面高度上加一层（Fusion 的 Flat Area Detection），等高贴着平面边走；
    - flats：平缓处补刀——比“加层也加不够”的坡度（arcsin(最小层深 / 行距)）还缓的地方（含真平面）用平行往复补，行距按残留高度；
      不加层时只补真平面（坡度 < 0.1°）；
    - direction：climb = 顺铣（零件在刀路右手边），conventional = 逆铣。
    返回 {"paths": [从上往下的等高环 / 段], "flat": [补刀行], "levels", "added": 加层的高度, "stepdown", "stepover",
          "flat_deg": 补刀坡度上限, "grid", "cl"}"""
    if not 0.0 <= slope_from < slope_to <= 90.0:
        raise ValueError(f"坡度范围要 0° ≤ 起 < 止 ≤ 90°，现在是 {slope_from}° ~ {slope_to}°")
    if direction not in ("climb", "conventional"):
        raise ValueError(f"走刀方向只有 climb、conventional，不是 {direction}")
    fl = mesh.zmin if floor is None else float(floor)
    so = stepover if stepover is not None else cusp_stepover(c, cusp)
    if so is None:
        raise ValueError("平底刀没有圆角，残留高度定不了行距：请填行距")
    dz = float(stepdown) if stepdown is not None else float(so)
    dz_min = float(min_stepdown) if min_stepdown is not None else dz / 16.0
    h = waterline_grid_step(c, tol, cap=min(0.5, so))
    g = NodeGrid.cover(lo, hi, h, c.R + h)
    cl = cl_grid(mesh, c, g)
    on = cl["kind"] != 0
    if region is not None:
        on &= np.asarray(region(g), bool)
    cm = None if contain is None else np.asarray(contain(g), bool)
    if cm is not None:
        on &= cm
    sl = slope_deg(cl["normal"])
    inr = on & (sl >= slope_from - 1e-9) & (sl <= slope_to + 1e-9)
    keep = dilate_mask(inr, 1.5)
    if cm is not None:
        keep &= cm
    levels: list[float] = []
    added: list[float] = []
    if inr.any():
        zs = cl["z"][inr]
        z_top, z_bot = float(zs.max()), max(float(zs.min()), fl)
        n = max(1, math.ceil((z_top - z_bot) / dz - 1e-9))
        levels = [float(z) for z in np.linspace(z_top, z_bot, n + 1)]
        if flat_levels:                                   # 平面高度上加一层（Fusion 的 Flat Area Detection）：等高贴着平面边走一圈
            fz = cl["z"][on & (cl["kind"] == 1) & (sl < 0.1)]
            for z in np.unique(np.round(fz, 3)):
                if z_bot - 1e-9 <= z <= z_top + 1e-9 and min(abs(z - q) for q in levels) > max(tol, 0.01):
                    levels.append(float(z))
            levels.sort(reverse=True)
    need = so * np.sin(np.radians(sl))                    # 每个结点要的层深（沿面距离 ≈ 层深 / sin θ ≤ 行距）
    extra: list[tuple[float, np.ndarray]] = []            # 加的层：(高度, 哪些结点要)
    if add_cuts and len(levels) > 1:
        Z = cl["z"]

        def split(z1, z0):
            if z1 - z0 < 2.0 * dz_min - 1e-9:
                return
            band = inr & (Z <= z1 + 1e-9) & (Z >= z0 - 1e-9) & (need < z1 - z0 - 1e-9)
            if not band.any():
                return
            zm = 0.5 * (z1 + z0)
            extra.append((zm, dilate_mask(band, 2.0) & keep))
            split(z1, zm)
            split(zm, z0)
        for z1, z0 in itertools.pairwise(levels):
            split(z1, z0)
    zs_all = levels + [z for z, _m in extra]
    masks = [keep] * len(levels) + [m for _z, m in extra]
    rings = waterlines(mesh, c, cl, g, zs_all, tol)
    out: list[tuple[float, np.ndarray]] = []
    for z, m, loops in zip(zs_all, masks, rings, strict=True):
        for ring in loops:
            closed = bool(np.allclose(ring[0], ring[-1]))
            for P in _split_by(ring, lookup(m, g, ring[:, :2]), closed=closed):
                out.append((z, P if direction == "climb" else P[::-1]))
    out.sort(key=lambda t: -t[0])                         # 从上往下
    added = sorted({round(z, 6) for z, _m in extra}, reverse=True)
    flat_paths: list[np.ndarray] = []
    flat_deg = math.degrees(math.asin(min(1.0, dz_min / so))) if add_cuts else 0.1   # 不加层：只补真平面（同 flat_finish 缺省）
    if flats and slope_from <= 1e-9:
        fr = flat_finish(mesh, c, lo, hi, max_deg=flat_deg, tol=tol, cusp=cusp, stepover=stepover, floor=fl, contain=contain)
        flat_paths = fr["paths"]
        if region is not None:
            rm = np.asarray(region(fr["grid"]), bool)
            flat_paths = [q for P in flat_paths for q in _split_by(P, lookup(rm, fr["grid"], P[:, :2]), False)]
    return {"paths": [P for _z, P in out], "z": [z for z, _P in out], "flat": flat_paths, "levels": levels, "added": added,
            "stepdown": dz, "stepover": so, "flat_deg": flat_deg, "grid": g, "cl": cl}


def _in_poly(pt, P) -> bool:
    """点在封闭折线（XY）里（射线法）"""
    x, y = float(pt[0]), float(pt[1])
    xs, ys = P[:, 0], P[:, 1]
    x2, y2 = np.roll(xs, -1), np.roll(ys, -1)
    cross = (ys > y) != (y2 > y)
    with np.errstate(divide="ignore", invalid="ignore"):
        xi = xs + (y - ys) * (x2 - xs) / (y2 - ys)
    return bool(np.count_nonzero(cross & (x < xi)) % 2)


def _touch(A: np.ndarray, B: np.ndarray, link: float) -> bool:
    """两条等高刀路是不是同一个岛上下相邻（ADR-0359 第 2 条）：封闭环一个套住另一个；开放段最近距离 ≤ link"""
    ca, cb = bool(np.allclose(A[0], A[-1])), bool(np.allclose(B[0], B[-1]))
    if ca and cb:
        return _in_poly(A[0], B) or _in_poly(B[0], A)
    a = A[:: max(1, len(A) // 200), :2]
    b = B[:: max(1, len(B) // 200), :2]
    d = np.hypot(a[:, None, 0] - b[None, :, 0], a[:, None, 1] - b[None, :, 1])
    return float(d.min()) <= link


def area_groups(paths, zs, link: float) -> tuple[list[int], list[set]]:
    """等高刀路按岛分组（ADR-0359 第 2 条）→ (每条刀路的岛号, 每个岛要排在哪些岛之后)。从上往下：只挨一个岛 → 归它；
    一个不挨 → 新岛；挨两个以上 → 新岛（排在它们之后，它们不再往下接）"""
    order = sorted(range(len(paths)), key=lambda i: -zs[i])
    gid = [-1] * len(paths)
    parents: list[set] = []
    last: dict[int, list[int]] = {}                       # 每个岛最近一层的刀路
    closed: set[int] = set()
    k = 0
    while k < len(order):
        z = zs[order[k]]
        same = []
        while k < len(order) and abs(zs[order[k]] - z) < 1e-9:
            same.append(order[k])
            k += 1
        snap = {g_: list(v) for g_, v in last.items() if g_ not in closed}
        now: dict[int, list[int]] = {}
        for i in same:
            hit = sorted(g_ for g_, ids in snap.items() if any(_touch(paths[i], paths[j], link) for j in ids))
            if len(hit) == 1:
                g_ = hit[0]
            else:
                g_ = len(parents)
                parents.append(set(hit))
                closed.update(hit)
            gid[i] = g_
            now.setdefault(g_, []).append(i)
        last.update(now)
    return gid, parents


def area_order(paths, zs, link: float, start=None) -> tuple[list[np.ndarray], int]:
    """等高精加工按岛排序（ADR-0359 第 3 条，对照 Fusion Contour 的 Order by Area）→ (排好的刀路, 岛数)。
    从前面的岛都铣完的岛里挑离刀最近的，岛内从上往下、同一层按最近邻、不反向。只改顺序"""
    if not paths:
        return [], 0
    gid, parents = area_groups(paths, zs, link)
    groups: dict[int, list[int]] = {}
    for i, g_ in enumerate(gid):
        groups.setdefault(g_, []).append(i)
    done: set[int] = set()
    out: list[np.ndarray] = []
    cur = None if start is None else np.asarray(start, float)
    while len(done) < len(groups):
        ready = [g_ for g_ in groups if g_ not in done and parents[g_] <= done]
        if cur is None:
            g_ = min(ready, key=lambda q: (-max(zs[i] for i in groups[q]), q))
        else:
            g_ = min(ready, key=lambda q: min(float(np.hypot(*(paths[i][0, :2] - cur[:2]))) for i in groups[q]))
        done.add(g_)
        for z in sorted({zs[i] for i in groups[g_]}, reverse=True):
            lvl = [paths[i] for i in groups[g_] if zs[i] == z]
            if cur is not None:                           # 同一层按最近邻、不反向：从离刀最近的那条开始
                lvl.sort(key=lambda P: float(np.hypot(*(P[0, :2] - cur[:2]))))
            seg = _order_keep(lvl)
            out += seg
            if seg:
                cur = seg[-1][-1]
    return out, len(groups)


# ---------------------------------------------------------------- 螺旋、放射（ADR-0231，对标清单 B9）
SPIRAL_MAX_DEG = 10.0      # 螺旋靠中心处每段转角上限


def _center_radii(lo, hi, center, r_out):
    lo = np.asarray(lo, float)[:2]
    hi = np.asarray(hi, float)[:2]
    c0 = (lo + hi) / 2 if center is None else np.asarray(center, float)[:2]
    if r_out is None:
        corners = np.array([[lo[0], lo[1]], [hi[0], lo[1]], [hi[0], hi[1]], [lo[0], hi[1]]])
        r_out = float(np.hypot(*(corners - c0).T).max())
    return lo, hi, c0, float(r_out)


def _clip_parts(P: np.ndarray, lo, hi, keep) -> list[np.ndarray]:
    """XY 折线按矩形范围和 keep 剪成连续段（每段至少 2 点）"""
    inb = (P[:, 0] >= lo[0] - 1e-9) & (P[:, 0] <= hi[0] + 1e-9) & (P[:, 1] >= lo[1] - 1e-9) & (P[:, 1] <= hi[1] + 1e-9)
    if keep is not None:
        inb &= np.asarray(keep(P), bool)
    idx = np.nonzero(inb)[0]
    if not len(idx):
        return []
    cuts = np.nonzero(np.diff(idx) > 1)[0]
    return [P[part] for part in np.split(idx, cuts + 1) if len(part) >= 2]


def spiral_xy(stepover: float, c0, r_in: float, r_out: float, ds: float) -> np.ndarray:
    """阿基米德螺线 r = r_in + stepover·θ/2π（逆时针由里向外），沿线点距不超过 ds、每段转角不超过 SPIRAL_MAX_DEG"""
    if stepover <= 0:
        raise ValueError(f"螺旋精加工：行距要大于 0（现在 {stepover:g}）")
    if r_out <= r_in:
        raise ValueError(f"螺旋精加工：外半径 {r_out:g} 要大于内半径 {r_in:g}")
    a = stepover / (2 * math.pi)
    th_end = (r_out - r_in) / a
    dmax = math.radians(SPIRAL_MAX_DEG)
    th = [0.0]
    t = 0.0
    while t < th_end:
        r = r_in + a * t
        t = min(th_end, t + min(dmax, ds / math.hypot(r, a)))
        th.append(t)
    th = np.asarray(th)
    r = r_in + a * th
    return np.column_stack([c0[0] + r * np.cos(th), c0[1] + r * np.sin(th)])


def spiral(mesh: Mesh, c: Cutter, lo, hi, *, stepover: float, center=None, r_in: float = 0.0, r_out: float | None = None,
           inward: bool = False, tol: float = 0.01, floor: float | None = None, keep=None) -> list[np.ndarray]:
    """螺旋精加工（ADR-0231）：中心缺省是 XY 范围中点，外半径缺省盖住整个范围；每圈半径正好增加一个行距；
    超出范围或 keep 为 False 的点剪掉分段。inward = True 由外向里。返回折线列表 (M,3)，按走刀顺序"""
    lo, hi, c0, r_out = _center_radii(lo, hi, center, r_out)
    fl = mesh.zmin if floor is None else float(floor)
    xy = spiral_xy(float(stepover), c0, float(r_in), r_out, min(0.5, c.R / 2))
    parts = _clip_parts(xy, lo, hi, keep)
    out = refine_many(mesh, c, parts, tol, floor=fl) if parts else []
    return [q[::-1] for q in out[::-1]] if inward else out


def radial_spokes(stepover: float, r_in: float, r_out: float) -> tuple[float, list[float]]:
    """放射辐条：N 取 2 的幂，外圈相邻辐条弧长 ≤ 行距；第 i 条（i 二进制末尾 k 个 0）从 行距 / (2^(k+1)·Δθ) 走到外圈，
    i = 0、N/2 走到 r_in。返回 (Δθ, 各条起始半径)"""
    if stepover <= 0:
        raise ValueError(f"放射精加工：行距要大于 0（现在 {stepover:g}）")
    if r_out <= r_in:
        raise ValueError(f"放射精加工：外半径 {r_out:g} 要大于内半径 {r_in:g}")
    n = max(4, 1 << math.ceil(math.log2(2 * math.pi * r_out / stepover)))
    dth = 2 * math.pi / n
    top = int(math.log2(n)) - 1
    starts = []
    for i in range(n):
        k = top if i == 0 else min(top, (i & -i).bit_length() - 1)
        starts.append(float(r_in) if k >= top else max(float(r_in), stepover / (2 ** (k + 1) * dth)))
    return dth, starts


def radial(mesh: Mesh, c: Cutter, lo, hi, *, stepover: float, center=None, r_in: float = 0.0, r_out: float | None = None,
           tol: float = 0.01, floor: float | None = None, keep=None) -> list[np.ndarray]:
    """放射精加工（ADR-0231）：辐条按角度排，相邻方向相反（偶数条向外、奇数条向里），首尾在外圈相连；中心附近按二进制分级少走。
    返回折线列表 (M,3)，按走刀顺序"""
    lo, hi, c0, r_out = _center_radii(lo, hi, center, r_out)
    fl = mesh.zmin if floor is None else float(floor)
    dth, starts = radial_spokes(float(stepover), float(r_in), r_out)
    ds = min(0.5, c.R / 2)
    todo: list[tuple[int, list]] = []
    for i, r0 in enumerate(starts):
        if r0 >= r_out - 1e-9:
            continue
        r = np.linspace(r0, r_out, max(2, math.ceil((r_out - r0) / ds) + 1))
        P = np.column_stack([c0[0] + r * math.cos(i * dth), c0[1] + r * math.sin(i * dth)])
        parts = _clip_parts(P, lo, hi, keep)
        if parts:
            todo.append((i, parts))
    flat = [p for _, parts in todo for p in parts]
    done = iter(refine_many(mesh, c, flat, tol, floor=fl)) if flat else iter(())
    out: list[np.ndarray] = []
    for i, parts in todo:
        qs = [next(done) for _ in parts]
        out += qs if i % 2 == 0 else [q[::-1] for q in qs[::-1]]
    return out


# ---------------------------------------------------------------- 区域（网格上的布尔图）
def dilate_mask(mask: np.ndarray, r_cells: float) -> np.ndarray:
    """布尔图按圆盘（半径 r_cells 格）膨胀：每一行偏移 dy 上做宽 2w+1 的滑动“或”（累加和），再错行合并"""
    if r_cells <= 0:
        return mask.copy()
    ny, nx = mask.shape
    r = math.floor(r_cells)
    out = np.zeros_like(mask)
    cs = np.concatenate([np.zeros((ny, 1), np.int32), np.cumsum(mask, axis=1, dtype=np.int32)], axis=1)
    rows: dict[int, np.ndarray] = {}
    for dy in range(-r, r + 1):
        w = math.floor(math.sqrt(max(r_cells * r_cells - dy * dy, 0.0)))
        if w not in rows:
            j = np.arange(nx)
            rows[w] = (cs[:, np.minimum(j + w + 1, nx)] - cs[:, np.maximum(j - w, 0)]) > 0
        rw = rows[w]
        if dy >= 0:
            out[dy:] |= rw[:ny - dy]
        else:
            out[:dy] |= rw[-dy:]
    return out


def lookup(mask: np.ndarray, g: NodeGrid, xy) -> np.ndarray:
    """XY 点落在最近结点的布尔值（网格外为 False）"""
    P = np.asarray(xy, float).reshape(-1, 2)
    j = np.rint((P[:, 0] - g.x0) / g.h).astype(np.int64)
    i = np.rint((P[:, 1] - g.y0) / g.h).astype(np.int64)
    ok = (i >= 0) & (i < g.ny) & (j >= 0) & (j < g.nx)
    out = np.zeros(len(P), bool)
    out[ok] = mask[i[ok], j[ok]]
    return out


def cusp_stepover(c: Cutter, cusp: float) -> float | None:
    """残留高度 → 行距（圆角半径 rc 的刀在平面上：2·√(2·rc·c − c²)）；平底刀没有圆角，返回 None（要人给行距）"""
    if c.rc <= 0:
        return None
    cc = min(float(cusp), c.rc)
    return 2.0 * math.sqrt(max(2.0 * c.rc * cc - cc * cc, 0.0))


def _split_by(path: np.ndarray, ok: np.ndarray, closed: bool) -> list[np.ndarray]:
    """折线按每点的 ok 切成连续为 True 的段；闭环全 True 时原样返回，否则从断开处转过来再切"""
    if ok.all():
        return [path]
    if not ok.any():
        return []
    if closed:
        body, okb = path[:-1], ok[:-1]
        k = int(np.nonzero(~okb)[0][0])
        body, okb = np.roll(body, -k, axis=0), np.roll(okb, -k)
        path, ok = body, okb
    idx = np.nonzero(ok)[0]
    cuts = np.nonzero(np.diff(idx) > 1)[0]
    return [path[p] for p in np.split(idx, cuts + 1) if len(p) >= 2]


# ---------------------------------------------------------------- 陡缓分区（B5）
def steep_shallow(mesh: Mesh, c: Cutter, lo, hi, *, tol: float = 0.01, cusp: float = 0.005, stepover: float | None = None,
                  stepdown: float | None = None, stepdown_max: float | None = None, threshold_deg: float = 45.0, overlap: float | None = None,
                  wall_clearance: float = 0.0, angle_deg=None, floor: float | None = None,
                  region=None, contain=None, flat_deg: float | None = None, shallow_type: str = "parallel",
                  continuous: bool = False, smooth: float = 0.0, junction: bool = False) -> dict:
    """陡缓分区精加工（ADR-0168 第 2 节 3）：陡处（零件面与水平面夹角 ≥ 分界角）走等高，缓处走平行；
    两区各向外扩“重叠距离”，接缝不留台阶。lo / hi：XY 加工范围（零件外形）。
    层深：给了 stepdown 就固定；否则按残留高度——两层之间陡区里最缓处要求的层深（行距 × sin 坡度）不够就在中间加层。
    contain：刀心不出的范围（g → mask，毛坯侧面那几边，ADR-0173），与 region 不同，两区往外扩重叠距离时也不出它。
    angle_deg = "slope"：缓区的平行刀路沿缓区的等高线方向（与主坡向垂直，ADR-0188）；flat_deg：坡度小于它的地方让给平坦区工序（`flat_finish`）。
    shallow_type = "scallop"：缓区走等残高（从缓区外形往里一圈圈偏置，ADR-0269）；continuous：陡区相邻两层一一对应的闭环接成螺旋（ADR-0269），
    缓区走等残高时缓区的圈也接成螺旋（ADR-0368，同 scallop(spiral=True)）。
    返回 {"steep": [闭环或折线 (M,3)，从上往下], "shallow": [折线]（往复）, "stepover", "levels", "grid", "cl",
    "steep_level": 每条陡区刀路所在的层号（螺旋取起点那层）, "steep_group": 每条陡区刀路属于第几面墙（陡区外扩带的连通区）}。"""
    if shallow_type not in ("parallel", "scallop"):
        raise ValueError(f"缓区刀路只能是 parallel / scallop：{shallow_type}")
    fl = mesh.zmin if floor is None else float(floor)
    so = stepover if stepover is not None else cusp_stepover(c, cusp)
    if so is None:
        raise ValueError("平底刀没有圆角，残留高度定不了行距：请填行距")
    ov = so if overlap is None else float(overlap)
    h = waterline_grid_step(c, tol, cap=min(0.5, so))
    g = NodeGrid.cover(lo, hi, h, c.R + h)
    cl = cl_grid(mesh, c, g)
    on = cl["kind"] != 0
    if region is not None:                               # 只在给定区域里（三维残料精加工用；两区往外扩重叠距离时可以出这个区域）
        on &= np.asarray(region(g), bool)
    cm = None if contain is None else np.asarray(contain(g), bool)
    if cm is not None:                                   # 刀心不出的范围（毛坯侧面，ADR-0173）：往外扩重叠距离也不出
        on &= cm
    sl = slope_deg(cl["normal"])
    steep = on & (sl >= threshold_deg)
    shallow = on & ~steep
    if flat_deg is not None:                             # 平坦区让给平坦区工序（ADR-0188）；重叠带照样往外扩
        shallow &= sl >= float(flat_deg)
    if angle_deg == "slope":
        angle_deg = contour_angle_deg(cl["normal"], shallow)
    steep_k = dilate_mask(steep, ov / h)
    shallow_k = dilate_mask(shallow, ov / h)
    if cm is not None:
        steep_k &= cm
        shallow_k &= cm
    if wall_clearance > 0:
        shallow_k &= ~dilate_mask(steep, wall_clearance / h)
    # 层
    levels: list[float] = []
    if steep.any():
        zs = cl["z"][steep]
        # 层一直排到陡区外扩带里刀位最低处（ADR-0183）：刀贴着竖墙往下时刀位是相邻两结点间的一道“竖崖”（墙根那边的结点
        # 已落在底面上、算缓区），只排到陡区结点最低处会让墙下段留给平行走刀的第一刀整段刮掉（Ø20 球刀刮 5 mm）
        zk = cl["z"][steep_k & on]
        z_top, z_bot = float(zs.max()), max(float(min(zs.min(), zk.min())), fl)
        if stepdown is not None:
            n = max(1, math.ceil((z_top - z_bot) / float(stepdown) - 1e-9))
            levels = list(np.linspace(z_top, z_bot, n + 1))
        else:
            sin_a = np.sin(np.radians(sl[steep]))
            need = so * sin_a                         # 每个陡区结点要求的层深
            cap = so if stepdown_max is None else min(so, float(stepdown_max))   # 层深不超过刀具样本切深（ADR-0184）
            need = np.minimum(need, cap)

            def split(z1, z0, depth):
                band = (zs <= z1 + 1e-9) & (zs >= z0 - 1e-9)
                req = float(need[band].min()) if band.any() else min(z1 - z0, cap)
                if z1 - z0 <= req + 1e-9 or depth > 3:
                    return [z0]
                n = math.ceil((z1 - z0) / max(req, 1e-3) - 1e-9)
                zz = list(np.linspace(z1, z0, n + 1))
                return [q for a, b in itertools.pairwise(zz) for q in split(a, b, depth + 1)]

            n0 = max(1, math.ceil((z_top - z_bot) / cap - 1e-9))
            base = list(np.linspace(z_top, z_bot, n0 + 1))
            levels = [base[0]]
            for z1, z0 in itertools.pairwise(base):
                levels += split(z1, z0, 0)
    steep_paths: list[np.ndarray] = []
    steep_lv: list[int] = []
    full: list[bool] = []                                # 整圈都在陡区里的闭环（连续螺旋只接这种）
    for k, loops in enumerate(waterlines(mesh, c, cl, g, levels, tol)):
        for ring in loops:
            segs = _split_by(ring, lookup(steep_k, g, ring[:, :2]), closed=True)
            steep_paths += segs
            steep_lv += [k] * len(segs)
            full += [len(segs) == 1 and segs[0] is ring] * len(segs)
    if continuous and steep_paths:
        gap = 2.0 * so + (max(-np.diff(levels).max(), 0.0) if len(levels) > 1 else 0.0) / math.tan(math.radians(max(threshold_deg, 5.0)))
        steep_paths, steep_lv = spiralize(mesh, c, steep_paths, steep_lv, full, levels, gap, floor=fl, step=h)   # 点距同等高环（弦高不超过公差）
    lab, _n = _label(steep_k)
    steep_grp = []
    for P in steep_paths:                                # 一条刀路属于它多数点所在的连通区
        la = _lab_at(lab, g, P[:, :2])
        steep_grp.append(int(np.bincount(la[la > 0]).argmax()) if (la > 0).any() else 0)
    n_sh_spiral = 0
    if not shallow.any():
        shallow_paths = []
    elif shallow_type == "scallop":                      # 等残高（ADR-0269）：区域 = 缓区外扩重叠距离（同平行）
        sh = scallop(mesh, c, (g.x0, g.y0), (g.x0 + (g.nx - 1) * h, g.y0 + (g.ny - 1) * h), tol=tol, cusp=cusp, stepover=so,
                     region=lambda g2: lookup(shallow_k, g, g2.nodes()).reshape(g2.ny, g2.nx), floor=fl,
                     smooth=smooth, junction=junction,                          # 偏置倒圆、交汇处补刀（ADR-0270 第 7 条）
                     spiral=continuous)                                         # 连续螺旋：缓区等残高也接（ADR-0368）
        shallow_paths, n_sh_spiral = sh["paths"], int(sh.get("spirals", 0))
    else:
        shallow_paths = parallel(mesh, c, (g.x0, g.y0), (g.x0 + (g.nx - 1) * h, g.y0 + (g.ny - 1) * h), stepover=so,
                                 angle_deg=angle_deg, tol=tol, floor=fl, keep=lambda P: lookup(shallow_k, g, P))
    return {"steep": steep_paths, "shallow": shallow_paths, "stepover": so, "levels": levels, "grid": g, "cl": cl,
            "steep_mask": steep, "shallow_mask": shallow, "angle_deg": angle_deg, "steep_level": steep_lv, "steep_group": steep_grp,
            "shallow_spirals": n_sh_spiral}


def _label(mask):
    """布尔图的连通区（8 邻接）：(标号图, 个数)，0 = 不在区里"""
    from scipy import ndimage

    return ndimage.label(np.asarray(mask, bool), structure=np.ones((3, 3), int))


def _lab_at(lab, g: NodeGrid, xy) -> np.ndarray:
    P = np.asarray(xy, float).reshape(-1, 2)
    j = np.clip(np.rint((P[:, 0] - g.x0) / g.h).astype(np.int64), 0, g.nx - 1)
    i = np.clip(np.rint((P[:, 1] - g.y0) / g.h).astype(np.int64), 0, g.ny - 1)
    return lab[i, j]


def _resample_closed(ring: np.ndarray, n: int, start_xy=None) -> np.ndarray:
    """闭环（首尾相同）按弧长等分成 n 点（不重复首点）；给了 start_xy 就从离它最近的点开始"""
    P = np.asarray(ring, float)
    if not np.allclose(P[0], P[-1]):
        P = np.vstack([P, P[:1]])
    if start_xy is not None:
        k = int(np.argmin(np.hypot(*(P[:-1, :2] - np.asarray(start_xy)[:2]).T)))
        P = np.vstack([np.roll(P[:-1], -k, axis=0), P[k:k + 1]])
    seg = np.hypot(*np.diff(P[:, :2], axis=0).T)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    t = np.linspace(0.0, s[-1], n, endpoint=False)
    return np.column_stack([np.interp(t, s, P[:, 0]), np.interp(t, s, P[:, 1]), np.interp(t, s, P[:, 2])])


def spiralize(mesh: Mesh, c: Cutter, paths, lv, full, levels, gap: float, *, floor: float | None = None, step: float = 0.5):
    """陡区连续螺旋（ADR-0269 决策 2）：相邻两层各一个整圈闭环、一一对应（下层环每点离上层环不超过 gap，两边都只有这一个候选）时接成螺旋。
    螺旋上第 k 点（共 N 点）的 XY = 两环第 k 点按 t = k/N 插值，Z = 上层 + t ×（下层 − 上层），再与精确刀位取大（只抬、不过切）；
    一串接完，最后一层整圈再走一遍。对不上的环、断开的段原样留着。返回 (paths, 层号)。"""
    fl = mesh.zmin if floor is None else float(floor)
    idx = [i for i, f in enumerate(full) if f]
    by_lv: dict[int, list[int]] = {}
    for i in idx:
        by_lv.setdefault(lv[i], []).append(i)

    def near(a, b) -> bool:                              # 环 b 的每点离环 a 不超过 gap
        A, B = paths[a][:, :2], paths[b][:, :2]
        sa = A[:: max(1, len(A) // 400)]
        d = np.sqrt(((B[:, None, :] - sa[None, :, :]) ** 2).sum(-1)).min(1) if len(B) * len(sa) < 4e6 else None
        if d is None:
            return False
        step_a = float(np.hypot(*np.diff(sa, axis=0).T).max()) if len(sa) > 1 else 0.0
        return float(d.max()) <= gap + step_a

    nxt: dict[int, int] = {}
    for k in sorted(by_lv):
        below = by_lv.get(k + 1, [])
        for a in by_lv[k]:
            cand = [b for b in below if near(a, b) and near(b, a)]
            if len(cand) == 1:
                back = [a2 for a2 in by_lv[k] if near(a2, cand[0]) and near(cand[0], a2)]
                if back == [a]:
                    nxt[a] = cand[0]
    has_prev = set(nxt.values())
    used: set[int] = set()
    out, out_lv = [], []
    for a in sorted(nxt, key=lambda i: (lv[i], i)):
        if a in has_prev or a in used:
            continue
        chain = [a]
        while chain[-1] in nxt:
            chain.append(nxt[chain[-1]])
        used.update(chain)
        pts = []
        cur = None
        for u, v in itertools.pairwise(chain):
            L = float(np.hypot(*np.diff(paths[u][:, :2], axis=0).T).sum())
            n = max(16, math.ceil(L / step))
            A = _resample_closed(paths[u], n, cur)
            B = _resample_closed(paths[v], n, A[0, :2])
            t = np.arange(n) / n
            xy = A[:, :2] + t[:, None] * (B[:, :2] - A[:, :2])
            z = levels[lv[u]] + t * (levels[lv[v]] - levels[lv[u]])
            z = np.maximum(z, np.maximum(drop(mesh, c, xy)["z"], fl))
            pts.append(np.column_stack([xy, z]))
            cur = B[0, :2]
        last = _resample_closed(paths[chain[-1]], max(16, len(paths[chain[-1]])), cur)
        last = np.vstack([last, last[:1]])
        last[:, 2] = np.maximum(last[:, 2], np.maximum(drop(mesh, c, last[:, :2])["z"], fl))   # 重新取点后弦上的点也按精确刀位抬
        pts.append(last)
        out.append(np.vstack(pts))
        out_lv.append(lv[chain[0]])
    rest = [i for i in range(len(paths)) if i not in used]
    return [paths[i] for i in rest] + out, [lv[i] for i in rest] + out_lv


def steep_order(paths, lv, grp, mode: str = "level", start=None) -> list[np.ndarray]:
    """陡区刀路的顺序（ADR-0269 决策 4）：level = 按最近邻（原来的做法）；region = 一面墙（陡区外扩带的连通区）铣到底再换下一面，
    墙内从上往下、同一层按最近邻，墙与墙按最近邻接"""
    if mode == "level":
        return order_paths(paths, start=start)
    if mode != "region":
        raise ValueError(f"陡区顺序只能是 level / region：{mode}")
    groups: dict[int, list[int]] = {}
    for i, gi in enumerate(grp):
        groups.setdefault(gi, []).append(i)
    out: list[np.ndarray] = []
    cur = None if start is None else np.asarray(start, float)
    todo = set(groups)
    while todo:
        if cur is None:
            gi = min(todo, key=lambda q: (min(lv[i] for i in groups[q]), q))
        else:
            gi = min(todo, key=lambda q: min(float(np.hypot(*(paths[i][0, :2] - cur[:2]))) for i in groups[q]))
        todo.discard(gi)
        for k in sorted({lv[i] for i in groups[gi]}):
            seg = order_paths([paths[i] for i in groups[gi] if lv[i] == k], start=cur)
            out += seg
            if seg:
                cur = seg[-1][-1]
    return out


# ---------------------------------------------------------------- 平坦区、主坡向（ADR-0188，书 15 章⑤）
def main_slope_deg(normal, mask) -> float | None:
    """区域里零件面的主坡向（水平面里的下坡方向所在直线，0–180°）：面法向的水平分量按“倍角”平均（朝东、朝西的坡算同一个方向），
    权重是水平分量的长短（越陡越算数）。区域里没有坡（全水平）或各向抵消时返回 None"""
    n = np.asarray(normal, float)[np.asarray(mask, bool)]
    if n.size == 0:
        return None
    w = np.hypot(n[:, 0], n[:, 1])
    phi = 2.0 * np.arctan2(n[:, 1], n[:, 0])
    cx, cy = float((w * np.cos(phi)).sum()), float((w * np.sin(phi)).sum())
    if math.hypot(cx, cy) <= 1e-6 * max(float(w.sum()), 1e-12):
        return None
    return math.degrees(math.atan2(cy, cx) / 2.0) % 180.0


def contour_angle_deg(normal, mask) -> float | None:
    """平行刀路沿等高线方向（与主坡向垂直）：缓区被陡带隔成长条时，刀路顺着长条走，跨陡带的抬刀少；没有主坡向返回 None"""
    a = main_slope_deg(normal, mask)
    return None if a is None else (a + 90.0) % 180.0


def _profile(R: float, rc: float, x: np.ndarray) -> np.ndarray:
    """平底 / 圆鼻 / 球头刀过刀轴的截面下轮廓：刀尖平面以上的高度（|x| > R 为 inf）"""
    ax = np.abs(x)
    flat = R - rc
    z = np.where(ax <= flat, 0.0, rc - np.sqrt(np.maximum(rc * rc - (ax - flat) ** 2, 0.0)))
    return np.where(ax <= R + 1e-12, z, np.inf)


def tilted_cusp(R: float, rc: float, s: float, theta_deg: float, n: int = 4001) -> float:
    """倾角 θ 的平面上、行距 s（沿下坡方向量的水平距离）相邻两刀之间的残留高度（垂直于面量），数值算：
    两刀各自压到面上（刀尖平面高度 = max(面 − 轮廓)），取两轮廓的下包络减去面，取最大值，再乘 cos θ 换成垂直于面"""
    t = math.tan(math.radians(theta_deg))
    x = np.linspace(-R, R + s, n)
    surf = t * x

    def env(p):
        prof = _profile(R, rc, x - p)
        d = np.where(np.isfinite(prof), surf - prof, -np.inf)
        k = int(np.argmax(d))
        return np.where(np.isfinite(prof), float(d[k]) + prof, np.inf), k
    (e0, k0), (e1, k1) = env(0.0), env(s)
    lo = np.minimum(e0, e1)[k0:k1 + 1]                  # 两刀接触点之间（斜面上接触点不在刀轴下）
    return float(np.max(lo - surf[k0:k1 + 1])) * math.cos(math.radians(theta_deg))


def flat_stepover(c: Cutter, cusp: float, max_deg: float) -> float:
    """平坦区（坡度 ≤ max_deg）的行距：0 ~ max_deg 各倾角里残留高度都不超过 cusp 的最大行距（二分，最多 2R）。
    平底、圆鼻刀的平底在水平面上不留残高，所以行距能比球刀大得多；倾角越大越小"""
    R, rc = float(c.R), float(c.rc)
    angles = np.linspace(0.0, float(max_deg), 6)

    def worst(s):
        return max(tilted_cusp(R, rc, s, a) for a in angles)
    lo, hi = 1e-3, 2.0 * R * 0.999
    if worst(hi) <= cusp:
        return hi
    for _ in range(40):
        m = 0.5 * (lo + hi)
        lo, hi = (m, hi) if worst(m) <= cusp else (lo, m)
    return lo


def flat_finish(mesh: Mesh, c: Cutter, lo, hi, *, max_deg: float = 0.1, tol: float = 0.01, cusp: float = 0.005,
                stepover: float | None = None, overlap: float | None = None, angle_deg=None, floor: float | None = None,
                contain=None) -> dict:
    """平坦区精加工（ADR-0188，书 15 章⑤）：只铣坡度 < max_deg 的地方（缺省 0.1°，即真平面），平行往复，适合圆鼻刀——行距按 0 ~ max_deg 各倾角的
    残留高度定（`flat_stepover`，按区域里实际最陡处）：真平面上平底不留残高，行距接近刀径；
    但平底在斜面上留台阶——5° 斜面上 Ø10 R1 圆鼻刀残高 0.005 的行距只有约 0.2，比同径球刀（约 0.45）还小，这时不如用球刀——所以缺省只认真平面（书 15 章⑤原想 5°，施工时按残高算出来改的）。陡缓分区工序写 flat_deg = max_deg 时把这些地方让给本工序。
    angle_deg = "slope" 时刀路沿区域的等高线方向。返回 {"paths", "stepover", "mask", "angle_deg", "grid", "cl"}"""
    fl = mesh.zmin if floor is None else float(floor)
    h = waterline_grid_step(c, tol, cap=0.5)
    g = NodeGrid.cover(lo, hi, h, c.R + h)
    cl = cl_grid(mesh, c, g)
    on = cl["kind"] != 0
    cm = None if contain is None else np.asarray(contain(g), bool)
    if cm is not None:
        on &= cm
    sl = slope_deg(cl["normal"])
    flat = on & (cl["kind"] == 1) & (sl < float(max_deg))      # 只认面内接触：刀骑在凸棱上（边、顶点接触）的结点法向是过渡的，棱顶看着“平”
    worst = float(sl[flat].max()) if flat.any() else 0.0          # 行距按区域里实际最陡的面算（真平面上平底不留残高，行距最大）
    so = float(stepover) if stepover is not None else flat_stepover(c, cusp, worst)
    ov = min(so, c.R) if overlap is None else float(overlap)      # 重叠带缺省不超过刀半径（平面上行距接近刀径，按行距扩会扩到坡上去）
    keep = dilate_mask(flat, ov / h)
    if cm is not None:
        keep &= cm
    ang = contour_angle_deg(cl["normal"], flat) if angle_deg == "slope" else angle_deg
    paths = parallel(mesh, c, (g.x0, g.y0), (g.x0 + (g.nx - 1) * h, g.y0 + (g.ny - 1) * h), stepover=so, angle_deg=ang,
                     tol=tol, floor=fl, keep=lambda P: lookup(keep, g, P)) if flat.any() else []
    return {"paths": paths, "stepover": so, "mask": flat, "slope_max_deg": worst, "angle_deg": ang, "grid": g, "cl": cl}


# ---------------------------------------------------------------- 刀路 → 中间格式动作
def _lead(mesh: Mesh, c: Cutter, p: np.ndarray, d: np.ndarray, r: float, floor: float, *, out: bool) -> list[np.ndarray]:
    """竖直面内四分之一圆弧进退刀。p：刀路端点；d：刀路在 p 处的走向（XY）。
    进刀：圆心在 p 正上方 r，从 (p − d·r, z + r) 沿圆弧下到 p，到 p 时刚好沿 d 走；退刀对称（从 p 沿 d 往前上去）。
    圆弧碰零件就不用，返回 []（改直上直下）。"""
    n = float(np.hypot(d[0], d[1]))
    if n < 1e-9 or r <= 0:
        return []
    t = np.asarray(d[:2], float) / n
    a = np.linspace(0.0, math.pi / 2, 7)
    sgn = 1.0 if out else -1.0
    xy = p[:2][None] + sgn * t[None] * (r * np.cos(a))[:, None]
    arc = np.column_stack([xy, p[2] + r - r * np.sin(a)])       # a=0 在高处，a=π/2 在 p
    if out:
        arc = arc[::-1]
    cz = np.maximum(drop(mesh, c, arc[:, :2])["z"], floor)
    if (cz > arc[:, 2] + 1e-9).any():
        return []
    return list(arc)


def path_moves(mesh: Mesh, c: Cutter, paths, *, safe: float, f: float, f_plunge: float, link_max: float,
               lead_r: float = 0.0, floor: float = -np.inf, comment: str | None = None,
               feed_plane: float = -np.inf, stay_down: float = 0.0, tol: float = 0.01, link_ok=None) -> list[dict]:
    """刀路折线（各自 (M,3)）→ 中间格式动作：第一条从安全高度下刀；相邻两条首尾距离不超过 link_max 且直线连过去不碰零件，
    就贴着零件走过去（不抬刀）；否则退到安全高度再过去。进退刀用竖直面内的四分之一圆弧（半径 lead_r，碰零件就改直上直下）。
    下刀：快移只到“进给高度”= max(进刀点 + 1, feed_plane)，再按下刀进给下去。零件上面还有前道工序留的料（开粗的台阶、余量），
    零件网格看不见它们，调用方要把 feed_plane 设在毛坯顶面以上，免得快移切料。
    stay_down（ADR-0169）：直线连不过去、但首尾距离不超过它时，沿零件表面走过去（刀位按 tol 加密），不抬刀——
    残料区、分区边上的短刀路很多，每段都抬刀会满屏快移。
    link_ok（ADR-0268）：给了就是 XY 点列 → 能不能走（避让区域、避开的面）；贴着零件连过去、进退刀圆弧经过的点都要能走，否则抬刀 / 直上直下。"""
    out: list[dict] = []
    ok_ = (lambda q: True) if link_ok is None else (lambda q: bool(link_ok(np.asarray(q, float)[:, :2])))

    def lead(*a, **k):
        arc = _lead(*a, **k)
        return arc if not arc or ok_(np.array(arc)) else []
    if comment:
        out.append({"t": "comment", "text": comment})
    cur = prev_in = None
    for P in paths:
        P = np.asarray(P, float)
        if len(P) < 2:
            continue
        s = P[0]
        linked = False
        if cur is not None and float(np.hypot(*(s[:2] - cur[:2]))) <= link_max:
            k = max(2, math.ceil(float(np.hypot(*(s[:2] - cur[:2]))) / 0.1) + 1)
            tt = np.linspace(0, 1, k)[:, None]
            L = cur[None] + tt * (s - cur)[None]
            cz = np.maximum(drop(mesh, c, L[:, :2])["z"], floor)
            if (cz <= L[:, 2] + 1e-9).all() and ok_(L):
                out.append({"t": "feed", "x": float(s[0]), "y": float(s[1]), "z": float(s[2]), "f": f})
                linked = True
        if not linked and cur is not None and float(np.hypot(*(s[:2] - cur[:2]))) <= stay_down:
            Lf = refine_many(mesh, c, [np.array([cur[:2], s[:2]])], tol, floor=floor)[0]
            if ok_(Lf):
                for q in Lf[1:]:
                    out.append({"t": "feed", "x": float(q[0]), "y": float(q[1]), "z": float(q[2]), "f": f})
                out[-1]["z"] = float(s[2])
                linked = True
        if not linked:
            if cur is not None:
                lo_ = lead(mesh, c, cur, cur - prev_in, lead_r, floor, out=True)
                for q in lo_[1:]:
                    out.append({"t": "feed", "x": float(q[0]), "y": float(q[1]), "z": float(q[2]), "f": f, "lead": True})
                out.append({"t": "rapid", "x": out[-1]["x"], "y": out[-1]["y"], "z": safe})
            li = lead(mesh, c, s, P[1] - s, lead_r, floor, out=False)
            first = li[0] if li else s
            out.append({"t": "rapid", "x": float(first[0]), "y": float(first[1]), "z": safe})
            zf = min(safe, max(float(first[2]) + 1.0, feed_plane))
            if zf < safe:
                out.append({"t": "rapid", "x": float(first[0]), "y": float(first[1]), "z": zf})
            out.append({"t": "feed", "x": float(first[0]), "y": float(first[1]), "z": float(first[2]), "f": f_plunge, "entry": True})
            for q in li[1:]:
                out.append({"t": "feed", "x": float(q[0]), "y": float(q[1]), "z": float(q[2]), "f": f_plunge, "lead": True})
        for q in P[1:]:
            out.append({"t": "feed", "x": float(q[0]), "y": float(q[1]), "z": float(q[2]), "f": f})
        cur = P[-1]
        prev_in = P[-2]
    if cur is not None:
        lo_ = lead(mesh, c, cur, cur - prev_in, lead_r, floor, out=True)
        for q in lo_[1:]:
            out.append({"t": "feed", "x": float(q[0]), "y": float(q[1]), "z": float(q[2]), "f": f, "lead": True})
        out.append({"t": "rapid", "x": out[-1]["x"], "y": out[-1]["y"], "z": safe})
    return out


def order_paths(paths, start=None) -> list[np.ndarray]:
    """按最近邻排顺序（闭环可从任一点开始，这里只比首点；折线可反向走）"""
    todo = [np.asarray(p, float) for p in paths if len(p) >= 2]
    out: list[np.ndarray] = []
    cur = None if start is None else np.asarray(start, float)
    while todo:
        if cur is None:
            out.append(todo.pop(0))
        else:
            best, bi, rev = math.inf, 0, False
            for i, p in enumerate(todo):
                closed = bool(np.allclose(p[0], p[-1]))
                d0 = float(np.hypot(*(p[0, :2] - cur[:2]))) + abs(p[0, 2] - cur[2])
                d1 = math.inf if closed else float(np.hypot(*(p[-1, :2] - cur[:2]))) + abs(p[-1, 2] - cur[2])
                if d0 < best:
                    best, bi, rev = d0, i, False
                if d1 < best:
                    best, bi, rev = d1, i, True
            p = todo.pop(bi)
            out.append(p[::-1] if rev else p)
        cur = out[-1][-1]
    return out


def moves_check(mesh: Mesh, c: Cutter, moves, tol: float, *, floor: float = -np.inf) -> list[str]:
    """动作表自查：切削和快移都按 check 查（快移碰零件也是撞刀）"""
    pts = [(m["x"], m["y"], m["z"]) for m in moves if m["t"] in ("feed", "rapid")]
    return check(mesh, c, np.array(pts, float), tol, floor=floor) if pts else []


# ---------------------------------------------------------------- 清根（B7）
def _chain(points: np.ndarray, link: float) -> list[np.ndarray]:
    """散点串成折线：从只有一个近邻的点（端点）开始，每次走到最近的没走过的点（距离 ≤ link）"""
    # 先合并挨得很近的点（横、竖两个方向的网格边会在同一处各找到一个点），免得串的时候来回跳
    keep_pts: list[np.ndarray] = []
    grid: dict[tuple[int, int], list[int]] = {}
    r_merge = link / 6
    for p in points:
        cx, cy = math.floor(p[0] / r_merge), math.floor(p[1] / r_merge)
        dup = False
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for k in grid.get((cx + dx, cy + dy), ()):
                    if math.hypot(*(keep_pts[k] - p)) < r_merge:
                        dup = True
                        break
        if not dup:
            grid.setdefault((cx, cy), []).append(len(keep_pts))
            keep_pts.append(p)
    points = np.array(keep_pts)
    n = len(points)
    if n < 2:
        return []
    cell = link
    key = {}
    for i, (x, y) in enumerate(points):
        key.setdefault((math.floor(x / cell), math.floor(y / cell)), []).append(i)

    def near(i):
        x, y = points[i]
        cx, cy = math.floor(x / cell), math.floor(y / cell)
        out = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in key.get((cx + dx, cy + dy), ()):
                    if j != i:
                        d = math.hypot(points[j][0] - x, points[j][1] - y)
                        if d <= link:
                            out.append((d, j))
        return sorted(out)

    nb = [near(i) for i in range(n)]
    used = np.zeros(n, bool)
    order = sorted(range(n), key=lambda i: len(nb[i]))        # 端点（近邻少）先开头
    lines = []
    for s in order:
        if used[s]:
            continue
        line = [s]
        used[s] = True
        cur = s
        while True:
            back = points[cur] - points[line[-2]] if len(line) >= 2 else None
            nxt = None
            for _d, j in nb[cur]:
                if used[j]:
                    continue
                if back is not None and float(np.dot(points[j] - points[cur], back)) <= 0:
                    used[j] = True                    # 往回的点（同一处横竖两条网格边各找到的）：丢掉
                    continue
                nxt = j
                break
            if nxt is None:
                break
            used[nxt] = True
            line.append(nxt)
            cur = nxt
        if len(line) >= 2:
            if len(line) > 3 and math.hypot(*(points[line[0]] - points[line[-1]])) <= 2 * link:
                line.append(line[0])                  # 首尾挨着：闭环
            lines.append(points[line])
    return lines


def _crease_locate(mesh: Mesh, c: Cutter, A, B, tol: float, fl: float, h: float) -> np.ndarray:
    """A、B 两点分在折痕两侧（接触面不同）：按法向二分到 tol/2，取刀位低的一端，再往低的一侧挪 tol/2"""
    A, B = np.array(A, float), np.array(B, float)
    na = drop(mesh, c, A)["normal"]
    nb_ = drop(mesh, c, B)["normal"]
    w = float(np.hypot(*(B[0] - A[0]))) if len(A) else h
    for _ in range(max(1, math.ceil(math.log2(max(w / max(tol / 2, 1e-6), 2.0))))):
        M = 0.5 * (A + B)
        nm = drop(mesh, c, M)["normal"]
        to_b = (nm * na).sum(-1) >= (nm * nb_).sum(-1)      # 中点法向更像 A 端的，折痕在中点和 B 之间
        A = np.where(to_b[:, None], M, A)
        B = np.where(to_b[:, None], B, M)
        na = np.where(to_b[:, None], nm, na)
        nb_ = np.where(to_b[:, None], nb_, nm)
    # 取两端里刀位低的一端（陡壁处刀位面是“悬崖”：高的一侧是刀搭在棱上，低的一侧才是清根位置）
    za = np.maximum(drop(mesh, c, A)["z"], fl)
    zb = np.maximum(drop(mesh, c, B)["z"], fl)
    low_a = (za <= zb)[:, None]
    P = np.where(low_a, A, B)
    u = P - np.where(low_a, B, A)
    u /= np.maximum(np.hypot(u[:, 0], u[:, 1]), 1e-12)[:, None]
    return P + u * (tol / 2)                             # 再往低的一侧挪 tol/2：相邻两点连线（弦）不会蹭到悬崖上面


def side_region(lo, hi, sides):
    """刀心不出零件外形的哪几边（ADR-0173）：sides = (x 小, x 大, y 小, y 大) 四个布尔，True 的那边刀心不出 lo–hi。
    返回 g → mask 的函数，给 steep_shallow / pencil / scallop 的 region 用"""
    def f(g: NodeGrid) -> np.ndarray:
        X, Y = np.meshgrid(g.x0 + np.arange(g.nx) * g.h, g.y0 + np.arange(g.ny) * g.h)
        m = np.ones(X.shape, bool)
        if sides[0]:
            m &= X >= lo[0] - 1e-9
        if sides[1]:
            m &= X <= hi[0] + 1e-9
        if sides[2]:
            m &= Y >= lo[1] - 1e-9
        if sides[3]:
            m &= Y <= hi[1] + 1e-9
        return m
    return f


PENCIL_ORDERS = ("shortest", "inside_out", "outside_in")
PENCIL_DIRS = ("any", "climb", "conventional", "both")
PENCIL_UPDOWN = ("both", "down", "up")


def pencil(mesh: Mesh, c: Cutter, lo, hi, *, tol: float = 0.01, bitangency_deg: float = 20.0, n_offsets: int = 0,
           stepover: float | None = None, floor: float | None = None, min_length: float | None = None, region=None,
           overthickness: float = 0.0, order: str | None = None, direction: str = "any", updown: str = "both",
           unlimited: bool = False, slope_from: float = 0.0, slope_to: float = 90.0) -> list[np.ndarray]:
    """清根（ADR-0168 第 2 节 5）：刀同时碰两个面的地方（相邻两刀位接触点法向夹角 > 双切角，且刀位面在这里是内凹折痕），
    二分定到 tol，串成线，按 tol 加密；n_offsets > 0 时在两侧各加 n 条，间距 stepover。短于 min_length（缺省刀具半径）的线不要。
    region：区域布尔图（与内部网格同形状）的生成函数 g → mask，缺省整个零件。
    对标参数（ADR-0271）：overthickness 找折痕时刀加厚（找比刀尖圆角大的内圆角），出刀路仍按真刀；order None = 生成顺序（原样），
    shortest / inside_out / outside_in；direction any / climb / conventional / both；updown both / down / up（在 Z 拐点处拆开、每段同向）。
    ADR-0360：unlimited = 不限偏置——两侧一直偏置到加厚刀（参考刀）留下的残料区外，每条只留在残料区里的部分（要 overthickness > 0）；
    slope_from / slope_to = 坡度范围，按清根线本身的倾角（0° 水平折痕、90° 竖直折痕，对照 PowerMill 清角的陡缓分界角），范围外断开。"""
    if not 0.0 <= slope_from < slope_to <= 90.0:
        raise ValueError(f"清根坡度范围要 0° ≤ 起 < 止 ≤ 90°，现在是 {slope_from}° ~ {slope_to}°")
    if unlimited and overthickness <= 0:
        raise ValueError("清根不限偏置要写加厚（参考刀比本刀大多少）：偏到加厚刀留下的残料区外为止")
    if order is not None and order not in PENCIL_ORDERS:
        raise ValueError(f"清根里外顺序只能是 {PENCIL_ORDERS}")
    if direction not in PENCIL_DIRS:
        raise ValueError(f"清根走刀方向只能是 {PENCIL_DIRS}")
    if updown not in PENCIL_UPDOWN:
        raise ValueError(f"清根只下坡/只上坡只能是 {PENCIL_UPDOWN}")
    if overthickness < 0:
        raise ValueError("清根加厚不能小于 0")
    c_real = c
    if overthickness > 0:                                 # 找折痕用加厚的假想刀（ADR-0271 第 2 条）
        c = Cutter(c.R + float(overthickness), c.rc + float(overthickness))
    fl = mesh.zmin if floor is None else float(floor)
    h = waterline_grid_step(c, tol, cap=0.25)
    g = NodeGrid.cover(lo, hi, h, c.R + h)
    cl = cl_grid(mesh, c, g)
    N = cl["normal"]
    cos_b = math.cos(math.radians(bitangency_deg))
    on = cl["kind"] != 0
    if region is not None:                                # 只在给定区域里（刀心不出毛坯侧面，ADR-0173）
        on &= np.asarray(region(g), bool)
    pts_a, pts_b = [], []
    for axis in (0, 1):                                   # 0：x 方向相邻；1：y 方向相邻
        if axis == 0:
            a_sl, b_sl = (slice(None), slice(None, -1)), (slice(None), slice(1, None))
        else:
            a_sl, b_sl = (slice(None, -1), slice(None)), (slice(1, None), slice(None))
        dot = (N[a_sl] * N[b_sl]).sum(-1)
        hit = (dot < cos_b) & on[a_sl] & on[b_sl]
        ii, jj = np.nonzero(hit)
        if not len(ii):
            continue
        A = np.column_stack([g.x0 + jj * g.h, g.y0 + ii * g.h])
        B = A + ((g.h, 0.0) if axis == 0 else (0.0, g.h))
        pts_a.append(A)
        pts_b.append(B)
    if not pts_a:
        return []
    A, B = np.vstack(pts_a), np.vstack(pts_b)
    # 内凹：两端接触点法向“相向”（(n_B − n_A)·(B − A) < 0）；凸棱上刀滚过去，法向是“相背”的
    na = drop(mesh, c, A)["normal"]
    nb_ = drop(mesh, c, B)["normal"]
    keep = ((nb_[:, :2] - na[:, :2]) * (B - A)).sum(-1) < 0
    A, B = A[keep], B[keep]
    if not len(A):
        return []
    P = _crease_locate(mesh, c, A, B, tol, fl, h)
    lines = _chain(P, 2.5 * h)
    ml = c_real.R if min_length is None else float(min_length)
    lines = [L for L in lines if np.hypot(*np.diff(L, axis=0).T).sum() >= ml]
    # 加密：弦太长时（弦高超过 tol/4，绕凸角的清根线曲率半径约为刀具半径）在中点两侧重新找折痕
    s_max = math.sqrt(2.0 * c.R * tol)
    for _ in range(6):
        more = False
        for k, L in enumerate(lines):
            seg = np.hypot(*np.diff(L, axis=0).T)
            long_ = np.nonzero(seg > s_max)[0]
            if not len(long_):
                continue
            more = True
            Mxy = 0.5 * (L[long_] + L[long_ + 1])
            t = (L[long_ + 1] - L[long_]) / seg[long_][:, None]
            nrm = np.column_stack([-t[:, 1], t[:, 0]])
            Q = _crease_locate(mesh, c, Mxy - h * nrm, Mxy + h * nrm, tol, fl, h)
            lines[k] = np.insert(L, long_ + 1, Q, axis=0)
        if not more:
            break
    c_fat = c
    c = c_real
    so = stepover if stepover is not None else (cusp_stepover(c, 0.005) or 0.5 * c.R)
    inrest = None
    if unlimited:                                         # 不限偏置（ADR-0360 第 1 条）：加厚刀留下的残料区
        rmask, rg, _left = rest_region(mesh, c_fat, c, lo, hi, tol=tol, floor=fl, grow=False)

        def inrest(xy):
            """刀放在这条线上时，接触点（不是刀心）在不在残料区里"""
            n = drop(mesh, c, xy)["normal"]
            nxy = np.hypot(n[:, 0], n[:, 1])
            u = n[:, :2] / np.maximum(nxy, 1e-12)[:, None]
            cxy = xy - c.rc * n[:, :2] - np.where(nxy[:, None] > 1e-9, (c.R - c.rc) * u, 0.0)
            j = np.clip(np.rint((cxy[:, 0] - rg.x0) / rg.h).astype(int), 0, rg.nx - 1)
            i = np.clip(np.rint((cxy[:, 1] - rg.y0) / rg.h).astype(int), 0, rg.ny - 1)
            return rmask[i, j]
    xy_lines, meta = [], []                               # meta：(清根线号, 第几次偏置, 哪一侧 +1 左 / −1 右 / 0 中线)
    for li, L in enumerate(lines):
        xy_lines.append(L)
        meta.append((li, 0, 0))
        if (n_offsets > 0 or unlimited) and len(L) >= 2:
            t = np.gradient(L, axis=0)
            t /= np.maximum(np.hypot(t[:, 0], t[:, 1]), 1e-12)[:, None]
            nrm = np.column_stack([-t[:, 1], t[:, 0]])
            if not unlimited:
                for k in range(1, int(n_offsets) + 1):
                    xy_lines.append(L + k * so * nrm)
                    meta.append((li, k, 1))
                    xy_lines.append(L - k * so * nrm)
                    meta.append((li, k, -1))
                continue
            gap = max(1, math.ceil(c_fat.R / so))        # 中线旁边残料薄于检测下限：连着空 gap 条（= 加厚刀半径）才算到头
            for side in (1, -1):                          # 每侧偏到残料区外为止，最多 PENCIL_MAX_OFFSETS 条
                empty = 0
                for k in range(1, PENCIL_MAX_OFFSETS + 1):
                    Q = L + side * k * so * nrm
                    ok = inrest(Q)
                    if not ok.any():
                        empty += 1
                        if empty >= gap:
                            break
                        continue
                    empty = 0
                    for a, b in _runs(ok):                # 短于最短线长（同清根线）的碎段不要
                        if b - a >= 2 and np.hypot(*np.diff(Q[a:b], axis=0).T).sum() >= ml:
                            xy_lines.append(Q[a:b])
                            meta.append((li, k, side))
    out = refine_many(mesh, c, xy_lines, tol, floor=fl)
    if slope_from > 0.0 or slope_to < 90.0:               # 坡度范围（ADR-0360 第 2 条）：按清根线本身的倾角断开
        out2, meta2 = [], []
        for P, m in zip(out, meta, strict=True):
            for Q in _slope_runs(P, slope_from, slope_to):
                out2.append(Q)
                meta2.append(m)
        out, meta = out2, meta2
        if order is None and direction == "any" and updown == "both":
            return [P for P in out if len(P) >= 2]
    if order is None and direction == "any" and updown == "both":
        return out
    return _pencil_arrange(out, meta, order or "shortest", direction, updown)


PENCIL_MAX_OFFSETS = 100                                  # 不限偏置每侧最多几条（ADR-0360）


def _runs(ok: np.ndarray) -> list[tuple[int, int]]:
    """布尔数组里连续为真的段 → [(起, 止)]（止不含）"""
    d = np.diff(np.concatenate([[0], ok.astype(np.int8), [0]]))
    return list(zip(np.nonzero(d == 1)[0].tolist(), np.nonzero(d == -1)[0].tolist(), strict=True))


def _slope_runs(P: np.ndarray, a: float, b: float) -> list[np.ndarray]:
    """折线按每段本身的倾角（0° 水平、90° 竖直）断开，只留倾角在 [a, b] 里的连续段（ADR-0360 第 2 条）"""
    if len(P) < 2:
        return []
    d = np.diff(P, axis=0)
    ang = np.degrees(np.arctan2(np.abs(d[:, 2]), np.hypot(d[:, 0], d[:, 1])))
    ok = (ang >= a - 1e-9) & (ang <= b + 1e-9)
    return [P[s:e + 1].copy() for s, e in _runs(ok)]


def step_params(pts_at, v0: float, v1: float, so: float, *, it: int = 32, max_lines: int = 5000, even: bool = True) -> list[float]:
    """流线按三维行距排线（ADR-0369）：pts_at(b) → 第 b 条参数线上一组取样点 (K, 3)（面外的点给 NaN）。
    从 v0 起，每条下一条用二分找：与上一条在同一组取样位置上的最大三维距离 = 行距；最后一条落在 v1。
    同参数位置的距离 ≥ 两条线之间的真垂距，所以只会偏密、不会偏稀（残留高度不超）。返回参数表（含两端）。
    最后一档允许超行距 1 %（取样位置错开几微米就多走一刀不值）；even（ADR-0370）：最后一档不到半个行距时，条数不变、把行距收小到各档一样宽（不留一刀薄片）。"""
    def gap(b, c):
        a, d = np.asarray(pts_at(b), float), np.asarray(pts_at(c), float)
        m = ~(np.isnan(a).any(axis=1) | np.isnan(d).any(axis=1))
        return float(np.linalg.norm(a[m] - d[m], axis=1).max()) if m.any() else 0.0

    def run(s_):
        out, b = [v0], v0
        while True:
            if gap(b, v1) <= s_ * 1.01:                 # 最后一档允许超 1 %：免得为几微米多走一刀（ADR-0370）
                out.append(v1)
                return out
            lo, hi = b, v1
            for _ in range(it):
                mid = 0.5 * (lo + hi)
                if gap(b, mid) <= s_:
                    lo = mid
                else:
                    hi = mid
            if abs(lo - b) <= abs(v1 - v0) * 1e-12:      # 一步也迈不动（取样点重合处跳变）：至少走到 hi
                lo = hi
            out.append(lo)
            b = lo
            if len(out) > max_lines:
                raise ValueError("流线条数超过上限：行距太小或面太大")

    if not (so > 0) or v1 == v0:
        return [v0, v1] if v1 != v0 else [v0]
    best = run(so)
    n = len(best) - 1
    if even and n >= 2 and gap(best[-2], best[-1]) < 0.5 * so:
        lo_s, hi_s = 0.9 * so * (n - 1) / n, so           # 找条数还是 n 的最小行距：各档最匀
        for _ in range(14):
            mid = 0.5 * (lo_s + hi_s)
            q = run(mid)
            if len(q) - 1 <= n:
                best, hi_s = q, mid
            else:
                lo_s = mid
    return best


def _resample(L, n: int) -> np.ndarray:
    """折线按弧长等分成 n 段（n + 1 个点）"""
    L = np.asarray(L, float)
    d = np.r_[0.0, np.cumsum(np.hypot(*np.diff(L, axis=0).T))]
    t = np.linspace(0.0, d[-1], n + 1)
    return np.column_stack([np.interp(t, d, L[:, 0]), np.interp(t, d, L[:, 1])])


def blend_curves(c0, c1, so: float, *, mode: str = "along", zfun=None, step: float = 0.3) -> list[np.ndarray]:
    """混合精加工（ADR-0370，对标清单 B9，对照 Mastercam Blend）：两条 XY 引导线之间的刀路（XY 折线表，再交 project_curves 落到零件上）。
    mode = along：沿引导线走，从第一条渐变到第二条（中间线 = 两条按弧长对齐后线性插值）；
    mode = across：横跨走，一条条从第一条走到第二条（对齐点连线）。
    两条都开口或都封闭；开口线方向自动对齐（首尾交叉就把第二条反过来），封闭线同向、起点对到离第一条起点最近处。
    排线用 step_params（ADR-0369）：zfun(xy) → 刀尖高度时按三维距离，不给按 XY；沿走往复（封闭线同向），横跨往复。"""
    A, B = np.asarray(c0, float).reshape(-1, 2), np.asarray(c1, float).reshape(-1, 2)
    if len(A) < 2 or len(B) < 2:
        raise ValueError("混合精加工：两条引导线都要有长度")
    if mode not in ("along", "across"):
        raise ValueError(f"混合精加工：方式只能是 along（沿引导线）/ across（横跨），不是 {mode}")
    ca, cb = bool(np.hypot(*(A[0] - A[-1])) < 1e-6), bool(np.hypot(*(B[0] - B[-1])) < 1e-6)
    if ca != cb:
        raise ValueError("混合精加工：两条引导线要都开口或都封闭")

    def length(L):
        return float(np.hypot(*np.diff(L, axis=0).T).sum())

    n = int(min(4000, max(32, math.ceil(max(length(A), length(B)) / step))))
    if ca:
        def area(L):
            return 0.5 * float(np.sum(L[:-1, 0] * L[1:, 1] - L[1:, 0] * L[:-1, 1]))
        if area(A) * area(B) < 0:
            B = B[::-1]
        a0, d = B[:-1], B[1:] - B[:-1]                     # 第二条从离第一条起点最近的那一点（线段上的垂足）断开重排
        t = np.clip(np.einsum("ij,ij->i", A[0] - a0, d) / np.maximum(np.einsum("ij,ij->i", d, d), 1e-30), 0.0, 1.0)
        q = a0 + d * t[:, None]
        j = int(np.argmin(np.hypot(*(q - A[0]).T)))
        B = np.vstack([q[j], B[j + 1:-1], B[:j + 1], q[j]])
        Ra, Rb = _resample(A, n), _resample(B, n)
    else:
        if np.hypot(*(A[0] - B[0])) + np.hypot(*(A[-1] - B[-1])) > np.hypot(*(A[0] - B[-1])) + np.hypot(*(A[-1] - B[0])):
            B = B[::-1]
        Ra, Rb = _resample(A, n), _resample(B, n)

    def lift(P):
        z = np.zeros(len(P)) if zfun is None else np.asarray(zfun(P), float)
        z = np.where(np.isfinite(z), z, np.nan)
        out = np.column_stack([P, z])
        out[np.isnan(z)] = np.nan
        return out

    if mode == "along":
        idx = np.linspace(0, n, 33).round().astype(int)
        ts = step_params(lambda t: lift(((1 - t) * Ra + t * Rb)[idx]), 0.0, 1.0, so)
        out = [(1 - t) * Ra + t * Rb for t in ts]
        return out if ca else [L[::-1] if i % 2 else L for i, L in enumerate(out)]
    w = np.linspace(0.0, 1.0, 33)[:, None]

    def at(R, s):
        x = s * n
        i = min(int(x), n - 1)
        return R[i] + (R[i + 1] - R[i]) * (x - i)

    ss = step_params(lambda s: lift(at(Ra, s) + (at(Rb, s) - at(Ra, s)) * w), 0.0, 1.0, so)
    if ca and len(ss) > 2:
        ss = ss[:-1]                                   # 封闭线：s = 1 与 s = 0 是同一条
    out = []
    for i, s_ in enumerate(ss):
        a, b = at(Ra, s_), at(Rb, s_)
        m = max(1, math.ceil(float(np.hypot(*(b - a))) / step))
        L = a + (b - a) * np.linspace(0.0, 1.0, m + 1)[:, None]
        out.append(L[::-1] if i % 2 else L)
    return out


def project_curves(mesh: Mesh, c: Cutter, curves, tol: float = 0.01, *, floor: float) -> list[np.ndarray]:
    """投影精加工（ADR-0363，对标清单 B9，对照 Fusion Project、Mastercam 曲线投影）：XY 曲线（开口、封闭都行）沿刀轴往下
    放到零件上——每点精确刀位（drop），再按 tol 加密；起始点先按刀具半径的一半加密（refine_many 的前提）。曲线顺序、方向照原样"""
    step = max(0.5 * c.R, 4 * tol)
    lines = []
    for L in curves:
        L = np.asarray(L, float).reshape(-1, 2)
        if len(L) < 2:
            continue
        pts = [L[0]]
        for a, b in itertools.pairwise(L):
            n = max(1, math.ceil(float(np.hypot(*(b - a))) / step))
            pts += [a + (b - a) * k / n for k in range(1, n + 1)]
        lines.append(np.array(pts))
    return [P for P in refine_many(mesh, c, lines, tol, floor=floor) if len(P) >= 2]


def _order_keep(paths) -> list[np.ndarray]:
    """最近邻排顺序，不把折线反过来走（走向已定时用，ADR-0271 第 4 条）"""
    todo = [np.asarray(p, float) for p in paths if len(p) >= 2]
    out: list[np.ndarray] = []
    while todo:
        if not out:
            out.append(todo.pop(0))
            continue
        e = out[-1][-1]
        d = [float(np.hypot(*(p[0, :2] - e[:2]))) + abs(p[0, 2] - e[2]) for p in todo]
        out.append(todo.pop(int(np.argmin(d))))
    return out


def _split_updown(P: np.ndarray, want: str) -> list[np.ndarray]:
    """在 Z 拐点处拆开，每段调成往下切（down）或往上切（up）；平的段不动（ADR-0271 第 5 条）"""
    if len(P) < 3:
        runs = [P]
    else:
        dz = np.diff(P[:, 2])
        sg = np.where(dz > 1e-6, 1, np.where(dz < -1e-6, -1, 0))
        cuts, cur = [], 0
        for i, s_ in enumerate(sg):
            if s_ == 0:
                continue
            if cur and s_ != cur:
                cuts.append(i)                            # 第 i 个点是拐点，两段共用
            cur = s_
        runs, a = [], 0
        for i in cuts:
            runs.append(P[a:i + 1])
            a = i
        runs.append(P[a:])
    out = []
    for R_ in runs:
        if len(R_) < 2:
            continue
        rise = R_[-1, 2] - R_[0, 2]
        if (want == "down" and rise > 1e-6) or (want == "up" and rise < -1e-6):
            R_ = R_[::-1].copy()
        out.append(R_)
    return out


def _pencil_arrange(paths, meta, order: str, direction: str, updown: str) -> list[np.ndarray]:
    """清根刀路的顺序、走向、单向切（ADR-0271 第 3–5 条）。顺铣 = 没铣的一侧在右边：
    从中线往外铣时没铣的是外侧（左侧偏置要反着走），从外往中线铣时没铣的是靠中线一侧（右侧偏置要反着走）。"""
    items = [(P, m) for P, m in zip(paths, meta, strict=True) if len(P) >= 2]
    if order == "inside_out":
        items.sort(key=lambda it: (it[1][0], it[1][1], -it[1][2]))
    elif order == "outside_in":
        items.sort(key=lambda it: (it[1][0], -it[1][1], -it[1][2]))
    outward = order != "outside_in"
    seq = []
    for P, (_li, _k, side) in items:
        if direction in ("climb", "conventional") and side != 0:
            rev = (side > 0) == outward                  # 顺铣时要反着走的情形
            if direction == "conventional":
                rev = not rev
            if rev:
                P = P[::-1].copy()
        seq.append(P)
    if order == "shortest":
        seq = order_paths(seq) if direction in ("any", "both") else _order_keep(seq)
    if direction == "both":                              # 往复：从离上一条终点近的一端开始
        for i in range(1, len(seq)):
            e = seq[i - 1][-1]
            if np.hypot(*(seq[i][-1, :2] - e[:2])) < np.hypot(*(seq[i][0, :2] - e[:2])):
                seq[i] = seq[i][::-1].copy()
    if updown != "both":
        seq = [R_ for P in seq for R_ in _split_updown(P, updown)]
    return seq


# ---------------------------------------------------------------- 等残高（B6）
def contours(field: np.ndarray, g: NodeGrid, level: float) -> list[np.ndarray]:
    """网格标量场的等值线（线性插值定位），闭环 (M,2)；“高于 level”的一侧在右手边"""
    nxt, ends, _A = _wl_topology({"z": field}, float(level))
    if not ends:
        return []
    E = np.array([(a[0], a[1], b[0], b[1]) for a, b in ends.values()], np.int64)
    fa, fb = field[E[:, 0], E[:, 1]], field[E[:, 2], E[:, 3]]
    good = np.isfinite(fa) & np.isfinite(fb) & (fa != fb)
    with np.errstate(invalid="ignore", divide="ignore"):
        t = np.where(good, np.clip((level - fa) / np.where(good, fb - fa, 1.0), 0.0, 1.0), 0.5)
    i = E[:, 0] + t * (E[:, 2] - E[:, 0])
    j = E[:, 1] + t * (E[:, 3] - E[:, 1])
    pt = dict(zip(ends.keys(), zip((g.x0 + j * g.h).tolist(), (g.y0 + i * g.h).tolist(), strict=True), strict=True))
    return [L[:, :2] for L in _wl_chain(nxt, pt, 0.0)]


def _dist3(Pn: np.ndarray, segs_a: np.ndarray, segs_b: np.ndarray, cell: float, *, chunk: int = 4_000_000) -> np.ndarray:
    """点 (n,3) 到一组三维线段的最近距离（按 XY 分桶，只查附近 3×3 桶的段；远于 cell 的返回 inf）
    ADR-0169：段按桶排序，每个点对 9 个相邻桶各查一段连续区间，逐对排成一维一起算（不按桶循环）；取最小值，结果与按桶算相同。"""
    out = np.full(len(Pn), np.inf)
    if not len(segs_a) or not len(Pn):
        return out
    M = 1_000_003
    mid = 0.5 * (segs_a + segs_b)
    sk = np.floor(mid[:, :2] / cell).astype(np.int64)
    skey = sk[:, 0] * M + sk[:, 1]
    so_ = np.argsort(skey, kind="stable")
    uk, st = np.unique(skey[so_], return_index=True)
    st = np.r_[st, len(so_)]
    A_s, B_s = segs_a[so_], segs_b[so_] - segs_a[so_]
    L2 = np.maximum((B_s * B_s).sum(-1), 1e-18)
    pk_all = np.floor(Pn[:, :2] / cell).astype(np.int64)
    # 先挑出附近 3×3 桶里有段的点（其余直接是 inf），免得大片远处的点每个都查 9 次
    near = np.unique(uk[None] + (np.repeat([-1, 0, 1], 3) * M + np.tile([-1, 0, 1], 3))[:, None])
    sub = np.nonzero(np.isin(pk_all[:, 0] * M + pk_all[:, 1], near))[0]
    if not len(sub):
        return out
    pk = pk_all[sub]
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            kk = (pk[:, 0] + dx) * M + (pk[:, 1] + dy)
            j = np.minimum(np.searchsorted(uk, kk), len(uk) - 1)
            found = uk[j] == kk
            loc = np.nonzero(found)[0]
            if not len(loc):
                continue
            ii_all = sub[loc]
            s0_all = st[j[loc]]
            cn_all = st[j[loc] + 1] - s0_all
            cum = np.cumsum(cn_all)
            b0 = 0
            while b0 < len(ii_all):
                b1 = max(int(np.searchsorted(cum, (cum[b0 - 1] if b0 else 0) + chunk // 8, side="right")), b0 + 1)
                ii, s0, cn = ii_all[b0:b1], s0_all[b0:b1], cn_all[b0:b1]
                b0 = b1
                off = np.cumsum(cn) - cn
                sg = np.repeat(s0 - off, cn) + np.arange(int(cn.sum()))
                P = Pn[np.repeat(ii, cn)]
                a, ab = A_s[sg], B_s[sg]
                t = np.clip(((P - a) * ab).sum(-1) / L2[sg], 0.0, 1.0)
                q = a + t[:, None] * ab
                out[ii] = np.minimum(out[ii], np.minimum.reduceat(np.sqrt(((P - q) ** 2).sum(-1)), off))
    return out


def _blur(f: np.ndarray, k: int) -> np.ndarray:
    """(2k+1)×(2k+1) 方框平均，做两遍（近似高斯），边上按边界值延伸"""
    out = f
    for _ in range(2):
        p = np.pad(out, k, mode="edge")
        cs = np.cumsum(np.cumsum(np.pad(p, ((1, 0), (1, 0))), axis=0), axis=1)
        n = 2 * k + 1
        out = (cs[n:, n:] - cs[:-n, n:] - cs[n:, :-n] + cs[:-n, :-n]) / (n * n)
    return out


def _resample_loop(L: np.ndarray, spacing: float) -> np.ndarray:
    """闭环（首尾相同）按弧长等间距重采样（去掉等值线穿过结点附近时的极短段）"""
    seg = np.hypot(*np.diff(L, axis=0).T)
    s = np.r_[0.0, np.cumsum(seg)]
    n = max(8, math.ceil(s[-1] / spacing))
    u = np.linspace(0.0, s[-1], n + 1)
    return np.column_stack([np.interp(u, s, L[:, 0]), np.interp(u, s, L[:, 1])])


def _scallop_correct(mesh: Mesh, c: Cutter, loops, sa, sb, target: float, band: float, fl: float, spacing: float, iters: int = 2):
    """等值线定出的新一圈，每点沿圈的法向（XY）挪一挪，使它到上一圈的三维距离正好等于 target（牛顿法，导数用差分）。
    陡坡上网格在三维里变稀，等值线误差变大，这一步把它拉回来。
    ADR-0169：一圈里的各条环一起算，“当前点”和“差分点”合成一次刀位计算；最后一轮只算位置的刀位高度；
    返回带刀位高度的闭环 (M,3)（不用再算一遍）。"""
    if not loops:
        return []
    Ps, nrms = [], []
    for L in loops:
        P = _resample_loop(L, spacing)[:-1]
        t = np.roll(P, -1, axis=0) - np.roll(P, 1, axis=0)
        t /= np.maximum(np.hypot(t[:, 0], t[:, 1]), 1e-12)[:, None]
        Ps.append(P)
        nrms.append(np.column_stack([t[:, 1], -t[:, 0]]))
    cut = np.cumsum([len(P) for P in Ps])[:-1]
    P = np.vstack(Ps)
    nrm = np.vstack(nrms)
    n = len(P)

    def dist(*Qs):
        Q = np.vstack(Qs)
        z = np.maximum(drop(mesh, c, Q)["z"], fl)
        d = _dist3(np.column_stack([Q, z]), sa, sb, band)
        return [d[k * n:(k + 1) * n] for k in range(len(Qs))], z[:n]

    eps = 0.02
    (d0, d1), _ = dist(P, P + eps * nrm)
    # 法向朝远离上一圈的一侧
    flip = d1 < d0
    nrm[flip] *= -1
    if flip.any():
        (d1f,), _ = dist(P[flip] + eps * nrm[flip])
        d1 = d1.copy()
        d1[flip] = d1f
    z = None
    for it in range(iters):
        with np.errstate(invalid="ignore"):
            dd = (d1 - d0) / eps
        ok = np.isfinite(d0) & np.isfinite(dd) & (dd > 0.2)
        delta = np.where(ok, np.clip((target - d0) / np.where(ok, dd, 1.0), -0.5 * target, 0.5 * target), 0.0)
        P = P + delta[:, None] * nrm
        if it == iters - 1:                               # 最后一轮只要位置的刀位高度，不要距离和差分点
            z = np.maximum(drop(mesh, c, P)["z"], fl)
        else:
            (d0, d1), z = dist(P, P + eps * nrm)
    if z is None:
        z = np.maximum(drop(mesh, c, P)["z"], fl)
    out = []
    for Pk, zk in zip(np.split(P, cut), np.split(z, cut), strict=True):
        L = np.column_stack([Pk, zk])
        out.append(np.vstack([L, L[:1]]))
    return out


def scallop(mesh: Mesh, c: Cutter, lo, hi, *, tol: float = 0.01, cusp: float = 0.005, stepover: float | None = None,
            region=None, floor: float | None = None, max_passes: int = 2000, order: str = "outside_in", direction: str = "any",
            max_levels: int = 0, slope_from: float = 0.0, slope_to: float = 90.0, smooth: float = 0.0,
            junction: bool = False, spiral: bool = False) -> dict:
    """等残高（ADR-0168 第 2 节 4）：从区域边界往里一圈圈偏置，相邻两圈沿刀位面的距离 = 行距（残留高度处处相等）。
    距离按“一步一个行距”往里推：每一步算网格结点到上一圈的三维距离（刀位面上的直线距离，一步很短，近似曲面距离），
    取“已走距离 + 这一步距离”的等值线作下一圈。region：区域布尔图（与内部网格同形状）的生成函数 g → mask，缺省整个零件。
    对标参数（ADR-0270，缺省 = 原来的做法）：order 里外顺序（outside_in / inside_out / shortest）；direction 走刀方向（any / climb /
    conventional / both，顺铣 = 没铣的一侧在右边）；max_levels 只出离边界最近的几层（0 = 不限）；slope_from / slope_to 只铣接触点坡度在范围里的地方；
    smooth 偏置倒圆距离（mm，每点离原圈不超过它）；junction 交汇处补刀（铺满时在“最后一层 + 半个行距”处再出一层）。
    spiral 连续螺旋（ADR-0367）：相邻两层一一对应的整圈接成一条螺旋（XY 在两圈之间按转过的弧长插值、刀位逐点精确），不再一圈圈下刀换行。
    返回 {"paths": [闭环 (M,3)，按 order 排好], "level": [每条刀路的层号，0 起], "stepover", "grid", "dist", "levels"}。"""
    if order not in ("outside_in", "inside_out", "shortest"):
        raise ValueError(f"等残高里外顺序只能是 outside_in / inside_out / shortest，现在是 {order}")
    if direction not in ("any", "climb", "conventional", "both"):
        raise ValueError(f"等残高走刀方向只能是 any / climb / conventional / both，现在是 {direction}")
    if not 0.0 <= slope_from < slope_to <= 90.0:
        raise ValueError(f"坡度范围要 0° ≤ 起 < 止 ≤ 90°，现在是 {slope_from}° ~ {slope_to}°")
    if max_levels < 0 or smooth < 0:
        raise ValueError("限圈数、偏置倒圆距离不能小于 0")
    if spiral and direction == "both":
        raise ValueError("等残高连续螺旋不能往复走（螺旋一直朝一个方向转）")
    fl = mesh.zmin if floor is None else float(floor)
    so = stepover if stepover is not None else cusp_stepover(c, cusp)
    if so is None:
        raise ValueError("平底刀没有圆角，残留高度定不了行距：请填行距")
    h = min(waterline_grid_step(c, tol, cap=0.5), so / 4)   # 距离场等值线的位置误差随格子变小（so/4 时相邻两圈距离误差约 1%）
    g = NodeGrid.cover(lo, hi, h, c.R + h)
    cl = cl_grid(mesh, c, g)
    X, Y = np.meshgrid(g.x0 + np.arange(g.nx) * h, g.y0 + np.arange(g.ny) * h)
    # 刀心只在 lo–hi 范围里（与平行、陡缓分区相同）；范围整个在零件上时，边界就是范围的边（ADR-0169 演示时查出：原来没有边界，一圈不出）
    box = (X >= lo[0] - 1e-9) & (X <= hi[0] + 1e-9) & (Y >= lo[1] - 1e-9) & (Y <= hi[1] + 1e-9)
    reg = (cl["kind"] != 0) & box
    if region is not None:
        reg &= np.asarray(region(g), bool)
    if slope_from > 0.0 or slope_to < 90.0:            # 坡度范围（ADR-0270 第 4 条）：区域再与接触点坡度在范围里求交
        sl, hit = slope_deg(cl["normal"]), cl["kind"] > 0
        ok = (sl >= slope_from - 1e-9) & (sl <= slope_to + 1e-9) & hit
        if slope_from <= 0.0:
            ok |= ~hit
        reg &= ok
    Zc = np.where(np.isfinite(cl["z"]), cl["z"], fl)
    P3 = np.stack([X, Y, Zc], -1)
    D = np.where(reg, np.inf, -1.0)                       # 区域外 -1（等值线都闭在区域里）
    # 第 0 圈：区域边界（布尔图 0.5 等值线）
    curves = [L for L in contours(_blur(reg.astype(float), 3), g, 0.5) if len(L) >= 4]   # 布尔图的边界是台阶状：先模糊再取 0.5 等值线

    def lift(xy_loops):
        out = []
        for L in xy_loops:
            z = np.maximum(drop(mesh, c, L)["z"], fl)
            out.append(np.column_stack([L, z]))
        return out

    cur = lift(curves)
    step = so
    base = 0.0
    levels: list[float] = []
    rings: list[list[np.ndarray]] = []
    band = 1.6 * so
    for _ in range(max_passes):
        if not cur:
            break
        sa = np.vstack([C[:-1] for C in cur])
        sb = np.vstack([C[1:] for C in cur])
        lo_xy = np.minimum(sa[:, :2], sb[:, :2]).min(0) - band
        hi_xy = np.maximum(sa[:, :2], sb[:, :2]).max(0) + band
        j0, j1 = max(0, math.floor((lo_xy[0] - g.x0) / h)), min(g.nx, math.ceil((hi_xy[0] - g.x0) / h) + 1)
        i0, i1 = max(0, math.floor((lo_xy[1] - g.y0) / h)), min(g.ny, math.ceil((hi_xy[1] - g.y0) / h) + 1)
        sub = D[i0:i1, j0:j1]
        todo = np.nonzero(reg[i0:i1, j0:j1] & (sub > base))
        if not len(todo[0]):
            break
        Pn = P3[i0:i1, j0:j1][todo]
        d = _dist3(Pn, sa, sb, band)
        new = base + d
        cur_v = sub[todo]
        sub[todo] = np.minimum(cur_v, new)
        D[i0:i1, j0:j1] = sub
        # 下一圈：D = base + so（还没算到的结点是 inf，在“高”的一侧）
        nxt_level = base + step
        Df = np.where(np.isinf(D), 1e9, D)
        loops = [L for L in contours(Df, g, nxt_level) if len(L) >= 4]
        if not loops:
            break
        cur = _scallop_correct(mesh, c, loops, sa, sb, step, band, fl, h)   # 已带刀位高度
        levels.append(nxt_level)
        rings.append([L[:, :2] for L in cur])
        base = nxt_level
        if max_levels and len(rings) >= max_levels:
            break
    else:
        cur = []
    if junction and not max_levels and cur and rings:   # 交汇处补刀（ADR-0270 第 6 条）：还有结点离最后一层超过半个行距
        sa = np.vstack([C[:-1] for C in cur])
        sb = np.vstack([C[1:] for C in cur])
        left = reg & (D > base + 0.5 * step) & np.isfinite(D)
        if left.any():
            Df = np.where(np.isinf(D), 1e9, D)
            loops = [L for L in contours(Df, g, base + 0.5 * step) if len(L) >= 4]
            if loops:
                extra = _scallop_correct(mesh, c, loops, sa, sb, 0.5 * step, band, fl, h)
                levels.append(base + 0.5 * step)
                rings.append([L[:, :2] for L in extra])
    # 刀路：每一圈（不含区域边界那一圈本身，就是推进时算出来、磨过的那一圈），按 tol 加密
    paths: list[np.ndarray] = []
    xy = [L for loops in rings for L in loops]
    lv = [k for k, loops in enumerate(rings) for _ in loops]
    if xy and smooth > 0:                              # 偏置倒圆（ADR-0270 第 5 条）：只改出刀路的圈，下一圈仍按原圈推
        xy = [smooth_ring(L, smooth) for L in xy]
    n_spiral = 0
    if xy and spiral:                                  # 连续螺旋（ADR-0367）：先定每圈转向，再在 XY 里接，最后统一算精确刀位
        xy = _orient_rings(xy, inward=True, direction=direction)   # 螺旋总是从外往里接；从里往外时最后整条倒过来，转向随之反、顺逆铣仍对
        xy, lv, n_spiral = spiral_rings(xy, lv, gap=1.5 * so, step=min(0.5, 0.25 * so))
    if xy:
        paths = refine_many(mesh, c, xy, tol, floor=fl)
    if spiral:
        if order == "inside_out":                      # 从里往外：整条螺旋倒着走（转向跟着反，顺逆铣仍对）
            paths, lv = [P[::-1].copy() for P in paths[::-1]], lv[::-1]
        elif order == "shortest":
            paths, lv = _scallop_arrange(paths, lv, order, "any")
        return {"paths": paths, "level": lv, "stepover": so, "grid": g, "dist": D, "levels": levels, "spirals": n_spiral}
    paths, lv = _scallop_arrange(paths, lv, order, direction)
    return {"paths": paths, "level": lv, "stepover": so, "grid": g, "dist": D, "levels": levels}


def smooth_ring(L, dist: float, iters: int = 200) -> np.ndarray:
    """闭环 XY 拉普拉斯光顺（ADR-0270 第 5 条）：每次每点往两邻点中点挪一半，总位移超过 dist 的点拉回到离原位置 dist 处。
    先按 dist / 4 加密，尖角才倒得圆。首尾相同的闭环进、闭环出。"""
    L = np.asarray(L, float)[:, :2]
    closed = len(L) > 2 and np.allclose(L[0], L[-1])
    P = L[:-1] if closed else L
    if len(P) < 3 or dist <= 0:
        return L.copy()
    seg = np.diff(np.vstack([P, P[:1]] if closed else P), axis=0)
    n = np.maximum(np.ceil(np.hypot(*seg.T) / max(dist / 4, 1e-6)).astype(int), 1)
    pts = [P[i] + seg[i] * (k / n[i]) for i in range(len(seg)) for k in range(n[i])]
    if not closed:
        pts.append(P[-1])
    Q0 = np.array(pts)
    Q = Q0.copy()
    for _ in range(iters):
        if closed:
            mid = 0.5 * (np.roll(Q, 1, 0) + np.roll(Q, -1, 0))
            Q = Q + 0.5 * (mid - Q)
        else:
            mid = 0.5 * (Q[:-2] + Q[2:])
            Q[1:-1] += 0.5 * (mid - Q[1:-1])
        d = Q - Q0
        r = np.hypot(*d.T)
        far = r > dist
        Q[far] = Q0[far] + d[far] * (dist / r[far])[:, None]
    return np.vstack([Q, Q[:1]]) if closed else Q


def _ring_area(P) -> float:
    x, y = np.asarray(P)[:, 0], np.asarray(P)[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def _closed2(L) -> bool:
    L = np.asarray(L)
    return len(L) > 3 and bool(np.allclose(L[0, :2], L[-1, :2]))


def _orient_rings(xy, inward: bool, direction: str):
    """连续螺旋前先定每圈转向（ADR-0367）：any = 都照第一圈的转向（螺旋要同向）；climb / conventional 按 _scallop_arrange 同一规则"""
    rings = [np.asarray(L, float)[:, :2] for L in xy]
    if direction == "any":
        ref = next((L for L in rings if _closed2(L)), None)
        want = None if ref is None else _ring_area(ref[:-1]) < 0
    else:
        want = inward if direction == "climb" else not inward
    out = []
    for L in rings:
        if want is not None and _closed2(L) and (_ring_area(L[:-1]) < 0) != want:
            L = L[::-1].copy()
        out.append(L)
    return out


def _resample_xy(ring: np.ndarray, n: int, start_xy=None) -> np.ndarray:
    """闭环（首尾相同）XY 按弧长等分成 n 点（不重复首点）；给了 start_xy 就从离它最近的点开始"""
    P = np.asarray(ring, float)[:, :2]
    if start_xy is not None:
        k = int(np.argmin(np.hypot(*(P[:-1] - np.asarray(start_xy)[:2]).T)))
        P = np.vstack([np.roll(P[:-1], -k, axis=0), P[k:k + 1]])
    s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(P, axis=0).T))])
    t = np.linspace(0.0, s[-1], n, endpoint=False)
    return np.column_stack([np.interp(t, s, P[:, 0]), np.interp(t, s, P[:, 1])])


def spiral_rings(xy, lv, gap: float, step: float = 0.5):
    """等残高连续螺旋（ADR-0367，对照 PowerMill 三维偏置的螺旋）：相邻层各一个整圈、一一对应（每点离对方不超过 gap、两边都只有这一个候选）
    的圈接成一条：从上一圈走到下一圈的那一整圈里，第 k 点（共 N 点）XY = 两圈第 k 点按 t = k/N 插值（两圈从离得最近的点对齐、同向）。
    一串接完，最后一圈整圈再走一遍。对不上的圈、开口段原样留着。只在 XY 里做，返回 (XY 折线表, 层号, 接成的螺旋条数)。"""
    rings = [np.asarray(L, float)[:, :2] for L in xy]
    full = [_closed2(L) for L in rings]
    by_lv: dict[int, list[int]] = {}
    for i, f in enumerate(full):
        if f:
            by_lv.setdefault(lv[i], []).append(i)

    def near(a, b) -> bool:                               # 圈 b 的每点离圈 a 不超过 gap
        A, B = rings[a], rings[b]
        sa = A[:: max(1, len(A) // 400)]
        sb = B[:: max(1, len(B) // 400)]
        d = np.sqrt(((sb[:, None, :] - sa[None, :, :]) ** 2).sum(-1)).min(1)
        step_a = float(np.hypot(*np.diff(sa, axis=0).T).max()) if len(sa) > 1 else 0.0
        return float(d.max()) <= gap + step_a

    nxt: dict[int, int] = {}
    for k in sorted(by_lv):
        below = by_lv.get(k + 1, [])
        for a in by_lv[k]:
            cand = [b for b in below if near(a, b) and near(b, a)]
            if len(cand) == 1 and [a2 for a2 in by_lv[k] if near(a2, cand[0]) and near(cand[0], a2)] == [a]:
                nxt[a] = cand[0]
    has_prev = set(nxt.values())
    used: set[int] = set()
    out, out_lv = [], []
    for a in sorted(nxt, key=lambda i: (lv[i], i)):
        if a in has_prev or a in used:
            continue
        chain = [a]
        while chain[-1] in nxt:
            chain.append(nxt[chain[-1]])
        used.update(chain)
        pts, cur = [], None
        for u, v in itertools.pairwise(chain):
            A0, B0 = rings[u], rings[v]
            if (_ring_area(A0[:-1]) < 0) != (_ring_area(B0[:-1]) < 0):
                B0 = B0[::-1].copy()                      # 两圈同向
            n = max(16, math.ceil(float(np.hypot(*np.diff(A0, axis=0).T).sum()) / step))
            A = _resample_xy(A0, n, cur)
            B = _resample_xy(B0, n, A[0])
            t = (np.arange(n) / n)[:, None]
            pts.append(A + t * (B - A))
            cur = B[0]
        last = _resample_xy(rings[chain[-1]], max(16, len(rings[chain[-1]])), cur)
        pts.append(np.vstack([last, last[:1]]))
        out.append(np.vstack(pts))
        out_lv.append(lv[chain[0]])
    rest = [i for i in range(len(rings)) if i not in used]
    keep = [rings[i] for i in rest] + out
    keep_lv = [lv[i] for i in rest] + out_lv
    order = sorted(range(len(keep)), key=lambda i: keep_lv[i])   # 外圈（层号小）在前
    return [keep[i] for i in order], [keep_lv[i] for i in order], len(out)


def _scallop_arrange(paths, lv, order: str, direction: str):
    """等残高圈的顺序与走向（ADR-0270 第 1、2 条）。顺铣 = 没铣的一侧在右边：从外往里（没铣的在圈里）顺时针，从里往外逆时针。"""
    if not paths:
        return paths, lv
    idx = list(range(len(paths)))
    if order == "inside_out":
        idx = idx[::-1]
    paths = [paths[i] for i in idx]
    lv = [lv[i] for i in idx]
    if direction != "any":
        inward = order != "inside_out"
        out = []
        for k, P in enumerate(paths):
            cw_want = inward                                   # 顺铣时要顺时针的情形
            if direction == "conventional" or (direction == "both" and k % 2 == 1):
                cw_want = not cw_want
            closed = len(P) > 2 and np.allclose(P[0], P[-1])
            is_cw = _ring_area(P[:-1] if closed else P) < 0
            out.append(P[::-1].copy() if is_cw != cw_want else P)
        paths = out
    if order == "shortest":
        key = {id(P): k for P, k in zip(paths, lv)}
        ordered = order_paths(paths)
        lv = [key.get(id(P), -1) for P in ordered]
        paths = ordered
    return paths, lv


# ---------------------------------------------------------------- 三维残料精加工（B8）
def surface_after(cl_z: np.ndarray, g: NodeGrid, c: Cutter) -> np.ndarray:
    """刀沿刀位网格走一遍后留下的表面高度（刀形的下包络）：env(p) = min_q cl(q) + h(|q − p|)，|q − p| ≤ R"""
    r = math.floor(c.R / g.h)
    Z = np.where(np.isfinite(cl_z), cl_z, np.inf)
    out = np.full_like(Z, np.inf)
    ny, nx = Z.shape
    for di in range(-r, r + 1):
        for dj in range(-r, r + 1):
            d = math.hypot(di, dj) * g.h
            if d > c.R:
                continue
            hh = float(c.h(d))
            src = Z[max(0, -di):ny - max(0, di), max(0, -dj):nx - max(0, dj)] + hh
            dst = out[max(0, di):ny - max(0, -di), max(0, dj):nx - max(0, -dj)]
            np.minimum(dst, src, out=dst)
    return out


def rest_region(mesh: Mesh, ref: Cutter, cur: Cutter, lo, hi, *, tol: float = 0.01, thickness: float | None = None,
                floor: float | None = None, grow: bool = True) -> tuple[np.ndarray, NodeGrid, np.ndarray]:
    """参考刀（前面那把）精加工后还剩、本刀能铣掉的地方：两把刀各自“走完留下的表面”之差大于 thickness（缺省 5 × tol），
    再向外扩半个本刀刀径。返回 (区域布尔图, 网格, 剩余厚度)。"""
    fl = mesh.zmin if floor is None else float(floor)
    th = 5 * tol if thickness is None else float(thickness)
    h = min(waterline_grid_step(cur, tol, cap=0.25), cur.R / 4)
    g = NodeGrid.cover(lo, hi, h, max(ref.R, cur.R) + h)
    # 两把刀的刀心都只在 lo–hi 范围里（ADR-0169 演示时查出：原来刀心可以出范围、绕到零件外缘，外缘一圈都被当成残料）
    X, Y = np.meshgrid(g.x0 + np.arange(g.nx) * h, g.y0 + np.arange(g.ny) * h)
    box = (X >= lo[0] - 1e-9) & (X <= hi[0] + 1e-9) & (Y >= lo[1] - 1e-9) & (Y <= hi[1] + 1e-9)
    zr = np.where(box, np.maximum(cl_grid(mesh, ref, g)["z"], fl), np.inf)
    clc = cl_grid(mesh, cur, g)
    zc = np.where(box, np.maximum(clc["z"], fl), np.inf)
    with np.errstate(invalid="ignore"):
        left = surface_after(zr, g, ref) - surface_after(zc, g, cur)
    left = np.where(np.isfinite(left), left, 0.0)
    mask = (left > th) & (clc["kind"] != 0) & box
    return (dilate_mask(mask, 0.5 * cur.R / h) if grow else mask), g, left


REST_PATTERNS = ("steep_shallow", "along", "across")


def rest_finish(mesh: Mesh, ref: Cutter, cur: Cutter, lo, hi, *, tol: float = 0.01, thickness: float | None = None,
                floor: float | None = None, pattern: str = "steep_shallow", bitangency_deg: float = 20.0, **kw) -> dict:
    """三维残料精加工（ADR-0168 第 2 节 6）：只在残料区里按陡缓分区出刀路。kw 同 steep_shallow。
    pattern（ADR-0272）：steep_shallow（缺省）/ along（顺角：参考刀折痕线两侧按行距偏置）/ across（横角：垂直于折痕线的横线）；
    后两种返回的刀路在 "paths"（已排好顺序），"steep" 空、"shallow" 同 "paths"。"""
    if pattern not in REST_PATTERNS:
        raise ValueError(f"三维残料精加工刀路样式只能是 {REST_PATTERNS}")
    if thickness is not None and float(thickness) <= 0:
        thickness = None
    mask, g0, left = rest_region(mesh, ref, cur, lo, hi, tol=tol, thickness=thickness, floor=floor)
    so = kw.get("stepover") or cusp_stepover(cur, kw.get("cusp", 0.005)) or 0.5 * cur.R
    if not mask.any():
        return {"steep": [], "shallow": [], "paths": [], "stepover": so,
                "levels": [], "rest_mask": mask, "rest_grid": g0, "left": left}
    if pattern != "steep_shallow":
        fl = mesh.zmin if floor is None else float(floor)
        paths = _rest_corner(mesh, ref, cur, lo, hi, mask, g0, so, tol=tol, floor=fl, bitangency_deg=bitangency_deg,
                             across=pattern == "across")
        return {"steep": [], "shallow": paths, "paths": paths, "stepover": so, "levels": [], "rest_mask": mask, "rest_grid": g0,
                "left": left}

    def region(g):
        return lookup(mask, g0, g.nodes()).reshape(g.ny, g.nx)

    res = steep_shallow(mesh, cur, lo, hi, tol=tol, floor=floor, region=region, **kw)
    res.update({"rest_mask": mask, "rest_grid": g0, "left": left})
    return res


def _runs(ok: np.ndarray) -> list[tuple[int, int]]:
    """布尔序列里连续为真的段 [(起, 止+1)]"""
    d = np.diff(np.r_[0, ok.astype(np.int8), 0])
    return list(zip(np.nonzero(d == 1)[0].tolist(), np.nonzero(d == -1)[0].tolist(), strict=True))


def _rest_corner(mesh: Mesh, ref: Cutter, cur: Cutter, lo, hi, mask, g0, so: float, *, tol: float, floor: float,
                 bitangency_deg: float, across: bool) -> list[np.ndarray]:
    """顺角 / 横角（ADR-0272 第 3 条）：按参考刀的折痕线定角，半宽 = 参考刀半径 − 本刀半径，只留残料区里的部分；按真刀落 Z、加密；往复。"""
    lines = [P[:, :2] for P in pencil(mesh, ref, lo, hi, tol=tol, bitangency_deg=bitangency_deg, floor=floor) if len(P) >= 2]
    w = ref.R - cur.R
    inside = lambda Q: lookup(mask, g0, Q)
    xy: list[np.ndarray] = []
    for L in lines:
        t = np.gradient(L, axis=0)
        t /= np.maximum(np.hypot(t[:, 0], t[:, 1]), 1e-12)[:, None]
        nrm = np.column_stack([-t[:, 1], t[:, 0]])
        group: list[np.ndarray] = []
        if not across:                                 # 顺角：中线、+1、−1、+2、−2…
            K = math.floor(w / so + 1e-9)
            offs = [0.0] + [s_ * k * so for k in range(1, K + 1) for s_ in (1.0, -1.0)]
            for off in offs:
                Q = L + off * nrm
                for a, b in _runs(inside(Q)):
                    if b - a >= 2:
                        group.append(Q[a:b])
        else:                                          # 横角：沿折痕线每隔一个行距一条横线
            seg = np.hypot(*np.diff(L, axis=0).T)
            arc = np.r_[0.0, np.cumsum(seg)]
            if arc[-1] <= 0:
                continue
            st = np.arange(0.0, arc[-1] + 1e-9, so)
            px, py = np.interp(st, arc, L[:, 0]), np.interp(st, arc, L[:, 1])
            nx_ = np.interp(st, arc, nrm[:, 0])
            ny_ = np.interp(st, arc, nrm[:, 1])
            nn = np.maximum(np.hypot(nx_, ny_), 1e-12)
            n_s = max(math.ceil(2 * w / (0.25 * cur.R)), 2) + 1
            sv = np.linspace(-w, w, n_s)
            i0 = int(np.argmin(np.abs(sv)))
            for k in range(len(st)):
                Q = np.column_stack([px[k] + sv * nx_[k] / nn[k], py[k] + sv * ny_[k] / nn[k]])
                rs = [(a, b) for a, b in _runs(inside(Q)) if b - a >= 2]
                if rs:                                 # 折痕线本身可能刚好在残料区外（那里两把刀留下的面一样）：取离它最近的一段
                    a, b = min(rs, key=lambda r: 0 if r[0] <= i0 < r[1] else min(abs(r[0] - i0), abs(r[1] - 1 - i0)))
                    group.append(Q[a:b])
        for i in range(1, len(group)):                 # 往复：从离上一条终点近的一端开始
            e = group[i - 1][-1]
            if np.hypot(*(group[i][-1] - e)) < np.hypot(*(group[i][0] - e)):
                group[i] = group[i][::-1].copy()
        xy += group
    return refine_many(mesh, cur, xy, tol, floor=floor) if xy else []
