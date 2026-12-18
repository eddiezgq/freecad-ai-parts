"""独立的三维 Timoshenko 框架程序（细则-F5 决定 7，线索 #7、#8）：与 CalculiX 无关，给梁算例做复核、出截面内力。

- 单元：两节点三维 Timoshenko 梁（每节点 6 个自由度；Przemieniecki 刚度矩阵，含剪切变形参数 φ = 12EI/(κGAL²)），
  节点上精确、不闭锁。CalculiX 的每个 B32R（3 节点）在这里拆成两个两节点单元，节点、载荷、支承完全相同。
- 截面：面积 A、两个惯性矩、扭转常数 J、剪切系数 κ（Cowper 1966）。J 用精确式：圆 / 管 πd⁴/32；矩形 Roark 级数近似
  （a ≥ b：J = a b³ [1/3 − 0.21 (b/a)(1 − b⁴/(12a⁴))]，误差 < 0.5 %）；箱形 Bredt 薄壁公式。
- 局部坐标：x 沿梁，y = 截面局部 1 轴（`orientation`，与 CalculiX 相同），z = x × y。
- 输出：节点位移、转角；每个单元两端的截面内力（局部坐标：N、Vy、Vz、T、My、Mz）。

纯计算：不联网、不调用 LLM、不调用求解器。单位 mm、N、MPa、N·mm。
"""

from __future__ import annotations

import math

import numpy as np


def section(sec: dict, nu: float) -> dict:
    """截面常数：A、Iy（绕局部 y = 1 轴）、Iz（绕局部 z = 2 轴）、J、κy、κz（剪切沿局部 y、z 的剪切系数）"""
    shape = sec["shape"]
    if shape == "rect":
        a, b = float(sec["width_mm"]), float(sec["height_mm"])          # a 沿局部 1（y），b 沿局部 2（z）
        A, Iy, Iz = a * b, a * b ** 3 / 12, b * a ** 3 / 12
        lo, hi = min(a, b), max(a, b)
        J = hi * lo ** 3 * (1 / 3 - 0.21 * (lo / hi) * (1 - lo ** 4 / (12 * hi ** 4)))
        k = 10 * (1 + nu) / (12 + 11 * nu)
        return {"A": A, "Iy": Iy, "Iz": Iz, "J": J, "ky": k, "kz": k}
    if shape == "circle":
        d = float(sec["diameter_mm"])
        A, I = math.pi * d ** 2 / 4, math.pi * d ** 4 / 64
        k = 6 * (1 + nu) / (7 + 6 * nu)
        return {"A": A, "Iy": I, "Iz": I, "J": 2 * I, "ky": k, "kz": k}
    if shape == "pipe":
        do = float(sec["outer_diameter_mm"])
        di = do - 2 * float(sec["wall_mm"])
        A, I = math.pi * (do ** 2 - di ** 2) / 4, math.pi * (do ** 4 - di ** 4) / 64
        m = di / do
        k = 6 * (1 + nu) * (1 + m * m) ** 2 / ((7 + 6 * nu) * (1 + m * m) ** 2 + (20 + 12 * nu) * m * m)
        return {"A": A, "Iy": I, "Iz": I, "J": 2 * I, "ky": k, "kz": k}
    if shape == "box":
        a, b, t = float(sec["width_mm"]), float(sec["height_mm"]), float(sec["wall_mm"])
        A = a * b - (a - 2 * t) * (b - 2 * t)
        Iy = (a * b ** 3 - (a - 2 * t) * (b - 2 * t) ** 3) / 12
        Iz = (b * a ** 3 - (b - 2 * t) * (a - 2 * t) ** 3) / 12
        J = 2 * t * (a - t) ** 2 * (b - t) ** 2 / (a + b - 2 * t)                 # Bredt（中线）
        return {"A": A, "Iy": Iy, "Iz": Iz, "J": J,
                "ky": 2 * t * (a - 2 * t) / A, "kz": 2 * t * (b - 2 * t) / A}   # 剪力由平行于它的两块壁承担
    raise ValueError(f"不认识的截面 {shape}")


def _local_k(L, E, G, s) -> np.ndarray:
    """局部坐标下两节点 Timoshenko 梁的 12×12 刚度矩阵（自由度次序 u, v, w, θx, θy, θz × 2 节点）"""
    A, Iy, Iz, J = s["A"], s["Iy"], s["Iz"], s["J"]
    py = 12 * E * Iz / (s["ky"] * G * A * L * L)          # 沿 y 的弯曲（v, θz）用 Iz
    pz = 12 * E * Iy / (s["kz"] * G * A * L * L)          # 沿 z 的弯曲（w, θy）用 Iy
    k = np.zeros((12, 12))
    ea, gj = E * A / L, G * J / L
    k[0, 0] = k[6, 6] = ea
    k[0, 6] = k[6, 0] = -ea
    k[3, 3] = k[9, 9] = gj
    k[3, 9] = k[9, 3] = -gj
    # v–θz 平面
    c = E * Iz / ((1 + py) * L ** 3)
    for (i, j), v in {(1, 1): 12, (1, 5): 6 * L, (1, 7): -12, (1, 11): 6 * L, (5, 5): (4 + py) * L * L, (5, 7): -6 * L,
                      (5, 11): (2 - py) * L * L, (7, 7): 12, (7, 11): -6 * L, (11, 11): (4 + py) * L * L}.items():
        k[i, j] = k[j, i] = c * v
    # w–θy 平面（符号与 v–θz 相反）
    c = E * Iy / ((1 + pz) * L ** 3)
    for (i, j), v in {(2, 2): 12, (2, 4): -6 * L, (2, 8): -12, (2, 10): -6 * L, (4, 4): (4 + pz) * L * L, (4, 8): 6 * L,
                      (4, 10): (2 - pz) * L * L, (8, 8): 12, (8, 10): 6 * L, (10, 10): (4 + pz) * L * L}.items():
        k[i, j] = k[j, i] = c * v
    return k


def _frame_axes(xa, xb, ori) -> np.ndarray:
    """→ 3×3，行是局部 x、y、z 的整体方向。y = ori 去掉沿梁分量后单位化"""
    ex = xb - xa
    ex = ex / np.linalg.norm(ex)
    y = np.asarray(ori, float) - np.dot(ori, ex) * ex
    ny = np.linalg.norm(y)
    if ny < 1e-9:
        raise ValueError("截面方向与梁轴线平行")
    ey = y / ny
    return np.array([ex, ey, np.cross(ex, ey)])


def solve(P: dict, elems: list[list[int]], sec: dict, E: float, nu: float, ori, supports, forces: dict) -> dict:
    """P：节点 → 坐标；elems：两节点单元 [a, b]；supports：[(节点集, [(自由度 1..6, 值)])]；forces：节点 → 力（3 个分量）。
    → {"u": {节点: 6 个量}, "end_forces": [(a, b, 局部轴 3×3, 12 个量：a 端、b 端的 N, Vy, Vz, T, My, Mz)]}"""
    G = E / (2 * (1 + nu))
    s = section(sec, nu)
    ids = sorted(P)
    pos = {n: i for i, n in enumerate(ids)}
    nd = 6 * len(ids)
    K = np.zeros((nd, nd))
    cache = []
    for a, b in elems:
        R3 = _frame_axes(P[a], P[b], ori)
        T = np.kron(np.eye(4), R3)
        L = float(np.linalg.norm(P[b] - P[a]))
        kl = _local_k(L, E, G, s)
        kg = T.T @ kl @ T
        dofs = [6 * pos[a] + i for i in range(6)] + [6 * pos[b] + i for i in range(6)]
        K[np.ix_(dofs, dofs)] += kg
        cache.append((a, b, R3, T, kl, dofs))
    # 只约束平动时，绕梁轴的刚体扭转没有刚度（CalculiX 展开成实体后有）：转动自由度上加极小的弹簧（主对角线最大值的 1e-12），
    # 不影响受力的解
    rot = [6 * i + d for i in range(len(ids)) for d in (3, 4, 5)]
    K[rot, rot] += 1e-12 * float(np.max(np.diag(K)))
    F = np.zeros(nd)
    for n, f in forces.items():
        F[6 * pos[n]: 6 * pos[n] + 3] += np.asarray(f, float)[:3]
    fixed: dict[int, float] = {}
    for nodes, dofs in supports:
        for n in nodes:
            for d, v in dofs:
                fixed[6 * pos[n] + d - 1] = float(v)
    free = np.array([i for i in range(nd) if i not in fixed], int)
    U = np.zeros(nd)
    for i, v in fixed.items():
        U[i] = v
    rhs = F[free] - K[np.ix_(free, list(fixed))] @ np.array(list(fixed.values())) if fixed else F[free]
    U[free] = np.linalg.solve(K[np.ix_(free, free)], rhs)
    out = []
    for a, b, R3, T, kl, dofs in cache:
        fe = kl @ (T @ U[dofs])                             # 单元给节点的力（局部）：a 端 = −截面内力，b 端 = +截面内力
        out.append((a, b, R3, np.concatenate([-fe[:6], fe[6:]])))
    return {"u": {n: U[6 * pos[n]: 6 * pos[n] + 6] for n in ids}, "end_forces": out, "section": s}
