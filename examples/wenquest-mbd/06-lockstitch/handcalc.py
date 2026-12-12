"""平缝机 WQ-LS 整机算例的手算（与求解器无关的独立计算；wenquest-cad docs/细则-0.7.6.md 第十五节）。

只用 numpy：曲柄滑块、挑线四连杆按几何闭合式求位置，对主轴转角数值求导得速度、加速度，牛顿—欧拉逐个零件求铰点力。
零件的质量、质心、惯量由调用者从三维模型算好传进来（FreeCAD 形体的体积 × 密度、质心、惯性矩阵）。

坐标同 lockstitch-case.json：mm、y 向上、x 沿上轴、z 指向操作者；主轴绕 +x 转 θ（θ = 0 针杆上止点）。
平面量写成 (y, z) 两分量；绕 x 的力矩 M = y·Fz − z·Fy。
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
CASE = json.loads((HERE / "lockstitch-case.json").read_text(encoding="utf-8"))
DEG = math.pi / 180


def rot(v, th):
    """(y, z) 绕 +x 转 th（rad）：y→z 为正"""
    c, s = math.cos(th), math.sin(th)
    return np.array([c * v[0] - s * v[1], s * v[0] + c * v[1]])


def cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


def xN(th, r=None, l=None):
    """针杆从上止点下降的距离（mm），曲柄滑块闭合式（《缝纫机设计与制造》第 3 章）"""
    r = CASE["RN"] if r is None else r
    l = CASE["LN"] if l is None else l
    lam = r / l
    return r * (1 - math.cos(th)) - l * (1 - math.sqrt(1 - (lam * math.sin(th)) ** 2))


def needle_va(th, n_rpm):
    """针杆速度（m/s）、加速度（m/s²）解析式（同书 V、A 式，向下为正）"""
    r, l = CASE["RN"], CASE["LN"]
    w, la = n_rpm * math.pi / 30, r / l
    S = math.sqrt(1 - la * la * math.sin(th) ** 2)
    v = w * r * math.sin(th) * (1 - la * math.cos(th) / S) / 1000
    a = w * w * r * (math.cos(th) - la * (math.cos(2 * th) + la * la * math.sin(th) ** 4) / S ** 3) / 1000
    return v, a


def link_pose(f_deg):
    """挑线四连杆（同 lockstitch-kit.js takeup.linkPose）：返回 P、M、E、Q 的 (z, y)，原点在上轴中心"""
    lk = CASE["LK"]
    q = (f_deg + lk["d"]) * DEG
    P = (-lk["r"] * math.sin(q), -lk["r"] * math.cos(q))
    Q = (lk["Qz"], lk["Qy"])
    dz, dy = Q[0] - P[0], Q[1] - P[1]
    D = math.hypot(dz, dy)
    t = (lk["a"] ** 2 - lk["b"] ** 2 + D * D) / (2 * D)
    h = math.sqrt(lk["a"] ** 2 - t * t)
    mz, my = P[0] + t * dz / D, P[1] + t * dy / D
    M = (mz - h * dy / D, my + h * dz / D)
    uz, uy = (M[0] - P[0]) / lk["a"], (M[1] - P[1]) / lk["a"]
    ca, sa = math.cos(lk["al"] * DEG), math.sin(lk["al"] * DEG)
    E = (P[0] + lk["c"] * (uz * ca - uy * sa), P[1] + lk["c"] * (uz * sa + uy * ca))
    return P, M, E, Q


# 挑线机构的过线点（同 lockstitch-kit.js takeup.AC、B，u = 0），(z, y)，原点在上轴中心
GUIDE_A, GUIDE_B = (122.2, -45.7), (66.4, -117.7)


def supply(f_deg_list):
    """供线量 S(φ) = max(Lp) − Lp，Lp = |EA| + |EB|（同 takeup.compute 的 link 模式）"""
    Lp = []
    for f in f_deg_list:
        E = link_pose(f)[2]
        Lp.append(math.hypot(E[0] - GUIDE_A[0], E[1] - GUIDE_A[1]) + math.hypot(E[0] - GUIDE_B[0], E[1] - GUIDE_B[1]))
    Lp = np.asarray(Lp)
    return Lp.max() - Lp


def phc0():
    """钩线时刻：针过下止点后回升 2 mm 的主轴转角（同 needle.PHC0）"""
    a, b = 181.0, 240.0
    for _ in range(60):
        m = (a + b) / 2
        rise = xN(math.pi) - xN(m * DEG)
        a, b = (m, b) if rise < 2 else (a, m)
    return (a + b) / 2


class Mechanism:
    """上轴、针杆连杆、针杆、挑线杆、挑线连杆的平面运动与铰点力。

    mp：{零件名: {"m": kg, "cm": [x, y, z] mm（θ = 0 的位置）, "Ixx": kg·m²（过质心、绕 x）}}，零件名同 STEP 文件名。"""

    def __init__(self, mp):
        self.mp = mp
        pts = CASE["points"]
        self.O = np.array(pts["upper_axis"][1:3], float)             # 上轴中心 (y, z)
        self.U0 = np.array(pts["crank_pin"][1:3], float)
        self.L0 = np.array(pts["rod_lower_pin"][1:3], float)
        self.P0 = np.array(pts["tk_crank_pin"][1:3], float)
        self.M0 = np.array(pts["tk_M"][1:3], float)
        self.Q = np.array(pts["tk_Q"][1:3], float)
        yz = lambda k: np.array(mp[k]["cm"][1:3], float)              # noqa: E731
        self.g_shaft = yz("UpperShaft") - self.O
        self.g_rod = self._local(yz("NeedleRod"), self.U0, self.L0)
        self.g_bar = yz("NeedleBar") - self.L0
        self.g_lev = self._local(yz("TakeupLever"), self.P0, self.M0)
        self.g_lnk = self._local(yz("TakeupLink"), self.Q, self.M0)

    @staticmethod
    def _local(g, a, b):
        """g 在以 a 为原点、a→b 为第一轴的平面坐标系里的坐标"""
        u = (b - a) / np.linalg.norm(b - a)
        n = np.array([-u[1], u[0]])
        d = g - a
        return np.array([d @ u, d @ n])

    @staticmethod
    def _world(loc, a, b):
        u = (b - a) / np.linalg.norm(b - a)
        n = np.array([-u[1], u[0]])
        return a + loc[0] * u + loc[1] * n

    def pose(self, th):
        """θ（rad）时各零件质心 (y, z) 与转角（rad，绕 x）；以及铰点"""
        O = self.O
        U = O + rot(self.U0 - O, th)
        L = np.array([self.L0[0] - xN(th), self.L0[1]])
        f = math.degrees(th)
        P_zy, M_zy, E_zy, _ = link_pose(f)
        P = O + np.array([P_zy[1], P_zy[0]])
        M = O + np.array([M_zy[1], M_zy[0]])
        E = O + np.array([E_zy[1], E_zy[0]])
        ang = lambda a, b: math.atan2(b[1] - a[1], b[0] - a[0])       # noqa: E731
        return {
            "UpperShaft": (O + rot(self.g_shaft, th), th),
            "NeedleRod": (self._world(self.g_rod, U, L), ang(U, L)),
            "NeedleBar": (L + self.g_bar, 0.0),
            "TakeupLever": (self._world(self.g_lev, P, M), ang(P, M)),
            "TakeupLink": (self._world(self.g_lnk, self.Q, M), ang(self.Q, M)),
            "pins": {"U": U, "L": L, "P": P, "M": M, "E": E},
        }

    def kin(self, th, h=1e-3):
        """位置、对 θ 的一阶、二阶导（四阶中心差分）"""
        ps = [self.pose(th + k * h) for k in (-2, -1, 0, 1, 2)]
        out = {}
        for k in ("UpperShaft", "NeedleRod", "NeedleBar", "TakeupLever", "TakeupLink"):
            x = [np.array([*p[k][0], p[k][1]]) for p in ps]
            un = np.unwrap([xi[2] for xi in x])
            for i in range(5):
                x[i][2] = un[i]
            d1 = (x[0] - 8 * x[1] + 8 * x[3] - x[4]) / (12 * h)
            d2 = (-x[0] + 16 * x[1] - 30 * x[2] + 16 * x[3] - x[4]) / (12 * h * h)
            out[k] = (x[2], d1, d2)
        out["pins"] = ps[2]["pins"]
        return out

    def ke(self, th, w):
        """动能（J），主轴角速度 w（rad/s）"""
        k = self.kin(th)
        e = 0.0
        for n in ("UpperShaft", "NeedleRod", "NeedleBar", "TakeupLever", "TakeupLink"):
            _, d1, _ = k[n]
            v = d1[:2] * w / 1000
            e += 0.5 * self.mp[n]["m"] * (v @ v) + 0.5 * self.mp[n]["Ixx"] * (d1[2] * w) ** 2
        return e

    def drive_torque(self, th, w, alpha=0.0, h=1e-4):
        """驱动转矩（N·m）：功率平衡 T·ω = dE/dt；恒速时 T = dE/dθ，有角加速度时加 J_eq(θ)·α（J_eq = 2E/ω²）"""
        dE = (-self.ke(th + 2 * h, w) + 8 * self.ke(th + h, w) - 8 * self.ke(th - h, w) + self.ke(th - 2 * h, w)) / (12 * h)
        return dE + 2 * self.ke(th, w) / w ** 2 * alpha

    def forces(self, th, w, alpha=0.0):
        """各零件惯性加速度下的铰点力（N，(y, z)），返回作用在上轴上的力：
        F_U（连杆给曲柄销）、F_P（挑线杆给挑线曲柄销），以及上轴自身的 m·a；R = 机架给上轴的总力。"""
        k = self.kin(th)
        acc = {}
        for n in ("UpperShaft", "NeedleRod", "NeedleBar", "TakeupLever", "TakeupLink"):
            x, d1, d2 = k[n]
            a = (d2 * w * w + d1 * alpha)                          # mm/s², rad/s²
            acc[n] = (x[:2], a[:2] / 1000, a[2])
        pins = k["pins"]
        mp = self.mp
        # 针杆：只沿 y；连杆给针杆的 y 向力 = m·a_y
        Fb_y = mp["NeedleBar"]["m"] * acc["NeedleBar"][1][0]
        # 连杆：曲柄给连杆 Fu（未知 2），针杆给连杆 −Fb（Fb_z 未知）
        G, aG, al = acc["NeedleRod"]
        m, I = mp["NeedleRod"]["m"], mp["NeedleRod"]["Ixx"]
        rU, rL = (pins["U"] - G) / 1000, (pins["L"] - G) / 1000
        # 未知 x = [Fu_y, Fu_z, Fb_z]
        A = np.array([[1, 0, 0], [0, 1, -1], [-rU[1], rU[0], -rL[0]]])   # rL × (−Fb) = −rL_y·Fb_z + rL_z·Fb_y
        b = np.array([m * aG[0] + Fb_y, m * aG[1], I * al - rL[1] * Fb_y])
        Fu_y, Fu_z, Fb_z = np.linalg.solve(A, b)
        Fu = np.array([Fu_y, Fu_z])
        # 四连杆：杆（挑线杆）P、M；连杆（摇杆）M、Q。未知 [Fp_y, Fp_z, Fm_y, Fm_z, Fq_y, Fq_z]
        G1, a1, al1 = acc["TakeupLever"]
        G2, a2, al2 = acc["TakeupLink"]
        m1, I1 = mp["TakeupLever"]["m"], mp["TakeupLever"]["Ixx"]
        m2, I2 = mp["TakeupLink"]["m"], mp["TakeupLink"]["Ixx"]
        rP, rM1 = (pins["P"] - G1) / 1000, (pins["M"] - G1) / 1000
        rM2, rQ = (pins["M"] - G2) / 1000, (self.Q - G2) / 1000
        A = np.zeros((6, 6))
        b = np.zeros(6)
        # 挑线杆：Fp + Fm = m1 a1；rP×Fp + rM1×Fm = I1 al1（Fm 为挑线连杆给挑线杆的力）
        A[0, [0, 2]] = 1
        A[1, [1, 3]] = 1
        A[2, :4] = [-rP[1], rP[0], -rM1[1], rM1[0]]
        b[:3] = [m1 * a1[0], m1 * a1[1], I1 * al1]
        # 挑线连杆：−Fm + Fq = m2 a2；rM2×(−Fm) + rQ×Fq = I2 al2
        A[3, [2, 4]] = [-1, 1]
        A[4, [3, 5]] = [-1, 1]
        A[5, 2:] = [rM2[1], -rM2[0], -rQ[1], rQ[0]]
        b[3:] = [m2 * a2[0], m2 * a2[1], I2 * al2]
        Fp_y, Fp_z, *_ = np.linalg.solve(A, b)
        Fp = np.array([Fp_y, Fp_z])
        ms = mp["UpperShaft"]["m"] * acc["UpperShaft"][1]
        # 上轴：R − Fu − Fp = m_s a_s（曲柄销上受连杆的反作用 −Fu，挑线曲柄销受 −Fp）
        R = ms + Fu + Fp
        return {"F_U": Fu, "F_P": Fp, "m_a_shaft": ms, "R": R, "Fb_y": Fb_y, "Fb_z": Fb_z}

    def bearing_split(self, th, w, x_front, x_rear, alpha=0.0, extra=()):
        """两个轴承（铰支、轴线方向不受力矩）的径向力 (y, z)：上轴受的力按 x 位置做静力分解。
        extra：另加在上轴上的力 [(x, (Fy, Fz)), ...]（如皮带两边拉力之和）。返回 (前轴承, 后轴承) 机架给轴的力。"""
        f = self.forces(th, w, alpha)
        xs = CASE["XN"], CASE["X_TK"], self.mp["UpperShaft"]["cm"][0]
        applied = [(xs[0], -f["F_U"]), (xs[1], -f["F_P"]), (xs[2], -f["m_a_shaft"]), *[(x, np.asarray(F)) for x, F in extra]]
        S = sum(F for _, F in applied)
        Mf = sum((x - x_front) * F for x, F in applied)
        # 上轴自身的惯性力偶（动不平衡）：绕 x 转时 dH/dt 的 y、z 分量 C = I·α + ω × (I·ω)，惯性积随轴转动；
        # 力偶 (C_y, C_z) 在“Σ(x − x_f)·F”的写法里等价于 (C_z, −C_y)（mm·N，C 换成 N·mm）
        I3 = self.mp["UpperShaft"].get("I3")
        if I3 is not None:
            Iyx, Izx = rot(np.array([I3[1][0], I3[2][0]]), th)
            Cy = alpha * Iyx - w * w * Izx
            Cz = alpha * Izx + w * w * Iyx
            Mf = Mf - 1000.0 * np.array([Cz, -Cy])
        Rr = -Mf / (x_rear - x_front)
        Rf = -S - Rr
        return Rf, Rr


def l10(C_n, P_n, p=3.0):
    """ISO 281 基本额定寿命（转）"""
    return (C_n / P_n) ** p * 1e6


def l10_variable(C_n, P_list, p=3.0):
    """恒速变载荷：当量载荷 P_m = (mean Pᵖ)^(1/p)"""
    P = np.asarray(P_list, float)
    Pm = float(np.mean(P ** p) ** (1 / p))
    return Pm, l10(C_n, Pm, p)


def beam_freqs(segs, masses, supports, E=2.1e11, rho=7850.0, n_el=200, k_support=None):
    """梁单元法求一阶几个弯曲固有频率（Hz）：segs = [(x0, x1, d)] mm；masses = [(x, m kg, Ip kg·m² 绕直径)]；
    supports = [x] mm（铰支；k_support 给值时按弹簧 N/m）。同《机械设计》33.7 节的做法。"""
    x0, x1 = min(s[0] for s in segs), max(s[1] for s in segs)
    xs = np.linspace(x0, x1, n_el + 1)
    for s in supports:
        xs = np.sort(np.append(xs, s))
    for x, *_ in masses:
        xs = np.sort(np.append(xs, x))
    xs = np.unique(np.round(xs, 9))
    n = len(xs)
    K = np.zeros((2 * n, 2 * n))
    Mm = np.zeros((2 * n, 2 * n))
    for e in range(n - 1):
        xm = (xs[e] + xs[e + 1]) / 2
        d = next(s[2] for s in segs if s[0] <= xm <= s[1]) / 1000
        L = (xs[e + 1] - xs[e]) / 1000
        A, I = math.pi * d * d / 4, math.pi * d ** 4 / 64
        k = E * I / L ** 3 * np.array([[12, 6 * L, -12, 6 * L], [6 * L, 4 * L * L, -6 * L, 2 * L * L],
                                       [-12, -6 * L, 12, -6 * L], [6 * L, 2 * L * L, -6 * L, 4 * L * L]])
        m = rho * A * L / 420 * np.array([[156, 22 * L, 54, -13 * L], [22 * L, 4 * L * L, 13 * L, -3 * L * L],
                                          [54, 13 * L, 156, -22 * L], [-13 * L, -3 * L * L, -22 * L, 4 * L * L]])
        idx = [2 * e, 2 * e + 1, 2 * e + 2, 2 * e + 3]
        K[np.ix_(idx, idx)] += k
        Mm[np.ix_(idx, idx)] += m
    for x, m, Ip in masses:
        i = int(np.argmin(np.abs(xs - x)))
        Mm[2 * i, 2 * i] += m
        Mm[2 * i + 1, 2 * i + 1] += Ip
    fixed = []
    for s in supports:
        i = int(np.argmin(np.abs(xs - s)))
        if k_support is None:
            fixed.append(2 * i)
        else:
            K[2 * i, 2 * i] += k_support
    free = [i for i in range(2 * n) if i not in fixed]
    from numpy.linalg import eigh

    Lc = np.linalg.cholesky(Mm[np.ix_(free, free)])
    Li = np.linalg.inv(Lc)
    lam = eigh(Li @ K[np.ix_(free, free)] @ Li.T)[0]
    return np.sqrt(np.clip(lam, 0, None)) / (2 * math.pi)


class Beam:
    """梁单元（欧拉—伯努利，一个弯曲平面）：节点 xs（mm），每段 EI（N·m²）、质量 m（kg）、绕直径的转动惯量 Ip（kg·m²，
    集中到两端节点）。supports = [(x, "pin" | "clamp")]。上轴切成薄片、每片的质量和截面惯性矩由三维模型算（《机械设计》33.7 节的梁单元法）"""

    def __init__(self, xs, EI, m, Ip, supports):
        self.xs = np.asarray(xs, float)
        self._EI = list(EI)
        n = len(self.xs)
        K = np.zeros((2 * n, 2 * n))
        M = np.zeros((2 * n, 2 * n))
        for e in range(n - 1):
            L = (self.xs[e + 1] - self.xs[e]) / 1000
            k = EI[e] / L ** 3 * np.array([[12, 6 * L, -12, 6 * L], [6 * L, 4 * L * L, -6 * L, 2 * L * L],
                                           [-12, -6 * L, 12, -6 * L], [6 * L, 2 * L * L, -6 * L, 4 * L * L]])
            mc = m[e] / 420 * np.array([[156, 22 * L, 54, -13 * L], [22 * L, 4 * L * L, 13 * L, -3 * L * L],
                                        [54, 13 * L, 156, -22 * L], [-13 * L, -3 * L * L, -22 * L, 4 * L * L]])
            idx = [2 * e, 2 * e + 1, 2 * e + 2, 2 * e + 3]
            K[np.ix_(idx, idx)] += k
            M[np.ix_(idx, idx)] += mc
            M[2 * e + 1, 2 * e + 1] += Ip[e] / 2
            M[2 * e + 3, 2 * e + 3] += Ip[e] / 2
        fixed = []
        for x, kind in supports:
            i = int(np.argmin(np.abs(self.xs - x)))
            fixed.append(2 * i)
            if kind == "clamp":
                fixed.append(2 * i + 1)
        self.free = [i for i in range(2 * n) if i not in fixed]
        self.K, self.M = K, M

    def freqs(self, k=4):
        f = self.free
        Lc = np.linalg.cholesky(self.M[np.ix_(f, f)])
        Li = np.linalg.inv(Lc)
        lam = np.linalg.eigvalsh(Li @ self.K[np.ix_(f, f)] @ Li.T)
        return (np.sqrt(np.clip(lam, 0, None)) / (2 * math.pi))[:k]

    def static(self, loads):
        """loads = [(x mm, F N)] 横向力；返回节点挠度 w（mm）和各段中点弯矩（N·m）"""
        n = len(self.xs)
        F = np.zeros(2 * n)
        for x, P in loads:
            F[2 * int(np.argmin(np.abs(self.xs - x)))] += P
        u = np.zeros(2 * n)
        f = self.free
        u[f] = np.linalg.solve(self.K[np.ix_(f, f)], F[f])
        w = u[0::2] * 1000
        Mmid = []
        for e in range(n - 1):
            L = (self.xs[e + 1] - self.xs[e]) / 1000
            ue = u[2 * e:2 * e + 4]
            # 中点曲率 = B(ξ = ½) · ue，B = [0, −1/L, 0, 1/L]（三次形函数二阶导在中点）
            kappa = (ue[3] - ue[1]) / L
            Mmid.append(self.EI_of(e) * kappa)
        return w, np.asarray(Mmid)

    def EI_of(self, e):
        return self._EI[e]
