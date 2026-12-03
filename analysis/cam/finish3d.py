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
        u = np.clip(r - self.flat, 0.0, self.rc)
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


def _facets_drop(P, T, n, c: Cutter):
    """点 (n,2) × 三角形 (m) → 面内接触的刀尖 z（接触点不在三角形内的 -inf）"""
    nz = n[:, 2]
    nxy = np.hypot(n[:, 0], n[:, 1])
    up = nz > 1e-9
    theta = np.arctan2(nxy, np.where(up, nz, 1.0))
    rs = c.r_star(theta)                                # (m,)
    dirx = np.where(nxy > 1e-15, -n[:, 0] / np.where(nxy > 1e-15, nxy, 1.0), 0.0)
    diry = np.where(nxy > 1e-15, -n[:, 1] / np.where(nxy > 1e-15, nxy, 1.0), 0.0)
    cx = P[:, 0:1] + rs[None] * dirx[None]
    cy = P[:, 1:2] + rs[None] * diry[None]
    # 重心坐标判在不在三角形内（XY 投影）
    x0, y0 = T[None, :, 0, 0], T[None, :, 0, 1]
    x1, y1 = T[None, :, 1, 0], T[None, :, 1, 1]
    x2, y2 = T[None, :, 2, 0], T[None, :, 2, 1]
    den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    dens = np.where(np.abs(den) > 1e-18, den, 1.0)
    l0 = ((y1 - y2) * (cx - x2) + (x2 - x1) * (cy - y2)) / dens
    l1 = ((y2 - y0) * (cx - x2) + (x0 - x2) * (cy - y2)) / dens
    l2 = 1.0 - l0 - l1
    eps = 1e-12
    inside = (l0 >= -eps) & (l1 >= -eps) & (l2 >= -eps) & (np.abs(den) > 1e-18) & up[None]
    zc = l0 * T[None, :, 0, 2] + l1 * T[None, :, 1, 2] + l2 * T[None, :, 2, 2]
    z = zc - c.h(rs)[None]
    return np.where(inside, z, -np.inf), cx, cy, zc


def drop(mesh: Mesh, c: Cutter, xy, *, chunk: int = 2_000_000) -> dict:
    """精确刀位。xy：(N,2) → {"z": (N,) 刀尖高度（没有零件 -inf）, "cc": (N,3) 接触点, "normal": (N,3) 零件面法向,
    "kind": (N,) 0 没有零件 / 1 面内 / 2 边或顶点}"""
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
    ends = np.r_[starts[1:], N]
    lo, hi = mesh.lo, mesh.hi
    R = c.R
    for s0, s1 in zip(starts, ends, strict=True):
        idx = order[s0:s1]
        bx, by = ix[idx[0]] * cs, iy[idx[0]] * cs
        sel = np.nonzero((lo[:, 0] <= bx + cs + R) & (hi[:, 0] >= bx - R) & (lo[:, 1] <= by + cs + R) & (hi[:, 1] >= by - R))[0]
        if not len(sel):
            continue
        T, n = mesh.T[sel], mesh.n[sel]
        ea = mesh.ea.reshape(-1, 3, 3)[sel].reshape(-1, 3)
        eu = mesh.eu.reshape(-1, 3, 3)[sel].reshape(-1, 3)
        tvs = mesh.tv[sel].ravel()                      # 第 k 条边（ea[k]）的起点就是 tvs[k]
        vsel, first = np.unique(tvs, return_index=True)
        vedge = first
        step = max(1, chunk // (4 * len(sel)))
        for q0 in range(0, len(idx), step):
            ii = idx[q0:q0 + step]
            Pc = P[ii]
            zf, cx, cy, zc = _facets_drop(Pc, T, n, c)
            jf = zf.argmax(1)
            r = np.arange(len(ii))
            bzf = zf[r, jf]
            # 顶点（下界）
            V = mesh.V[vsel]
            dv = np.hypot(V[None, :, 0] - Pc[:, 0:1], V[None, :, 1] - Pc[:, 1:2])
            va = np.where(dv <= R, V[None, :, 2] - c.h(np.minimum(dv, R)), -np.inf)
            jv = va.argmax(1)
            bze = va[r, jv]
            je = vedge[jv]                              # 顶点所在的一条边（t = 0 处就是这个顶点）
            te = np.zeros(len(ii))
            # 三角形上界：最高顶点 − h(点到三角形外框的距离)；不比下界高的三角形，它的边不用算
            lb = np.maximum(bzf, bze)
            gx = np.maximum(np.maximum(lo[sel, 0][None] - Pc[:, 0:1], Pc[:, 0:1] - hi[sel, 0][None]), 0.0)
            gy = np.maximum(np.maximum(lo[sel, 1][None] - Pc[:, 1:2], Pc[:, 1:2] - hi[sel, 1][None]), 0.0)
            gd = np.hypot(gx, gy)
            ub = np.where(gd <= R, hi[sel, 2][None] - c.h(np.minimum(gd, R)), -np.inf)
            pi, pt = np.nonzero(ub > lb[:, None] + 1e-12)
            if len(pi):
                pi = np.repeat(pi, 3)
                pk = (3 * pt[:, None] + np.arange(3)[None]).ravel()
                ze_p, te_p = _edges_drop(Pc[pi], ea[pk], eu[pk], c)
                o = np.lexsort((-ze_p, pi))
                first = np.r_[True, pi[o][1:] != pi[o][:-1]]
                q = o[first]
                better = ze_p[q] > bze[pi[q]]
                rows = pi[q][better]
                bze[rows] = ze_p[q][better]
                je[rows] = pk[q][better]
                te[rows] = te_p[q][better]
            face = bzf >= bze
            best = np.where(face, bzf, bze)
            z[ii] = best
            hit = np.isfinite(best)
            kind[ii] = np.where(hit, np.where(face, 1, 2), 0)
            tt = te
            # 接触点与法向
            pe = ea[je] + tt[:, None] * eu[je]
            pf = np.stack([cx[r, jf], cy[r, jf], zc[r, jf]], 1)
            cc[ii] = np.where(face[:, None], pf, pe)
            # 边 / 顶点接触：法向取刀具表面在接触半径处的法向（反过来）
            w = pe[:, :2] - Pc
            rr = np.hypot(w[:, 0], w[:, 1])
            wn = np.where(rr[:, None] > 1e-12, w / np.where(rr > 1e-12, rr, 1.0)[:, None], 0.0)
            phi = c.slope_angle(np.minimum(rr, R))
            ne = np.stack([-wn[:, 0] * np.sin(phi), -wn[:, 1] * np.sin(phi), np.cos(phi)], 1)
            ne[rr <= 1e-12] = (0.0, 0.0, 1.0)
            nrm[ii] = np.where(face[:, None], n[jf], ne)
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


def _wl_topology(cl: dict, z: float):
    """等值线拓扑：(nxt 边→下一条边, ends 边→两端结点, A 结点在不在 z 以上)"""
    Z = cl["z"]
    A = Z >= z
    ny, nx = Z.shape
    if not A.any() or A.all():
        return {}, {}, A
    sq = A[:-1, :-1].astype(np.int8) + A[:-1, 1:] + A[1:, 1:] + A[1:, :-1]
    cells = np.argwhere((sq > 0) & (sq < 4))
    # 边编号：横边 (i,j)-(i,j+1) → i*nx + j；竖边 (i,j)-(i+1,j) → ny*nx + i*nx + j
    H0 = ny * nx

    def edge_id(i, j, e):
        if e == 0:
            return i * nx + j
        if e == 1:
            return H0 + i * nx + j + 1
        if e == 2:
            return (i + 1) * nx + j
        return H0 + i * nx + j

    def edge_nodes(i, j, e):
        a, b = _CORNER[e], _CORNER[(e + 1) % 4]
        return (i + a[0], j + a[1]), (i + b[0], j + b[1])

    nxt: dict[int, int] = {}
    ends: dict[int, tuple] = {}
    for i, j in cells:
        ab = tuple(bool(A[i + di, j + dj]) for di, dj in _CORNER)
        center = float(np.mean([Z[i + di, j + dj] for di, dj in _CORNER if np.isfinite(Z[i + di, j + dj])] or [-np.inf])) >= z
        for ea, eb, ref in _cell_segments(ab, center):
            ida, idb = edge_id(i, j, ea), edge_id(i, j, eb)
            for e, eid in ((ea, ida), (eb, idb)):
                if eid not in ends:
                    ends[eid] = edge_nodes(i, j, e)
            # 方向：参考角在上（零件）→ 参考角在右手边；在下 → 左手边
            pa = np.mean([(n[1], n[0]) for n in ends[ida]], axis=0)
            pb = np.mean([(n[1], n[0]) for n in ends[idb]], axis=0)
            rc = np.array((j + _CORNER[ref][1], i + _CORNER[ref][0]), float)
            cross = (pb[0] - pa[0]) * (rc[1] - pa[1]) - (pb[1] - pa[1]) * (rc[0] - pa[0])
            right = cross < 0
            if right != ab[ref]:
                ida, idb = idb, ida
            nxt[ida] = idb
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
                  stepdown: float | None = None, threshold_deg: float = 45.0, overlap: float | None = None,
                  wall_clearance: float = 0.0, angle_deg: float | None = None, floor: float | None = None,
                  region=None) -> dict:
    """陡缓分区精加工（ADR-0168 第 2 节 3）：陡处（零件面与水平面夹角 ≥ 分界角）走等高，缓处走平行；
    两区各向外扩“重叠距离”，接缝不留台阶。lo / hi：XY 加工范围（零件外形）。
    层深：给了 stepdown 就固定；否则按残留高度——两层之间陡区里最缓处要求的层深（行距 × sin 坡度）不够就在中间加层。
    返回 {"steep": [闭环或折线 (M,3)，从上往下], "shallow": [折线]（往复）, "stepover", "levels", "grid", "cl"}。"""
    fl = mesh.zmin if floor is None else float(floor)
    so = stepover if stepover is not None else cusp_stepover(c, cusp)
    if so is None:
        raise ValueError("平底刀没有圆角，残留高度定不了行距：请填行距")
    ov = so if overlap is None else float(overlap)
    h = waterline_grid_step(c, tol, cap=min(0.5, so))
    g = NodeGrid.cover(lo, hi, h, c.R + h)
    cl = cl_grid(mesh, c, g)
    on = cl["kind"] != 0
    if region is not None:                               # 只在给定区域里（三维残料精加工用）
        on &= np.asarray(region(g), bool)
    sl = slope_deg(cl["normal"])
    steep = on & (sl >= threshold_deg)
    shallow = on & ~steep
    steep_k = dilate_mask(steep, ov / h)
    shallow_k = dilate_mask(shallow, ov / h)
    if wall_clearance > 0:
        shallow_k &= ~dilate_mask(steep, wall_clearance / h)
    # 层
    levels: list[float] = []
    if steep.any():
        zs = cl["z"][steep]
        z_top, z_bot = float(zs.max()), max(float(zs.min()), fl)
        if stepdown is not None:
            n = max(1, math.ceil((z_top - z_bot) / float(stepdown) - 1e-9))
            levels = list(np.linspace(z_top, z_bot, n + 1))
        else:
            sin_a = np.sin(np.radians(sl[steep]))
            need = so * sin_a                         # 每个陡区结点要求的层深

            def split(z1, z0, depth):
                band = (zs <= z1 + 1e-9) & (zs >= z0 - 1e-9)
                req = float(need[band].min()) if band.any() else z1 - z0
                if z1 - z0 <= req + 1e-9 or depth > 3:
                    return [z0]
                n = math.ceil((z1 - z0) / max(req, 1e-3) - 1e-9)
                zz = list(np.linspace(z1, z0, n + 1))
                return [q for a, b in itertools.pairwise(zz) for q in split(a, b, depth + 1)]

            n0 = max(1, math.ceil((z_top - z_bot) / so - 1e-9))
            base = list(np.linspace(z_top, z_bot, n0 + 1))
            levels = [base[0]]
            for z1, z0 in itertools.pairwise(base):
                levels += split(z1, z0, 0)
    steep_paths: list[np.ndarray] = []
    for loops in waterlines(mesh, c, cl, g, levels, tol):
        for ring in loops:
            steep_paths += _split_by(ring, lookup(steep_k, g, ring[:, :2]), closed=True)
    shallow_paths = parallel(mesh, c, (g.x0, g.y0), (g.x0 + (g.nx - 1) * h, g.y0 + (g.ny - 1) * h), stepover=so,
                             angle_deg=angle_deg, tol=tol, floor=fl, keep=lambda P: lookup(shallow_k, g, P)) if shallow.any() else []
    return {"steep": steep_paths, "shallow": shallow_paths, "stepover": so, "levels": levels, "grid": g, "cl": cl,
            "steep_mask": steep, "shallow_mask": shallow}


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
               feed_plane: float = -np.inf) -> list[dict]:
    """刀路折线（各自 (M,3)）→ 中间格式动作：第一条从安全高度下刀；相邻两条首尾距离不超过 link_max 且直线连过去不碰零件，
    就贴着零件走过去（不抬刀）；否则退到安全高度再过去。进退刀用竖直面内的四分之一圆弧（半径 lead_r，碰零件就改直上直下）。
    下刀：快移只到“进给高度”= max(进刀点 + 1, feed_plane)，再按下刀进给下去。零件上面还有前道工序留的料（开粗的台阶、余量），
    零件网格看不见它们，调用方要把 feed_plane 设在毛坯顶面以上，免得快移切料。"""
    out: list[dict] = []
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
            if (cz <= L[:, 2] + 1e-9).all():
                out.append({"t": "feed", "x": float(s[0]), "y": float(s[1]), "z": float(s[2]), "f": f})
                linked = True
        if not linked:
            if cur is not None:
                lo_ = _lead(mesh, c, cur, cur - prev_in, lead_r, floor, out=True)
                for q in lo_[1:]:
                    out.append({"t": "feed", "x": float(q[0]), "y": float(q[1]), "z": float(q[2]), "f": f})
                out.append({"t": "rapid", "x": out[-1]["x"], "y": out[-1]["y"], "z": safe})
            li = _lead(mesh, c, s, P[1] - s, lead_r, floor, out=False)
            first = li[0] if li else s
            out.append({"t": "rapid", "x": float(first[0]), "y": float(first[1]), "z": safe})
            zf = min(safe, max(float(first[2]) + 1.0, feed_plane))
            if zf < safe:
                out.append({"t": "rapid", "x": float(first[0]), "y": float(first[1]), "z": zf})
            out.append({"t": "feed", "x": float(first[0]), "y": float(first[1]), "z": float(first[2]), "f": f_plunge})
            for q in li[1:]:
                out.append({"t": "feed", "x": float(q[0]), "y": float(q[1]), "z": float(q[2]), "f": f_plunge})
        for q in P[1:]:
            out.append({"t": "feed", "x": float(q[0]), "y": float(q[1]), "z": float(q[2]), "f": f})
        cur = P[-1]
        prev_in = P[-2]
    if cur is not None:
        lo_ = _lead(mesh, c, cur, cur - prev_in, lead_r, floor, out=True)
        for q in lo_[1:]:
            out.append({"t": "feed", "x": float(q[0]), "y": float(q[1]), "z": float(q[2]), "f": f})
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


def pencil(mesh: Mesh, c: Cutter, lo, hi, *, tol: float = 0.01, bitangency_deg: float = 20.0, n_offsets: int = 0,
           stepover: float | None = None, floor: float | None = None, min_length: float | None = None) -> list[np.ndarray]:
    """清根（ADR-0168 第 2 节 5）：刀同时碰两个面的地方（相邻两刀位接触点法向夹角 > 双切角，且刀位面在这里是内凹折痕），
    二分定到 tol，串成线，按 tol 加密；n_offsets > 0 时在两侧各加 n 条，间距 stepover。短于 min_length（缺省刀具半径）的线不要。"""
    fl = mesh.zmin if floor is None else float(floor)
    h = waterline_grid_step(c, tol, cap=0.25)
    g = NodeGrid.cover(lo, hi, h, c.R + h)
    cl = cl_grid(mesh, c, g)
    N = cl["normal"]
    cos_b = math.cos(math.radians(bitangency_deg))
    on = cl["kind"] != 0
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
    ml = c.R if min_length is None else float(min_length)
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
    so = stepover if stepover is not None else (cusp_stepover(c, 0.005) or 0.5 * c.R)
    xy_lines = []
    for L in lines:
        xy_lines.append(L)
        if n_offsets > 0 and len(L) >= 2:
            t = np.gradient(L, axis=0)
            t /= np.maximum(np.hypot(t[:, 0], t[:, 1]), 1e-12)[:, None]
            nrm = np.column_stack([-t[:, 1], t[:, 0]])
            for k in range(1, int(n_offsets) + 1):
                xy_lines.append(L + k * so * nrm)
                xy_lines.append(L - k * so * nrm)
    return refine_many(mesh, c, xy_lines, tol, floor=fl)


# ---------------------------------------------------------------- 等残高（B6）
def contours(field: np.ndarray, g: NodeGrid, level: float) -> list[np.ndarray]:
    """网格标量场的等值线（线性插值定位），闭环 (M,2)；“高于 level”的一侧在右手边"""
    nxt, ends, _A = _wl_topology({"z": field}, float(level))
    if not ends:
        return []
    pt = {}
    for e, (na, nb) in ends.items():
        fa, fb = field[na], field[nb]
        if not np.isfinite(fa) or not np.isfinite(fb) or fa == fb:
            t = 0.5
        else:
            t = float(np.clip((level - fa) / (fb - fa), 0.0, 1.0))
        i = na[0] + t * (nb[0] - na[0])
        j = na[1] + t * (nb[1] - na[1])
        pt[e] = (g.x0 + j * g.h, g.y0 + i * g.h)
    return [L[:, :2] for L in _wl_chain(nxt, pt, 0.0)]


def _dist3(Pn: np.ndarray, segs_a: np.ndarray, segs_b: np.ndarray, cell: float) -> np.ndarray:
    """点 (n,3) 到一组三维线段的最近距离（按 XY 分桶，只查附近的段；远于 cell 的返回 inf）"""
    out = np.full(len(Pn), np.inf)
    if not len(segs_a) or not len(Pn):
        return out
    mid = 0.5 * (segs_a + segs_b)
    sk = np.floor(mid[:, :2] / cell).astype(np.int64)
    buckets: dict[tuple[int, int], list[int]] = {}
    for k, (bx, by) in enumerate(sk):
        buckets.setdefault((int(bx), int(by)), []).append(k)
    pk = np.floor(Pn[:, :2] / cell).astype(np.int64)
    key = pk[:, 0] * 1_000_003 + pk[:, 1]
    order = np.argsort(key, kind="stable")
    _, starts = np.unique(key[order], return_index=True)
    ends_ = np.r_[starts[1:], len(Pn)]
    for s0, s1 in zip(starts, ends_, strict=True):
        idx = order[s0:s1]
        bx, by = int(pk[idx[0], 0]), int(pk[idx[0], 1])
        cand = [k for dx in (-1, 0, 1) for dy in (-1, 0, 1) for k in buckets.get((bx + dx, by + dy), ())]
        if not cand:
            continue
        a, b = segs_a[cand], segs_b[cand]
        ab = b - a
        L2 = np.maximum((ab * ab).sum(-1), 1e-18)
        P = Pn[idx]
        t = np.clip(((P[:, None, :] - a[None]) * ab[None]).sum(-1) / L2[None], 0.0, 1.0)
        q = a[None] + t[..., None] * ab[None]
        out[idx] = np.sqrt(((P[:, None, :] - q) ** 2).sum(-1)).min(1)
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
    陡坡上网格在三维里变稀，等值线误差变大，这一步把它拉回来。"""
    out = []
    for L in loops:
        P = _resample_loop(L, spacing)[:-1]
        t = np.roll(P, -1, axis=0) - np.roll(P, 1, axis=0)
        t /= np.maximum(np.hypot(t[:, 0], t[:, 1]), 1e-12)[:, None]
        nrm = np.column_stack([t[:, 1], -t[:, 0]])

        def dist(Q):
            z = np.maximum(drop(mesh, c, Q)["z"], fl)
            return _dist3(np.column_stack([Q, z]), sa, sb, band)

        d0 = dist(P)
        # 法向朝远离上一圈的一侧
        eps = 0.02
        d1 = dist(P + eps * nrm)
        flip = d1 < d0
        nrm[flip] *= -1
        d1 = np.where(flip, dist(P + eps * nrm), d1)
        for _ in range(iters):
            with np.errstate(invalid="ignore"):
                dd = (d1 - d0) / eps
            ok = np.isfinite(d0) & np.isfinite(dd) & (dd > 0.2)
            delta = np.where(ok, np.clip((target - d0) / np.where(ok, dd, 1.0), -0.5 * target, 0.5 * target), 0.0)
            P = P + delta[:, None] * nrm
            d0 = dist(P)
            d1 = dist(P + eps * nrm)
        out.append(np.vstack([P, P[:1]]))
    return out


def scallop(mesh: Mesh, c: Cutter, lo, hi, *, tol: float = 0.01, cusp: float = 0.005, stepover: float | None = None,
            region=None, floor: float | None = None, max_passes: int = 2000) -> dict:
    """等残高（ADR-0168 第 2 节 4）：从区域边界往里一圈圈偏置，相邻两圈沿刀位面的距离 = 行距（残留高度处处相等）。
    距离按“一步一个行距”往里推：每一步算网格结点到上一圈的三维距离（刀位面上的直线距离，一步很短，近似曲面距离），
    取“已走距离 + 这一步距离”的等值线作下一圈。region：区域布尔图（与内部网格同形状）的生成函数 g → mask，缺省整个零件。
    返回 {"paths": [闭环 (M,3)，从外往里], "stepover", "grid", "dist"}。"""
    fl = mesh.zmin if floor is None else float(floor)
    so = stepover if stepover is not None else cusp_stepover(c, cusp)
    if so is None:
        raise ValueError("平底刀没有圆角，残留高度定不了行距：请填行距")
    h = min(waterline_grid_step(c, tol, cap=0.5), so / 4)   # 距离场等值线的位置误差随格子变小（so/4 时相邻两圈距离误差约 1%）
    g = NodeGrid.cover(lo, hi, h, c.R + h)
    cl = cl_grid(mesh, c, g)
    reg = cl["kind"] != 0
    if region is not None:
        reg &= np.asarray(region(g), bool)
    Zc = np.where(np.isfinite(cl["z"]), cl["z"], fl)
    X, Y = np.meshgrid(g.x0 + np.arange(g.nx) * h, g.y0 + np.arange(g.ny) * h)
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
        loops = _scallop_correct(mesh, c, loops, sa, sb, step, band, fl, h)
        levels.append(nxt_level)
        rings.append(loops)
        cur = lift(loops)
        base = nxt_level
    # 刀路：每一圈（不含区域边界那一圈本身，就是推进时算出来、磨过的那一圈），按 tol 加密
    paths: list[np.ndarray] = []
    xy = [L for loops in rings for L in loops]
    if xy:
        paths = refine_many(mesh, c, xy, tol, floor=fl)
    return {"paths": paths, "stepover": so, "grid": g, "dist": D, "levels": levels}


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
                floor: float | None = None) -> tuple[np.ndarray, NodeGrid, np.ndarray]:
    """参考刀（前面那把）精加工后还剩、本刀能铣掉的地方：两把刀各自“走完留下的表面”之差大于 thickness（缺省 5 × tol），
    再向外扩半个本刀刀径。返回 (区域布尔图, 网格, 剩余厚度)。"""
    fl = mesh.zmin if floor is None else float(floor)
    th = 5 * tol if thickness is None else float(thickness)
    h = min(waterline_grid_step(cur, tol, cap=0.25), cur.R / 4)
    g = NodeGrid.cover(lo, hi, h, max(ref.R, cur.R) + h)
    zr = np.maximum(cl_grid(mesh, ref, g)["z"], fl)
    clc = cl_grid(mesh, cur, g)
    zc = np.maximum(clc["z"], fl)
    left = surface_after(zr, g, ref) - surface_after(zc, g, cur)
    left = np.where(np.isfinite(left), left, 0.0)
    mask = (left > th) & (clc["kind"] != 0)
    return dilate_mask(mask, 0.5 * cur.R / h), g, left


def rest_finish(mesh: Mesh, ref: Cutter, cur: Cutter, lo, hi, *, tol: float = 0.01, thickness: float | None = None,
                floor: float | None = None, **kw) -> dict:
    """三维残料精加工（ADR-0168 第 2 节 6）：只在残料区里按陡缓分区出刀路。kw 同 steep_shallow。"""
    mask, g0, left = rest_region(mesh, ref, cur, lo, hi, tol=tol, thickness=thickness, floor=floor)
    if not mask.any():
        return {"steep": [], "shallow": [], "stepover": kw.get("stepover") or cusp_stepover(cur, kw.get("cusp", 0.005)),
                "levels": [], "rest_mask": mask, "rest_grid": g0, "left": left}

    def region(g):
        return lookup(mask, g0, g.nodes()).reshape(g.ny, g.nx)

    res = steep_shallow(mesh, cur, lo, hi, tol=tol, floor=floor, region=region, **kw)
    res.update({"rest_mask": mask, "rest_grid": g0, "left": left})
    return res
