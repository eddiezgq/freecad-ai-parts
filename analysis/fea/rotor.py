"""转子动力学（细则-F18，ADR-0344）：回转体转轴的临界转速、坎贝尔图、不平衡响应和稳定性。

做法：CalculiX 算静止时（带轴承弹簧、附件质量）的振型，在振型上投影陀螺项 2Ω∫ρ φi·∂φj/∂θ，之后每个转速只解一个小特征值问题。
坐标系不转，所以轴承可以两个方向不同、可以有阻尼和交叉刚度；代价是转子必须是回转体（_axisymmetry 核对）。
离心拉紧与旋转软化对回转体的弯曲振型大体抵消，都不计（LIMITS 写明）。

单位：t、mm、s、N；转速 rad/s。振型坐标 q，方程 M q¨ + (C + ΩG) q˙ + K q = f，G 反对称。
"""

from __future__ import annotations

import math

import numpy as np

LIMITS = ["转子按回转体算，陀螺效应对整个实体积分；不计离心力把轴拉紧的影响，不计转动部件自己的内阻尼",
          "轴承座、机架按不动处理，只有填写的轴承弹簧和阻尼；轴承刚度、阻尼按不随转速变化"]
N_CAMPBELL = 81            # 坎贝尔图的转速点数
MODES_TOL = 0.02           # 振型减半、网格加密时临界转速允许的差
AXI_TOL = 0.03             # 截面偏离回转体的程度（见 _axisymmetry）
SPLIT_TOL = 0.01           # 静止时成对频率的差：超过就当两个方向刚度不同
GAP = 0.01                 # 没有阻尼时，曲线在临界转速 ±1 % 内断开
DAMPED_SHIFT = 0.05        # 有阻尼的涡动频率与无阻尼临界转速差超过这么多：临界转速要看响应曲线
MAX_MODES = 120
RPM = 30 / math.pi


class RotorError(ValueError):
    """转子算例本身不对（面不在轴上、没有支承住）"""


# ---------- 投影 ----------

_EDGES = [(0, 1), (1, 2), (2, 0), (3, 0), (2, 3), (1, 3)]          # Gmsh 二阶四面体的边中点次序


def _shape(l):
    n = [l[i] * (2 * l[i] - 1) for i in range(4)] + [4 * l[i] * l[j] for i, j in _EDGES]
    dl = np.array([[-1.0, -1, -1], [1, 0, 0], [0, 1, 0], [0, 0, 1]])
    d = [(4 * l[i] - 1) * dl[i] for i in range(4)] + [4 * (l[i] * dl[j] + l[j] * dl[i]) for i, j in _EDGES]
    return np.array(n), np.array(d)


def _quadrature():
    """四面体 14 点、5 阶对称规则：[(体积坐标, 权)]，权之和为 1"""
    a, wa, b, wb = .0927352503108912, .07349304311636194, .3108859192633005, .11268792571801585
    c, wc = .4544962958743506, .04254602077708147
    pts = []
    for x, w in ((a, wa), (b, wb)):
        for i in range(4):
            l = [x] * 4
            l[i] = 1 - 3 * x
            pts.append((l, w))
    for i in range(4):
        for j in range(i + 1, 4):
            l = [.5 - c] * 4
            l[i] = l[j] = c
            pts.append((l, wc))
    return pts


def frame(axis: dict, x_dir=None) -> tuple[np.ndarray, np.ndarray]:
    """(原点, 三行为 x、y、转轴方向的矩阵)。x 由 x_dir 投影到横截面得到"""
    z = np.asarray(axis["dir"], float)
    if not np.linalg.norm(z):
        raise RotorError("转轴的方向不能是零向量")
    z = z / np.linalg.norm(z)
    if x_dir is None:
        x = np.eye(3)[int(np.argmin(np.abs(z)))]
    else:
        x = np.asarray(x_dir, float)
        if np.linalg.norm(np.cross(x, z)) <= 1e-6 * max(np.linalg.norm(x), 1e-30):
            raise RotorError("x 方向不能与转轴平行")
    x = x - (x @ z) * z
    x = x / np.linalg.norm(x)
    return np.asarray(axis["origin_mm"], float), np.array([x, np.cross(z, x), z])


def project(ids, X, phi, parts, chunk=20000) -> dict:
    """在振型上积分（坐标、振型已转到“z = 转轴”）。parts = [(四面体的节点号, 密度 t/mm³)]。
    M = ∫ρφi·φj，G = 2∫ρφi·∂θφj，B = ∫ρφi·Lφj，H = ∫ρLφi·Lφj；L = ∂θ − z×：周向 n 个波的振型 H = n²M"""
    n = phi.shape[2]
    out = {k: np.zeros((n, n)) for k in "MGBH"}
    harm = np.zeros((6, 9), complex)                       # Σρ r² e^{ikθ} P_l(z)：k = 0..8，l = 0..5
    z0, z1 = float(X[:, 2].min()), float(X[:, 2].max())
    for tets, rho in parts:
        rows = np.searchsorted(ids, tets)
        for s in range(0, len(rows), chunk):
            t = rows[s:s + chunk]
            x, p = X[t], phi[t]
            for l, w in _quadrature():
                sh, d = _shape(l)
                jac = np.einsum("ia,eib->eab", d, x)
                det = np.linalg.det(jac)
                grad = np.einsum("eab,ib->eia", np.linalg.inv(jac), d)
                xg = np.einsum("i,eib->eb", sh, x)
                dth = xg[:, None, 0] * grad[:, :, 1] - xg[:, None, 1] * grad[:, :, 0]
                u = np.einsum("i,eicj->ecj", sh, p)
                ut = np.einsum("ei,eicj->ecj", dth, p)
                lu = ut.copy()
                lu[:, 0] += u[:, 1]                          # −z×u = (u_y, −u_x, 0)
                lu[:, 1] -= u[:, 0]
                wt = rho * w * np.abs(det) / 6
                a, b, c = (v.reshape(-1, n) for v in (u, ut, lu))
                q = np.repeat(wt, 3)[:, None]
                out["M"] += (a * q).T @ a
                out["G"] += 2 * (a * q).T @ b
                out["B"] += (a * q).T @ c
                out["H"] += (c * q).T @ c
                r = xg[:, 0] + 1j * xg[:, 1]
                rr, e = np.abs(r) ** 2, r / np.maximum(np.abs(r), 1e-30)
                leg = np.polynomial.legendre.legvander(2 * (xg[:, 2] - z0) / max(z1 - z0, 1e-30) - 1, 5)
                harm += (leg * (wt * rr)[:, None]).T @ np.stack([e ** k for k in range(9)], 1)
    out["asym"] = float(np.abs(harm[:, 1:]).max() / abs(harm[0, 0]))
    out["skew_error"] = float(np.abs(out["G"] + out["G"].T).max() / max(np.abs(out["G"]).max(), 1e-30))
    return out


def face_motion(ids, X, phi, tris) -> tuple[np.ndarray, np.ndarray]:
    """一组面的平均运动：(6×n [平移 3、转角 3]，面中心)，都在转轴坐标系里"""
    from analysis.fea import links

    P = {int(k): X[np.searchsorted(ids, k)] for k in np.unique(tris)}
    nodes, A, info = links.side_operator(links.weights(tris, P), P, None)
    u = phi[np.searchsorted(ids, nodes)].reshape(-1, phi.shape[2])
    return A @ u, info["centroid"]


# ---------- 小模型 ----------

class Model:
    """只留周向一个波的横向振动：M、K、G、C（n×n），L 是绕轴转 90° 的算子（分正、反进动用）"""

    def __init__(self, M, K, G, C=None, L=None):
        n = len(M)
        self.M, self.G = (M + M.T) / 2, (G - G.T) / 2
        self.K, self.C = K, np.zeros((n, n)) if C is None else C
        self.L = np.zeros((n, n)) if L is None else (L - L.T) / 2

    def direction(self, q) -> float:
        """+1 = 正进动（与转动同向），−1 = 反进动，0 = 来回直线晃"""
        return float(np.real(np.vdot(q, 1j * self.L @ q)) / max(np.real(np.vdot(q, self.M @ q)), 1e-300))

    def whirl(self, om):
        """转速 om 下的 (复特征值, 振型)，按频率从低到高；过阻尼（不振动）的不列"""
        n = len(self.M)
        mi = np.linalg.inv(self.M)
        a = np.block([[np.zeros((n, n)), np.eye(n)], [-mi @ self.K, -mi @ (self.C + om * self.G)]])
        w, v = np.linalg.eig(a)
        keep = np.where(w.imag > 1e-3)[0]
        keep = keep[np.argsort(w[keep].imag)]
        return w[keep], v[:n, keep]

    def criticals(self) -> list[tuple[float, float]]:
        """涡动频率 = 转速的点：K q = Ω²(M − iG) q。不计阻尼和引起失稳的反对称交叉刚度。返回 [(rad/s, 进动方向)]"""
        import scipy.linalg as sl

        mu, v = sl.eigh(self.M - 1j * self.G, (self.K + self.K.T) / 2)
        out = [(1 / math.sqrt(m), self.direction(v[:, i])) for i, m in enumerate(mu) if m > 1e-16]
        return sorted(out)

    def response(self, om, force):
        """不平衡力 force（已含 Ω²）下的复振幅"""
        return np.linalg.solve(self.K - om ** 2 * self.M + 1j * om * (self.C + om * self.G), force)

    def growth(self, om) -> float:
        """最危险一阶的 Re(λ)/|λ|：大于 0 就越晃越大"""
        w, _ = self.whirl(om)
        return float((w.real / np.abs(w)).max()) if len(w) else -1.0


def semi_major(ux: complex, uy: complex) -> float:
    """椭圆轨迹的长半轴"""
    f, b = abs(ux + 1j * uy) / 2, abs(ux - 1j * uy) / 2
    return float(f + b)


def campbell(model: Model, om_max: float, extra_hz: float) -> tuple[np.ndarray, list[dict]]:
    """各转速下的频率；相邻转速之间按振型相似度接成线（频率会交叉，不能按大小接）"""
    from scipy.optimize import linear_sum_assignment

    speeds = np.linspace(0, om_max, N_CAMPBELL)
    lines, prev = [], None
    top = max(1.5 * om_max, 2 * math.pi * extra_hz)
    for om in speeds:
        w, v = model.whirl(om if om else 1e-6 * om_max)        # 0 转时成对的频率相同，给一点点转速把正、反进动分开
        v = v / np.sqrt(np.real(np.einsum("ij,ij->j", v.conj(), model.M @ v)))
        if prev is None:
            keep = [i for i in range(len(w)) if w[i].imag <= top] or list(range(min(2, len(w))))
            lines = [{"w": [w[i]], "d": [model.direction(v[:, i])]} for i in keep]
            prev = [v[:, i] for i in keep]
            continue
        mac = np.abs(np.array(prev).conj() @ model.M @ v)
        fr = np.array([[abs(x["w"][-1].imag - y.imag) / max(y.imag, 1e-9) for y in w] for x in lines])
        r, c = linear_sum_assignment(-(mac - fr))
        for i, j in zip(r, c):
            lines[i]["w"].append(w[j])
            lines[i]["d"].append(model.direction(v[:, j]))
            prev[i] = v[:, j]
    return speeds, lines


def threshold(model: Model, om_max: float) -> float | None:
    """失稳转速（rad/s）：从低到高第一次出现越晃越大的转速；到 om_max 都稳定返回 None"""
    grid = np.linspace(om_max * 1e-3, om_max, 201)
    lo = 0.0
    for om in grid:
        if model.growth(om) > 1e-7:
            hi = om
            if lo == 0.0:
                return 0.0 if model.growth(om_max * 1e-6) > 1e-7 else float(om)
            for _ in range(50):
                mid = (lo + hi) / 2
                lo, hi = (lo, mid) if model.growth(mid) > 1e-7 else (mid, hi)
            return float(hi)
        lo = om
    return None


# ---------- 从有限元结果装配 ----------

def assemble(m: dict, st: dict, bearings: list, n_keep: int | None = None) -> dict:
    """有限元振型 → 小模型。bearings = [{id, body, faces, k0（算振型时用的径向刚度，None = 刚性）, k 2×2 或 None, c 2×2}]"""
    o, Q = frame(st["axis"], st.get("x_dir"))
    ids = m["node_ids"]
    X = (m["xyz"] - o) @ Q.T
    phi = np.einsum("ab,nbj->naj", Q, m["phi"])
    if n_keep:
        phi = phi[:, :, :n_keep]
    n = phi.shape[2]
    raw = {b["id"]: b for b in m["rotor_raw"]}
    pj = project(ids, X, phi, [(b["tets"], b["rho"]) for b in m["rotor_raw"]])
    M, G, B, H = (pj[k].copy() for k in "MGBH")
    mm = np.zeros((n, n))                                  # 求解器里按面积分到节点上的附件质量
    for b in m["rotor_raw"]:
        for node, mass in b["masses"].items():
            u = phi[np.searchsorted(ids, node)]
            mm += mass * u.T @ u
    ortho = float(np.abs(M + mm - np.eye(n)).max())
    size = float(np.hypot(X[:, 0], X[:, 1]).max())

    def motion(body, faces, what, name):
        A, c = face_motion(ids, X, phi, np.concatenate([raw[body]["conn"][f] for f in faces]))
        if math.hypot(c[0], c[1]) > 0.02 * size:
            raise RotorError(f"{what}“{name}”的面中心离转轴 {math.hypot(c[0], c[1]):.3g} mm：要选绕转轴一整圈的面（圆柱面或端面）")
        return A, c

    Jz = np.array([[0.0, 1], [-1, 0]])                     # θx·θy − θy·θx
    for i, a in enumerate(st.get("attachments") or [], 1):
        A, _c = motion(a["body"], a["faces"], "附件", a.get("label") or i)
        off, mass = float(a.get("offset_mm") or 0), a["mass_kg"] * 1e-3
        ip, idd = (float(a.get(k) or 0) * 1e3 for k in ("polar_inertia_kg_m2", "diametral_inertia_kg_m2"))   # kg·m² → t·mm²
        U, T = A[:3].copy(), A[3:]
        U[0] += T[1] * off                                 # 质心 = 面中心 + off·z：θ × off z
        U[1] -= T[0] * off
        M += mass * U.T @ U + idd * T[:2].T @ T[:2] + ip * np.outer(T[2], T[2])
        G += ip * T[:2].T @ Jz @ T[:2]
        lu, lt = np.array([U[1], -U[0], 0 * U[0]]), np.array([T[1], -T[0], 0 * T[0]])   # 刚体盘上 L = −z×
        B += mass * U.T @ lu + idd * T[:2].T @ lt[:2]
        H += mass * lu.T @ lu + idd * lt.T @ lt
    K = np.diag((2 * math.pi * m["freqs_hz"][:n]) ** 2)
    C = np.zeros((n, n))
    seats = []
    for b in bearings:
        A, _c = motion(b["body"], b["faces"], "轴承", b["id"])
        if b["k"] is not None:
            K = K + A[:2].T @ (b["k"] - b["k0"] * np.eye(2)) @ A[:2]
        C += A[:2].T @ b["c"] @ A[:2]
        seats.append({"id": b["id"], "A": A, "b": b})
    # 周向波数：H 的特征值 ≈ n²（对 M）。只有 n = 1 会被不平衡量激起来
    import scipy.linalg as sl

    h, V = sl.eigh((H + H.T) / 2, (M + M.T) / 2)
    lat = V[:, (h > 0.5) & (h < 2.5)]
    if lat.shape[1] < 2:
        raise RotorError("所取的振型里没有轴的弯曲振型：加大振型数")
    r = lambda a: lat.T @ a @ lat
    model = Model(r(M), r(K), r(G), r(C), r(B))
    others = []
    zero = V[:, h <= 0.5]                                  # 扭转、轴向（、径向）
    if zero.shape[1]:
        w2, y = sl.eigh(zero.T @ ((K + K.T) / 2) @ zero, zero.T @ M @ zero)
        nd = X[:, 0] ** 2 + X[:, 1] ** 2
        for k in range(len(w2)):
            u = phi @ (zero @ y[:, k])
            tan = (X[:, 0] * u[:, 1] - X[:, 1] * u[:, 0]) / np.sqrt(np.maximum(nd, 1e-30))
            e = {"torsion": float((tan ** 2).sum()), "axial": float((u[:, 2] ** 2).sum())}
            others.append({"kind": max(e, key=e.get), "hz": round(math.sqrt(max(float(w2[k]), 0)) / 2 / math.pi, 4)})
    return {"model": model, "lat": lat, "others": others, "asym": pj["asym"], "skew_error": pj["skew_error"], "ortho": ortho,
            "seats": seats, "motion": motion, "phi": phi, "X": X, "Q": Q}


def lateral_rigid(m: dict, st: dict) -> bool:
    """零频振型里有没有横向的平移或倾斜（轴没被支承住）。绕轴自转、沿轴窜动是允许的"""
    R = m.get("rigid_phi")
    if R is None or not R.shape[2]:
        return False
    o, Q = frame(st["axis"], st.get("x_dir"))
    X = (m["xyz"] - o) @ Q.T
    size = float(np.ptp(X, axis=0).max())
    A = np.zeros((3 * len(X), 6))
    for c in range(3):
        A[c::3, c] = 1
    A[0::3, 4], A[0::3, 5] = X[:, 2], -X[:, 1]
    A[1::3, 3], A[1::3, 5] = -X[:, 2], X[:, 0]
    A[2::3, 3], A[2::3, 4] = X[:, 1], -X[:, 0]
    for j in range(R.shape[2]):
        u = (R[:, :, j] @ Q.T).reshape(-1)
        s = np.linalg.lstsq(A, u, rcond=None)[0]
        if max(np.abs(s[:2]).max(), np.abs(s[3:5]).max() * size) > 0.05 * np.abs(u).max():
            return True
    return False


# ---------- 整个分析步 ----------

def bearing_list(study: dict, st: dict) -> tuple[list, list]:
    """轴承连接 + 分析步里补充的参数 → (bearings, 没给刚度的轴承 id)"""
    extra = {b["connection"]: b for b in st.get("bearings") or []}
    out, rigid = [], []
    for c in study.get("connections") or []:
        if c["type"] != "bearing":
            continue
        e = extra.get(c.get("id")) or {}
        k = k0 = None
        if e.get("k_xx_n_per_mm"):
            k = np.array([[e["k_xx_n_per_mm"], e.get("k_xy_n_per_mm", 0.0)], [e.get("k_yx_n_per_mm", 0.0), e["k_yy_n_per_mm"]]], float)
            k0 = float((k[0, 0] + k[1, 1]) / 2)
        elif c.get("radial_stiffness_n_per_mm"):
            k0 = float(c["radial_stiffness_n_per_mm"])
            k = k0 * np.eye(2)
        else:
            rigid.append(c.get("id") or "")
        cc = np.array([[e.get(f"c_{i}{j}_n_s_per_mm", 0.0) for j in "xy"] for i in "xy"], float)
        out.append({"id": c.get("id") or "", "body": c["a"]["body"], "faces": list(c["a"]["faces"]), "k0": k0, "k": k, "c": cc})
    return out, rigid


def solver_input(inner: dict, study: dict, st: dict, bearings: list) -> dict:
    """求振型用的输入：轴承弹簧取两个方向的平均，附件质量按面积分到面上（投影时再换成刚性附件）"""
    k0 = {b["id"]: b["k0"] for b in bearings}
    links = []
    for lk in inner["links"]:
        lk = dict(lk)
        if lk["type"] == "bearing" and k0.get(lk.get("id") or "") is not None:
            lk["radial_stiffness_n_per_mm"] = k0[lk.get("id") or ""]
        links.append(lk)
    bodies = [dict(b, loads=list(b["loads"]), rotor_faces=sorted(
        {f for x in [*(st.get("attachments") or []), *(st.get("unbalance") or [])] if x["body"] == b["id"] for f in x["faces"]}))
        for b in inner["bodies"]]
    for a in st.get("attachments") or []:
        for b in bodies:
            if b["id"] == a["body"]:
                b["loads"].append({"type": "mass", "faces": list(a["faces"]), "mass_t": a["mass_kg"] * 1e-3})
    return dict(inner, bodies=bodies, loads=bodies[0]["loads"], links=links, rotor=True)


def critical_list(model: Model, aniso: bool, om_max: float) -> list[dict]:
    """临界转速表：范围内全部，加上范围外第一个会被激起来的（算裕量用）"""
    out = []
    for om, d in model.criticals():
        way = "forward" if d > 0.2 else "backward" if d < -0.2 else "mixed"
        ex = aniso or way != "backward"
        if om <= om_max or (ex and not any(x["excited"] and not x["in_range"] for x in out)):
            out.append({"rpm": om * RPM, "whirl": way, "excited": ex, "in_range": bool(om <= om_max)})
    return out


def margin(crit: list[dict], op: list[float] | None, need: float | None) -> dict | None:
    """工作转速离最近的（会被激起来的）临界转速多远，相对临界转速"""
    if not op:
        return None
    lo, hi = min(op), max(op)
    best = None
    for c in crit:
        if not c["excited"]:
            continue
        r = 0.0 if lo <= c["rpm"] <= hi else min(abs(lo - c["rpm"]), abs(hi - c["rpm"])) / c["rpm"]
        if best is None or r < best[0]:
            best = (r, c["rpm"])
    out = {"operating_rpm": [lo, hi], "required_ratio": need}
    if best is None:
        return {**out, "ratio": None, "nearest_rpm": None, "verdict": "unknown"}
    return {**out, "ratio": round(best[0], 6), "nearest_rpm": round(best[1], 2),
            "verdict": "unknown" if need is None else "pass" if best[0] >= need else "fail"}


def evaluate(a: dict, st: dict, bearings: list) -> dict:
    """一组振型 → 坎贝尔图、临界转速、稳定性、不平衡响应"""
    md: Model = a["model"]
    om_max = st["max_speed_rpm"] / RPM
    rest = np.sqrt(np.maximum(np.linalg.eigvals(np.linalg.solve(md.M, (md.K + md.K.T) / 2)).real, 0))
    rest = np.sort(rest)
    split = abs(rest[1] / rest[0] - 1) if len(rest) > 1 and rest[0] > 0 else 0.0
    aniso = bool(split > SPLIT_TOL or any(
        b["k"] is not None and (abs(b["k"][0, 0] - b["k"][1, 1]) > 1e-6 * b["k"][0, 0] or abs(b["k"][0, 1] + b["k"][1, 0]) > 1e-6 * b["k"][0, 0])
        for b in bearings))
    crit = critical_list(md, aniso, om_max)
    damped = bool(np.abs(md.C).max() > 0)
    crossed = bool(np.abs(md.K - md.K.T).max() > 1e-9 * np.abs(md.K).max())
    speeds, lines = campbell(md, om_max, rest[min(3, len(rest) - 1)] / 2 / math.pi)
    out = {"criticals": crit, "anisotropic": aniso, "damped": damped,
           "campbell": {"speed_rpm": [round(float(s * RPM), 3) for s in speeds], "lines": [
               {"hz": [round(float(w.imag / 2 / math.pi), 4) for w in x["w"]],
                "whirl": "forward" if np.mean(x["d"]) > 0.2 else "backward" if np.mean(x["d"]) < -0.2 else "mixed",
                **({"log_decrement": [round(float(-2 * math.pi * w.real / w.imag), 5) for w in x["w"]]} if damped or crossed else {})}
               for x in lines]},
           "other_modes": [x for x in a["others"] if x["hz"] <= 1.5 * om_max / 2 / math.pi]}
    if damped or crossed:
        t = threshold(md, om_max)
        out["stability"] = {"stable_to_max": t is None, **({"threshold_rpm": round(t * RPM, 2)} if t is not None else {})}
    if damped:                                             # 阻尼大时，无阻尼的临界转速不代表真正的峰值
        for c in crit:
            om = c["rpm"] / RPM
            w, _ = md.whirl(om)
            c["damped_shift"] = round(float(np.abs(w.imag / om - 1).min()), 5) if len(w) else 1.0
    if st.get("unbalance"):
        out["response"] = _response(a, st, crit, om_max, damped)
    for c in crit:
        c["rpm"] = round(float(c["rpm"]), 2)
    return out


def _response(a, st, crit, om_max, damped) -> dict:
    md, lat = a["model"], a["lat"]
    f0 = np.zeros(len(md.M), complex)
    places = []
    for i, u in enumerate(st["unbalance"], 1):
        A = a["motion"](u["body"], u["faces"], "不平衡量", i)[0][:2] @ lat
        me = u["unbalance_g_mm"] * 1e-6 * np.exp(1j * math.radians(float(u.get("angle_deg") or 0)))      # t·mm
        f0 += me * (A[0] - 1j * A[1])                      # 力随轴正转：x = cos(Ωt)、y = sin(Ωt)
        places.append({"where": "unbalance", "name": str(i), "A": A})
    places += [{"where": "bearing", "name": s["id"], "A": s["A"][:2] @ lat, "b": s["b"]} for s in a["seats"]]
    exc = [c["rpm"] / RPM for c in crit if c["excited"]]
    grid = set(np.linspace(om_max / 200, om_max, 200))
    for w in exc:
        grid |= {w * (1 + s * d) for s in (-1, 1) for d in (.001, .002, .005, .01, .02, .035, .05, .08, .12)}
    grid = sorted(x for x in grid if 0 < x <= om_max)

    def amp(om, A):
        q = md.response(om, f0 * om ** 2)
        return semi_major(*(A @ q)), q

    out = {"speed_rpm": [round(x * RPM, 3) for x in grid], "places": []}
    gap = lambda om: not damped and any(abs(om / w - 1) < GAP for w in exc)
    op = [x / RPM for x in st.get("operating_speed_rpm") or []]
    if damped:                                             # 真正的峰值不一定落在取样的转速上：先找到，再并进曲线
        from scipy.optimize import minimize_scalar

        for p in places:
            ys = [amp(om, p["A"])[0] for om in grid]
            j = int(np.argmax(ys))
            lo, hi = grid[max(j - 1, 0)], grid[min(j + 1, len(grid) - 1)]
            r = minimize_scalar(lambda x, A=p["A"]: -amp(x, A)[0], bounds=(lo, hi), method="bounded", options={"xatol": 1e-6 * hi})
            p["peak"] = max((float(-r.fun), float(r.x)), (ys[j], grid[j]))
        grid = sorted({*grid, *(p["peak"][1] for p in places)})
        out["speed_rpm"] = [round(x * RPM, 3) for x in grid]
    for p in places:
        ys = [None if gap(om) else amp(om, p["A"])[0] for om in grid]
        it = {"where": p["where"], "name": p["name"], "amplitude_um": [None if y is None else round(y * 1e3, 6) for y in ys]}
        if damped:
            it["peak"] = {"rpm": round(p["peak"][1] * RPM, 2), "amplitude_um": round(p["peak"][0] * 1e3, 6)}
        if op:
            it["at_operating_um"] = [None if gap(x) else round(amp(x, p["A"])[0] * 1e3, 6) for x in op]
            if p["where"] == "bearing" and p["b"]["k"] is not None:
                fs = []
                for x in op:
                    d = p["A"] @ amp(x, p["A"])[1]
                    fs.append(None if gap(x) else round(semi_major(*((p["b"]["k"] + 1j * x * p["b"]["c"]) @ d)), 6))
                it["force_at_operating_n"] = fs
        out["places"].append(it)
    return out


def compare(a: list[dict], b: list[dict], top_rpm: float) -> float | None:
    """两组临界转速（会被激起来的、同一进动方向按次序对上）的最大相对差；个数对不上返回 None"""
    worst = 0.0
    for way in ("forward", "backward", "mixed"):
        x, y = ([c["rpm"] for c in s if c["whirl"] == way and c["excited"]] for s in (a, b))
        for i, v in enumerate(x):
            if v > top_rpm and i > 0:
                continue
            if i >= len(y):
                return None
            worst = max(worst, abs(y[i] / v - 1))
    return worst


def run(inner: dict, study: dict, st: dict, solve_modes, checks: dict) -> tuple[dict, dict, dict]:
    """solve_modes(输入, 振型数) → 有限元模态结果。返回 (结果, 表面, 可信度)"""
    from analysis.fea import trust

    bearings, rigid = bearing_list(study, st)
    base = solver_input(inner, study, st, bearings)
    n = int(st.get("n_modes", 30))
    top = max([st["max_speed_rpm"], *(st.get("operating_speed_rpm") or [])])
    while True:
        m = solve_modes(base, n)
        if lateral_rigid(m, st):
            raise RotorError("转轴没有被支承住（有低于 1 Hz 的横向移动或倾斜）：至少要两个轴承，或者一端固定")
        full = assemble(m, st, bearings)
        res = evaluate(full, st, bearings)
        got = m["phi"].shape[2]
        try:
            half = evaluate(assemble(m, st, bearings, max(got // 2, 4)), {**st, "unbalance": []}, bearings)["criticals"]
            dn = compare(res["criticals"], half, top)
        except RotorError:
            dn = None
        if (dn is not None and dn <= MODES_TOL) or n >= MAX_MODES:
            break
        n = min(2 * n, MAX_MODES)
    items = [trust.mesh_quality(m["mesh_quality"])]
    items.append(trust.item("振型够不够", trust.PASS, f"用了 {got} 个振型；减半再算，临界转速最多差 {dn:.2%}", modes=got) if dn is not None and dn <= MODES_TOL else
                 trust.item("振型够不够", trust.UNKNOWN, f"用了 {got} 个振型，减半再算临界转速差超过 {MODES_TOL:.0%}：振型不够，结果不能信",
                            "把最高转速调低，或检查轴承刚度是不是比轴本身硬得多", modes=got))
    if checks.get("convergence", True):
        fine = dict(base, mesh=dict(base["mesh"], size_mm=0.7 * m["mesh_size_mm"]))
        m2 = solve_modes(fine, n)
        full2 = assemble(m2, st, bearings)
        r2 = evaluate(full2, st, bearings)
        dm = compare(r2["criticals"], res["criticals"], top)
        txt = "两层网格（{:.3g} mm、{:.3g} mm）".format(m["mesh_size_mm"], m2["mesh_size_mm"])
        items.append(trust.item("网格收敛", trust.PASS, f"{txt}的临界转速最多差 {dm:.2%}") if dm is not None and dm <= MODES_TOL else
                     trust.item("网格收敛", trust.UNKNOWN, f"{txt}的临界转速差超过 {MODES_TOL:.0%}", "把网格调细再算"))
        m, full, res = m2, full2, r2
    else:
        items.append(trust.item("网格收敛", trust.UNKNOWN, "没有做两层网格的比较，不知道网格够不够细", "打开收敛核查再算"))
    asym = full["asym"]
    items.append(trust.item("是不是回转体", trust.PASS, f"截面偏离回转体 {asym:.2%}（要 ≤ {AXI_TOL:.0%}）", asymmetry=asym) if asym <= AXI_TOL else
                 trust.item("是不是回转体", trust.UNKNOWN, f"截面偏离回转体 {asym:.1%}（要 ≤ {AXI_TOL:.0%}）：这种转子转起来刚度随转角变，这里的算法不适用",
                            "去掉不影响结果的小特征；真是方轴、曲轴、两极电机转子，这一版算不了", asymmetry=asym))
    bad = max(full["ortho"], full["skew_error"])
    items.append(trust.item("积分核对", trust.PASS, f"质量矩阵、陀螺矩阵与理论性质最多差 {bad:.2%}") if bad <= 0.02 else
                 trust.item("积分核对", trust.UNKNOWN, f"质量矩阵、陀螺矩阵与理论性质差 {bad:.1%}：网格太粗，陀螺项不准", "把网格调细再算"))
    if rigid:
        items.append(trust.item("轴承刚度", trust.UNKNOWN,
                                f"轴承 {'、'.join(rigid)} 没给径向刚度，按完全刚性算：真实的临界转速会更低", "填写轴承的径向刚度（样本或试验值）"))
    lack = [a.get("label") or str(i) for i, a in enumerate(st.get("attachments") or [], 1)
            if not a.get("polar_inertia_kg_m2") or not a.get("diametral_inertia_kg_m2")]
    if lack:
        items.append(trust.item("附件的转动惯量", trust.UNKNOWN, f"附件 {'、'.join(lack)} 没给全转动惯量，陀螺效应没有算全：临界转速可能差很多",
                                "填写绕转轴和绕横向轴的转动惯量"))
    if any(x["type"] == "mass" for x in study.get("loads") or []):
        items.append(trust.item("附加质量", trust.UNKNOWN, "载荷里的附加质量没有转动惯量，陀螺效应没有算全", "改写成转子分析里的附件，填上转动惯量"))
    if damped := damping_item(res["criticals"]):
        items.append(damped)
    tr = {"items": items, "notes": []}
    tr["verdict"] = trust.verdict(items)
    mg = margin(res["criticals"], st.get("operating_speed_rpm"), st.get("required_margin_ratio"))
    if mg:
        if tr["verdict"] != trust.PASS:                    # 计算本身不可信时，够不够远都不下结论
            mg.update(verdict="unknown")
        res["margin"] = mg
    res = {"analysis": "rotor", "nodes": m["nodes"], "elements": m["elements"], "mesh_size_mm": m["mesh_size_mm"], "modes": got,
           "max_speed_rpm": st["max_speed_rpm"], **res}
    return res, _shape_surface(m, full, res), tr


def damping_item(criticals: list[dict]) -> dict | None:
    """只看范围内、会被激起来的临界转速：有阻尼的涡动频率偏离太多，表里的临界转速就不是响应峰值的位置"""
    from analysis.fea import trust

    shift = max((c["damped_shift"] for c in criticals if c["in_range"] and c["excited"] and "damped_shift" in c), default=0)
    if shift <= DAMPED_SHIFT:
        return None
    return trust.item("阻尼的影响", trust.UNKNOWN, f"阻尼较大，有阻尼的涡动频率与表里的临界转速差 {shift:.0%}",
                      "填写不平衡量，看响应曲线的峰值在多少转")


def _shape_surface(m, a, res) -> dict:
    """表面上画第一个会被激起来的临界转速的振型（没有就画静止时第一阶）"""
    import scipy.linalg as sl

    md = a["model"]
    mu, v = sl.eigh(md.M - 1j * md.G, (md.K + md.K.T) / 2)
    want = next((c["rpm"] / RPM for c in res["criticals"] if c["excited"]), None)
    i = int(np.argmin([abs(1 / math.sqrt(x) - want) if x > 1e-16 else 1e30 for x in mu])) if want else len(mu) - 1
    q = a["lat"] @ v[:, i]
    sf = m["surface"]
    U = np.einsum("naj,j->na", a["phi"][np.searchsorted(m["node_ids"], sf["nodes"])], q)
    k = int(np.argmax(np.linalg.norm(np.abs(U), axis=1)))
    c = U[k][int(np.argmax(np.abs(U[k])))]
    U = np.real(U * np.conj(c) / abs(c)) @ a["Q"]           # 位移最大的那一刻，转回整体坐标
    U = U / max(float(np.linalg.norm(U, axis=1).max()), 1e-12)
    return {"positions": np.round(sf["positions"], 4), "triangles": sf["triangles"], "u": np.round(U, 6),
            "vm": np.round(np.linalg.norm(U, axis=1), 6)}
