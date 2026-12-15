"""扫掠六面体网格（细则-F5 决定 1，ADR-0260）。

能扫掠：零件是一个截面沿直线拉伸出来的——有一对平面端面（法向相反、面积相等），其余每个面在多个参数点上的法向都和端面法向垂直
（平面侧面、平行于拉伸方向的圆柱孔壁都满足）。做法：复制一个端面，沿法向拉伸同样长度并分层（gmsh extrude + numElements +
recombine），端面划四边形，得到全六面体；原来的零件删掉，新零件的面、边、点按几何对回原来的编号（gmsh.model.setTag），
这样支承、载荷写的面号照样能用。对不上（面数不同、某个面找不到唯一的对应）就不扫掠，说明原因，调用方退回四面体。

单元：C3D20R（二次、缩减积分；20 节点，gmsh 的 serendipity 二阶六面体）或 C3D8I（一次、非协调；8 节点）。
"""

from __future__ import annotations

import numpy as np

# gmsh 20 节点六面体（类型 17）边中点次序：01 03 04 12 15 23 26 37 45 47 56 67；
# CalculiX C3D20：01 12 23 30 45 56 67 74 04 15 26 37
GMSH2CCX_HEX20 = [0, 1, 2, 3, 4, 5, 6, 7, 8, 11, 13, 9, 16, 18, 19, 17, 10, 12, 14, 15]
HEX_FACES = ((0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0))   # 角点（gmsh 次序），法向朝外
TOL_N = 1e-6


class NotSweepable(Exception):
    """不能扫掠：说明原因（调用方退回四面体，并把原因写进结果）"""


def _normals(gmsh, f, k=5):
    lo, hi = gmsh.model.getParametrizationBounds(2, f)
    us = np.linspace(lo[0], hi[0], k + 2)[1:-1]
    vs = np.linspace(lo[1], hi[1], k + 2)[1:-1]
    uv = np.array([[u, v] for u in us for v in vs]).ravel()
    return np.array(gmsh.model.getNormal(f, uv)).reshape(-1, 3)


def find_direction(gmsh):
    """→ (源端面, 目标端面, 单位方向 d（源 → 目标）, 长度)；不能扫掠时抛 NotSweepable"""
    vols = gmsh.model.getEntities(3)
    if len(vols) != 1:
        raise NotSweepable(f"零件有 {len(vols)} 个实体，扫掠只认单个实体")
    faces = [f for _, f in gmsh.model.getEntities(2)]
    occ = gmsh.model.occ
    N = {f: _normals(gmsh, f) for f in faces}
    planar = {f for f in faces if gmsh.model.getType(2, f) == "Plane"}
    cands = []
    for i in sorted(planar):
        d = N[i][0] / np.linalg.norm(N[i][0])
        if not np.allclose(N[i], N[i][0], atol=TOL_N):
            continue
        ends = [j for j in planar if j != i and np.allclose(N[j], -d, atol=TOL_N)]
        if len(ends) != 1:
            continue
        j = ends[0]
        ai, aj = occ.getMass(2, i), occ.getMass(2, j)
        if abs(ai - aj) > 1e-6 * ai:
            continue
        if not all(np.all(np.abs(N[f] @ d) < 1e-6) for f in faces if f not in (i, j)):
            continue
        ci, cj = np.array(occ.getCenterOfMass(2, i)), np.array(occ.getCenterOfMass(2, j))
        L = float(np.dot(cj - ci, -d))                          # 端面 i 的外法向是 d，零件在 −d 一侧
        if L > 0:
            cands.append((i, j, -d, L))
    if not cands:
        raise NotSweepable("找不到一对平行、形状相同、其余面都与之垂直的端面（零件不是一个截面直线拉伸出来的）")
    # 多个方向都能扫（如长方体、平板）：取端面最大的方向——平板就是沿厚度扫（面内四边形、厚度方向分层），
    # 不会出现“沿长度扫、厚度方向只有一层”的情况（细则-F5 线索 #26 的固支薄板实测：沿长度扫差 1.9 %）
    return max(cands, key=lambda c: (round(gmsh.model.occ.getMass(2, c[0]), 6), c[3]))


def _signature(gmsh, dim, tag):
    occ = gmsh.model.occ
    c = np.array(occ.getCenterOfMass(dim, tag)) if dim > 0 else np.array(gmsh.model.getValue(0, tag, []))
    m = occ.getMass(dim, tag) if dim > 0 else 0.0
    return c, m


def _balls_field(gmsh, h: float, balls) -> float:
    """加密球（收敛核查、ADR-0093 F1）→ gmsh Ball 场作背景网格（端面的四边形网格在球内变细）。返回最小尺寸"""
    smin = h / 8
    if not balls:
        return smin
    f = gmsh.model.mesh.field
    ids = []
    for rb in balls:
        hs = min(float(rb["size_mm"]), h)
        smin = min(smin, hs)
        c, r = [float(x) for x in rb["center_mm"]], float(rb["radius_mm"])
        tb = f.add("Ball")
        for k, v in (("XCenter", c[0]), ("YCenter", c[1]), ("ZCenter", c[2]), ("Radius", r), ("Thickness", r),
                     ("VIn", hs), ("VOut", h)):
            f.setNumber(tb, k, v)
        ids.append(tb)
    if len(ids) > 1:
        m = f.add("Min")
        f.setNumbers(m, "FieldsList", ids)
        f.setAsBackgroundMesh(m)
    else:
        f.setAsBackgroundMesh(ids[0])
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    return smin


def _layers(L: float, h: float, x0, d, balls):
    """沿拉伸方向的分层位置（0..1 的累计比例）：加密球在轴向覆盖的那一段（球半径 + 一个半径的过渡带）用球内尺寸，其余用 h"""
    def size_at(t):
        hs = h
        p = np.asarray(x0, float) + t * np.asarray(d, float)
        for rb in balls or ():
            c, r = np.asarray(rb["center_mm"], float), float(rb["radius_mm"])
            along = abs(float(np.dot(p - c, d)))
            if along <= r:
                hs = min(hs, float(rb["size_mm"]))
            elif along <= 2 * r:
                w = (along - r) / r
                hs = min(hs, float(rb["size_mm"]) * (1 - w) + h * w)
        return hs
    pos = [0.0]
    while pos[-1] < L - 1e-9:
        pos.append(min(L, pos[-1] + size_at(pos[-1])))
    if len(pos) >= 4 and L - pos[-2] < 0.3 * (pos[-2] - pos[-3]):   # 最后一层太薄：并到前一层
        pos.pop(-2)
    if len(pos) < 3:                                           # 至少两层（二次单元厚度方向两层，弯曲才准）
        pos = [0.0, L / 2, L]
    return [p / L for p in pos[1:]]


def _mesh_linear(gmsh, h: float, smin: float | None = None):
    """扫掠体划一阶网格：端面用 Blossom 四边形，出现三角形（→ 楔形）就改全四边形算法"""
    gmsh.option.setNumber("Mesh.MeshSizeMax", h)
    gmsh.option.setNumber("Mesh.MeshSizeMin", smin or h / 8)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 16)
    gmsh.option.setNumber("Mesh.ElementOrder", 1)
    for alg in (1, 3):                                        # 1 Blossom；3 Blossom 全四边形（细分一次，单元更小）
        gmsh.model.mesh.clear()
        gmsh.option.setNumber("Mesh.RecombinationAlgorithm", alg)
        for _, f in gmsh.model.getEntities(2):
            gmsh.model.mesh.setRecombine(2, f)
        gmsh.model.mesh.generate(3)
        et, _, _ = gmsh.model.mesh.getElements(3)
        if list(et) == [5]:                                   # 全是 8 节点六面体
            return
    raise NotSweepable("端面划不成全四边形（会出现楔形单元）")


def mesh(gmsh, h: float, hex_type: str = "C3D20R", layers: int | None = None, refine=None, balls=()):
    """把当前模型里的零件换成扫掠重建的零件并划六面体网格；面、边、点编号同原来（支承、载荷的面号照用）。
    → (节点号, 坐标, 单元 (n, 20) 或 (n, 8)，gmsh 次序, 信息 {"direction", "length_mm", "layers", "source_face"})"""
    i, j, d, L = find_direction(gmsh)
    occ = gmsh.model.occ
    old = {dim: {t: _signature(gmsh, dim, t) for _, t in gmsh.model.getEntities(dim)} for dim in (0, 1, 2)}
    vol = gmsh.model.getEntities(3)
    src = occ.copy([(2, i)])
    occ.remove(vol, recursive=True)
    occ.synchronize()
    bl = ([refine] if refine else []) + list(balls or [])
    x0 = np.array(old[2][i][0])
    if layers:
        fr = [(k + 1) / layers for k in range(layers)]
    else:
        fr = _layers(L, h, x0, d, bl)
    n = len(fr)
    occ.extrude(src, *(d * L), numElements=[1] * n, heights=fr, recombine=True)
    occ.synchronize()
    new = {dim: [t for _, t in gmsh.model.getEntities(dim)] for dim in (0, 1, 2)}
    scale = max(L, 1.0)
    maps = {}
    for dim in (2, 1, 0):                                     # 新旧对上（这时 OCC 编号 = 模型编号）
        if len(new[dim]) != len(old[dim]):
            raise NotSweepable(f"扫掠重建后的几何元素个数和原来不同（维数 {dim}：{len(new[dim])} 对 {len(old[dim])}）")
        pairs = {}
        for t in new[dim]:
            c, m = _signature(gmsh, dim, t)
            hit = [o for o, (c0, m0) in old[dim].items()
                   if np.linalg.norm(c - c0) <= 1e-6 * scale and abs(m - m0) <= 1e-6 * max(m0, 1e-9)]
            if len(hit) != 1:
                raise NotSweepable(f"扫掠重建后有几何元素对不回原来的编号（维数 {dim}）")
            pairs[t] = hit[0]
        if len(set(pairs.values())) != len(pairs):
            raise NotSweepable(f"扫掠重建后几何元素的对应不唯一（维数 {dim}）")
        maps[dim] = pairs
    smin = _balls_field(gmsh, h, bl)
    _mesh_linear(gmsh, h, smin)                              # 先划网格（拉伸网格要按 OCC 编号找源面），再改号
    big = 10 ** 6
    for dim in (2, 1, 0):
        for t in maps[dim]:
            gmsh.model.setTag(dim, t, t + big)
        for t, o in maps[dim].items():
            gmsh.model.setTag(dim, t + big, o)
    want = 17 if hex_type == "C3D20R" else 5
    if want == 17:
        gmsh.option.setNumber("Mesh.SecondOrderIncomplete", 1)
        gmsh.model.mesh.setOrder(2)
    et, _, en = gmsh.model.mesh.getElements(3)
    if list(et) != [want]:
        raise NotSweepable("扫掠网格升阶后单元类型不对")
    k = 20 if want == 17 else 8
    elems = np.asarray(en[0], np.int64).reshape(-1, k)
    nt, xyz, _ = gmsh.model.mesh.getNodes()
    info = {"direction": [round(float(x), 6) for x in d], "length_mm": round(L, 6), "layers": n, "source_face": i, "end_face": j}
    return np.asarray(nt, np.int64), np.asarray(xyz, float).reshape(-1, 3), elems, info


def quality(gmsh) -> dict:
    """六面体网格质量：最小缩放雅可比（≤ 0 翻转）与长宽比（最长棱 / 最短棱）。ANSYS 的 Jacobian Ratio、Aspect Ratio 同类判据"""
    _et, etags, en = gmsh.model.mesh.getElements(3)
    tags = list(etags[0])
    sj = np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSJ"), float)
    k = len(en[0]) // len(tags)
    conn = np.asarray(en[0], np.int64).reshape(-1, k)[:, :8]
    nt, xyz, _ = gmsh.model.mesh.getNodes()
    pos = dict(zip(np.asarray(nt, np.int64).tolist(), np.asarray(xyz, float).reshape(-1, 3)))
    X = np.array([[pos[int(n)] for n in r] for r in conn])
    edges = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)]
    L = np.stack([np.linalg.norm(X[:, a] - X[:, b], axis=1) for a, b in edges], axis=1)
    ar = L.max(axis=1) / np.maximum(L.min(axis=1), 1e-300)
    return {"elements": len(tags), "element_kind": "hex", "min_sj_min": round(float(sj.min()), 4), "inverted": int((sj <= 0).sum()),
            "aspect_max": round(float(ar.max()), 3), "aspect_p99": round(float(np.percentile(ar, 99)), 3),
            "aspect_above_20": int((ar > 20).sum())}
