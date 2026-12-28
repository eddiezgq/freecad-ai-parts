"""优化出来的实体由小平面拼成：小平面之间的折痕是应力奇异线，折角再小，网格越密最大应力越高，永远不收敛
（12-28 支架实测：44 → 49 → 54 → 62 MPa，细则-F21）。

抹匀后的密度场本来是光滑的，实体的小平面只是它的等值面的近似。这里把等值面存在 STEP 旁边（optimized-35.smooth.npz，带 STEP 的校验码），
有限元划完网格后把小平面上的节点挪到等值面上，附近的节点跟着挪：加密网格时逼近的就是光滑的形状。原零件的面（安装面、孔）不动。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as sl
from scipy.ndimage import map_coordinates, spline_filter

FLAT = 0.12                          # 压扁的单元：形状指标低于它就删（只删两个面都在表面上的）
SJ_MIN, GAMMA_MIN = 0.2, 0.12        # 挪过之后单元形状的下限（gmsh 的 minSJ、gamma；gamma 比核查“局部网格质量”的 0.1 严一点）


def side_file(step_path) -> Path:
    return Path(step_path).with_suffix(".smooth.npz")


def _digest(step_path) -> str:
    return hashlib.sha256(Path(step_path).read_bytes()).hexdigest()


class Field:
    """v 取样场（格心在 base + step·编号），iso 等值；planes 原零件的平面（单位法向, 到原点的距离）"""

    def __init__(self, v, base, step, iso, planes=()):
        self.planes = np.asarray(planes, float).reshape(-1, 4)
        self.v, self.base, self.step, self.iso = np.asarray(v, float), np.asarray(base, float), np.asarray(step, float), float(iso)
        self.c = spline_filter(self.v, order=3)

    def value(self, x):
        return map_coordinates(self.c, ((x - self.base) / self.step).T, order=3, mode="nearest", prefilter=False)

    def slope(self, x):
        g = np.empty((len(x), 3))
        for k in range(3):
            d = np.zeros(3)
            d[k] = 0.05 * self.step[k]
            g[:, k] = (self.value(x + d) - self.value(x - d)) / (2 * d[k])
        return g

    def pull(self, x, hold=None, times: int = 6):
        """沿坡度走到等值面上；hold：每点不许动的方向（单位向量，没有就全 0）。单点最多挪一个取样间距"""
        y, most = x.copy(), float(self.step.max())
        for _ in range(times):
            g = self.slope(y)
            if hold is not None:
                g -= np.einsum("ij,ij->i", g, hold)[:, None] * hold
            n2 = np.einsum("ij,ij->i", g, g)
            ok = n2 > 1e-8
            y[ok] -= ((self.value(y) - self.iso)[ok] / n2[ok])[:, None] * g[ok]
            d = y - x
            r = np.linalg.norm(d, axis=1)
            far = r > most
            y[far] = x[far] + d[far] * (most / r[far])[:, None]
        return y

    def off(self, x):
        """离等值面多远（mm，一阶估计）和该处的法向"""
        g = self.slope(x)
        n = np.linalg.norm(g, axis=1)
        return np.abs(self.value(x) - self.iso) / np.maximum(n, 1e-6), g / np.maximum(n, 1e-12)[:, None]


def save(step_path, field: Field) -> Path:
    p = side_file(step_path)
    np.savez_compressed(p, v=field.v, base=field.base, step=field.step, iso=field.iso, planes=field.planes, sha256=_digest(step_path))
    return p


def load(step_path) -> Field | None:
    """STEP 旁边没有光滑面、或 STEP 已经不是那一份：返回 None"""
    if not step_path or not side_file(step_path).is_file() or not Path(step_path).is_file():
        return None
    with np.load(side_file(step_path)) as z:
        if str(z["sha256"]) != _digest(step_path):
            return None
        return Field(z["v"], z["base"], z["step"], z["iso"], z["planes"])


def _follow(T, x0, d, skin, hold, slide):
    """里面的节点像橡皮一样跟着表面变形：棱长越短越硬的弹簧网，表面位移给定。slide：原零件平面上的节点，只在面内动。
    只跟最近的表面点走会在薄壁中间打架，单元挤坏后只好不挪，折痕就留下来"""
    e = np.concatenate([T[:, [a, b]] for a, b in ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))])
    mid = np.concatenate([T[:, k] for k in (4, 5, 6, 7, 9, 8)])
    e, first = np.unique(np.sort(e, 1), axis=0, return_index=True)
    a, b, mid = e[:, 0], e[:, 1], mid[first]
    w = 1 / np.maximum(((x0[a] - x0[b]) ** 2).sum(1), 1e-12)
    n = len(x0)
    A = sp.coo_matrix((np.r_[w, w], (np.r_[a, b], np.r_[b, a])), (n, n)).tocsr()
    A = sp.diags(np.asarray(A.sum(1)).ravel()) - A
    corner = np.zeros(n, bool)
    corner[T[:, :4]] = True

    def spread(known):
        un = np.flatnonzero(corner & ~known)
        kn = np.flatnonzero(corner & known)
        if not len(un) or not len(kn):
            return
        K = A[un][:, un]
        pre = sp.diags(1 / K.diagonal())
        for k in range(3):
            d[un, k] = sl.cg(K, -(A[un][:, kn] @ d[kn, k]), x0=d[un, k], rtol=1e-5, maxiter=2000, M=pre)[0]
    known = skin.copy()
    spread(known)
    on = np.flatnonzero(slide)
    d[on] -= np.einsum("ij,ij->i", d[on], hold[on])[:, None] * hold[on]
    spread(known | slide)
    rest = ~skin[mid]                                             # 边中点：表面上的自己落到曲面上，其余取两端平均
    d[mid[rest]] = (d[a[rest]] + d[b[rest]]) / 2
    m = mid[rest & slide[mid]]
    d[m] -= np.einsum("ij,ij->i", d[m], hold[m])[:, None] * hold[m]
    return d


MIDS = {(0, 1): 4, (1, 2): 5, (0, 2): 6, (0, 3): 7, (2, 3): 8, (1, 3): 9}      # gmsh 十节点四面体的边中点
SIDES = ((0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3))                             # 四个面，朝外


def _shape(X):
    """四面体形状（正四面体 1，压扁 0）：体积与棱长平方和之比"""
    e = sum(((X[:, a] - X[:, b]) ** 2).sum(1) for a, b in MIDS)
    v = np.einsum("ij,ij->i", X[:, 1] - X[:, 0], np.cross(X[:, 2] - X[:, 0], X[:, 3] - X[:, 0]))
    return 12 * np.cbrt(np.maximum(v / 2, 0) ** 2) / np.maximum(e, 1e-30)


def _peel(gmsh, T, tags, y, organic):
    """折痕拉平后，骑在凸折痕上的单元（两个面都在表面上）被压扁：删掉，里侧的两个面就是新的表面。
    organic {小平面号}；T 单元节点（0 起），y 挪好后的坐标。返回（保留的单元, 新露出来的边中点）"""
    owner, tri_tag = {}, {}
    ids, _x, _ = gmsh.model.mesh.getNodes()
    ids = np.asarray(ids, np.int64)
    at = np.full(int(ids.max()) + 1, -1)
    at[ids] = np.arange(len(ids))
    for f in organic:
        for et, etg, en in zip(*gmsh.model.mesh.getElements(2, f)):
            k = gmsh.model.mesh.getElementProperties(et)[3]
            for g, q in zip(etg, at[np.asarray(en, np.int64)].reshape(-1, k)):
                owner[frozenset(q[:3].tolist())] = f
                tri_tag[frozenset(q[:3].tolist())] = int(g)
    flat = _shape(y[T[:, :4]]) < FLAT
    alive, shown, drop, gone = np.ones(len(T), bool), [], {}, {}
    todo = np.flatnonzero(flat)
    for _ in range(4):
        hit = False
        for k in todo[alive[todo]]:
            q = T[k, :4]
            sides = [frozenset(q[list(c)].tolist()) for c in SIDES]
            on = [j for j in range(4) if sides[j] in owner]
            if len(on) != 2:
                continue
            f = owner[sides[on[0]]]
            for j in on:
                fj = owner.pop(sides[j])
                if sides[j] in tri_tag:
                    drop.setdefault(fj, []).append(tri_tag.pop(sides[j]))
                else:
                    gone.pop(sides[j], None)
            for j in range(4):
                if j not in on:
                    c = SIDES[j][::-1]                            # 从里侧单元看朝外，正好反过来
                    owner[sides[j]] = f
                    gone[sides[j]] = (f, [q[c[0]], q[c[1]], q[c[2]], *(T[k, MIDS[tuple(sorted((c[u], c[(u + 1) % 3])))]] for u in range(3))])
            shared = set(range(4)) - (set(SIDES[on[0]]) & set(SIDES[on[1]]))      # 新表面上那条棱：不在原折痕上的两个角
            shown.append(int(T[k, MIDS[tuple(sorted(shared))]]))
            alive[k], hit = False, True
        if not hit:
            break
    if not alive.all():
        by = {}
        for _, v in gmsh.model.getEntities(3):
            for etg in gmsh.model.mesh.getElements(3, v)[1]:
                by.update(dict.fromkeys(np.asarray(etg, np.int64).tolist(), v))
        for v in set(by.values()):
            gmsh.model.mesh.removeElements(3, v, [int(g) for g in tags[~alive] if by[int(g)] == v])
        for f, g in drop.items():
            gmsh.model.mesh.removeElements(2, f, g)
        new = {}
        for f, nodes in gone.values():
            new.setdefault(f, []).extend(int(ids[n]) for n in nodes)
        for f, nodes in new.items():
            gmsh.model.mesh.addElementsByType(f, 9, [], nodes)
    return alive, np.array(shown, int)


def move(gmsh, field: Field, tets):
    """当前网格的节点挪到光滑面上。返回（节点号, 坐标, 单元, {moved, max_move_mm, faces, given_up}）"""
    ids, xyz, _ = gmsh.model.mesh.getNodes()
    ids, x0 = np.asarray(ids, np.int64), np.asarray(xyz, float).reshape(-1, 3)
    at = np.full(int(ids.max()) + 1, -1)
    at[ids] = np.arange(len(ids))
    free, hold, stuck = np.zeros(len(ids), bool), np.zeros((len(ids), 3)), np.zeros(len(ids), bool)
    organic = []
    for _, f in gmsh.model.getEntities(2):
        nodes = at[np.unique(np.concatenate([np.asarray(e, np.int64) for e in gmsh.model.mesh.getElements(2, f)[2]]))]
        plane = gmsh.model.getType(2, f) == "Plane"
        if plane:
            c = gmsh.model.getParametrizationBounds(2, f)
            nv = np.array(gmsh.model.getNormal(f, [(c[0][0] + c[1][0]) / 2, (c[0][1] + c[1][1]) / 2]), float)
            nv /= max(np.linalg.norm(nv), 1e-30)
            # 与原零件的某个平面共面的是原来的面，其余都是小平面（曲面只会是原来的）。按“离等值面近不近”猜会认错几个，折痕就留下来
            c0 = float(x0[nodes[0]] @ nv)
            if not ((np.abs(field.planes[:, :3] @ nv) > 1 - 1e-6) & (np.abs(np.abs(field.planes[:, 3]) - abs(c0)) < 1e-3)).any():
                free[nodes] = True
                organic.append(f)
                continue
            two = np.linalg.norm(hold[nodes], axis=1) > 0
            stuck[nodes[two]] |= np.abs(hold[nodes[two]] @ nv) < 0.999    # 两个原有平面的交线：不动
            hold[nodes[~two]] = nv
        else:
            stuck[nodes] = True
    move_ = free & ~stuck
    d = np.zeros_like(x0)
    d[move_] = field.pull(x0[move_], hold[move_]) - x0[move_]
    fixed = np.linalg.norm(hold, axis=1) > 0
    if move_.any():
        d = _follow(at[np.asarray(tets, np.int64)], x0, d, free | stuck, hold, fixed & ~free & ~stuck)
    T, scale = at[np.asarray(tets, np.int64)], np.ones(len(ids))
    tags = np.concatenate([np.asarray(e, np.int64) for e in gmsh.model.mesh.getElements(3)[1]])
    alive, shown = _peel(gmsh, T, tags, x0 + d, organic)
    if len(shown):
        d[shown] = field.pull((x0 + d)[shown], hold[shown]) - x0[shown]
    tets, T, tags = np.asarray(tets)[alive], T[alive], tags[alive]
    now = x0.copy()
    least = np.minimum(GAMMA_MIN, 0.9 * np.asarray(gmsh.model.mesh.getElementQualities(tags, "gamma")))      # 本来就差的，不许更差
    for k in range(40):                                           # 挪坏了的单元（比原来差得多）：它的节点少挪一半，最后不挪
        x = x0 + scale[:, None] * d
        for i in np.flatnonzero(np.abs(x - now).max(1) > 1e-9):
            gmsh.model.mesh.setNode(int(ids[i]), x[i].tolist(), [])
        now = x
        sj = np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSJ"))
        gamma = np.asarray(gmsh.model.mesh.getElementQualities(tags, "gamma"))
        bad = (sj < SJ_MIN) | (gamma < least)
        bad &= scale[T].max(1) > 0
        if not bad.any():
            break
        scale[np.unique(T[bad])] *= 0.5 if k < 6 else 0.0
    far = np.linalg.norm(x - x0, axis=1)
    return ids, x, tets, {"moved": int((far > 1e-9).sum()), "max_move_mm": round(float(far.max()), 4), "faces": len(organic), "peeled": int((~alive).sum()), "given_up": int((scale[move_] < 1).sum())}
