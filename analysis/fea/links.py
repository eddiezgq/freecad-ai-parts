"""连接单元：弹簧、衬套、轴承、关节（细则-F4 决定 6，ADR-0252）。纯计算，不调用求解器。

做法（细则-F4 第七节偏差 2）：每组面按节点面积加权，取“最接近的刚体运动”——平移 T = Σ wᵢuᵢ、转角
Θ = J⁻¹ Σ wᵢ rᵢ × uᵢ（J = Σ wᵢ(|rᵢ|²I − rᵢrᵢᵀ)，rᵢ 从面形心量起）。这和分布耦合（RBE3）的运动关系相同，不把面变硬。
连接点 p 处的平移 u(p) = T + Θ × (p − c)。

两侧在连接点的相对运动 [Δu; Δθ]（a 减 b，b 缺省为地）按连接的局部坐标分解，写成 CalculiX 的约束方程：
每个连接两个辅助节点（相对平移、相对转角各一个，三个自由度都由方程定义），在它们上面挂 SPRING1：
有刚度的方向用给定刚度，被锁住的方向用罚刚度（PEN_REL × E × √面积，转动乘回转半径平方），放开的方向不挂。
CalculiX 2.21～2.24 的耦合参考点只认转动方向的集中力矩，转动自由度上的约束方程、边界条件、弹簧都不起作用或崩溃（本机实测），
所以不用参考点的转动自由度。
"""

from __future__ import annotations

import numpy as np

PEN_REL = 1e3          # 锁住方向的罚刚度：PEN_REL × E × √A（N/mm）；比连接面本身的刚度（约 E√A）大三个数量级
LOCK = "lock"


def _unit(v) -> np.ndarray:
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    if n == 0:
        raise ValueError("方向向量是零向量")
    return v / n


def frame(axis=None, ref=None) -> np.ndarray:
    """局部坐标（行向量 x、y、z）：z = axis，x = ref 在垂直于 z 的平面上的投影；没给 axis 就是全局坐标"""
    if axis is None:
        return np.eye(3)
    z = _unit(axis)
    if ref is None:
        ref = [1, 0, 0] if abs(z[0]) < 0.9 else [0, 1, 0]
    x = np.asarray(ref, float) - np.dot(ref, z) * z
    if np.linalg.norm(x) < 1e-9:
        raise ValueError("ref_dir 与 axis_dir 平行，定不出局部 x 方向")
    x = x / np.linalg.norm(x)
    return np.array([x, np.cross(z, x), z])


def weights(tris, P) -> dict:
    """面上各节点的面积权重（和为 1）"""
    from analysis.fea.solve import nodal_areas
    a = {int(n): float(v) for n, v in nodal_areas(tris, P).items() if v > 0}
    s = sum(a.values())
    if s <= 0:
        raise ValueError("连接面面积为 0")
    return {n: v / s for n, v in a.items()}


def side_operator(w: dict, P, point) -> tuple[list, np.ndarray, dict]:
    """一侧面的运动算子：返回 (节点列表, 6×3n 矩阵 [u(p); Θ], 面信息)"""
    nodes = sorted(w)
    X = np.array([P[n] for n in nodes], float)
    wv = np.array([w[n] for n in nodes])
    c = wv @ X
    R = X - c
    J = sum(wi * (np.dot(r, r) * np.eye(3) - np.outer(r, r)) for wi, r in zip(wv, R))
    if np.linalg.cond(J) > 1e12:
        raise ValueError("连接面退化成一条线，定不出转角：换成一个面")
    Ji = np.linalg.inv(J)
    p = c if point is None else np.asarray(point, float)
    d = p - c
    A = np.zeros((6, 3 * len(nodes)))
    for m, (wi, r) in enumerate(zip(wv, R)):
        rx = np.array([[0, -r[2], r[1]], [r[2], 0, -r[0]], [-r[1], r[0], 0]])
        th = wi * Ji @ rx                                  # Θ 对这个节点位移的系数
        A[3:6, 3 * m:3 * m + 3] = th
        dx = np.array([[0, -d[2], d[1]], [d[2], 0, -d[0]], [-d[1], d[0], 0]])
        A[0:3, 3 * m:3 * m + 3] = wi * np.eye(3) - dx @ th  # u(p) = T + Θ × d = T − [d]× Θ
    return nodes, A, {"centroid": c, "rho2": float(np.trace(J)) / 2.0}


def dofs(link: dict) -> tuple[np.ndarray, list, list]:
    """连接的局部坐标与六个方向的刚度：每个方向 None = 放开，LOCK = 锁住，数值 = 刚度（平移 N/mm、转动 N·mm/rad）"""
    t = link["type"]
    if t == "spring":
        z = _unit(link["direction"])
        return frame(z), [None, None, float(link["stiffness_n_per_mm"])], [None] * 3
    if t == "bushing":
        F = frame(link.get("axis_dir"), link.get("ref_dir"))
        tr = [float(k) or None for k in link["translational_stiffness_n_per_mm"]]
        ro = [float(k) or None for k in link["rotational_stiffness_nmm_per_rad"]]
        return F, tr, ro
    if t == "bearing":
        F = frame(link["axis_dir"])
        kr = link.get("radial_stiffness_n_per_mm")
        rad = float(kr) if kr else LOCK
        ax = None
        if link.get("axial") == "fixed":
            ka = link.get("axial_stiffness_n_per_mm")
            ax = float(ka) if ka else LOCK
        return F, [rad, rad, ax], [None] * 3                # 转动和偏摆都不限（深沟球轴承当简支）
    if t == "joint":
        k = link["kind"]
        F = frame(link.get("axis_dir"))
        L, f = LOCK, None
        return F, *{"fixed": ([L, L, L], [L, L, L]), "revolute": ([L, L, L], [L, L, f]),
                    "cylindrical": ([L, L, f], [L, L, f]), "translational": ([L, L, f], [L, L, L]),
                    "spherical": ([L, L, L], [f, f, f])}[k]
    if t == "bolt":                                       # 螺栓（细则-F11）：z = 孔轴（螺纹面形心指向头部面形心），刚度在 solve._links 里算好
        return frame(link["_axis"]), list(link["_k_tr"]), list(link["_k_ro"])
    raise ValueError(f"不认识的连接类型 {t}")


def build(link: dict, wa: dict, wb: dict | None, P, e_mpa: float) -> dict:
    """一个连接的方程系数与弹簧：返回 {nodes, G（6×3n，局部坐标下的相对运动 = G·u）, k（6 个弹簧刚度或 None）, locked, info}"""
    point = link.get("point_mm")
    na, Aa, ia = side_operator(wa, P, point)
    p = ia["centroid"] if point is None else np.asarray(point, float)
    nodes, A = list(na), Aa
    area = float(link.get("_area_mm2") or 0.0)
    rho2 = ia["rho2"]
    if wb is not None:
        nb, Ab, ib = side_operator(wb, P, p)
        nodes = na + nb
        A = np.hstack([Aa, -Ab])
        rho2 = min(rho2, ib["rho2"])
    F, tr, ro = dofs(link)
    T = np.zeros((6, 6))
    T[:3, :3] = F
    T[3:, 3:] = F
    G = T @ A                                          # 局部坐标下的相对平移、相对转角
    kpen = PEN_REL * e_mpa * np.sqrt(max(area, 1e-12))
    ks, locked = [], []
    for j, v in enumerate(tr + ro):
        if v == LOCK:
            ks.append(kpen if j < 3 else kpen * rho2)
            locked.append(j)
        else:
            ks.append(v)
    return {"nodes": nodes, "G": G, "k": ks, "locked": locked, "frame": F, "point": p, "rho2": rho2, "kpen": kpen}


def preload(link: dict, wa: dict, wb: dict | None, P) -> dict:
    """弹簧预载（正 = 拉，两面互相拉近）：按面积分到两组面上的节点力。接地弹簧不收预载（另一端在哪不定）"""
    f = float(link.get("preload_n") or 0)
    if not f:
        return {}
    if wb is None:
        raise ValueError(f"弹簧 {link.get('id') or ''} 接地，没有另一端，预载方向不定：请改成力载荷")
    z = _unit(link["direction"])
    ca = sum(w * np.asarray(P[n], float) for n, w in wa.items())
    cb = sum(w * np.asarray(P[n], float) for n, w in wb.items())
    s = 1.0 if np.dot(cb - ca, z) >= 0 else -1.0       # a 被拉向 b
    out = {}
    for n, w in wa.items():
        out[n] = out.get(n, 0) + s * f * w * z
    for n, w in wb.items():
        out[n] = out.get(n, 0) - s * f * w * z
    return out


def equation_lines(L: dict, dt: int, dr: int) -> list[str]:
    """CalculiX *EQUATION 数据：辅助节点 dt（相对平移）、dr（相对转角）的三个自由度 = G 的对应行（每行最多 4 项）"""
    out = []
    for row in range(6):
        node, dof = (dt, row + 1) if row < 3 else (dr, row - 2)
        g = L["G"][row]
        scale = float(np.abs(g).max()) or 1.0
        terms = [(node, dof, 1.0)] + [(L["nodes"][m // 3], m % 3 + 1, -float(g[m])) for m in range(len(g))
                                      if abs(g[m]) > 1e-12 * scale]
        out.append(str(len(terms)))
        out += [",".join("{},{},{:.12g}".format(*x) for x in terms[q:q + 4]) for q in range(0, len(terms), 4)]
    return out


def result(L: dict, disp: dict, aux: dict | None = None) -> dict:
    """算完：局部坐标下的相对运动、弹簧力（锁住的方向是约束反力），以及作用在 a 组面节点上的力（b 组面上的反向）。
    aux：求解器直接打印的辅助节点位移。挂了弹簧的方向用它（锁住方向的相对运动只有 1e-9 量级，按节点位移重算会被
    结果文件 6 位有效数字的舍入淹没），放开的方向没有弹簧、按节点位移算"""
    u = np.concatenate([np.asarray(disp.get(int(n), [0, 0, 0])[:3], float) for n in L["nodes"]])
    rel = L["G"] @ u
    for j, k in enumerate(L["k"]):
        node, dof = (L["dt"], j) if j < 3 else (L["dr"], j - 3)
        if k and aux and node in aux:
            rel[j] = aux[node][dof]
    if L.get("adj") and aux and L["adj"] in aux:            # 螺栓：轴向弹簧接在调节节点上，弹簧伸长 = 相对位移 − 调节量
        rel[2] -= aux[L["adj"]][0]
    k = np.array([x or 0.0 for x in L["k"]])
    gen = -k * rel                                        # 连接给 a 侧的广义力（局部坐标：力 N、力矩 N·mm）
    nodal = L["G"].T @ gen                                # 虚功等效的节点力（a 侧为正、b 侧为负）
    forces = {}
    for m, n in enumerate(L["nodes"]):
        forces[int(n)] = forces.get(int(n), np.zeros(3)) + nodal[3 * m:3 * m + 3]
    return {"relative": rel, "force_local": gen, "nodal": forces}


LOCK_SLIP_REL = 0.01   # 锁住方向的相对位移（罚刚度带来的）≤ 局部网格尺寸的 1 %


def stats(L: dict, res: dict) -> dict:
    """写进结果的一条连接：局部坐标下的相对运动和力，锁住方向的残余相对位移"""
    rel, f = res["relative"], res["force_local"]
    F = L["frame"]
    r = lambda v, d=6: [round(float(x), d) for x in v]
    out = {"id": L["id"], "type": L["type"], "point_mm": r(L["point"], 4), "frame": [r(x) for x in F],
           "relative_translation_mm": r(rel[:3], 9), "relative_rotation_rad": r(rel[3:], 9),
           "force_n": r(f[:3]), "moment_nmm": r(f[3:], 3), "force_global_n": r(F.T @ f[:3]),
           "moment_global_nmm": r(F.T @ f[3:], 3), "grounded": L["b_body"] is None,
           "locked": list(L["locked"]), "free": [j for j, k in enumerate(L["k"]) if not k]}
    if L.get("kind"):
        out["kind"] = L["kind"]
    lt = [abs(float(rel[j])) for j in L["locked"] if j < 3]
    lr = [abs(float(rel[j])) * float(np.sqrt(L["rho2"])) for j in L["locked"] if j >= 3]
    if lt or lr:
        out["locked_slip_mm"] = round(max(lt + lr), 9)           # 转动换算成回转半径处的位移
    return out


def link_item(links: list, h_mm: float) -> dict | None:
    """可信度：锁住的方向是罚刚度，残余相对位移要远小于网格尺寸"""
    from analysis.fea import trust
    if not links:
        return None
    lim = LOCK_SLIP_REL * h_mm
    bad = [x for x in links if (x.get("locked_slip_mm") or 0) > lim]
    if bad:
        x = max(bad, key=lambda y: y["locked_slip_mm"])
        return trust.item("连接单元", trust.UNKNOWN,
                          f"连接 {x['id']} 锁住的方向还有 {x['locked_slip_mm']:.3g} mm 的相对位移（要 ≤ 网格尺寸的 1 %，{lim:.3g} mm）："
                          "罚刚度不够，连接偏软",
                          "检查连接面是否太小、或者两侧零件之间的力是否大得不合理（载荷单位）", link=x["id"])
    return trust.item("连接单元", trust.PASS,
                      f"{len(links)} 个连接；锁住方向的残余相对位移都 ≤ 网格尺寸的 1 %（按罚刚度处理）")


def notes(links_in: list) -> list[str]:
    """写进说明的建模假设：没给刚度的轴承按理想刚性"""
    out = []
    for lk in links_in:
        if lk["type"] == "bearing" and not lk.get("radial_stiffness_n_per_mm"):
            out.append(f"轴承 {lk.get('id') or ''} 没给径向刚度，按理想刚性算（真实轴承有游隙和弹性，轴的挠度会偏小）")
    return out
