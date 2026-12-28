"""密度 → 实体。

先把密度往零件外面延伸几格，再取等值面、光顺，最后与原零件求交：外表面、安装面、孔都是原来的精确几何，只有去掉材料的地方是小平面。
等值面用“每格一个点”的办法取（表面网），每个面片都在两格之间，封闭；一条棱上接了四个面片的地方（两块只靠一条棱相连）先填实。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np
import scipy.sparse as sp
from scipy.ndimage import binary_dilation, distance_transform_edt, label

EXTEND = 3                           # 往零件外延伸几格
MAX_FACETS = 9000                    # 三角面太多时布尔运算很慢：超过就把场变粗一档
VOLUME_TOL = 0.03


class SolidFailed(RuntimeError):
    pass


def largest_piece(model: dict, rho: np.ndarray, iso: float = 0.5):
    """留下与约束面相连的那一块。返回（清理后的密度, {pieces, removed_ratio, loads_connected}）"""
    on = (rho >= iso) & model["active"]
    lab, m = label(on)                                            # 面相邻才算连着
    keep = lab[model["keep"] & on]
    if not keep.size:
        raise SolidFailed("没有留下材料")
    main = int(np.bincount(keep).argmax())
    joined = bool((keep == main).all())
    out = np.where(on & (lab != main), 0.0, rho)
    return out, {"pieces": int(m), "removed_ratio": float((on & (lab != main)).sum() / on.sum()), "keep_connected": joined}


def _extend(model, rho):
    pad = EXTEND + 1
    a, r = np.pad(model["active"], pad), np.pad(rho, pad)
    dist, idx = distance_transform_edt(~a, return_indices=True)
    return np.where(dist <= EXTEND, r[tuple(idx)], 0.0), pad


def _fill_pinches(v, iso):
    """2×2 的对角两格是实的、另两格是空的：填实一格，直到没有（否则表面在那条棱上自己碰自己）"""
    for _ in range(20):
        on, hit = v >= iso, False
        for ax in range(3):
            o = np.moveaxis(on, ax, 0)
            a, b, c, d = o[:, :-1, :-1], o[:, 1:, :-1], o[:, :-1, 1:], o[:, 1:, 1:]
            w = np.moveaxis(v, ax, 0)
            for bad, sh in (((a & d & ~b & ~c), (1, 0)), ((b & c & ~a & ~d), (0, 0))):
                if bad.any():
                    hit = True
                    i, j, k = np.nonzero(bad)
                    w[i, j + sh[0], k + sh[1]] = iso + 0.05
            on = v >= iso
        if not hit:
            return v
    raise SolidFailed("表面有自己碰自己的地方，修不掉")


def surface(v: np.ndarray, iso: float):
    """返回（点，按格计；三角形，朝外）。点在格心坐标系里：格 (i,j,k) 的中心就是 (i,j,k)"""
    v = _fill_pinches(v.copy(), iso)
    on = v >= iso
    # 每个“对偶格”（8 个格心围成）一个点：放在各条穿过等值面的棱的交点平均处
    n = tuple(s - 1 for s in v.shape)
    acc, cnt = np.zeros((*n, 3)), np.zeros(n)
    for ax in range(3):
        a, b = np.moveaxis(v, ax, 0)[:-1], np.moveaxis(v, ax, 0)[1:]
        cross = (a >= iso) != (b >= iso)
        t = np.where(cross, (iso - a) / np.where(cross, b - a, 1.0), 0.0)
        for p in (0, 1):
            for q in (0, 1):
                m = cross[:, p:cross.shape[1] - 1 + p, q:cross.shape[2] - 1 + q]
                tt = t[:, p:t.shape[1] - 1 + p, q:t.shape[2] - 1 + q]
                rest = [d for d in range(3) if d != ax]
                back = np.moveaxis(cnt, ax, 0)
                back += m
                A = np.moveaxis(acc, ax, 0)
                A[..., ax] += tt * m
                A[..., rest[0]] += p * m
                A[..., rest[1]] += q * m
    use = cnt > 0
    ident = np.full(n, -1)
    ident[use] = np.arange(use.sum())
    pts = np.argwhere(use) + acc[use] / cnt[use][:, None]
    tris = []
    for ax in range(3):
        o, idn = np.moveaxis(on, ax, 0), np.moveaxis(ident, ax, 0)
        a, b = o[:-1, 1:-1, 1:-1], o[1:, 1:-1, 1:-1]
        for flip, m in ((False, a & ~b), (True, ~a & b)):
            i, j, k = np.nonzero(m)
            q = np.stack([idn[i, j, k], idn[i, j + 1, k], idn[i, j + 1, k + 1], idn[i, j, k + 1]], 1)      # j、k 已经是 +1 之前的对偶格
            if flip != (ax == 1):                                 # 第二个轴移到最前后，手性反了
                q = q[:, ::-1]
            tris += [q[:, [0, 1, 2]], q[:, [0, 2, 3]]]
    return pts, np.concatenate(tris)


def volume_of(p, t) -> float:
    a, b, c = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    return float(np.einsum("ij,ij->", a, np.cross(b, c)) / 6)


def smooth(p, t, times: int = 12):
    """Taubin 光顺：一收一放，不缩体积"""
    e = np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])
    A = sp.coo_matrix((np.ones(len(e)), (e[:, 0], e[:, 1])), (len(p),) * 2).tocsr()
    A = ((A + A.T) > 0).astype(float)
    W = sp.diags(1 / np.asarray(A.sum(1)).ravel()) @ A
    for _ in range(times):
        p = p + 0.5 * (W @ p - p)
        p = p - 0.53 * (W @ p - p)
    return p


def _coarser(v):
    v = np.pad(v, [(0, s % 2) for s in v.shape])
    return v.reshape(v.shape[0] // 2, 2, v.shape[1] // 2, 2, v.shape[2] // 2, 2).mean((1, 3, 5))


def shape(model: dict, rho: np.ndarray, target_mm3: float):
    """光顺后的封闭表面（mm）。等值面的高度调到与原零件求交后的体积等于目标。返回（点, 三角形, 等值, 估计体积）"""
    from analysis.fea.topology.model import fill

    v, pad = _extend(model, rho)
    size, origin = np.array(model["size"]), np.array(model["origin"])
    factor = 1
    _p, t = surface(v, 0.5)
    while len(t) > MAX_FACETS and factor < 4:
        v = np.pad(_coarser(v), 1)
        origin = origin - size * 0                                # 原点在下面按 factor 换算
        factor *= 2
        pad = pad / 2 + 1
        _p, t = surface(v, 0.5)
    step = size * factor
    base = origin + step * (0.5 - pad)
    lo, hi, best = 0.15, 0.85, None
    for _ in range(9):
        iso = (lo + hi) / 2
        p, t = surface(v, iso)
        p = smooth(p, t) * step + base
        got = float((fill(p[t], model["n"], model["size"], model["origin"]) * model["fraction"]).sum() * np.prod(size))
        best = (p, t, iso, got)
        if abs(got / target_mm3 - 1) < 0.004:
            break
        lo, hi = (iso, hi) if got > target_mm3 else (lo, iso)
    return best


def write_step(model: dict, p, t, out: str | Path) -> dict:
    """小平面实体与原零件求交，写 STEP。返回 {volume_mm3, facets, solids}"""
    from analysis.fea.geometry import _LOCK, _gmsh, load_step

    with _LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = _gmsh()
        part = load_step(gmsh, model["step_path"], tmp)
        occ = gmsh.model.occ
        full = sum(occ.getMass(3, v[1]) for v in part)
        P = [occ.addPoint(*map(float, q)) for q in p]
        lines = {}

        def edge(a, b):
            k = (a, b) if a < b else (b, a)
            if k not in lines:
                lines[k] = occ.addLine(P[k[0]], P[k[1]])
            return lines[k] if a < b else -lines[k]
        faces = [occ.addPlaneSurface([occ.addCurveLoop([edge(a, b), edge(b, c), edge(c, a)])]) for a, b, c in t.tolist()]
        body = occ.addVolume([occ.addSurfaceLoop(faces)])
        own = abs(occ.getMass(3, body))
        got, _ = occ.intersect(part, [(3, body)])
        got = [g for g in got if g[0] == 3]
        occ.synchronize()
        vol = sum(abs(occ.getMass(3, g[1])) for g in got)
        if not got or not 0 < vol <= min(full, own) * (1 + 1e-6):
            raise SolidFailed(f"与原零件求交出错：得到 {vol:.0f} mm³（原零件 {full:.0f}，优化后的外形 {own:.0f}）")
        gmsh.write(str(out))
        return {"volume_mm3": float(vol), "facets": len(gmsh.model.getEntities(2)), "solids": len(got)}


def thickness(model: dict, rho: np.ndarray) -> float:
    """最薄处（mm）：骨架上的内切球直径。取 2 % 分位，避开尖角"""
    v, _pad = _extend(model, rho)
    on = v >= 0.5
    d = distance_transform_edt(on, sampling=model["size"])
    ridge = on & (d >= np.max([np.roll(d, s, a) for a in range(3) for s in (1, -1)], axis=0) - 1e-9)
    inner = ridge & ~binary_dilation(~on)                         # 只看里面的脊
    r = d[inner] if inner.any() else d[on]
    return float(2 * np.quantile(r, 0.02) - min(model["size"]))
