"""三维精加工边界控制（ADR-0268，对标清单 B11）

加工边界（零件外形框 / 零件影子 / 选中的封闭线）+ 刀具位置（刀在里 / 刀心 / 刀在外）+ 附加偏置、接触点边界、避让区域、
只铣 / 避开选中面（带避让间隙）、只在接触零件处走刀。各工序照旧出刀路，`clip` 逐点判留不留，在留与不留之间二分找分界点断开。
纯计算：不联网、不调用大模型。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from analysis.cam import finish3d as F3

CONTAINS = ("center", "inside", "outside")
MODES = ("none", "box", "silhouette", "curves")
_EPS_FACE = 1e-6          # 选中面网格的刀位高度与整件相同（同一批三角形）的判据
_NEEDLE = F3.Cutter(1e-4, 0.0)     # “刀心正下方有没有零件”：极细平底刀做精确刀位


def poly_sd(polys, xy, *, chunk: int = 4_000_000) -> np.ndarray:
    """点到一组封闭多边形边界的有符号距离：在里面为正（多个、嵌套按奇偶算，套在里面的是洞）"""
    P = np.asarray(xy, float).reshape(-1, 2)
    segs = []
    for q in polys:
        q = np.asarray(q, float)
        if len(q) >= 2 and np.allclose(q[0], q[-1]):
            q = q[:-1]
        if len(q) < 3:
            continue
        segs.append(np.column_stack([q, np.roll(q, -1, axis=0)]))
    out = np.full(len(P), -np.inf)
    if not segs or not len(P):
        return out
    S = np.concatenate(segs)
    a, b = S[:, :2], S[:, 2:]
    d = b - a
    L2 = np.maximum((d * d).sum(1), 1e-30)
    step = max(1, chunk // len(S))
    for i in range(0, len(P), step):
        p = P[i:i + step]
        w = p[:, None, :] - a[None]
        t = np.clip((w * d[None]).sum(2) / L2[None], 0.0, 1.0)
        e = w - t[..., None] * d[None]
        dist = np.sqrt((e * e).sum(2)).min(1)
        ay, by = a[None, :, 1], b[None, :, 1]
        cond = (ay > p[:, None, 1]) != (by > p[:, None, 1])
        with np.errstate(divide="ignore", invalid="ignore"):
            xint = a[None, :, 0] + (p[:, None, 1] - ay) * d[None, :, 0] / (by - ay)
        inside = (cond & (p[:, None, 0] < xint)).sum(1) % 2 == 1
        out[i:i + step] = np.where(inside, dist, -dist)
    return out


@dataclass
class Boundary:
    """R：真刀半径（不含径向余量）。polys：加工边界多边形（box / curves）；mode = silhouette 时按零件影子。
    touch / avoid：选中面网格（与整件同一批三角形）；avoid_cutter：放大了避让间隙的刀（间隙 0 时 = 工序的刀）。"""

    R: float
    mode: str = "none"
    polys: list = field(default_factory=list)
    contain: str = "center"
    offset: float = 0.0
    contact_point: bool = False
    avoid_polys: list = field(default_factory=list)
    avoid_clear: float = 0.0
    touch: F3.Mesh | None = None
    avoid: F3.Mesh | None = None
    avoid_cutter: F3.Cutter | None = None
    contact_only: bool = False
    _grids: dict = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError(f"没有这种加工边界：{self.mode}")
        if self.contain not in CONTAINS:
            raise ValueError(f"没有这种刀具位置：{self.contain}")
        if self.mode == "curves" and not self.polys:
            raise ValueError("加工边界选了草图，但没有封闭的线")

    @property
    def active(self) -> bool:
        return (self.mode != "none" or bool(self.avoid_polys) or self.touch is not None or self.avoid is not None
                or self.contact_only)

    @property
    def guards_links(self) -> bool:
        """有“不能进去”的东西（避让区域、避开选中面）：连刀、进退刀也要躲"""
        return bool(self.avoid_polys) or self.avoid is not None

    def _threshold(self) -> float:
        if self.contact_point:
            return -self.offset
        return {"center": -self.offset, "inside": self.R + self.offset, "outside": -self.R - self.offset}[self.contain]

    def _silhouette_ok(self, mesh: F3.Mesh, xy: np.ndarray, t: float) -> np.ndarray:
        def over(q):
            return F3.drop(mesh, _NEEDLE, q)["kind"] != 0

        c0 = over(xy)
        r = abs(t)
        if r < 1e-9:
            return c0
        # 先用 0.25 mm 结点上的“有没有零件”粗判：离影子边远于 r + 2 格的点直接定，只有边附近的点才按刀刃一圈判（ADR-0268）
        key = round(r, 9)
        if key not in self._grids:
            h = 0.25
            lo, hi = mesh.bounds()
            g = F3.NodeGrid.cover(lo[:2], hi[:2], h, r + 4 * h)
            og = over(g.nodes()).reshape(g.ny, g.nx)
            rc = (r + 2 * h) / h
            self._grids[key] = (g, ~F3.dilate_mask(~og, rc), ~F3.dilate_mask(og, rc))
        g, far_in, far_out = self._grids[key]
        fin, fout = F3.lookup(far_in, g, xy), F3.lookup(far_out, g, xy)
        res = fin.copy() if t > 0 else (fin | c0)
        todo = np.nonzero(~fin & ~fout)[0]
        if not len(todo):
            return res
        q0 = xy[todo]
        ang = np.linspace(0, 2 * math.pi, 24, endpoint=False)
        hits = []
        for rr, aa in ((r, ang), (r / 2, ang[::2])):
            off = np.column_stack([np.cos(aa), np.sin(aa)]) * rr
            q = (q0[:, None, :] + off[None]).reshape(-1, 2)
            hits.append(over(q).reshape(len(q0), len(aa)))
        H = np.concatenate(hits, axis=1)
        if t > 0:                       # 刀在里：刀心和一圈都在影子里
            res[todo] = c0[todo] & H.all(1)
        else:                           # 刀在外：盘里有一点在影子里就算碰到
            res[todo] = c0[todo] | H.any(1)
        return res

    def keep(self, mesh: F3.Mesh, c: F3.Cutter, xy, floor: float) -> np.ndarray:
        """每个刀心 XY 留不留"""
        xy = np.asarray(xy, float).reshape(-1, 2)
        ok = np.ones(len(xy), bool)
        if not len(xy):
            return ok
        need_drop = self.contact_point or self.contact_only or self.touch is not None or self.avoid is not None
        dr = F3.drop(mesh, c, xy) if need_drop else None
        if self.mode != "none":
            t = self._threshold()
            if self.contact_point:
                touching = (dr["kind"] != 0) & (dr["z"] > floor + 1e-9)
                q = np.where(touching[:, None], dr["cc"][:, :2], xy)
            else:
                q = xy
            if self.mode == "silhouette":
                ok &= self._silhouette_ok(mesh, q, 0.0 if self.contact_point else t)
            else:
                ok &= poly_sd(self.polys, q) >= t - 1e-12
        if self.avoid_polys:
            ok &= poly_sd(self.avoid_polys, xy) <= -(self.R + self.avoid_clear) + 1e-12
        if self.contact_only:
            ok &= (dr["kind"] != 0) & (dr["z"] > floor + 1e-9)
        if self.touch is not None:
            zt = F3.drop(self.touch, c, xy)["z"]
            ok &= (dr["kind"] != 0) & (zt >= dr["z"] - _EPS_FACE) & (dr["z"] >= floor - 1e-9)
        if self.avoid is not None:
            ca = self.avoid_cutter or c
            za = F3.drop(self.avoid, ca, xy)["z"] + (ca.R - c.R)
            ok &= ~(za >= np.maximum(dr["z"], floor) - _EPS_FACE)
        return ok

    def links_ok(self, mesh: F3.Mesh, c: F3.Cutter, xy, floor: float) -> bool:
        """连刀、进退刀经过的 XY 都不碰避让区域 / 避开的面"""
        if not self.guards_links:
            return True
        sub = Boundary(R=self.R, avoid_polys=self.avoid_polys, avoid_clear=self.avoid_clear, avoid=self.avoid,
                       avoid_cutter=self.avoid_cutter)
        return bool(sub.keep(mesh, c, xy, floor).all())


def _densify(P: np.ndarray, step: float) -> np.ndarray:
    """XY 段长超过 step 的地方线性插点（高度也线性插：相邻刀位连线离真刀位不超过公差，ADR-0247）"""
    d = np.hypot(*(P[1:, :2] - P[:-1, :2]).T)
    k = np.maximum(1, np.ceil(d / step).astype(int))
    if (k == 1).all():
        return P
    out = [P[:1]]
    for i in range(len(P) - 1):
        n = k[i]
        t = (np.arange(1, n + 1) / n)[:, None]
        out.append(P[i][None] + t * (P[i + 1] - P[i])[None])
    return np.concatenate(out)


def clip(mesh: F3.Mesh, c: F3.Cutter, paths, bnd: Boundary, *, tol: float, floor: float, step: float | None = None) -> list[np.ndarray]:
    """刀路按边界裁断：分界点二分到 XY 误差 ≤ tol / 4；闭环（首尾相同）断开后首尾两段并回一段"""
    if not bnd.active:
        return [np.asarray(p, float) for p in paths]
    step = step or min(0.5, max(c.R / 2, 4 * tol))
    out: list[np.ndarray] = []
    for P0 in paths:
        P0 = np.asarray(P0, float)
        if len(P0) < 2:
            continue
        closed = len(P0) > 2 and np.allclose(P0[0], P0[-1])
        Q = _densify(P0, step)
        ok = bnd.keep(mesh, c, Q[:, :2], floor)
        if ok.all():
            out.append(P0)
            continue
        if not ok.any():
            continue
        tr = np.nonzero(ok[:-1] != ok[1:])[0]
        A = np.where(ok[tr][:, None], Q[tr], Q[tr + 1])        # 留的一侧
        B = np.where(ok[tr][:, None], Q[tr + 1], Q[tr])
        while True:
            gap = np.hypot(*(B[:, :2] - A[:, :2]).T)
            if (gap <= tol / 4).all():
                break
            M = (A + B) / 2
            okm = bnd.keep(mesh, c, M[:, :2], floor)
            A = np.where(okm[:, None], M, A)
            B = np.where(okm[:, None], B, M)
        rows, flags = [], []
        j = 0
        for i in range(len(Q)):
            rows.append(Q[i])
            flags.append(ok[i])
            if j < len(tr) and tr[j] == i:
                rows.append(A[j])
                flags.append(True)
                j += 1
        out += F3._split_by(np.array(rows), np.array(flags), closed)
    return out


def from_spec(b: dict, *, R: float, lo, hi, c: F3.Cutter, touch: F3.Mesh | None = None, avoid: F3.Mesh | None = None) -> Boundary:
    """工序 spec 的 boundary 段 → Boundary。b：{"mode", "polys", "contain", "offset_mm", "contact_point", "avoid_polys",
    "avoid_clear_mm", "contact_only"}；选中面网格由调用方按 surf_faces / surf_mode 建好传进来"""
    mode = str(b.get("mode") or "none")
    polys = [np.asarray(p, float) for p in b.get("polys") or []]
    if mode == "box":
        polys = [np.array([[lo[0], lo[1]], [hi[0], lo[1]], [hi[0], hi[1]], [lo[0], hi[1]]], float)]
    clear = float(b.get("avoid_clear_mm") or 0.0)
    if clear < 0:
        raise ValueError("避让间隙不能是负的")
    ac = F3.Cutter(c.R + clear, c.rc + clear) if (avoid is not None and clear > 0) else None
    return Boundary(R=float(R), mode=mode, polys=polys if mode in ("box", "curves") else [],
                    contain=str(b.get("contain") or "center"), offset=float(b.get("offset_mm") or 0.0),
                    contact_point=bool(b.get("contact_point")),
                    avoid_polys=[np.asarray(p, float) for p in b.get("avoid_polys") or []], avoid_clear=clear,
                    touch=touch, avoid=avoid, avoid_cutter=ac, contact_only=bool(b.get("contact_only")))
