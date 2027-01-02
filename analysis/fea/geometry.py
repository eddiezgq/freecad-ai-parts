"""读 STEP，列出每个面（编号、类型、面积、中心、法向或轴线）——搬自问渠数字工厂第 11 轮（ADR-0056）。

约束与载荷按面编号指定；FreeCAD 中选的面按中心与面积对应到这里的编号。
"""

from __future__ import annotations

import math
import os
import shutil
import tempfile
import threading
from pathlib import Path

import numpy as np

_LOCK = threading.Lock()           # gmsh 是全局状态，同一进程里一次只做一件事


_GMSH_TOUCHES = ("PATH", "PYTHONPATH")


def _restore_env() -> None:
    """gmsh.initialize() 在 C 层改本进程的 PATH、PYTHONPATH；Windows 上 PATH 太长时还会截断（问渠 CAD 里 5365 字变 305 字），
    此后本进程起的程序找不到动态库、起不来（退出码 0xC0000135）。os.environ 里还是原来的值，写回去。"""
    for k in _GMSH_TOUCHES:
        if k in os.environ:
            os.environ[k] = os.environ[k]                    # 不是白写：赋值会 putenv
        else:
            os.unsetenv(k)


def _gmsh():
    import gmsh
    if not gmsh.isInitialized():
        gmsh.initialize(interruptible=False)
        _restore_env()
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.Verbosity", 1)
    return gmsh


def load_step(gmsh, step_path, tmp, require_solid=True):
    """读 STEP。require_solid=False 时也接受只有曲面（壳的中面）或曲线（梁的轴线）的 STEP（ADR-0095）"""
    p = str(Path(tmp) / "part.step")
    shutil.copyfile(step_path, p)
    gmsh.clear()
    # 选项恢复缺省：网格不受同一进程里上一次划分的影响（细则-F3：算前试算会先划一次粗网格，划失败时留下的选项曾让正式网格
    # 生成不出二阶单元）。随后照 _gmsh() 的设置关掉终端输出
    gmsh.option.restoreDefaults()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.Verbosity", 1)
    gmsh.model.add("part")
    gmsh.option.setString("Geometry.OCCTargetUnit", "MM")
    gmsh.model.occ.importShapes(p)
    gmsh.model.occ.synchronize()
    vols = gmsh.model.getEntities(3)
    if not vols and not require_solid:
        if not gmsh.model.getEntities(2) and not gmsh.model.getEntities(1):
            raise ValueError("STEP 里没有曲面也没有曲线")
        # 框架、钣金的 STEP 里，相接处的点、边常各有一份（FreeCAD 导出的折线也是这样）：合并成共用的，否则各段互不相连
        gmsh.model.occ.removeAllDuplicates()
        gmsh.model.occ.synchronize()
        return []
    if not vols:
        raise ValueError("STEP 里没有实体（只有曲面或线框）：薄壁件按壳、型材按梁算（算例里写 kind，ADR-0095）")
    if len(vols) > 1:
        # 一个零件由几块实体拼成（STEP 里贴合的面是两份）：粘成共面共节点的网格，否则各块互不相连、算不出来（ADR-0093 F2）
        gmsh.model.occ.fragment(vols[:1], vols[1:])
        gmsh.model.occ.synchronize()
        vols = gmsh.model.getEntities(3)
    return vols


def _face_info(gmsh, tag):
    typ = gmsh.model.getType(2, tag)
    area = gmsh.model.occ.getMass(2, tag)
    c = gmsh.model.occ.getCenterOfMass(2, tag)
    bb = gmsh.model.getBoundingBox(2, tag)
    info = {"id": int(tag), "kind": {"Plane": "plane", "Cylinder": "cylinder", "Cone": "cone", "Sphere": "sphere",
                                     "Torus": "torus"}.get(typ, "other"),
            "area_mm2": round(area, 3), "center": [round(x, 4) for x in c],
            "bbox": [round(x, 4) for x in bb]}
    # 法向（平面）或轴线（圆柱）：在面中心附近取参数点求法向
    try:
        uv = gmsh.model.getParametrization(2, tag, list(c))
        n = gmsh.model.getNormal(tag, uv)
        n = np.array(n[:3], float)
        if np.linalg.norm(n) > 0:
            n = n / np.linalg.norm(n)
            info["normal"] = [round(float(x), 4) for x in n]
    except Exception:  # noqa: BLE001, S110 — 某些曲面取不到法向，不影响其余信息
        pass
    if info["kind"] == "cylinder":
        _axis_fit(gmsh, tag, info)
    return info


def _axis_fit(gmsh, tag, info):
    """圆柱、圆锥面：用网格节点处的法向求轴线方向（法向都垂直于轴线），再在垂直面上拟合圆得到轴心和半径"""
    try:
        _, xyz, uv = gmsh.model.mesh.getNodes(2, tag, includeBoundary=False, returnParametricCoord=True)
        if len(xyz) < 9:
            return
        pts = np.asarray(xyz, float).reshape(-1, 3)
        nrm = np.asarray(gmsh.model.getNormal(tag, list(uv)), float).reshape(-1, 3)
        _w, v = np.linalg.eigh(nrm.T @ nrm)
        d = v[:, 0] / np.linalg.norm(v[:, 0])
        e1 = np.cross(d, [1, 0, 0] if abs(d[0]) < 0.9 else [0, 1, 0])
        e1 /= np.linalg.norm(e1)
        e2 = np.cross(d, e1)
        x, y = pts @ e1, pts @ e2
        A = np.c_[2 * x, 2 * y, np.ones_like(x)]
        (cx, cy, k), *_ = np.linalg.lstsq(A, x * x + y * y, rcond=None)
        r = math.sqrt(max(k + cx * cx + cy * cy, 0))
        o = cx * e1 + cy * e2 + d * float(np.mean(pts @ d))
        info["axis"] = [round(float(t), 4) + 0.0 for t in d]
        info["axis_origin"] = [round(float(t), 4) + 0.0 for t in o]
        info["radius_mm"] = round(r, 3)
    except Exception:  # noqa: BLE001, S110 — 拟合失败时不给轴线
        pass


def faces(step_path, size_hint=None, with_mesh=False):
    """返回（面清单, 实体信息）；with_mesh=True 时再返回每个面的表面三角形 {面编号: (节点坐标 mm, 三角形)}（工厂网页画模型用）。"""
    with _LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = _gmsh()
        vols = load_step(gmsh, step_path, tmp, require_solid=False)
        bb = gmsh.model.getBoundingBox(-1, -1)
        diag = math.dist(bb[:3], bb[3:])
        gmsh.option.setNumber("Mesh.MeshSizeMax", size_hint or diag / 40)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 24)
        gmsh.model.mesh.generate(2)
        out = [_face_info(gmsh, tag) for _, tag in gmsh.model.getEntities(2)]
        meshes = {}
        if with_mesh:
            for _, tag in gmsh.model.getEntities(2):
                ntags, xyz, _ = gmsh.model.mesh.getNodes(2, tag, includeBoundary=True)
                etypes, _, enodes = gmsh.model.mesh.getElements(2, tag)
                if not len(ntags) or not etypes:
                    continue
                idx = {int(t): i for i, t in enumerate(ntags)}
                meshes[int(tag)] = (np.asarray(xyz, float).reshape(-1, 3),
                                    np.array([idx[int(n)] for n in enodes[0]], int).reshape(-1, 3))
        edges = []
        for _, tag in gmsh.model.getEntities(1):                 # 边（强制位移可作用在边上，ADR-0093 补充二）
            typ = gmsh.model.getType(1, tag)
            edges.append({"id": int(tag), "kind": {"Line": "line", "Circle": "circle", "Ellipse": "ellipse"}.get(typ, "other"),
                          "length_mm": round(gmsh.model.occ.getMass(1, tag), 4),
                          "center": [round(x, 4) for x in gmsh.model.occ.getCenterOfMass(1, tag)],
                          "bbox": [round(x, 4) for x in gmsh.model.getBoundingBox(1, tag)]})
        vol = sum(gmsh.model.occ.getMass(3, t) for _, t in gmsh.model.getEntities(3))
        verts = [{"id": int(t), "point": [round(float(x), 4) for x in gmsh.model.getValue(0, t, [])]} for _, t in gmsh.model.getEntities(0)]
        geo_kind = "solid" if vols else ("shell" if out else "beam")
        solid = {"bbox_mm": [round(x, 3) for x in bb], "volume_mm3": round(vol, 1), "faces": len(out),
                 "solids": len(gmsh.model.getEntities(3)), "edge_list": edges, "vertex_list": verts,
                 "geometry_kind": geo_kind}
    return (out, solid, meshes) if with_mesh else (out, solid)


CONCAVE_DOT = 0.1          # ADR-0249：t₁·n₂ > 0.1（两面夹角约 > 186°）算凹棱；相切的圆角过渡（≈ 0）不算


MANY_FACES = 200                     # 面多于此数：平面之间的棱用表面三角形判凹凸，不逐面问几何内核


def _fold_from_mesh(gmsh) -> dict:
    """{棱: 面 1 指向面内的切向 · 面 2 的外法向}，只含两侧都是平面的棱。
    表面划一层粗三角形，按“共用一条边的两个三角形走向相反”把朝向传遍整张表面，再用体积的正负定出朝外；代价与面数成正比"""
    plane = {f for _, f in gmsh.model.getEntities(2) if gmsh.model.getType(2, f) == "Plane"}
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    gmsh.model.mesh.generate(2)
    ids, xyz, _ = gmsh.model.mesh.getNodes()
    at = {int(n): k for k, n in enumerate(ids)}
    xyz = np.asarray(xyz).reshape(-1, 3)
    tris, owner = [], []
    for _, f in gmsh.model.getEntities(2):
        for kind, _t, nodes in zip(*gmsh.model.mesh.getElements(2, f)):
            if kind == 2:
                q = [at[int(n)] for n in nodes]
                tris += [q[k:k + 3] for k in range(0, len(q), 3)]
                owner += [f] * (len(q) // 3)
    by_edge: dict = {}
    for k, (a, b, c) in enumerate(tris):
        for u, v in ((a, b), (b, c), (c, a)):
            by_edge.setdefault((min(u, v), max(u, v)), []).append((k, u < v))
    sign = np.zeros(len(tris))
    for start in range(len(tris)):
        if sign[start]:
            continue
        sign[start], todo, part = 1, [start], [start]
        while todo:
            k = todo.pop()
            a, b, c = tris[k]
            for u, v in ((a, b), (b, c), (c, a)):
                pair = by_edge[(min(u, v), max(u, v))]
                if len(pair) != 2:
                    continue
                for j, way in pair:
                    if j != k and not sign[j]:
                        sign[j] = sign[k] * (-1 if way == (u < v) else 1)
                        todo.append(j)
                        part.append(j)
        T = xyz[np.array([tris[k] for k in part])]
        if float(np.einsum("i,ij,ij->", sign[part], T[:, 0], np.cross(T[:, 1], T[:, 2]))) < 0:
            sign[part] *= -1
    out = {}
    for _, e in gmsh.model.getEntities(1):
        up, _ = gmsh.model.getAdjacencies(1, e)
        fs = [int(f) for f in up]
        if len(fs) != 2 or not (fs[0] in plane and fs[1] in plane):
            continue
        for kind, _t, nodes in zip(*gmsh.model.mesh.getElements(1, e)):
            if kind != 1 or e in out:
                continue
            u, v = at[int(nodes[0])], at[int(nodes[1])]
            side = {owner[k]: k for k, _w in by_edge.get((min(u, v), max(u, v)), [])}
            if set(side) != set(fs):
                continue
            t0, t1 = tris[side[fs[0]]], tris[side[fs[1]]]
            tan = (xyz[v] - xyz[u]) / np.linalg.norm(xyz[v] - xyz[u])
            into = xyz[next(k for k in t0 if k not in (u, v))] - xyz[u]
            into = into - (into @ tan) * tan
            n2 = sign[side[fs[1]]] * np.cross(xyz[t1[1]] - xyz[t1[0]], xyz[t1[2]] - xyz[t1[0]])
            out[int(e)] = float(into @ n2 / max(np.linalg.norm(into) * np.linalg.norm(n2), 1e-30))
    return out


def concave_edges(step_path: str, samples: int = 3) -> list[dict]:
    """实体上的凹棱（两面夹角 > 180°，没倒圆的内角）：理论上的应力奇异线（ADR-0249，线索 #58(2)）。
    判据：棱上取点 p，面 1 上垂直于棱、指向面 1 内部的切向 t₁，面 2 的外法向 n₂；t₁·n₂ > 0 即面 1 伸到面 2 的外侧 = 凹。
    返回 [{"id", "points": [[x, y, z], ...], "length_mm", "path": 沿真实曲线加密的点, 圆棱另有 "circle": {"radius_mm", "center_mm"}}]；
    points 只是判凹凸用的取样点，量距离要用 path（细则-F26 决定 1：整圆只取 3 点连成折线，离轴肩棱 0.1 mm 的点曾被量成 27 mm）"""
    out = []
    with _LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = _gmsh()
        vols = load_step(gmsh, step_path, tmp)
        vt = [t for _, t in vols]

        kind, side = {}, {}
        many = len(gmsh.model.getEntities(2)) > MANY_FACES
        fold = _fold_from_mesh(gmsh) if many else {}

        def flat(f):
            if f not in kind:
                kind[f] = gmsh.model.getType(2, f) == "Plane"
            return kind[f]

        def outward(f, p, sign_at):
            """面 f 在棱上点 p 处的外法向；朝向在面内离棱一小段的 sign_at 处判（棱上另一块面会干扰 isInside）。
            平面的朝向处处相同，只判一次（小平面拼成的零件有几千条棱，逐处判要十几分钟，细则-F21）"""
            n = np.array(gmsh.model.getNormal(f, gmsh.model.getParametrization(2, f, list(p))), float)
            n /= max(np.linalg.norm(n), 1e-30)
            if f in side:
                return side[f] * n
            m = np.array(gmsh.model.getNormal(f, gmsh.model.getParametrization(2, f, list(sign_at))), float)
            eps = 1e-4 * max(1.0, np.linalg.norm(p))
            inside = any(gmsh.model.isInside(3, v, list(sign_at + eps * m / max(np.linalg.norm(m), 1e-30))) for v in vt)
            if flat(f) or many:                                       # 参数法向朝里还是朝外，整个面都一样；面多时只问一次
                side[f] = -1.0 if inside else 1.0
            return -n if inside else n

        def into_face(f, p, tan, n):
            """面 f 上垂直于棱、指向面内部的切向：两个方向各走一小步，落在（剪裁后的）面上的那个"""
            t = np.cross(tan, n)
            t /= max(np.linalg.norm(t), 1e-30)
            eps = 1e-3 * max(1.0, np.linalg.norm(p))
            best = None
            for s in (1, -1):
                q = np.array(gmsh.model.getClosestPoint(2, f, list(p + s * eps * t))[0], float)
                if gmsh.model.isInside(2, f, list(q)):
                    # 圆柱面边上，走错方向的那一步会被投到圆弧的另一头，也“在面上”：取投影离这一步最近的（细则-F26 偏差 1）
                    far = float(np.linalg.norm(q - p - s * eps * t))
                    if best is None or far < best[0]:
                        best = (far, s)
            if best is None:
                raise ValueError("取不到面内方向")
            return best[1] * t

        for _, e in gmsh.model.getEntities(1):
            up, _ = gmsh.model.getAdjacencies(1, e)
            fs = [int(f) for f in up]
            if len(fs) != 2:
                continue
            lo, hi = gmsh.model.getParametrizationBounds(1, e)
            pts, hits, last = [], 0, (int(fold[e] > CONCAVE_DOT) if e in fold else None)
            straight = flat(fs[0]) and flat(fs[1])                    # 两个平面的交线：各处夹角相同，只判一处
            for k in range(samples):
                u = lo[0] + (hi[0] - lo[0]) * (k + 1) / (samples + 1)
                p = np.array(gmsh.model.getValue(1, e, [u]), float)
                tan = np.array(gmsh.model.getDerivative(1, e, [u]), float)
                tan /= max(np.linalg.norm(tan), 1e-30)
                if straight and last is not None:
                    pts.append([round(float(x), 4) for x in p])
                    hits += last
                    continue
                try:
                    eps = 1e-3 * max(1.0, np.linalg.norm(p))
                    nn = []
                    for f in fs:
                        uv = gmsh.model.getParametrization(2, f, list(p))
                        nf = np.array(gmsh.model.getNormal(f, uv), float)
                        tf = into_face(f, p, tan, nf)
                        nn.append((tf, outward(f, p, np.array(gmsh.model.getClosestPoint(2, f, list(p + eps * tf))[0], float))))
                    t1, n2 = nn[0][0], nn[1][1]
                except Exception:  # noqa: BLE001, S112  个别退化的棱（缝合线、极点）取不到法向：跳过
                    continue
                pts.append([round(float(x), 4) for x in p])
                last = int(float(np.dot(t1, n2)) > CONCAVE_DOT)
                hits += last
            if pts and hits * 2 > len(pts):
                length = float(gmsh.model.occ.getMass(1, e))
                out.append({"id": int(e), "points": pts, "length_mm": round(length, 4), **_edge_path(gmsh, e, length)})
    return out


PATH_SAG_MM = 0.01                   # 细则-F26 决定 1：折线代替真实曲线的弦高误差上限（另不超过棱长的万分之一）
PATH_MAX = 8192


def _edge_path(gmsh, e: int, length: float) -> dict:
    """棱的折线：直线取两端；曲线逐次加倍取点，到各段中点离弦的距离不超过限值。圆另给半径与圆心"""
    lo, hi = gmsh.model.getParametrizationBounds(1, e)

    def at(u):
        return np.array(gmsh.model.getValue(1, e, [float(x) for x in u]), float).reshape(-1, 3)

    kind = gmsh.model.getType(1, e)
    if kind == "Line":
        return {"path": at([lo[0], hi[0]]).tolist()}
    tol = min(PATH_SAG_MM, 1e-4 * length)
    n = 16
    P = at(np.linspace(lo[0], hi[0], n + 1))
    while n < PATH_MAX:
        n *= 2
        Q = at(np.linspace(lo[0], hi[0], n + 1))
        a, b, m = Q[:-2:2], Q[2::2], Q[1::2]
        ab = b - a
        t = np.einsum("ij,ij->i", m - a, ab) / np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-30)
        sag = float(np.linalg.norm(a + t[:, None] * ab - m, axis=1).max())
        P = Q
        if sag <= tol:
            break
    out = {"path": P.tolist()}
    if kind == "Circle":
        a, b, c = P[0], P[n // 3], P[2 * n // 3]
        u, v = b - a, c - a
        w = np.cross(u, v)
        center = a + (np.dot(v, v) * np.cross(w, u) + np.dot(u, u) * np.cross(v, w)) / (2 * np.dot(w, w))
        out["circle"] = {"radius_mm": round(float(np.linalg.norm(a - center)), 4), "center_mm": [round(float(x), 4) + 0.0 for x in center]}
    return out


def nearest_edge(point, edges: list[dict]) -> tuple[float, dict | None, list[float] | None]:
    """离点最近的凹棱：(距离 mm, 棱, 棱上最近的点)；没有凹棱时 (inf, None, None)"""
    p = np.asarray(point, float)
    best, edge, at = math.inf, None, None
    for e in edges:
        P = np.asarray(e.get("path") or e["points"], float)
        a, b = (P[:-1], P[1:]) if len(P) > 1 else (P, P)
        ab = b - a
        t = np.clip(np.einsum("ij,ij->i", p - a, ab) / np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-30), 0, 1)
        q = a + t[:, None] * ab
        d = np.linalg.norm(q - p, axis=1)
        k = int(d.argmin())
        if d[k] < best:
            best, edge, at = float(d[k]), e, [float(x) for x in q[k]]
    return best, edge, at


def distance_to_edges(point, edges: list[dict]) -> float:
    """点到凹棱（真实曲线，弦高误差 ≤ 0.01 mm）的最近距离；没有凹棱时 inf"""
    return nearest_edge(point, edges)[0]


def sphere_radius(step_path: str, face_id: int) -> float | None:
    """球面的半径（mm）：面中心处的曲率取倒数（ADR-0249 F2-7 用；faces() 只给圆柱的半径）"""
    with _LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = _gmsh()
        load_step(gmsh, step_path, tmp)
        if gmsh.model.getType(2, face_id) != "Sphere":
            return None
        lo, hi = gmsh.model.getParametrizationBounds(2, face_id)
        uv = [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2]
        k = abs(float(gmsh.model.getCurvature(2, face_id, uv)[0]))
        return 1 / k if k > 0 else None
