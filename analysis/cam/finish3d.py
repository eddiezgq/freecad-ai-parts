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
        for _ in range(36):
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


def check(mesh: Mesh, c: Cutter, path, tol: float, *, step: float = 0.1, floor: float = -np.inf) -> list[str]:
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
    Z = cl["z"]
    A = Z >= z
    ny, nx = Z.shape
    if not A.any() or A.all():
        return []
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
    # 每条边上的交点：二分到真刀位
    eids = np.array(list(ends.keys()))
    na = np.array([ends[e][0] for e in eids], float)     # (i, j)
    nb = np.array([ends[e][1] for e in eids], float)
    va = np.array([A[int(a[0]), int(a[1])] for a in na])
    lo_ = np.where(va[:, None], nb, na)                  # 在下（刀能到 z 以下）的一端
    hi_ = np.where(va[:, None], na, nb)
    n_it = max(1, math.ceil(math.log2(max(g.h / max(tol / 4, 1e-9), 2.0))))
    for _ in range(n_it):
        mid = 0.5 * (lo_ + hi_)
        xy = np.column_stack([g.x0 + mid[:, 1] * g.h, g.y0 + mid[:, 0] * g.h])
        up = drop(mesh, c, xy)["z"] >= z
        hi_ = np.where(up[:, None], mid, hi_)
        lo_ = np.where(up[:, None], lo_, mid)
    pos = lo_                                            # 取刀能到的那一侧（不碰零件）
    pt = {int(e): (g.x0 + p[1] * g.h, g.y0 + p[0] * g.h) for e, p in zip(eids, pos, strict=True)}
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
