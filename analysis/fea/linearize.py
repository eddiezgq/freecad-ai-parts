"""应力线性化（细则-F13 决定 5，ADR-0299）：沿穿过壁厚的一条线，把应力分成薄膜、弯曲、峰值。纯计算：不联网、不调用 LLM。

线上 49 个点（48 段），在二次四面体里插值节点应力，转到线的局部坐标（1 = 沿线即径向，2 = 环向，3 = 轴向）：
  薄膜 σm = (1/t)∫σ dx；弯曲（起点）σb = (6/t²)∫σ (t/2 − x) dx，终点反号（ASME BPVC VIII-2 附录 5-A 的做法，公式见公开教材）。
当量值先对分量线性化、再求 von Mises / Tresca。
"""

from __future__ import annotations

import math

import numpy as np

N_POINTS = 49
ANGLE_WARN_DEG = 10.0
MIN_LAYERS = 3.0            # 线长 ÷ 沿线单元平均边长
END_CLEAR_H = 2.0           # 端点离约束边、尖角至少两倍单元尺寸

_EDGES = ((0, 1), (1, 2), (2, 0), (3, 0), (3, 2), (3, 1))      # gmsh 二次四面体的边中点次序（4…9）


class PathError(ValueError):
    pass


def _shape10(L):
    return np.array([x * (2 * x - 1) for x in L] + [4 * L[i] * L[j] for i, j in _EDGES])


def _dshape10(L):
    """形函数对 (L1, L2, L3) 的导数（L0 = 1 − L1 − L2 − L3）"""
    g = np.zeros((10, 4))
    for i in range(4):
        g[i, i] = 4 * L[i] - 1
    for k, (i, j) in enumerate(_EDGES, 4):
        g[k, i], g[k, j] = 4 * L[j], 4 * L[i]
    return g[:, 1:] - g[:, :1]


def _locate(X, p):
    """点在这个二次四面体里的体积坐标（Newton 求逆）；不收敛返回 None"""
    A = np.column_stack([X[1] - X[0], X[2] - X[0], X[3] - X[0]])
    try:
        q = np.linalg.solve(A, p - X[0])
        for _ in range(12):
            L = np.array([1 - q.sum(), *q])
            r = p - _shape10(L) @ X
            if np.linalg.norm(r) < 1e-10 * np.linalg.norm(X[1] - X[0]):
                return L
            q = q + np.linalg.solve(X.T @ _dshape10(L), r)
            if np.abs(q).max() > 5:
                return None
    except np.linalg.LinAlgError:
        return None
    return None


class Field:
    """一个实体的二次四面体网格上的插值"""

    def __init__(self, tets, P, h):
        self.tets, self.h = np.asarray(tets), h
        self.X = np.array([[P[int(n)] for n in e] for e in self.tets], float)
        self.c = self.X[:, :4].mean(axis=1)
        self.r = np.linalg.norm(self.X[:, :4] - self.c[:, None], axis=2).max(axis=1)

    def find(self, p):
        """返回 (单元下标, 体积坐标)；允许贴着表面略出去一点（弦高），再远就是在零件外面"""
        d = np.linalg.norm(self.c - p, axis=1)
        best = (None, None, -math.inf)
        for i in np.argsort(d - self.r)[:40]:
            if d[i] > 1.6 * self.r[i]:
                continue
            L = _locate(self.X[i], p)
            if L is not None and L.min() > best[2]:
                best = (int(i), L, float(L.min()))
                if best[2] >= -1e-9:
                    break
        return best if best[2] > -0.02 else None


def _smooth_tri(X6, L):
    """二次三角形上的位置与单位法向（gmsh 次序：3 角点 + 01、12、20 边中点）"""
    a, b, c = L
    N = np.array([a * (2 * a - 1), b * (2 * b - 1), c * (2 * c - 1), 4 * a * b, 4 * b * c, 4 * c * a])
    da = np.array([4 * a - 1, 0, 0, 4 * b, 0, 4 * c])
    db = np.array([0, 4 * b - 1, 0, 4 * a, 4 * c, 0])
    dc = np.array([0, 0, 4 * c - 1, 0, 4 * b, 4 * a])
    n = np.cross((db - da) @ X6, (dc - da) @ X6)
    return N @ X6, n / np.linalg.norm(n)


def _bary(p, a, b, c):
    v0, v1, v2 = b - a, c - a, p - a
    d00, d01, d11, d20, d21 = v0 @ v0, v0 @ v1, v1 @ v1, v2 @ v0, v2 @ v1
    den = d00 * d11 - d01 * d01
    v, w = (d11 * d20 - d01 * d21) / den, (d00 * d21 - d01 * d20) / den
    L = np.clip([1 - v - w, v, w], 0, 1)
    return L / L.sum()


def _nearest(T, p):
    """离 p 最近的面三角形：(下标, 面坐标, 曲面上的点, 法向)。T：(m, 6, 3)"""
    from analysis.fea.contact_diag import _closest_on_tri

    order = np.argsort(np.linalg.norm(T[:, :3].mean(axis=1) - p, axis=1))[:60]
    best = min((float(np.linalg.norm(_closest_on_tri(p, *T[i, :3]) - p)), int(i)) for i in order)
    i = best[1]
    L = _bary(_closest_on_tri(p, *T[i, :3]), *T[i, :3])
    x, n = _smooth_tri(T[i], L)
    return i, L, x, n


def _ray(T, x0, d, tmin):
    """从 x0 沿 d 碰到的第一个面三角形：(距离, 下标, 曲面上的点, 法向)"""
    a, e1, e2 = T[:, 0], T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]
    h = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, h)
    det = np.where(np.abs(det) > 1e-14, det, np.nan)               # 与线平行的三角形：不算相交
    with np.errstate(invalid="ignore"):
        s = x0 - a
        u = np.einsum("ij,ij->i", s, h) / det
        q = np.cross(s, e1)
        v = q @ d / det
        t = np.einsum("ij,ij->i", e2, q) / det
        ok = (u >= -1e-6) & (v >= -1e-6) & (u + v <= 1 + 1e-6) & (t > tmin)
    if not ok.any():
        raise PathError("从这一点沿内法向没有碰到对面")
    i = int(np.flatnonzero(ok)[np.argmin(t[ok])])
    L = np.clip([1 - u[i] - v[i], u[i], v[i]], 0, 1)
    x, n = _smooth_tri(T[i], L / L.sum())
    return float((x - x0) @ d), i, x0 + d * float((x - x0) @ d), n


def _simpson(y, L):
    n = len(y) - 1
    w = np.ones(n + 1)
    w[1:-1:2], w[2:-1:2] = 4, 2
    return (L / n / 3) * (w @ y)


def split(s, t, bending="all"):
    """s：(49, 6) 局部坐标下的应力 (11, 22, 33, 12, 23, 31)，等距。返回 (薄膜, 起点弯曲)"""
    x = np.linspace(0, t, len(s))
    m = _simpson(s, t) / t
    b = _simpson(s * (t / 2 - x)[:, None], t) * 6 / t ** 2
    if bending == "in_plane":                                      # 只对平行于壁面的正应力（环向、轴向）
        b = b * np.array([0, 1, 1, 0, 0, 0])
    return m, b


def _tensor(s):
    return np.array([[s[0], s[3], s[5]], [s[3], s[1], s[4]], [s[5], s[4], s[2]]])


def equivalents(s):
    p = np.linalg.eigvalsh(_tensor(s))
    vm = math.sqrt(0.5 * ((p[0] - p[1]) ** 2 + (p[1] - p[2]) ** 2 + (p[2] - p[0]) ** 2))
    return {"von_mises_mpa": round(vm, 6), "tresca_mpa": round(float(p[2] - p[0]), 6)}


def _named(s, names):
    return {k: round(float(v), 6) for k, v in zip(names, s, strict=True)}


def assess(category, allow, m, mb):
    """按人选的分类与许用应力判。用 Tresca（应力强度，不小于 von Mises，偏保守）。m、mb：薄膜、薄膜 + 弯曲（两端取大）的 Tresca"""
    if not category or not allow:
        miss = "、".join(x for x, ok in (("应力分类", category), ("许用应力 S", allow)) if not ok)
        return {"verdict": "unknown", "text": f"没有给{miss}：只给数值，不判"}
    rows = {"general": (("Pm ≤ S", m, 1.0), ("Pm + Pb ≤ 1.5S", mb, 1.5)), "local": (("PL ≤ 1.5S", m, 1.5), ("PL + Pb ≤ 1.5S", mb, 1.5)),
            "secondary": (("P + Q ≤ 3S", mb, 3.0),)}[category]
    out = [{"rule": r, "value_mpa": round(v, 6), "limit_mpa": round(k * allow, 6), "ratio": round(v / (k * allow), 6)} for r, v, k in rows]
    ok = all(x["ratio"] <= 1 for x in out)
    return {"verdict": "pass" if ok else "fail", "checks": out,
            "text": "各项都不超过限值" if ok else "超过限值：" + "；".join(x["rule"] for x in out if x["ratio"] > 1)}


def run(spec, B, stress, constrained, axis=None):
    """一条线。B：solve 的实体（tets、P、surf、face_of、h）；axis：圆柱面的轴线（起点面是圆柱面时由调用方给）"""
    P = B["P"]
    F = Field(B["tets"], P, B["h"])
    T = np.array([[P[int(n)] for n in t] for t in B["surf"]], float)
    warn = []
    if spec.get("point_mm") is not None:
        p = np.asarray(spec["point_mm"], float)
        own = np.flatnonzero(np.asarray(B["face_of"]) == int(spec["face"]))
        i, _L, x0, n0 = _nearest(T, p)
        if len(own):                                               # 点在棱上时优先用指定的面；指定的面离点太远（几何改过号）就用最近的
            j, _l, xo, no = _nearest(T[own], p)
            if np.linalg.norm(xo - p) <= np.linalg.norm(x0 - p) + 1e-3 * B["h"]:
                i, x0, n0 = int(own[j]), xo, no
        if np.linalg.norm(x0 - p) > 0.5 * B["h"]:
            raise PathError(f"给的点离零件表面 {np.linalg.norm(x0 - p):.3g} mm，不在面上")
        d = -n0
        if F.find(x0 + 0.05 * B["h"] * d) is None:
            d = n0
        t, k, x1, n1 = _ray(T, x0, d, 1e-3 * B["h"])
        faces = [int(B["face_of"][i]), int(B["face_of"][k])]
    else:
        x0, x1 = np.asarray(spec["from_mm"], float), np.asarray(spec["to_mm"], float)
        t = float(np.linalg.norm(x1 - x0))
        if t <= 0:
            raise PathError("两个端点重合")
        d = (x1 - x0) / t
        (i, _a, _b, n0), (k, _c, _e, n1) = _nearest(T, x0), _nearest(T, x1)
        faces = [int(B["face_of"][i]), int(B["face_of"][k])]
    ang = [math.degrees(math.acos(min(1.0, abs(float(n @ d))))) for n in (n0, n1)]
    if max(ang) > ANGLE_WARN_DEG:
        warn.append(f"线与壁面法向差 {max(ang):.0f}°（超过 {ANGLE_WARN_DEG:g}°）：线性化要求线垂直于壁面")
    pts = x0 + np.linspace(0, 1, N_POINTS)[:, None] * (x1 - x0)
    s, els = np.zeros((N_POINTS, 6)), set()
    for j, q in enumerate(pts):
        hit = F.find(q)
        if hit is None:
            raise PathError(f"线在离起点 {t * j / (N_POINTS - 1):.3g} mm 处穿出了零件")
        e, L, _m = hit
        els.add(e)
        s[j] = _shape10(L) @ np.array([stress[int(n)][:6] for n in F.tets[e]])
    # 局部坐标：1 沿线，3 轴向（给了轴线时），2 环向
    ax = np.asarray(axis if axis is not None else [0, 0, 0], float)
    e3 = ax - (ax @ d) * d
    known = np.linalg.norm(e3) > 0.1 * max(np.linalg.norm(ax), 1e-30) and np.linalg.norm(ax) > 0
    if not known:
        a = np.eye(3)[int(np.argmin(np.abs(d)))]
        e3 = a - (a @ d) * d
    e3 /= np.linalg.norm(e3)
    R = np.array([d, np.cross(e3, d), e3])
    loc = np.array([(R @ _tensor(v) @ R.T)[(0, 1, 2, 0, 1, 2), (0, 1, 2, 1, 2, 0)] for v in s])
    names = ("radial", "hoop", "axial", "radial_hoop", "hoop_axial", "axial_radial") if known else \
        ("normal", "tangent1", "tangent2", "normal_tangent1", "tangent1_tangent2", "tangent2_normal")
    m, b = split(loc, t, spec.get("bending", "all"))
    ends = [{"membrane_bending": m + b, "total": loc[0]}, {"membrane_bending": m - b, "total": loc[-1]}]
    h = float(np.mean([np.linalg.norm(F.X[e][i] - F.X[e][j]) for e in els for i in range(4) for j in range(i + 1, 4)]))
    why = []
    if t / h < MIN_LAYERS:
        why.append(f"壁厚方向只有约 {t / h:.1f} 层单元（至少 {MIN_LAYERS:g} 层）：加密网格")
    if constrained:
        C = np.array([P[n] for n in constrained if n in P])
        if len(C):
            near = min(float(np.linalg.norm(C - x, axis=1).min()) for x in (x0, x1))
            if near < END_CLEAR_H * h:
                why.append(f"线的端点离约束面只有 {near:.3g} mm（不到两倍单元尺寸 {END_CLEAR_H * h:.3g} mm）：那里的应力受边界条件影响")
    M = equivalents(m)
    MB = [equivalents(x["membrane_bending"]) for x in ends]
    out = {"start_mm": [round(float(x), 6) for x in x0], "end_mm": [round(float(x), 6) for x in x1], "thickness_mm": round(t, 6), "faces": faces,
           "axes": {k: [round(float(x), 9) for x in v] for k, v in zip(names[:3], R, strict=True)}, "bending_mode": spec.get("bending", "all"),
           "membrane": {**_named(m, names), **M}, "bending_start": {**_named(b, names), **equivalents(b)},
           "membrane_bending": [{**_named(x["membrane_bending"], names), **q} for x, q in zip(ends, MB, strict=True)],
           "total": [{**_named(x["total"], names), **equivalents(x["total"])} for x in ends],
           "peak": [{**_named(x["total"] - x["membrane_bending"], names), **equivalents(x["total"] - x["membrane_bending"])} for x in ends],
           "curve": {"distance_mm": [round(float(x), 6) for x in np.linspace(0, t, N_POINTS)],
                     **{k: [round(float(x), 6) for x in loc[:, i]] for i, k in enumerate(names)}},
           "element_layers": round(t / h, 2), "local_h_mm": round(h, 4), "angle_deg": [round(x, 3) for x in ang], "warnings": warn, "unreliable": why}
    out["assessment"] = assess(spec.get("category"), spec.get("allowable_mpa"), M["tresca_mpa"], max(x["tresca_mpa"] for x in MB))
    if spec.get("category"):
        out["category"] = spec["category"]
    if spec.get("allowable_mpa"):
        out["allowable_mpa"] = float(spec["allowable_mpa"])
    return finish(out)


def finish(out):
    """有不可信的原因时，判定一律改成未知（数值照给）"""
    if out["unreliable"] and out["assessment"]["verdict"] != "unknown":
        out["assessment"] = {**out["assessment"], "verdict": "unknown", "text": "；".join(out["unreliable"])}
    return out
