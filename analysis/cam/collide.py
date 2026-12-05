"""凸体碰撞检查（ADR-0104 第 2 节“仿真”块；C1：长方体、圆柱）。

机床部件、夹具、刀具、刀柄用长方体（可以斜放）、圆柱表示，机床部件还可以是三角网格（STL，ADR-0106 Q2 第 2 步）。
凸体之间用 GJK：两个凸体各自“往某方向最远的点”（support）组成闵可夫斯基差，看它是否包含原点。`margin` 是安全间隙：
两体距离小于 margin 也算碰（把其中一个往外胀 margin）。
三角网格：三角形包围盒树粗筛，与对方包围盒（胀 margin）相交的三角形逐个用 GJK 判（三角形是凸的）；
一个三角形都没碰到时，再看对方是不是整个在网格里面（网格要封闭；射线奇偶判断），在里面也算碰。

距离（附录 F.26.3 第 3 条，整机仿真的保守推进要用）：`lower_distance(a, b)` 给两体距离的**下界**（相交为 0）——
先看包围球、轴向包围盒的间隔；凸体之间还不够时再用 GJK 求距离，取 GJK 的下界 v·w/|v|（迭代没收敛也只会偏小，不会偏大）。
网格只用包围球、包围盒的间隔（便宜、偏保守）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

EPS = 1e-12


def _norm(v) -> float:
    """一维向量的长度：与 np.linalg.norm 逐位相同（numpy 也是 sqrt(x·x)），少了参数检查的开销（ADR-0172）"""
    return math.sqrt(float(v.dot(v)))


@dataclass
class Box:
    """中心 c、旋转 R（列是三根局部轴）、半边长 h。off：只平移时带着走的包围盒偏移（ADR-0175，与 c 无关）"""
    c: np.ndarray
    R: np.ndarray
    h: np.ndarray
    off: tuple | None = field(default=None, repr=False, compare=False)

    @staticmethod
    def from_minmax(v) -> Box:
        lo, hi = np.asarray(v[:3], float), np.asarray(v[3:], float)
        return Box((lo + hi) / 2, np.eye(3), np.abs(hi - lo) / 2)

    def support(self, d: np.ndarray) -> np.ndarray:
        s = np.where(self.R.T @ d >= 0, 1.0, -1.0)
        return self.c + self.R @ (s * self.h)

    def moved(self, T: np.ndarray) -> Box:
        if _pure_shift(T):                 # 只平移（ADR-0175）：单位阵乘 c、R 是原值，省掉矩阵乘，偏移带着走
            return Box(self.c + T[:3, 3], self.R, self.h, self._offsets())
        return Box(T[:3, :3] @ self.c + T[:3, 3], T[:3, :3] @ self.R, self.h)

    def _offsets(self):
        """包围盒各方向相对 c 的偏移 (lo, hi) 与 |h|：只与 R、h 有关"""
        if self.off is None:
            hi, lo = [], []
            for i in range(3):
                r = self.R[i]
                hi.append((self.R @ (np.where(r >= 0, 1.0, -1.0) * self.h))[i])
                lo.append((self.R @ (np.where(-r >= 0, 1.0, -1.0) * self.h))[i])
            self.off = (np.array(lo), np.array(hi), _norm(self.h))
        return self.off

    def bound(self) -> tuple[np.ndarray, float]:
        return self.c, (self.off[2] if self.off is not None else _norm(self.h))


@dataclass
class Cylinder:
    """端面圆心 p0、p1，半径 r"""
    p0: np.ndarray
    p1: np.ndarray
    r: float

    def support(self, d: np.ndarray) -> np.ndarray:
        u = self.p1 - self.p0
        L = _norm(u)
        u = u / L if L > EPS else np.array([0.0, 0.0, 1.0])
        end = self.p1 if d @ u >= 0 else self.p0
        rad = d - (d @ u) * u
        n = _norm(rad)
        return end + (self.r * rad / n if n > EPS else 0.0)

    def moved(self, T: np.ndarray) -> Cylinder:
        if _pure_shift(T):                 # 只平移（ADR-0175）
            t = T[:3, 3]
            return Cylinder(self.p0 + t, self.p1 + t, self.r)
        return Cylinder(T[:3, :3] @ self.p0 + T[:3, 3], T[:3, :3] @ self.p1 + T[:3, 3], self.r)

    def bound(self) -> tuple[np.ndarray, float]:
        c = (self.p0 + self.p1) / 2
        return c, float(np.hypot(_norm(self.p1 - self.p0) / 2, self.r))


@dataclass
class Triangle:
    v: np.ndarray            # (3, 3)

    def support(self, d: np.ndarray) -> np.ndarray:
        return self.v[int(np.argmax(self.v @ d))]

    def moved(self, T: np.ndarray) -> Triangle:
        return Triangle(self.v @ T[:3, :3].T + T[:3, 3])

    def bound(self) -> tuple[np.ndarray, float]:
        c = self.v.mean(0)
        return c, float(np.linalg.norm(self.v - c, axis=1).max())


_E = np.eye(3)


def _pure_shift(T: np.ndarray) -> bool:
    """齐次变换的转动部分正好是单位阵（三轴机床、只有直线轴的链）"""
    return bool((T[:3, :3] == _E).all())


def _box_aabb(s: Box) -> tuple[np.ndarray, np.ndarray]:
    """长方体的轴向包围盒：与按 support(±eᵢ) 逐位相同（Rᵀ·eᵢ 就是 R 的第 i 行，乘 0、1 加 0 不舍入），省掉矩阵乘和方法调用（ADR-0172）"""
    if s.off is not None:                  # c 加上与 c 无关的偏移：每一分量就是原来的 c[i] + (R·(±h))[i]，逐位相同（ADR-0175）
        return s.c + s.off[0], s.c + s.off[1]
    hi, lo = [], []
    for i in range(3):
        r = s.R[i]
        hi.append((s.c + s.R @ (np.where(r >= 0, 1.0, -1.0) * s.h))[i])
        lo.append((s.c + s.R @ (np.where(-r >= 0, 1.0, -1.0) * s.h))[i])
    return np.array(lo), np.array(hi)


_CYL_OFF: dict = {}


def _cyl_offsets(u: np.ndarray, r: float):
    """圆柱包围盒每个方向取哪一端（p1 为真）和相对那一端的偏移：只与轴向单位向量 u、半径 r 有关（ADR-0175）"""
    key = (u.tobytes(), r)
    got = _CYL_OFF.get(key)
    if got is None:
        f_lo, f_hi, o_lo, o_hi = [], [], [], []
        for i in range(3):
            for sg, fl, ol in ((1.0, f_hi, o_hi), (-1.0, f_lo, o_lo)):
                d = _E[i] if sg > 0 else -_E[i]
                du = d @ u
                rad = d - du * u
                n = _norm(rad)
                fl.append(du >= 0)
                ol.append((r * rad / n)[i] if n > EPS else 0.0)
        got = (np.array(f_lo), np.array(f_hi), np.array(o_lo), np.array(o_hi))
        if len(_CYL_OFF) > 4096:
            _CYL_OFF.clear()
        _CYL_OFF[key] = got
    return got


def _cyl_aabb(s: Cylinder) -> tuple[np.ndarray, np.ndarray]:
    """圆柱的轴向包围盒：与按 support(±eᵢ) 逐位相同（同一组运算，轴向单位向量只算一次；±eᵢ·u 就是 ±uᵢ），见 ADR-0172"""
    u = s.p1 - s.p0
    L = _norm(u)
    u = u / L if L > EPS else np.array([0.0, 0.0, 1.0])
    f_lo, f_hi, o_lo, o_hi = _cyl_offsets(u, s.r)      # 端点分量加偏移，与逐个方向算 support 逐位相同（ADR-0175）
    return np.where(f_lo, s.p1, s.p0) + o_lo, np.where(f_hi, s.p1, s.p0) + o_hi


def aabb(s) -> tuple[np.ndarray, np.ndarray]:
    """凸体的轴向包围盒（用 support）"""
    if isinstance(s, Mesh):
        return s.world_box()
    if type(s) is Box:
        return _box_aabb(s)
    if type(s) is Cylinder:
        return _cyl_aabb(s)
    e = np.eye(3)
    hi = np.array([s.support(e[i])[i] for i in range(3)])
    lo = np.array([s.support(-e[i])[i] for i in range(3)])
    return lo, hi


class Mesh:
    """三角网格（局部坐标的三角形 + 包围盒树）放在位姿 T（4×4）上。moved 只改位姿，不动三角形。"""

    LEAF = 8

    def __init__(self, tris, T=None, _tree=None):
        self.tris = np.asarray(tris, float).reshape(-1, 3, 3)
        self.T = np.eye(4) if T is None else np.asarray(T, float)
        self.tree = _tree if _tree is not None else self._build()

    def _build(self):
        """节点：(lo, hi, 左, 右, 三角形下标)；叶子的左右为 -1"""
        lo_t, hi_t = self.tris.min(1), self.tris.max(1)
        cen = self.tris.mean(1)
        nodes = []

        def rec(idx):
            lo, hi = lo_t[idx].min(0), hi_t[idx].max(0)
            k = len(nodes)
            nodes.append(None)
            if len(idx) <= self.LEAF:
                nodes[k] = (lo, hi, -1, -1, idx)
                return k
            ax = int(np.argmax(hi - lo))
            order = idx[np.argsort(cen[idx, ax])]
            half = len(order) // 2
            left = rec(order[:half])
            right = rec(order[half:])
            nodes[k] = (lo, hi, left, right, None)
            return k

        if len(self.tris):
            rec(np.arange(len(self.tris)))
        return nodes

    def moved(self, T: np.ndarray) -> Mesh:
        return Mesh(self.tris, np.asarray(T, float) @ self.T, self.tree)

    def bound(self) -> tuple[np.ndarray, float]:
        lo, hi = self.tree[0][0], self.tree[0][1]
        c = (lo + hi) / 2
        return self.T[:3, :3] @ c + self.T[:3, 3], float(np.linalg.norm(hi - lo) / 2)

    def world_box(self):
        lo, hi = self.tree[0][0], self.tree[0][1]
        corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
        w = corners @ self.T[:3, :3].T + self.T[:3, 3]
        return w.min(0), w.max(0)

    def candidates(self, lo, hi):
        """局部坐标下与盒子 [lo, hi] 相交的三角形下标"""
        out, stack = [], [0] if self.tree else []
        while stack:
            nlo, nhi, left, right, idx = self.tree[stack.pop()]
            if (nlo > hi).any() or (nhi < lo).any():
                continue
            if left < 0:
                out.extend(idx.tolist())
            else:
                stack += [left, right]
        return out

    def contains(self, p_world) -> bool:
        """点是否在封闭网格里面（沿一个不平行于坐标轴的方向打射线，数交点奇偶）"""
        Ti = np.linalg.inv(self.T)
        p = Ti[:3, :3] @ np.asarray(p_world, float) + Ti[:3, 3]
        d = np.array([0.5773502691896258, 0.5773502692896258, 0.5773502690896258])
        a, b, c = self.tris[:, 0], self.tris[:, 1], self.tris[:, 2]
        e1, e2 = b - a, c - a
        h = np.cross(d, e2)
        det = np.einsum("ij,ij->i", e1, h)
        ok = np.abs(det) > 1e-14
        f = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
        s = p - a
        u = f * np.einsum("ij,ij->i", s, h)
        q = np.cross(s, e1)
        v = f * (q @ d)
        t = f * np.einsum("ij,ij->i", e2, q)
        hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 1e-12)
        return bool(hit.sum() % 2)


def read_stl(path) -> np.ndarray:
    """STL（二进制或 ASCII）→ 三角形 (n, 3, 3)，单位按文件里的数（问渠的机床文件约定 mm）"""
    data = open(path, "rb").read()  # noqa: SIM115
    if len(data) >= 84:
        n = int(np.frombuffer(data[80:84], "<u4")[0])
        if len(data) == 84 + 50 * n:
            rec = np.frombuffer(data[84:], np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]), n)
            return rec["v"].astype(float)
    txt = data.decode("utf-8", errors="replace").split()
    vs = [[float(txt[i + 1]), float(txt[i + 2]), float(txt[i + 3])] for i, w in enumerate(txt) if w == "vertex"]
    if not vs or len(vs) % 3:
        raise ValueError(f"{path}：读不出三角形（不是 STL？）")
    return np.asarray(vs, float).reshape(-1, 3, 3)


_MESH_CACHE: dict = {}


def shape(spec: dict, base_dir=None):
    """cam-machine/1 部件或夹具的外形（box_mm / cylinder_mm / mesh）→ Box / Cylinder / Mesh。
    网格文件相对 base_dir（机床文件所在目录）；读不到返回 None（调用方报“未知”）"""
    if "mesh" in spec:
        from pathlib import Path

        if base_dir is None:
            return None
        p = (Path(base_dir) / spec["mesh"]).resolve()
        if not p.is_file():
            return None
        key = (str(p), p.stat().st_mtime_ns)
        if key not in _MESH_CACHE:
            _MESH_CACHE[key] = Mesh(read_stl(p))
        return _MESH_CACHE[key]
    if "box_mm" in spec:
        return Box.from_minmax(spec["box_mm"])
    if "cylinder_mm" in spec:
        c = spec["cylinder_mm"]
        return Cylinder(np.asarray(c["p0"], float), np.asarray(c["p1"], float), float(c["r"]))
    return None


def _support(a, b, d, margin):
    n = np.linalg.norm(d)
    dn = d / n if n > EPS else d
    return a.support(d) - b.support(-d) + margin * dn


def _line(s, d):
    b, a = s
    ab, ao = b - a, -a
    if ab @ ao > 0:
        return [b, a], np.cross(np.cross(ab, ao), ab)
    return [a], ao


def _triangle(s, d):
    c, b, a = s
    ab, ac, ao = b - a, c - a, -a
    abc = np.cross(ab, ac)
    if np.cross(abc, ac) @ ao > 0:
        if ac @ ao > 0:
            return [c, a], np.cross(np.cross(ac, ao), ac)
        return _line([b, a], d)
    if np.cross(ab, abc) @ ao > 0:
        return _line([b, a], d)
    if abc @ ao > 0:
        return [c, b, a], abc
    return [b, c, a], -abc


def _tetra(s, d):
    d_, c, b, a = s
    ab, ac, ad, ao = b - a, c - a, d_ - a, -a
    abc, acd, adb = np.cross(ab, ac), np.cross(ac, ad), np.cross(ad, ab)
    if abc @ ao > 0:
        return _triangle([c, b, a], d), False
    if acd @ ao > 0:
        return _triangle([d_, c, a], d), False
    if adb @ ao > 0:
        return _triangle([b, d_, a], d), False
    return (s, d), True


def hit(a, b, margin: float = 0.0) -> bool:
    """两个物体（距离小于 margin 也算）是否相碰。凸体之间用 GJK；有一方是三角网格时见模块说明。"""
    if isinstance(a, Mesh) or isinstance(b, Mesh):
        return _hit_mesh(a, b, margin)
    return _gjk(a, b, margin)


def _hit_mesh(a, b, margin):
    if not isinstance(a, Mesh):
        a, b = b, a
    ca, ra = a.bound()
    cb, rb = b.bound()
    if np.linalg.norm(ca - cb) > ra + rb + margin:
        return False
    Ti = np.linalg.inv(a.T)
    bl = b.moved(Ti)                                  # 对方搬到网格的局部坐标
    lo, hi = aabb(bl)
    for i in a.candidates(lo - margin, hi + margin):
        tri = Triangle(a.tris[i])
        if isinstance(bl, Mesh):
            if _hit_mesh(bl, tri, margin):
                return True
        elif _gjk(tri, bl, margin):
            return True
    # 一个三角形都没碰到：看对方是不是整个在网格里（或网格整个在对方里——对方是凸体时看网格的一个顶点）
    probe = bl.tris[0, 0] @ bl.T[:3, :3].T + bl.T[:3, 3] if isinstance(bl, Mesh) else bl.support(np.array([1.0, 0, 0]))
    if Mesh(a.tris, np.eye(4), a.tree).contains(probe):
        return True
    if isinstance(bl, Mesh):
        return Mesh(bl.tris, bl.T, bl.tree).contains(a.tris[0, 0])
    return _gjk(Triangle(np.repeat(a.tris[0, :1], 3, 0)), bl, margin)


def bound_gap(a, b) -> float:
    """包围球间隔与轴向包围盒间隔里大的那个：两体距离的下界（可能为负或 0，表示粗筛分不开）"""
    ca, ra = a.bound()
    cb, rb = b.bound()
    sph = float(_norm(ca - cb) - ra - rb)
    la, ha = aabb(a)
    lb, hb = aabb(b)
    box = float(_norm(np.maximum(0.0, np.maximum(lb - ha, la - hb))))
    return max(sph, box)


def _solve_small(G: list, r: list) -> list | None:
    """1–3 阶线性方程组（克莱姆法则；几乎奇异返回 None）。GJK 的子单纯形很小，纯 Python 比 numpy 快得多"""
    k = len(r)
    if k == 1:
        return None if abs(G[0][0]) < 1e-18 else [r[0] / G[0][0]]
    if k == 2:
        det = G[0][0] * G[1][1] - G[0][1] * G[1][0]
        scale = abs(G[0][0] * G[1][1]) + abs(G[0][1] * G[1][0])
        if abs(det) <= 1e-12 * max(scale, 1e-300):
            return None
        return [(r[0] * G[1][1] - G[0][1] * r[1]) / det, (G[0][0] * r[1] - r[0] * G[1][0]) / det]

    def d3(M):
        return (M[0][0] * (M[1][1] * M[2][2] - M[1][2] * M[2][1]) - M[0][1] * (M[1][0] * M[2][2] - M[1][2] * M[2][0])
                + M[0][2] * (M[1][0] * M[2][1] - M[1][1] * M[2][0]))
    det = d3(G)
    scale = G[0][0] * G[1][1] * G[2][2]
    if abs(det) <= 1e-12 * max(abs(scale), 1e-300):
        return None
    out = []
    for j in range(3):
        M = [[r[i] if c == j else G[i][c] for c in range(3)] for i in range(3)]
        out.append(d3(M) / det)
    return out


def _closest_on_simplex(W: np.ndarray) -> tuple[np.ndarray, list[int]]:
    """点集 W（1–4 个点）凸包上离原点最近的点，以及用到的点的下标。逐个子单纯形求仿射最近点、留重心坐标都非负且最近的（点少，穷举稳）"""
    P = [tuple(float(x) for x in w) for w in W]
    k = len(P)
    best = None
    for mask in range(1, 1 << k):
        idx = [i for i in range(k) if mask >> i & 1]
        p0 = P[idx[0]]
        if len(idx) == 1:
            lam = [1.0]
        else:
            D = [tuple(P[i][c] - p0[c] for c in range(3)) for i in idx[1:]]
            G = [[sum(x * y for x, y in zip(di, dj)) for dj in D] for di in D]
            rhs = [-sum(x * y for x, y in zip(di, p0)) for di in D]
            mu = _solve_small(G, rhs)
            if mu is None:
                continue
            lam = [1.0 - sum(mu)] + mu
        if min(lam) < -1e-12:
            continue
        v = [sum(lam[j] * P[i][c] for j, i in enumerate(idx)) for c in range(3)]
        n2 = v[0] * v[0] + v[1] * v[1] + v[2] * v[2]
        if best is None or n2 < best[0] - 1e-18:
            best = (n2, v, idx)
    return np.array(best[1]), best[2]


def gjk_distance(a, b, tol: float = 1e-6, max_iter: int = 64) -> float:
    """两个凸体的距离下界（GJK 距离版；相交为 0）。每步 w = A−B 沿 −v 的支撑点，v·w/|v| 是距离的下界，取历次最大"""
    ca, _ = a.bound()
    cb, _ = b.bound()
    d = ca - cb
    if np.linalg.norm(d) < EPS:
        d = np.array([1.0, 0.0, 0.0])
    W = np.array([a.support(-d) - b.support(d)])
    v = W[0]
    lower = 0.0
    for _ in range(max_iter):
        nv = _norm(v)
        if nv < 1e-12:
            return 0.0
        w = a.support(-v) - b.support(v)
        lower = max(lower, float(v @ w) / nv)
        if nv - lower <= tol * max(1.0, nv):
            break
        if any(np.linalg.norm(w - x) < 1e-12 for x in W):
            break
        v, idx = _closest_on_simplex(np.vstack([W, w]))
        W = np.vstack([W, w])[idx]
        if len(W) == 4:
            return 0.0
    return max(0.0, lower)


def lower_distance(a, b, need: float = np.inf) -> float:
    """两体距离的下界（相交为 0）。包围球、包围盒的间隔已经 ≥ need 就不再细算；凸体之间再用 GJK 距离"""
    g = bound_gap(a, b)
    if g >= need or isinstance(a, Mesh) or isinstance(b, Mesh):
        return max(0.0, g)
    return max(g, gjk_distance(a, b))


def _gjk(a, b, margin: float = 0.0) -> bool:
    ca, ra = a.bound()
    cb, rb = b.bound()
    if np.linalg.norm(ca - cb) > ra + rb + margin:
        return False
    d = cb - ca
    if np.linalg.norm(d) < EPS:
        d = np.array([1.0, 0.0, 0.0])
    s = [_support(a, b, d, margin)]
    d = -s[0]
    for _ in range(100):
        if np.linalg.norm(d) < 1e-14:
            return True          # 原点在单纯形上：接触
        p = _support(a, b, d, margin)
        if p @ d < 1e-12:
            return False
        s.append(p)
        if len(s) == 2:
            s, d = _line(s, d)
        elif len(s) == 3:
            s, d = _triangle(s, d)
        else:
            (s, d), inside = _tetra(s, d)
            if inside:
                return True
    return True                  # 不收敛按碰处理（宁可多报）
