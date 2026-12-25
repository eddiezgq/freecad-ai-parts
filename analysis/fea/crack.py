"""平面裂纹：开进四面体网格、算应力强度因子（细则-F16 决定 1–3，ADR-0324）。不联网、不调用 LLM。

- place / imprint：在 OCC 几何里压进一个椭圆面，记下前缘、裂口、原来的面号和边号变成了几号；
- open_up：网格划好后把裂纹面两侧的节点分开，前缘一圈的边中点移到四分之一点；
- intensity：域积分求 J（虚拟裂纹扩展），再由裂纹面的张开、错动位移分出张开（I）、滑开（II）、撕开（III）三种方式。
  J 用真实场的 σ、∇u 直接算，不用辅助场，所以前缘弯曲时没有近似；K 按平面应变换算。
只管一次计算；失效评定和扩展寿命在 fracture.py。单位 mm、N、MPa；K 对外用 MPa·√m。
"""

from __future__ import annotations

import math

import numpy as np

ROOT_M = 1000 ** 0.5             # MPa·√mm → MPa·√m
FRONT_DIV = 6.0                  # 前缘单元尺寸 = 最小半轴 / 6（预研：前缘 1/7–1/10 时 J 差 ≤ 1.5 %）
LIGAMENT_DIV = 5.0               # 前缘到对面的距离里至少有 5 个单元：积分范围不碰到对面
MIN_FRONT = 0.06                 # 前缘单元小于最小半轴的 6 %（剩余壁厚不到裂纹深度的三成）就算快穿透：再细，单元数和时间翻几倍
RADII = (2.0, 3.0, 4.0)          # 三个积分范围的半径，单元尺寸的倍数
INNER = 0.5                      # 半径 0.5h 以内 q = 1
HAT = 2.0                        # 沿前缘的帽函数半宽
END = 1.0                        # 离自由表面 1 个单元以内不取值
SNAP = 0.25                      # 给的位置离表面（棱边）不超过这么多倍深度时，移到表面上
LAMBDA = (.1381966011250105, .5854101966249685)
GAUSS = [(LAMBDA[0],) * 3, (LAMBDA[1], LAMBDA[0], LAMBDA[0]), (LAMBDA[0], LAMBDA[1], LAMBDA[0]), (LAMBDA[0], LAMBDA[0], LAMBDA[1])]
EDGES = ((0, 1, 4), (1, 2, 5), (2, 0, 6), (3, 0, 7), (2, 3, 8), (1, 3, 9))        # gmsh 二阶四面体：两端、中点


class CrackError(ValueError):
    """裂纹放不进去：位置、尺寸或方向不对，或者会切穿零件"""


def _unit(v) -> np.ndarray:
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    if not n:
        raise CrackError("裂纹的方向不能是零向量")
    return v / n


def _outward(gmsh, tag, x) -> np.ndarray:
    """面上一点的外法线"""
    n = np.asarray(gmsh.model.getNormal(tag, gmsh.model.getParametrization(2, tag, list(x))), float)
    n /= np.linalg.norm(n)
    e = 1e-3 * math.dist(*np.asarray(gmsh.model.getBoundingBox(-1, -1)).reshape(2, 3))
    vol = gmsh.model.getEntities(3)[0][1]
    for k in (1.0, 0.1, 0.01):
        a, b = (gmsh.model.isInside(3, vol, (np.asarray(x) + s * k * e * n).tolist()) for s in (1, -1))
        if bool(a) != bool(b):
            return -n if a else n
    raise CrackError("裂纹位置处的表面方向判断不了：换一个离棱边远一点的位置")


def _nearest(gmsh, dim, x):
    best = None
    for _d, t in gmsh.model.getEntities(dim):
        q, _p = gmsh.model.getClosestPoint(dim, t, list(x))
        d = math.dist(q, x)
        if best is None or d < best[0]:
            best = (d, t, np.asarray(q, float))
    return best


def place(gmsh, crk: dict) -> dict:
    """裂纹的位置和坐标系：center、normal（裂纹面法向）、deep（深度 a 的方向）、along（半轴 c 的方向）。要先有法向"""
    x, a, c = np.asarray(crk["center_mm"], float), float(crk["depth_mm"]), float(crk["half_length_mm"])
    n, shape = _unit(crk["normal"]), crk["shape"]
    moved, d = 0.0, crk.get("depth_direction")
    if shape == "embedded":
        if not gmsh.model.isInside(3, gmsh.model.getEntities(3)[0][1], x.tolist()):
            raise CrackError("内部裂纹的中心不在零件里面")
        if d is None:
            if abs(a - c) > 1e-9 * a:
                raise CrackError("内部裂纹两个半轴不等时，要写深度方向")
            d = np.cross(n, [1, 0, 0] if abs(n[0]) < 0.9 else [0, 1, 0])
    else:
        moved, tag, q = _nearest(gmsh, 2 if shape == "surface" else 1, x)
        if moved > SNAP * a:
            raise CrackError(f"裂纹的位置离最近的表面有 {moved:.3g} mm：请点在表面上" if shape == "surface" else
                             f"裂纹的位置离最近的棱边有 {moved:.3g} mm：请点在棱边上")
        x = q
        if d is None:
            d = -_outward(gmsh, tag, x)
    d = np.asarray(d, float) - np.dot(d, n) * n
    if np.linalg.norm(d) < 0.2:
        raise CrackError("裂纹面几乎和表面平行，或者深度方向和裂纹面垂直：请改法向或深度方向")
    d = _unit(d)
    return {"center": x, "normal": n, "deep": d, "along": np.cross(n, d), "a": a, "c": c, "shape": shape, "moved_mm": float(moved)}


def _signature(gmsh, dim) -> dict:
    return {t: (float(gmsh.model.occ.getMass(dim, t)), np.asarray(gmsh.model.occ.getCenterOfMass(dim, t), float))
            for _d, t in gmsh.model.getEntities(dim)}


def _match(gmsh, dim, old, ref, new_tags, tol) -> dict:
    """原来的面（边）→ 现在的面（边）。没被切开的，面积和形心不变；被切开的，看新面上的点落在哪个旧面的副本上"""
    out, now = {t: [] for t in old}, _signature(gmsh, dim)
    rest = []
    for t in new_tags:
        m, g = now[t]
        hit = [o for o, (mo, go) in old.items() if abs(mo - m) < 1e-6 * max(mo, m) and np.linalg.norm(go - g) < tol]
        if len(hit) == 1:
            out[hit[0]].append(t)
        else:
            rest.append(t)
    for t in rest:                                     # 取三个内部点，都落在同一个旧面上才算
        lo, hi = gmsh.model.getParametrizationBounds(dim, t)
        votes = []
        for f in ((.5, .5), (.37, .61), (.61, .37), (.3, .3), (.7, .7), (.2, .5), (.8, .5), (.5, .2), (.5, .8)):
            u = [lo[i] + f[i] * (hi[i] - lo[i]) for i in range(dim)]
            if dim == 2 and not gmsh.model.isInside(2, t, u, True):
                continue
            x = gmsh.model.getValue(dim, t, u)
            votes.append(min(ref, key=lambda o, x=x: math.dist(gmsh.model.getClosestPoint(dim, ref[o], list(x))[0], x)))
        if not votes or len(set(votes)) > 1:
            raise CrackError("裂纹把零件的一个面切碎了，认不出原来的面号：把裂纹挪开一点")
        out[votes[0]].append(t)
    lost = [o for o, v in out.items() if not v]
    if lost:
        raise CrackError("裂纹开进去以后有的面找不到了：把裂纹挪开一点")
    return out


def _arc(phi: np.ndarray) -> tuple[float, float, bool]:
    """前缘上各采样点的椭圆角 → （起、止、是不是整圈）：最大的空当就是裂口"""
    p = np.sort(np.mod(phi, 2 * math.pi))
    gap = np.diff(np.r_[p, p[0] + 2 * math.pi])
    k = int(gap.argmax())
    if gap[k] < 0.1:
        return 0.0, 2 * math.pi, True
    return float(p[(k + 1) % len(p)]), float(p[(k + 1) % len(p)] + 2 * math.pi - gap[k]), False


def point(fr: dict, phi) -> np.ndarray:
    phi = np.asarray(phi, float)[..., None]
    return fr["center"] + fr["c"] * np.cos(phi) * fr["along"] + fr["a"] * np.sin(phi) * fr["deep"]


def _polyline(fr: dict, n=4001) -> dict:
    ph = np.linspace(fr["phi0"], fr["phi1"], n)
    out = np.cos(ph)[:, None] / fr["c"] * fr["along"] + np.sin(ph)[:, None] / fr["a"] * fr["deep"]
    out /= np.linalg.norm(out, axis=1)[:, None]
    P = point(fr, ph)
    s = np.r_[0, np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))]
    return {"phi": ph, "x": P, "dir": out, "s": s}


def imprint(gmsh, crk: dict, coarsen: float = 1.0) -> dict:
    """把裂纹面压进零件的几何。返回坐标系、前缘和裂口的曲线、前缘单元尺寸、新旧面号边号对照"""
    vols = gmsh.model.getEntities(3)
    if len(vols) != 1:
        raise CrackError("带裂纹的零件只能是一整块实体")
    fr = place(gmsh, crk)
    occ = gmsh.model.occ
    diag = math.dist(*np.asarray(gmsh.model.getBoundingBox(-1, -1)).reshape(2, 3))
    olds = {d: _signature(gmsh, d) for d in (1, 2)}
    copy = occ.copy(vols)
    a, c = fr["a"], fr["c"]
    big, x_axis = (a, fr["deep"]) if a >= c else (c, fr["along"])
    disc = occ.addDisk(*fr["center"], big, min(a, c), zAxis=fr["normal"].tolist(), xAxis=x_axis.tolist())
    try:
        cut, _ = occ.intersect([(2, disc)], vols, removeTool=False)
    except Exception as e:  # noqa: BLE001  gmsh 的错误都是 Exception
        raise CrackError(f"裂纹面和零件求交失败：{e}") from None
    if len(cut) != 1:
        raise CrackError("裂纹面和零件的交不是一整片：换一个位置，或者改小尺寸")
    _out, mp = occ.fragment(vols, cut)
    occ.synchronize()
    main = [t for d, t in mp[0] if d == 3]
    if len(main) != 1:
        raise CrackError("裂纹把零件切成了几块：尺寸太大")
    face = [t for d, t in mp[1] if d == 2]
    if len(face) != 1:
        raise CrackError("裂纹面被切成了几片：换一个位置")
    skin = {d: [t for _d, t in gmsh.model.getBoundary([(3, main[0])], oriented=False, recursive=False)] for d in (2,)}
    skin[2] = sorted({t for t in skin[2]} - set(face))
    skin[1] = sorted({t for _d, t in gmsh.model.getBoundary([(2, f) for f in skin[2]], combined=False, oriented=False)})
    ref = {}
    cf = {2: [t for _d, t in gmsh.model.getBoundary(copy, oriented=False)]}
    cf[1] = sorted({t for _d, t in gmsh.model.getBoundary([(2, f) for f in cf[2]], combined=False, oriented=False)})
    now = {d: _signature(gmsh, d) for d in (1, 2)}
    tol = 1e-5 * diag
    for d in (1, 2):                                   # 副本的面 ↔ 原来的面号
        ref[d] = {}
        for o, (mo, go) in olds[d].items():
            k = min(cf[d], key=lambda t, d=d, mo=mo, go=go: abs(now[d][t][0] - mo) / max(mo, 1e-12) + np.linalg.norm(now[d][t][1] - go) / diag)
            ref[d][o] = k
    front, mouth, phis = [], [], []
    for _d, l in gmsh.model.getBoundary([(2, face[0])], oriented=False):
        (lo,), (hi,) = gmsh.model.getParametrizationBounds(1, l)
        x = np.asarray(gmsh.model.getValue(1, l, np.linspace(lo, hi, 201).tolist())).reshape(-1, 3) - fr["center"]
        u, v = x @ fr["along"] / c, x @ fr["deep"] / a
        on = np.abs(np.hypot(u, v) - 1) < 1e-3
        if on.all():
            front.append(l)
            phis.append(np.arctan2(v, u))
        else:
            mouth.append(l)
    if not front:
        raise CrackError("裂纹没有前缘：整个截面都被切开了")
    fr["phi0"], fr["phi1"], fr["closed"] = _arc(np.concatenate(phis))
    if (crk["shape"] == "embedded") != fr["closed"]:
        raise CrackError("内部裂纹碰到了表面：请按表面裂纹算" if crk["shape"] == "embedded" else "这条裂纹没有开到表面上：请检查位置和深度方向")
    if not fr["closed"]:                               # 只允许一段前缘：前缘被表面切成两段，就是快穿透或已经穿透
        q = np.sort(np.mod(np.concatenate(phis) - fr["phi0"], 2 * math.pi))
        if np.diff(q).max() > 0.25:
            raise CrackError("裂纹已经穿透到另一个表面：这一版只算没有穿透的裂纹")
    m2 = _match(gmsh, 2, olds[2], ref[2], skin[2], tol)
    m1 = {}
    for o, (mo, go) in olds[1].items():                # 边只认没被切开的；加了载荷、支承的边被切开时再报
        m1[o] = [t for t in skin[1] if abs(now[1][t][0] - mo) < 1e-6 * max(mo, 1e-9) and np.linalg.norm(now[1][t][1] - go) < tol]
    occ.remove(copy, recursive=True)
    occ.synchronize()
    lips = set()                                       # 裂口所在的表面：裂口线嵌在面里，拓扑上查不到，按距离认
    for l in mouth:
        (lo,), (hi,) = gmsh.model.getParametrizationBounds(1, l)
        x = gmsh.model.getValue(1, l, [(lo + hi) / 2])
        lips |= {f for f in skin[2] if math.dist(gmsh.model.getClosestPoint(2, f, list(x))[0], x) < tol}
    line = _polyline(fr)
    lig = math.inf
    frac = np.linspace(0, 1, 12, endpoint=False) if fr["closed"] else np.linspace(.15, .85, 9)
    for x in line["x"][(frac * (len(line["x"]) - 1)).astype(int)]:
        for f in skin[2]:
            if f not in lips:
                lig = min(lig, math.dist(gmsh.model.getClosestPoint(2, f, x.tolist())[0], x))
    h = min(min(a, c) / FRONT_DIV, lig / LIGAMENT_DIV) * coarsen
    if h < MIN_FRONT * min(a, c) * coarsen:
        raise CrackError(f"裂纹前缘离对面只剩 {lig:.3g} mm，快穿透了，划不了网格")
    fr.update(front=front, mouth=mouth, face=face[0], faces=m2, edges=m1, h=h, ligament=None if lig == math.inf else lig,
              length=float(line["s"][-1]))
    return fr


def add_size_field(gmsh, fr: dict, h: float) -> int:
    """前缘附近的尺寸场：4 个小单元以内取前缘尺寸，再慢慢过渡到 h"""
    f = gmsh.model.mesh.field
    d = f.add("Distance")
    f.setNumbers(d, "CurvesList", fr["front"])
    f.setNumber(d, "Sampling", 300)
    t = f.add("Threshold")
    near = (max(RADII) + 1) * fr["h"]
    for k, v in (("InField", d), ("SizeMin", min(fr["h"], h)), ("SizeMax", h), ("DistMin", near), ("DistMax", near + 3 * max(h - fr["h"], 0.0) + 1e-9)):
        f.setNumber(t, k, v)
    return t


def open_up(gmsh, fr: dict) -> None:
    """网格划好后：前缘一圈边中点移到四分之一点；裂纹面两侧节点分开（外表面的单元跟着更新）。记下成对的节点和前缘节点"""
    mm = gmsh.model.mesh
    front = {int(n) for l in fr["front"] for e in mm.getElements(1, l)[2] for n in e}
    et, _g, en = mm.getElements(3)
    T = np.asarray(en[list(et).index(11)], np.int64).reshape(-1, 10)
    isf = np.zeros(int(max(mm.getNodes()[0])) + 1, bool)
    isf[list(front)] = True
    nt, xyz, _ = mm.getNodes()
    X = np.zeros((len(isf), 3))
    X[np.asarray(nt, np.int64)] = np.asarray(xyz, float).reshape(-1, 3)
    for i, j, k in EDGES:
        for u, v in ((i, j), (j, i)):
            r = T[isf[T[:, u]] & ~isf[T[:, v]]]
            for n, q in {int(m): (int(a), int(b)) for a, b, m in zip(r[:, u], r[:, v], r[:, k])}.items():
                mm.setNode(n, (0.75 * X[q[0]] + 0.25 * X[q[1]]).tolist(), [])
    lip = np.unique(np.concatenate([np.asarray(e, np.int64) for e in mm.getElements(2, fr["face"])[2]]))
    top = int(max(nt))
    p = gmsh.model.addPhysicalGroup(2, [fr["face"]])
    for k, v in (("Dimension", 2), ("PhysicalGroup", p)):
        gmsh.plugin.setNumber("Crack", k, v)
    gmsh.plugin.setNumber("Crack", "OpenBoundaryPhysicalGroup", gmsh.model.addPhysicalGroup(1, fr["mouth"]) if fr["mouth"] else 0)
    gmsh.plugin.run("Crack")
    nt, xyz, _ = mm.getNodes()
    nt, xyz = np.asarray(nt, np.int64), np.asarray(xyz, float).reshape(-1, 3)
    new = {int(t): x for t, x in zip(nt, xyz) if t > top}
    at = {tuple(np.round(xyz[i], 9)): int(nt[i]) for i in np.nonzero(np.isin(nt, lip))[0]}
    pairs = [(at.get(tuple(np.round(x, 9))), t) for t, x in new.items()]
    want = {int(n) for n in lip} - front
    if {a for a, _b in pairs} != want or len(pairs) != len(want):
        raise RuntimeError("求解失败：裂纹面两侧的节点没有完全分开")
    et, _g, en = mm.getElements(3)
    T = np.asarray(en[list(et).index(11)], np.int64).reshape(-1, 10)
    X = np.zeros((int(nt.max()) + 1, 3))
    X[nt] = xyz
    side = np.zeros(len(X))
    np.add.at(side, T.ravel(), np.repeat((X[T[:, :4]].mean(1) - fr["center"]) @ fr["normal"], 10))
    fr["pairs"] = [(a, b) if side[a] < side[b] else (b, a) for a, b in pairs]            # （下，上）
    if any(side[a] >= 0 or side[b] <= 0 for a, b in fr["pairs"]):
        raise RuntimeError("求解失败：裂纹面两侧的节点分错了边")
    fr["front_nodes"] = sorted(front)


def _shape(g):
    r, s, t = g
    u = 1 - r - s - t
    n = np.array([u * (2 * u - 1), r * (2 * r - 1), s * (2 * s - 1), t * (2 * t - 1), 4 * u * r, 4 * r * s, 4 * s * u, 4 * u * t, 4 * s * t, 4 * r * t])
    a = 1 - 4 * u
    d = np.array([[a, a, a], [4 * r - 1, 0, 0], [0, 4 * s - 1, 0], [0, 0, 4 * t - 1], [4 * (u - r), -4 * r, -4 * r], [4 * s, 4 * r, 0],
                  [-4 * s, 4 * (u - s), -4 * s], [-4 * t, -4 * t, 4 * (u - t)], [0, 4 * t, 4 * s], [4 * t, 0, 4 * r]])
    return n, d


def _positions(line: dict, fr: dict, n=17) -> np.ndarray:
    L, h = line["s"][-1], fr["h"]
    return np.linspace(0, L, n, endpoint=False) if fr["closed"] else np.linspace(END * h, L - END * h, n)


def intensity(fr: dict, X: np.ndarray, T: np.ndarray, U: np.ndarray, e_mpa: float, nu: float, body_force=None) -> dict:
    """沿前缘的 J 与 K。X、U：按节点号排的坐标、位移；T：二阶四面体（gmsh 次序）；body_force(x) → N/mm³（自重、离心）"""
    from scipy.spatial import cKDTree

    line, h = _polyline(fr), fr["h"]
    L, S0 = float(line["s"][-1]), _positions(line, fr)
    tree = cKDTree(line["x"])
    lam, mu, ep = e_mpa * nu / (1 + nu) / (1 - 2 * nu), e_mpa / 2 / (1 + nu), e_mpa / (1 - nu * nu)
    rmax = max(RADII) * h
    near = tree.query(X[T[:, :4]].reshape(-1, 3), distance_upper_bound=rmax)[0].reshape(-1, 4)
    el = T[np.isfinite(near).any(1)]
    ids, inv = np.unique(el, return_inverse=True)
    inv = inv.reshape(el.shape)
    dist, at = tree.query(X[ids])
    s, qdir = line["s"][at], line["dir"][at]
    gp = []
    for g in GAUSS:
        N, dn = _shape(g)
        jac = np.einsum("ki,ekj->eij", dn, X[el])
        dx = np.einsum("ki,eji->ekj", dn, np.linalg.inv(jac))
        gu = np.einsum("eki,ekj->eij", U[el], dx)
        eps = (gu + gu.transpose(0, 2, 1)) / 2
        sig = 2 * mu * eps + lam * np.trace(eps, axis1=1, axis2=2)[:, None, None] * np.eye(3)
        w = np.abs(np.linalg.det(jac)) / 24
        bf = np.array([body_force(x) for x in np.einsum("k,eki->ei", N, X[el])]) if body_force else None
        gp.append((N, dx, gu, sig, .5 * np.einsum("eij,eij->e", sig, eps), w, bf))

    def along(s0, hat):
        d = np.abs(s - s0)
        return np.clip(1 - (np.minimum(d, L - d) if fr["closed"] else d) / hat, 0, 1)

    J = np.zeros((len(RADII), len(S0)))
    grid = np.linspace(0, L, 8001)
    for ir, r in enumerate(RADII):
        q0 = np.clip((r * h - dist) / ((r - INNER) * h), 0, 1)
        for k, s0 in enumerate(S0):
            q = ((q0 * along(s0, HAT * h))[:, None] * qdir)[inv]
            d = np.abs(grid - s0)
            area = np.trapezoid(np.clip(1 - (np.minimum(d, L - d) if fr["closed"] else d) / (HAT * h), 0, 1), grid)
            tot = 0.0
            for N, dx, gu, sig, w0, w, bf in gp:
                gq = np.einsum("eki,ekj->eij", q, dx)
                tot += float(((np.einsum("eij,eik,ekj->e", sig, gu, gq) - w0 * np.trace(gq, axis1=1, axis2=2)) * w).sum())
                if bf is not None:
                    tot -= float((np.einsum("ei,eik,ek->e", bf, gu, np.einsum("k,eki->ei", N, q)) * w).sum())
            J[ir, k] = tot / area
    # 裂纹面的相对位移（上 − 下）→ 各方式的 K：离前缘 0.3h–3h 的点，按 K* = K + 斜率·r 外推到前缘
    a, b = (np.array(x) for x in zip(*fr["pairs"]))
    d, i = tree.query(X[a])
    m = (d > 0.3 * h) & (d < 3 * h)
    dU, i, d = (U[b] - U[a])[m], i[m], d[m]
    t = np.cross(fr["normal"], line["dir"][i])
    ks = np.c_[dU @ fr["normal"], np.einsum("ij,ij->i", dU, line["dir"][i]), np.einsum("ij,ij->i", dU, t)] / np.sqrt(d / 2 / math.pi)[:, None] \
        * np.array([ep / 8, ep / 8, mu / 4])
    K = np.zeros((len(S0), 3))
    for k, s0 in enumerate(S0):
        ds = np.abs(line["s"][i] - s0)
        w = (np.minimum(ds, L - ds) if fr["closed"] else ds) < 2 * h
        K[k] = np.linalg.lstsq(np.c_[np.ones(w.sum()), d[w]], ks[w], rcond=None)[0][0]
    opening = (U[b] - U[a]) @ fr["normal"]
    ph = np.interp(S0, line["s"], line["phi"])
    return {"s_mm": S0, "phi": ph, "x_mm": point(fr, ph), "J": J, "K_disp": K / ROOT_M, "opening_min_mm": float(opening.min()),
            "opening_max_mm": float(opening.max()), "open_share": float((opening > 0).mean()), "ep_mpa": ep, "mu_mpa": mu}


def combine(res: dict) -> dict:
    """J 定大小、位移定比例 → 三种方式的 K（MPa·√m）、总的等效 K、两种算法与三个积分范围的差、闭合情况"""
    J, kd, ep, mu = res["J"], res["K_disp"] * ROOT_M, res["ep_mpa"], res["mu_mpa"]
    jd = (kd[:, 0] ** 2 + kd[:, 1] ** 2) / ep + kd[:, 2] ** 2 / 2 / mu
    j = J[-2]                                         # 用中间那个范围
    keq = np.sqrt(np.maximum(j, 0) * ep) / ROOT_M
    top = float(np.abs(J).max()) or 1.0
    spread = float((np.sqrt(np.maximum(J.max(0), 0)) - np.sqrt(np.maximum(J.min(0), 0))).max() / math.sqrt(top))
    f = np.sqrt(np.maximum(j, 0) / np.where(jd > 0, jd, 1.0))
    diff = float((np.abs(np.sqrt(np.maximum(jd, 0)) - np.sqrt(np.maximum(j, 0)))).max() / math.sqrt(top))
    K = kd * f[:, None] / ROOT_M
    shut = K[:, 0] <= 0
    small = 0.02 * float(np.abs(K).max() or 1.0)
    state = "closed" if (K[:, 0] <= small).all() and res["open_share"] < 0.05 else "open" if not shut.any() and res["open_share"] > 0.95 else "partial"
    if state == "closed":                             # 闭合：J 里含着假的“压入”，只留滑开、撕开两部分（不计摩擦，偏大）
        K[:, 0] = 0.0
        keq = np.sqrt(K[:, 1] ** 2 + K[:, 2] ** 2 * ep / 2 / mu)
    return {"k1": K[:, 0], "k2": K[:, 1], "k3": K[:, 2], "k_total": keq, "range_spread": spread, "method_diff": diff, "state": state}
