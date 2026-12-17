"""叶轮流道五轴加工的几何（ADR-0261，对标清单 C10）：不依赖 FreeCAD 的那部分。

叶轮绕自己的轴回转对称：一个流道由轮毂面和两侧的两个叶片面围成。叶片面取成网格 P[i, j]（i 沿流向、j 从轮毂到叶尖），
两侧叶片按子午坐标（轴向—半径平面里沿轮毂底线的弧长）对齐到同一组站位。流道里的点在两侧叶片之间按柱坐标插值
（半径、轴向线性，转角按差角线性），刀轴在两侧叶片的展向（叶根 → 叶尖）之间插值——刀杆顺着叶片走，不碰两侧（各家
“刀轴在两叶片间插值”的做法）。一个流道算完，绕轴转 360°/N 复制到其它流道。

- `Frame` / `to_cyl` / `from_cyl` / `rotate`：叶轮轴的坐标系、柱坐标、绕轴转。
- `match_walls`：两侧叶片网格按子午坐标对齐、重采样。
- `span_point(W, L, d)`：叶片网格上离叶根 d（沿展向弧长）的点。
- `lerp_cyl(A, B, t, fr)`：两点之间按柱坐标插值。
- `blade_count(...)`：按叶片面的重心、面积找回转对称的叶片数。
- `feasible_range(ok, ...)`：一条线上能放刀的区间（两头二分）。
- `scallop(R, s)`：球头在平面上的理论残留高度。
长度 mm、角度弧度（另注明的除外）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


class ImpellerError(ValueError):
    pass


def _unit(v) -> np.ndarray:
    v = np.asarray(v, float)
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.where(n < 1e-15, 1.0, n)


@dataclass
class Frame:
    """叶轮轴：o 轴上一点，k 轴向单位向量，e1、e2 与 k 正交（转角从 e1 量起，右手绕 k）"""

    o: np.ndarray
    k: np.ndarray
    e1: np.ndarray
    e2: np.ndarray

    @classmethod
    def make(cls, o, k) -> Frame:
        k = _unit(np.asarray(k, float))
        a = np.array([1.0, 0.0, 0.0]) if abs(k[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
        e1 = _unit(a - k * float(a @ k))
        return cls(np.asarray(o, float), k, e1, np.cross(k, e1))


def to_cyl(P, fr: Frame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """点 → (半径 r, 转角 th（−π…π）, 轴向坐标 za)"""
    d = np.asarray(P, float) - fr.o
    za = d @ fr.k
    x, y = d @ fr.e1, d @ fr.e2
    return np.hypot(x, y), np.arctan2(y, x), za


def from_cyl(r, th, za, fr: Frame) -> np.ndarray:
    r, th, za = (np.asarray(v, float) for v in (r, th, za))
    return (fr.o + r[..., None] * (np.cos(th)[..., None] * fr.e1 + np.sin(th)[..., None] * fr.e2)
            + za[..., None] * fr.k)


def rotate(P, fr: Frame, ang: float, vector: bool = False) -> np.ndarray:
    """绕叶轮轴转 ang（Rodrigues）；vector=True 只转方向（不平移）"""
    P = np.asarray(P, float)
    d = P if vector else P - fr.o
    c, s = math.cos(ang), math.sin(ang)
    kd = d @ fr.k
    out = d * c + np.cross(fr.k, d) * s + np.outer(kd, fr.k).reshape(d.shape) * (1 - c)
    return out if vector else out + fr.o


def _wrap(a):
    return (np.asarray(a, float) + math.pi) % (2 * math.pi) - math.pi


def lerp_cyl(A, B, t, fr: Frame) -> np.ndarray:
    """A、B 之间按柱坐标插值：半径、轴向线性，转角沿较短的一边线性（t 可以是数组，按广播）"""
    ra, ta, za = to_cyl(A, fr)
    rb, tb, zb = to_cyl(B, fr)
    t = np.asarray(t, float)
    dth = _wrap(tb - ta)
    return from_cyl(ra + t * (rb - ra), ta + t * dth, za + t * (zb - za), fr)


def _arclen(Q) -> np.ndarray:
    Q = np.asarray(Q, float)
    return np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(Q, axis=0), axis=1))])


def _project_m(poly, m_poly, q) -> np.ndarray:
    """平面折线 poly（n×2，累计弧长 m_poly）上离 q（k×2）最近的点的弧长"""
    a, b = poly[:-1], poly[1:]
    ab = b - a
    L2 = np.maximum((ab * ab).sum(1), 1e-30)
    out = []
    for p in np.atleast_2d(q):
        t = np.clip(((p - a) * ab).sum(1) / L2, 0.0, 1.0)
        c = a + t[:, None] * ab
        k = int(np.argmin(((c - p) ** 2).sum(1)))
        out.append(m_poly[k] + t[k] * math.sqrt(L2[k]))
    return np.array(out)


def span_lengths(W) -> np.ndarray:
    """叶片网格每个站位的展向弧长（叶根到叶尖）"""
    return np.linalg.norm(np.diff(W, axis=1), axis=2).sum(1)


def _resample_flow(W, m, m_new) -> np.ndarray:
    W = np.asarray(W, float)
    out = np.empty((len(m_new),) + W.shape[1:])
    for j in range(W.shape[1]):
        for c in range(W.shape[2]):
            out[:, j, c] = np.interp(m_new, m, W[:, j, c])
    return out


def match_walls(PL, NL, PR, NR, fr: Frame, n: int):
    """两侧叶片网格（站位 × 展向 × 3，法向同形状）按叶根的子午坐标对齐，取两边都有的那一段，重采样成 n 个站位。
    → (PL, NL, PR, NR, m)。子午坐标：轴向—半径平面里沿左侧叶根线的弧长"""
    rL, _t, zL = to_cyl(PL[:, 0], fr)
    rR, _t, zR = to_cyl(PR[:, 0], fr)
    polyL = np.stack([zL, rL], 1)
    mL = _arclen(polyL)
    mR = _project_m(polyL, mL, np.stack([zR, rR], 1))
    if np.any(np.diff(mR) < 0):                        # 右侧叶片网格的流向与左侧相反：倒过来
        if np.all(np.diff(mR[::-1]) >= -1e-9):
            PR, NR, mR = PR[::-1], NR[::-1], mR[::-1]
        else:
            mR = np.maximum.accumulate(mR)
    lo, hi = max(mL[0], mR[0]), min(mL[-1], mR[-1])
    if hi - lo < 1e-6:
        raise ImpellerError("两侧叶片沿流向没有重叠的一段（点的两个面不是同一个流道的两侧）")
    m = np.linspace(lo, hi, n)
    PL2, NL2 = _resample_flow(PL, mL, m), _unit(_resample_flow(NL, mL, m))
    PR2, NR2 = _resample_flow(PR, mR, m), _unit(_resample_flow(NR, mR, m))
    return PL2, NL2, PR2, NR2, m


def span_point(W, N, d):
    """叶片网格每个站位上离叶根 d（展向弧长，可按站位给数组）的点和法向；d 超过展长的站位给 nan"""
    W, N = np.asarray(W, float), np.asarray(N, float)
    seg = np.linalg.norm(np.diff(W, axis=1), axis=2)
    cum = np.concatenate([np.zeros((len(W), 1)), np.cumsum(seg, 1)], 1)
    d = np.broadcast_to(np.asarray(d, float), (len(W),))
    P = np.full((len(W), 3), np.nan)
    Q = np.full((len(W), 3), np.nan)
    for i in range(len(W)):
        if not 0.0 <= d[i] <= cum[i, -1] + 1e-9:
            continue
        for c in range(3):
            P[i, c] = np.interp(d[i], cum[i], W[i, :, c])
            Q[i, c] = np.interp(d[i], cum[i], N[i, :, c])
    return P, _unit(Q)


def span_dirs(W) -> np.ndarray:
    """每个站位的展向单位向量（叶根 → 叶尖的弦）"""
    return _unit(W[:, -1] - W[:, 0])


def axis_between(sL, sR, t) -> np.ndarray:
    """刀轴在两侧叶片展向之间按 t 插值（t = 0 左侧、1 右侧）"""
    t = np.asarray(t, float)[..., None]
    return _unit((1 - t) * sL + t * sR)


def lean(s, n, deg: float) -> np.ndarray:
    """展向 s 往法向 n（与 s 正交的分量）那边倒 deg 度（叶片精加工：刀杆离开叶片面）"""
    s, n = np.asarray(s, float), np.asarray(n, float)
    p = _unit(n - s * (s * n).sum(-1, keepdims=True))
    a = math.radians(deg)
    return _unit(math.cos(a) * s + math.sin(a) * p)


def blade_count(ref: tuple[float, float, float, float], faces: list[tuple[float, float, float, float]],
                tol: float = 0.05, n_max: int = 72) -> int | None:
    """回转对称的叶片数：ref、faces 是 (半径, 转角 rad, 轴向, 面积)（面的重心在柱坐标里 + 面积）。
    N 从大到小试：转 360°/N 的 1…N−1 倍处都有一个半径、轴向、面积相同的面，就是 N。找不到给 None"""
    r0, t0, z0, a0 = ref
    F = np.asarray(faces, float).reshape(-1, 4)
    same = (np.abs(F[:, 0] - r0) < tol) & (np.abs(F[:, 2] - z0) < tol) & (np.abs(F[:, 3] - a0) < max(tol, 1e-3 * a0))
    th = F[same, 1]
    if not len(th):
        return None
    ang_tol = tol / max(r0, 1.0)
    for N in range(n_max, 1, -1):
        ok = True
        for k in range(1, N):
            if not np.any(np.abs(_wrap(th - (t0 + 2 * math.pi * k / N))) < ang_tol):
                ok = False
                break
        if ok:
            return N
    return None


def feasible_range(ok, lo: float = 0.0, hi: float = 1.0, n: int = 9, iters: int = 18) -> tuple[float, float] | None:
    """[lo, hi] 上能放刀（ok(x) 为真）的那一段：先取 n 个点找中间能放的，再往两头二分到边。ok 接受数组，返回布尔数组"""
    xs = np.linspace(lo, hi, n)
    good = np.asarray(ok(xs), bool)
    if not good.any():
        return None
    idx = np.flatnonzero(good)
    mid = idx[len(idx) // 2]
    k0 = mid
    while k0 > 0 and good[k0 - 1]:
        k0 -= 1
    k1 = mid
    while k1 < n - 1 and good[k1 + 1]:
        k1 += 1
    a = xs[k0]
    if k0 > 0:
        b0, b1 = xs[k0 - 1], xs[k0]
        for _ in range(iters):
            m = 0.5 * (b0 + b1)
            if bool(np.asarray(ok(np.array([m])), bool)[0]):
                b1 = m
            else:
                b0 = m
        a = b1
    b = xs[k1]
    if k1 < n - 1:
        b0, b1 = xs[k1], xs[k1 + 1]
        for _ in range(iters):
            m = 0.5 * (b0 + b1)
            if bool(np.asarray(ok(np.array([m])), bool)[0]):
                b0 = m
            else:
                b1 = m
        b = b0
    return float(a), float(b)


def scallop(R: float, s: float) -> float:
    """球头（半径 R）在平面上行距 s 的理论残留高度"""
    if s >= 2 * R:
        return R
    return R - math.sqrt(R * R - s * s / 4)


def chunked(dist, size: int = 256):
    """距离函数按批调用（零件三角形多时一次传太多点内存会爆）"""

    def f(P):
        P = np.atleast_2d(np.asarray(P, float))
        if len(P) <= size:
            return np.asarray(dist(P), float)
        return np.concatenate([np.asarray(dist(P[i:i + size]), float) for i in range(0, len(P), size)])
    return f


def cutter_gap(tips, axes, R: float, rc: float, dist, n_ring: int = 12) -> np.ndarray:
    """刀头切削部分（球头 / 圆鼻 / 平底的刀底圆角那一圈）离零件的最近距离（负数是切进去了）：
    球头 = 球心距离 − R；圆鼻、平底 = 圆角圆心那一圈各点距离 − rc 的最小值。刀刃侧面、刀杆另查（shank_clear）"""
    T, A = np.atleast_2d(tips), _unit(np.atleast_2d(axes))
    if rc >= R - 1e-9:
        return dist(T + R * A) - R
    ref = np.where(np.abs(A[:, :1]) < 0.9, np.array([[1.0, 0, 0]]), np.array([[0, 1.0, 0]]))
    u = _unit(ref - A * (ref * A).sum(1, keepdims=True))
    v = np.cross(A, u)
    phis = np.linspace(0, 2 * math.pi, n_ring, endpoint=False)
    pts = [T + rc * A + (R - rc) * (math.cos(p) * u + math.sin(p) * v) for p in phis]
    d = dist(np.concatenate(pts)).reshape(n_ring, len(T))
    return d.min(0) - rc


class MeshDist:
    """点到三角网格的（不带符号）最近距离，KD 树筛候选三角形再精确算（同 dexel.point_triangle_distance）。
    叶轮这种零件三角形多、刀位多，逐点对全部三角形算太慢。刀头、刀杆都放在零件外面（球心离面 R 以上），
    整段钻进零件内部必然先穿过表面、在表面附近被查到，所以不需要符号。
    大三角形（平面上的长条）单独一组每次全算，小三角形按重心建 KD 树：离 p 最近的重心距离 dc 是真距离的上界，
    真正最近的三角形重心一定在 dc + 外接半径以内"""

    def __init__(self, tris):
        from scipy.spatial import cKDTree

        T = np.asarray(tris, float).reshape(-1, 3, 3)
        c = T.mean(1)
        rad = np.linalg.norm(T - c[:, None, :], axis=2).max(1)
        cut = float(np.quantile(rad, 0.95)) if len(rad) > 20 else float(rad.max(initial=0.0))
        big = rad > cut
        self.big = T[big]
        self.small = T[~big]
        self.c = c[~big]
        self.r = cut
        self.tree = cKDTree(self.c) if len(self.c) else None

    def __call__(self, P):
        from analysis.cam import dexel as DX

        P = np.atleast_2d(np.asarray(P, float))
        out = DX.point_triangle_distance(P, self.big) if len(self.big) else np.full(len(P), np.inf)
        if self.tree is None:
            return out
        dc, _i = self.tree.query(P)
        dc = np.minimum(dc, out)                      # 大三角形更近时候选范围也跟着缩
        for k, idx in enumerate(self.tree.query_ball_point(P, dc + self.r + 1e-9)):
            if idx:
                out[k] = min(out[k], float(DX.point_triangle_distance(P[k:k + 1], self.small[idx])[0]))
        return out
