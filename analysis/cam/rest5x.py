"""问渠CAM 五轴残料开粗（ADR-0258，对标清单 C7）：斜放毛坯与跨方向工序之后的料顶（三向 dexel，只多不少），按残料自动定向。

坐标约定（同 ADR-0106 C2a）：工件坐标 Z0 在零件顶面；一道工序的程序坐标 m 与工件坐标 w 的关系是 w = R·m + o
（竖直工序 R = I、o = 0；倾斜面工序 R = tilt.matrix(工序的 Frame)、o = Frame 的原点）。纯函数，不依赖 FreeCAD。
"""

from __future__ import annotations

import math

import numpy as np

from . import dexel as DX
from . import rough3d as R3
from . import tilt

DEXEL_H = 0.5          # 料顶 dexel 的射线间距 mm（ADR-0258 第 2 条）
AUTO_H = 1.0           # 自动定向找残料点的射线间距 mm
COVER_STOP = 0.02      # 剩下的残料点少于开始时的 2 % 就不再加方向
MAX_DIRS = 4           # 最多加几个方向
NEAR_DIRS = 12         # 候选方向：挨着残料的零件面法向，按面积取前几个
NO_CUT_KINDS = ("probe",)
SKIN_SAMPLES = 4_000_000   # 量“离零件多远”用的零件面取样点最多约这么多


class Rest5xError(ValueError):
    pass


def frame_of(fr: dict | None) -> tuple[np.ndarray, np.ndarray]:
    """工序的 Frame（工件坐标的原点、X、Z；None = 竖直）→ (R, o)"""
    if not fr:
        return np.eye(3), np.zeros(3)
    return tilt.matrix(fr), np.asarray(fr["origin"], float)


def box_triangles(lo, hi) -> np.ndarray:
    """长方体的 12 个三角形（外法向）"""
    x0, y0, z0 = (float(v) for v in lo)
    x1, y1, z1 = (float(v) for v in hi)
    V = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0], [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]])
    F = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return V[np.array(F)]


def to_program(P, R: np.ndarray, o: np.ndarray) -> np.ndarray:
    """工件坐标的点 (n,3) → 程序坐标（R、o 是这道工序的）"""
    return (np.asarray(P, float) - o) @ R


def stock_dexel(lo, hi, R: np.ndarray, o: np.ndarray, h: float = DEXEL_H) -> DX.Dexel:
    """工件坐标的长方体毛坯 → 程序坐标（R、o）里的 dexel：倾斜面里看是斜放的长方体"""
    tri = to_program(box_triangles(lo, hi).reshape(-1, 3), R, o).reshape(-1, 3, 3)
    return DX.Dexel.from_triangles(tri, h)


def segments(moves) -> np.ndarray:
    """动作表 → 会切料的直线段 (n, 2, 3)（工序自己的程序坐标）：进给段；钻孔从 R 平面到孔底。
    快速移动、圆弧段、螺纹不算切料（只会多留料），只更新当前位置"""
    out = []
    pos = None
    for mv in moves:
        t = mv.get("t")
        if t == "drill" and mv.get("cycle") == "back_bore":   # 背镗去的是底面的料，不算（只会多留料，ADR-0293）
            pos = np.array([mv["x"], mv["y"], mv.get("safe", mv["z"])], float)
            continue
        if t == "drill":
            out.append(([mv["x"], mv["y"], mv.get("r", mv["z"])], [mv["x"], mv["y"], mv["z"]]))
            pos = np.array([mv["x"], mv["y"], mv.get("safe", mv.get("r", mv["z"]))], float)
            continue
        if mv.get("x") is None or mv.get("y") is None or mv.get("z") is None:
            continue
        q = np.array([mv["x"], mv["y"], mv["z"]], float)
        if t in ("feed", "line") and pos is not None and np.linalg.norm(q - pos) > 1e-9:
            out.append((pos, q))
        pos = q
    return np.asarray(out, float).reshape(-1, 2, 3)


def _cut_z(dx: DX.Dexel, tool: DX.Tool, A, B, w) -> None:
    """一串刀轴不变的走刀一次减去全部扫掠，只减 Z 组射线（料顶只用这一组；ADR-0247 的并集减料）"""
    A = np.asarray(A, float).reshape(-1, 3)
    B = np.asarray(B, float).reshape(-1, 3)
    if not len(A):
        return
    w0 = DX._unit(w)
    M = B - A
    lo0, hi0 = DX._bbox_many(tool, A, w0)
    exact = DX._round_vertical(tool) and w0[0] == 0.0 and w0[1] == 0.0 and w0[2] == 1.0
    if exact:
        plans = [dx._plan_exact(tool, A, M, lo0, hi0, 2)]
    else:
        mn = np.linalg.norm(M, axis=1)
        plans = (dx._plan_many(tool, A[b], M[b], w0, lo0[b], hi0[b], 2, dx.h, [float(x) for x in mn[b]])
                 for b in dx.batches(A, M, lo0, hi0, 2, dx.h))
    for plan in plans:
        if plan is not None:
            _segr, loc, tin, tout = plan
            dx._subtract_union(2, loc, tin, tout)


def cut_ops(dx: DX.Dexel, ops, R: np.ndarray, o: np.ndarray) -> None:
    """前面的工序 [{"tool": 中间格式的刀（cam_fc.sim_tool）, "moves", "frame": 工序的 Frame 或 None}] 在本工序（R、o）的
    程序坐标里从 dexel 上减掉（只减 Z 组射线）"""
    for op in ops:
        st = op["tool"]
        if st.get("kind") in NO_CUT_KINDS:
            continue
        seg = segments(op["moves"])
        if not len(seg):
            continue
        Rp, op_o = frame_of(op.get("frame"))
        A = to_program(seg[:, 0] @ Rp.T + op_o, R, o)
        B = to_program(seg[:, 1] @ Rp.T + op_o, R, o)
        w = R.T @ Rp[:, 2]
        _cut_z(dx, DX.Tool.from_spec(st), A, B, w)


def surface_samples(tri, h: float) -> np.ndarray:
    """三角形面上的取样点，间距不超过 h（重心坐标网格）"""
    tri = np.asarray(tri, float)
    if not len(tri):
        return np.zeros((0, 3))
    L = np.max(np.linalg.norm(tri - np.roll(tri, 1, axis=1), axis=2), axis=1)
    n = np.maximum(1, np.ceil(L / h).astype(int))
    out = []
    for k in np.unique(n):
        a, b = np.meshgrid(np.arange(k + 1), np.arange(k + 1), indexing="ij")
        m = a + b <= k
        u, v = a[m] / k, b[m] / k
        T = tri[n == k]
        out.append((T[:, None, 0] * (1 - u - v)[None, :, None] + T[:, None, 1] * u[None, :, None]
                    + T[:, None, 2] * v[None, :, None]).reshape(-1, 3))
    return np.concatenate(out)


def ray_tops(dx: DX.Dexel, part_tri=None, gap: float = 0.0) -> np.ndarray:
    """每根 Z 射线上最高的料顶（没有料为 -inf）；有料的射线取周围 3 × 3 根的最高值、加一个射线间距：只会多算料。
    给了零件（同一坐标）和 gap：离零件不到 gap 的料不算（上一道工序留的余量层，侧着看很“厚”，ADR-0258 第 2 条），
    距离按零件面上的取样点量（间距 gap / 4，取样点太多时放大），离零件 0.7·gap 以内的料一定不算，再远一点的可能算上（多算料）"""
    E, S = dx.E[2], dx.S[2]
    n0, n1 = E.shape[:2]
    if part_tri is None or gap <= 0:
        with np.errstate(all="ignore"):
            top = np.where(np.isnan(E), -np.inf, E).max(axis=2)
    else:
        from scipy.spatial import cKDTree

        top = np.full((n0, n1), -np.inf)
        ii, jj, qq = np.nonzero(~np.isnan(S))
        if len(ii):
            s, e = S[ii, jj, qq], E[ii, jj, qq]
            cnt = np.maximum(1, np.ceil((e - s) / dx.h).astype(int))
            rep = np.repeat(np.arange(len(ii)), cnt)
            off = np.arange(len(rep)) - np.repeat(np.cumsum(cnt) - cnt, cnt)
            z = np.maximum(e[rep] - off * dx.h, s[rep])
            P = np.column_stack([dx.c[0][ii[rep]], dx.c[1][jj[rep]], z])
            tri = np.asarray(part_tri, float)
            area = float(np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum() / 2)
            s_ = max(gap / 4, math.sqrt(2 * area / SKIN_SAMPLES))       # 取样间距：离最近取样点的误差约 0.6 s_
            d, _ = cKDTree(surface_samples(tri, s_)).query(P, distance_upper_bound=gap)
            far = d > gap - 0.6 * s_
            zt = np.minimum(z[far] + dx.h, e[rep][far])
            np.maximum.at(top, (ii[rep][far], jj[rep][far]), zt)
    p = np.pad(top, 1, constant_values=-np.inf)
    m = np.max([p[a:a + n0, b:b + n1] for a in range(3) for b in range(3)], axis=0)
    return np.where(np.isfinite(top), m + dx.h, -np.inf)     # 没有料的射线不往外扩（横向差不到一根射线，残料开粗会把有料的格子再膨胀一个刀具半径）


def top_fn(dx: DX.Dexel, part_tri=None, gap: float = 0.0):
    """dexel → 料顶函数 fn(rough3d.Grid) → 每格料顶（rough3d.plan 的 stock_top；dexel 外面是 -inf）"""
    T = ray_tops(dx, part_tri, gap)

    def fn(g: R3.Grid) -> np.ndarray:
        xs, ys = g.centers()
        i = np.floor((xs - dx.lo[0]) / dx.h).astype(int)
        j = np.floor((ys - dx.lo[1]) / dx.h).astype(int)
        ok_i, ok_j = (i >= 0) & (i < T.shape[0]), (j >= 0) & (j < T.shape[1])
        out = np.full((g.nx, g.ny), -np.inf)
        ii, jj = np.meshgrid(np.where(ok_i)[0], np.where(ok_j)[0], indexing="ij")
        out[ii, jj] = T[i[ii], j[jj]]
        return out

    fn.z_max = float(T[np.isfinite(T)].max()) if np.isfinite(T).any() else -np.inf
    return fn


def stock_top(stock_lo, stock_hi, R: np.ndarray, o: np.ndarray, ops=(), h: float = DEXEL_H, part_tri=None, gap: float = 0.0,
              stock_tri=None):
    """工件坐标的毛坯、前面的工序 → 本工序程序坐标里的料顶函数（第 1、2 条）；part_tri：零件（本工序程序坐标），离它不到 gap 的料不算。
    stock_tri：毛坯模型的三角形（工件坐标；ADR-0337）——给了就按模型形状建初始毛坯，不给是长方体 stock_lo～stock_hi"""
    if stock_tri is not None and len(stock_tri):
        tri = to_program(np.asarray(stock_tri, float).reshape(-1, 3), R, o).reshape(-1, 3, 3)
        dx = DX.Dexel.from_triangles(tri, h)
    else:
        dx = stock_dexel(stock_lo, stock_hi, R, o, h)
    cut_ops(dx, ops, R, o)
    return top_fn(dx, part_tri, gap)


# ---------------------------------------------------------------- 按残料自动定向（第 3 条）
def leftover_points(stock_lo, stock_hi, part_tri, ops, gap: float, h: float = AUTO_H) -> np.ndarray:
    """已有工序走完后剩下的料里，离零件比 gap 还远的点（工件坐标，Z 射线上每 h 取一点）"""
    I3, z3 = np.eye(3), np.zeros(3)
    dx = DX.Dexel.box(stock_lo, stock_hi, h)
    cut_ops(dx, ops, I3, z3)
    part_tri = np.asarray(part_tri, float)
    pd = DX.Dexel.from_triangles(part_tri, h, lo=dx.lo, hi=dx.hi)
    pts = []
    S, E = dx.S[2], dx.E[2]
    PS, PE = pd.S[2], pd.E[2]
    for i in range(S.shape[0]):
        for j in range(S.shape[1]):
            ss = [(a, b) for a, b in zip(S[i, j], E[i, j], strict=True) if not math.isnan(a)]
            if not ss:
                continue
            zs = np.concatenate([np.arange(a + h / 2, b, h) for a, b in ss])
            if not len(zs):
                continue
            inside = np.zeros(len(zs), bool)
            for a, b in zip(PS[i, j], PE[i, j], strict=True):
                if not math.isnan(a):
                    inside |= (zs >= a) & (zs <= b)
            zs = zs[~inside]
            if len(zs):
                pts.append(np.column_stack([np.full(len(zs), dx.c[0][i]), np.full(len(zs), dx.c[1][j]), zs]))
    if not pts:
        return np.zeros((0, 3))
    P = np.concatenate(pts)
    d = DX.point_triangle_distance(P, part_tri)
    return P[d > gap]


def _near_normals(P, part_tri, gap: float, h: float, top: int = NEAR_DIRS) -> list[tuple[float, float, float]]:
    """挨着残料点（gap + 3h 以内）的零件三角形的朝外法向，按方向归组、按面积从大到小取前 top 个"""
    from scipy.spatial import cKDTree

    tri = np.asarray(part_tri, float)
    c = tri.mean(axis=1)
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    a = np.linalg.norm(n, axis=1)
    ok = a > 1e-12
    near = np.zeros(len(tri), bool)
    if len(P):
        dist, _ = cKDTree(P).query(c, distance_upper_bound=gap + 3 * h)
        near = np.isfinite(dist)
    area: dict[tuple[float, float, float], float] = {}
    for k in np.where(near & ok)[0]:
        key = tilt._key(n[k] / a[k])
        area[key] = area.get(key, 0.0) + a[k] / 2
    return [k for k, _ in sorted(area.items(), key=lambda kv: -kv[1])[:top]]


def reachable_mask(P, part_tri, z, spec: dict, allow: float, h: float = AUTO_H) -> np.ndarray:
    """沿方向 z 往下铣（这把刀、留 allow 余量），哪些残料点铣得到：离点的竖线一个刀具半径以内，有刀尖能下到点的高度以下的位置
    （只用来给方向打分；格子带来的保守量 √2·h 再加回去，免得墙边的点都算铣不到。真正的刀路由残料开粗工序按精确料顶算）"""
    R = tilt.matrix({"origin": [0.0, 0.0, 0.0], "z": list(z)})
    tri = (np.asarray(part_tri, float).reshape(-1, 3) @ R).reshape(-1, 3, 3)
    Q = np.asarray(P, float) @ R
    lo = np.minimum(tri.reshape(-1, 3).min(0), Q.min(0))
    hi = np.maximum(tri.reshape(-1, 3).max(0), Q.max(0))
    g = R3.Grid.cover(lo, hi, h, pad=float(spec["d"]) + 2 * h)
    cl = R3.cutter_map(R3.top_map(tri, g), g, spec, allow, allow, tol=h)
    cl = -R3._disc_max(-cl, (float(spec["d"]) / 2 + 2.5 * h) / h)
    i = np.clip(np.floor((Q[:, 0] - g.x0) / h).astype(int), 0, g.nx - 1)
    j = np.clip(np.floor((Q[:, 1] - g.y0) / h).astype(int), 0, g.ny - 1)
    return cl[i, j] <= Q[:, 2] + 1e-9


def directions(P, part_tri, spec: dict, allow: float, *, reachable, skip=(), gap: float = 0.0, h: float = AUTO_H) -> dict:
    """残料点 P（工件坐标）→ 贪心选方向：{"dirs": [{"z", "points"}], "total", "left"}。
    reachable(key) → 机床回转轴够不够得着；skip：已有装夹的方向（key），不再选"""
    P = np.asarray(P, float)
    out = {"dirs": [], "total": len(P), "left": len(P)}
    if not len(P):
        return out
    cand = list(dict.fromkeys(_near_normals(P, part_tri, gap, h) + [(1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, -1.0, 0.0)]))
    skip = {tilt._key(s) for s in skip}
    cand = [k for k in cand if k not in skip and reachable(k)]
    masks = {k: reachable_mask(P, part_tri, k, spec, allow, h) for k in cand}
    left = np.ones(len(P), bool)
    while len(out["dirs"]) < MAX_DIRS and left.sum() > COVER_STOP * len(P):
        best = max(cand, key=lambda k: (int((masks[k] & left).sum()), -cand.index(k)), default=None)
        if best is None:
            break
        n = int((masks[best] & left).sum())
        if n == 0 or n < COVER_STOP * len(P):
            break
        out["dirs"].append({"z": [float(v) for v in best], "points": n})
        left &= ~masks[best]
        cand.remove(best)
    out["left"] = int(left.sum())
    return out
