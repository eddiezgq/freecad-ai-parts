"""有限元算例 → 格子模型：哪些格子是零件、载荷和约束落在哪些格点、哪些格子必须保留。

载荷不另写一套：用有限元那边算好的节点力（solve._prep_body），按原来的作用点分到所在格子的 8 个格点，合力与合力矩不变。
约束面附近的格点固定；圆孔、斜面按局部方向固定。
"""

from __future__ import annotations

import math
import tempfile
from pathlib import Path

import numpy as np

from analysis.fea.topology.core import CORNERS, node_id
from analysis.fea.topology.form import Form, FormInvalid  # noqa: F401 — 上层按 model.FormInvalid 接

CELLS_PER_MIN = 4                    # 最小壁厚至少跨几格
MAX_CELLS = 400_000                  # 外包盒的总格数上限
LOADS = {"force", "pressure", "torque", "moment", "remote_load", "bearing_load", "patch_force"}
SUPPORTS = {"fixed", "cyl_support", "displacement", "symmetry"}


class TopologyInvalid(ValueError):
    pass


def check_study(study: dict) -> None:
    """这一版能优化什么；不能的说清原因"""
    if len(study.get("bodies") or []) != 1:
        raise TopologyInvalid("拓扑优化这一版只收一个实体")
    b = study["bodies"][0]
    if b.get("kind") not in (None, "solid"):
        raise TopologyInvalid("壳、梁不能做拓扑优化：请给实体")
    for k, w in (("plasticity", "塑性"), ("creep", "蠕变"), ("orthotropic", "各向异性材料"), ("hyperelastic", "超弹性材料"), ("crack", "裂纹")):
        if b.get(k):
            raise TopologyInvalid(f"拓扑优化只做线弹性、各向同性：先去掉{w}")
    if study.get("connections"):
        raise TopologyInvalid("带接触、螺栓等连接的算例不能做拓扑优化：先把连接换成等效的载荷和约束")
    if any(s["type"] != "static" for s in study["steps"]) or len(study["steps"]) != 1:
        raise TopologyInvalid("拓扑优化要一个静力分析步")
    if study["steps"][0].get("nlgeom"):
        raise TopologyInvalid("拓扑优化不做大变形")
    if study.get("geometry_prep"):
        raise TopologyInvalid("先把几何准备做完、存成新零件，再做拓扑优化")
    for ld in study.get("loads") or []:
        if ld["type"] not in LOADS:
            raise TopologyInvalid(f"载荷 {ld['type']} 不能用于拓扑优化：这一版只收不随形状变的面载荷（重力、离心、温度会随材料增减而变）")
        if not ld.get("faces"):
            raise TopologyInvalid("载荷要加在面上（点、边上的力在格子里会集中到一格）")
    for s in study.get("supports") or []:
        if s["type"] not in SUPPORTS:
            raise TopologyInvalid(f"约束 {s['type']} 不能用于拓扑优化")
        if not s.get("faces"):
            raise TopologyInvalid("约束要加在面上")
        if any(s.get(k) for k in ("ux_mm", "uy_mm", "uz_mm")):
            raise TopologyInvalid("给定了非零位移：使刚度最大和它的意思相反，不能做")


def grid(bbox, min_size: float, cell: float | None = None, multiple: int = 4):
    """外包盒 → （格数, 格子边长, 原点）。零件外形正好落在格子上；格数补到 multiple 的倍数（多重网格要能粗化），多出来的是空格子"""
    lo, hi = np.array(bbox[:3], float), np.array(bbox[3:], float)
    L = hi - lo
    if cell and cell > min_size / 2 + 1e-9:
        raise TopologyInvalid(f"格子边长 {cell:g} mm 太大：最小壁厚 {min_size:g} mm 至少要跨 2 格")
    h = cell or min_size / CELLS_PER_MIN
    n = np.maximum(1, np.round(L / h)).astype(int)
    if np.prod(n) > MAX_CELLS:
        need = (float(np.prod(L)) / MAX_CELLS) ** (1 / 3) * CELLS_PER_MIN
        raise TopologyInvalid(f"最小壁厚 {min_size:g} mm 相对零件太小，要 {int(np.prod(n))} 格（上限 {MAX_CELLS}）：请把最小壁厚加到约 {math.ceil(need * 10) / 10:g} mm")
    size = L / n
    full = (np.ceil(n / multiple) * multiple).astype(int)
    return tuple(int(v) for v in full), tuple(float(v) for v in size), lo


def fill(tris: np.ndarray, n, size, origin, sub: int = 2) -> np.ndarray:
    """封闭三角面（m×3×3）→ 每格被零件占的比例。沿 z 打竖线，数穿过面的次数；每格 sub×sub 条线，竖向按长度精确算"""
    out = np.zeros(n)
    nx, ny, nz = n
    # 线的位置略微错开，不碰格线、不碰零件的棱
    ox = (np.arange(nx * sub) + 0.5 + 0.0137) / sub * size[0] + origin[0]
    oy = (np.arange(ny * sub) + 0.5 + 0.0071) / sub * size[1] + origin[1]
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    det = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])
    hits = {}
    for t in np.flatnonzero(np.abs(det) > 1e-14):
        A, B, C = a[t], b[t], c[t]
        i0, i1 = np.searchsorted(ox, (min(A[0], B[0], C[0]), max(A[0], B[0], C[0])))
        j0, j1 = np.searchsorted(oy, (min(A[1], B[1], C[1]), max(A[1], B[1], C[1])))
        if i0 == i1 or j0 == j1:
            continue
        X, Y = np.meshgrid(ox[i0:i1], oy[j0:j1], indexing="ij")
        u = ((X - A[0]) * (C[1] - A[1]) - (C[0] - A[0]) * (Y - A[1])) / det[t]
        v = ((B[0] - A[0]) * (Y - A[1]) - (X - A[0]) * (B[1] - A[1])) / det[t]
        I, J = np.nonzero((u >= 0) & (v >= 0) & (u + v <= 1))
        for i, j, z in zip(I + i0, J + j0, (A[2] + u * (B[2] - A[2]) + v * (C[2] - A[2]))[I, J]):
            hits.setdefault((int(i), int(j)), []).append(float(z))
    edge = origin[2] + size[2] * np.arange(nz + 1)
    for (i, j), zs in hits.items():
        z = np.sort(zs)
        if len(z) % 2:                                            # 正好擦过一条棱：同一高度数了两次或漏了一次
            z = np.unique(np.round(z, 7))
            if len(z) % 2:
                continue
        col = np.zeros(nz)
        for p, q in zip(z[::2], z[1::2]):
            col += np.clip(np.minimum(edge[1:], q) - np.maximum(edge[:-1], p), 0, None)
        out[i // sub, j // sub] += col / size[2] / sub ** 2
    return np.minimum(out, 1.0)


def sample(tris: np.ndarray, step: float) -> np.ndarray:
    """三角面上间距不大于 step 的点"""
    out = []
    for t in tris:
        m = max(1, int(np.ceil(max(np.linalg.norm(t[1] - t[0]), np.linalg.norm(t[2] - t[1]), np.linalg.norm(t[0] - t[2])) / step)))
        i, j = np.meshgrid(np.arange(m + 1), np.arange(m + 1), indexing="ij")
        o = i + j <= m
        u, v = i[o] / m, j[o] / m
        out.append(t[0] + u[:, None] * (t[1] - t[0]) + v[:, None] * (t[2] - t[0]))
    return np.concatenate(out)


def _spread(points, forces, active, n, size, origin):
    """点力 → 格点力：放到最近的零件格子里，按该点在格子里的真实位置插值（可略微外推），合力、合力矩不变"""
    from scipy.spatial import cKDTree

    cells = np.argwhere(active)
    centre = (cells + 0.5) * size + origin
    _d, k = cKDTree(centre).query(points)
    c = cells[k]
    q = (points - origin) / size - c
    f = np.zeros((int(np.prod([v + 1 for v in n])), 3))
    for o in CORNERS:
        w = np.prod(np.where(o, q, 1 - q), axis=1)
        np.add.at(f, node_id(n, *(c + o).T), w[:, None] * forces)
    return f.ravel(), float(np.max(_d))


def build(study: dict, inner: dict, spec: dict, ccx: str) -> dict:
    """inner：study._inner 的结果（求解器用的单位和写法）。返回格子模型"""
    from scipy.spatial import cKDTree

    from analysis.fea import geometry, solve

    step = study["bodies"][0]["step_path"]
    dmin = float(spec["min_size_mm"])
    _faces, info = geometry.faces(step)
    n, size, origin = grid(info["bbox_mm"], dmin, spec.get("cell_mm"))
    h = max(size)
    faces, info, meshes = geometry.faces(step, size_hint=max(h, max(np.subtract(info["bbox_mm"][3:], info["bbox_mm"][:3])) / 60), with_mesh=True)
    if info["solids"] != 1:
        raise TopologyInvalid("STEP 里要正好一个实体")
    tri = {f: P[T] for f, (P, T) in meshes.items()}
    frac = fill(np.concatenate(list(tri.values())), n, size, origin)
    active = frac >= 0.5
    if not active.any():
        raise TopologyInvalid("零件太薄，格子里装不下：请把最小壁厚调小")
    centre = np.stack(np.meshgrid(*((np.arange(v) + 0.5) * s + o for v, s, o in zip(n, size, origin)), indexing="ij"), -1)

    known = {f["id"]: f for f in faces}
    keep_faces = {f for x in [*study["supports"], *study["loads"]] for f in x["faces"]} | set((spec.get("keep") or {}).get("faces") or [])
    lost = sorted(keep_faces - set(known))
    if lost:
        raise TopologyInvalid(f"零件上没有面 {lost}")
    depth = float((spec.get("keep") or {}).get("depth_mm") or dmin)
    near = cKDTree(np.concatenate([sample(tri[f], h / 2) for f in sorted(keep_faces)]))
    keep = np.zeros(n, bool)
    idx = np.argwhere(active)
    d, _ = near.query(centre[active], distance_upper_bound=depth + h)
    keep[tuple(idx[d <= depth + 0.1 * h].T)] = True
    form = Form(spec.get("manufacturing"), active, size, origin, info["bbox_mm"])
    keep = form.widen(keep)

    # 约束：面附近（半格以内）的格点
    nodes = np.stack(np.meshgrid(*(np.arange(v + 1) * s + o for v, s, o in zip(n, size, origin)), indexing="ij"), -1).reshape(-1, 3)
    used = np.zeros(len(nodes), bool)
    for o in CORNERS:
        used[node_id(n, *(idx + o).T)] = True
    un = np.flatnonzero(used)
    fixed, skew = np.zeros(3 * len(nodes), bool), []
    for s in study["supports"]:
        dist, _ = cKDTree(np.concatenate([sample(tri[f], h / 3) for f in s["faces"]])).query(nodes[un])
        at = un[dist <= 0.62 * h]
        if not len(at):
            raise TopologyInvalid(f"约束面 {s['faces']} 附近没有格点：最小壁厚太大")
        if s["type"] == "fixed":
            for k in range(3):
                fixed[3 * at + k] = True
        elif s["type"] == "displacement":
            for k, name in enumerate(("ux_mm", "uy_mm", "uz_mm")):
                if name in s:
                    fixed[3 * at + k] = True
        elif s["type"] == "symmetry":
            nv = np.array(known[s["faces"][0]].get("normal") or (0, 0, 0), float)
            if known[s["faces"][0]]["kind"] != "plane" or abs(np.linalg.norm(nv) - 1) > 1e-3:
                raise TopologyInvalid("对称约束要加在平面上")
            _hold(at, np.tile(nv, (len(at), 1)), fixed, skew)
        else:
            o, a = np.array(s["axis"]["origin_mm"], float), np.array(s["axis"]["dir"], float)
            a /= np.linalg.norm(a)
            r = nodes[at] - o
            r -= (r @ a)[:, None] * a
            r /= np.maximum(np.linalg.norm(r, axis=1), 1e-9)[:, None]
            for k in s.get("dofs") or ["radial"]:
                _hold(at, {"radial": r, "axial": np.tile(a, (len(at), 1)), "tangential": np.cross(a, r)}[k], fixed, skew)

    # 载荷：每个工况各一组有限元节点力
    cases, each = [], [c["id"] for c in study.get("load_cases") or []] or [None]
    weights = spec.get("case_weights") or {}
    unknown = sorted(set(weights) - set(each))
    if unknown:
        raise TopologyInvalid(f"算例里没有工况 {unknown}")
    body = inner["bodies"][0]
    supports = [ld for ld in body["loads"] if ld["type"] in SUPPORTS]
    owner = [ld.get("case") for ld in study["loads"]]
    real = [ld for ld in body["loads"] if ld["type"] not in SUPPORTS]
    for cid in each:
        w = float(weights.get(cid, 1.0))
        chosen = [ld for ld, c in zip(real, owner) if c == cid]
        if not chosen or w == 0:
            continue
        with solve._LOCK, tempfile.TemporaryDirectory() as tmp:
            B = solve._prep_body(solve._gmsh(), {**body, "loads": supports + chosen}, {**inner, "_ccx": ccx}, tmp)
        k = sorted(B["forces"])
        pts, f = np.array([B["P"][i] for i in k], float), np.array([B["forces"][i] for i in k], float)
        g, far = _spread(pts, f, active, n, np.array(size), origin)
        if far > 1.5 * h:
            raise TopologyInvalid("有载荷落在格子没有覆盖到的薄处：请把最小壁厚调小")
        cases.append({"id": cid, "weight": w, "f": g, "resultant_n": f.sum(0).tolist()})
    if not cases:
        raise TopologyInvalid("没有载荷")
    return {"n": n, "size": size, "origin": origin, "active": active, "form": form, "fraction": frac, "keep": keep, "fixed": fixed, "skew": skew, "cases": cases,
            "nodes": nodes, "tri": tri, "volume_mm3": info["volume_mm3"], "bbox": info["bbox_mm"], "keep_faces": sorted(keep_faces), "keep_depth_mm": depth,
            "faces": known, "step_path": str(Path(step))}


def _hold(at, d, fixed, skew):
    """格点沿方向 d 不许动：与坐标轴平行的直接固定，斜的记方向"""
    for i, v in zip(at, d):
        k = int(np.argmax(np.abs(v)))
        if abs(v[k]) > 1 - 1e-6:
            fixed[3 * i + k] = True
        elif np.linalg.norm(v) > 0.5:
            skew.append((int(i), v))
