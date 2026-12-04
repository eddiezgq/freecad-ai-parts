"""基准题：Andrews 挤压机构（Andrews' squeezing mechanism）——平面 7 构件、10 个转动副、1 根弹簧、恒定驱动力矩，无重力。

来源：Hairer & Wanner《Solving Ordinary Differential Equations II》VII.7 节（原始模型 Schiehlen 1990 / Giles 1978），
参数与 t = 0.03 s 的参考解取自 Bari 大学“IVP 求解器测试集”（Test Set for IVP Solvers, Mazzia & Magherini,
https://archimede.uniba.it/~testset/report/andrews.pdf ，PSIDE、atol = rtol = 1e-14 在 Cray C90 上算出，16 位有效数字）。

测试集用 7 个平面角（β, Θ, γ, Φ, δ, Ω, ε，其中 Θ、Φ、Ω 是相对角）写成指标 3 的 DAE；这里把同一个机构写成问渠 CAD 的
三维多体模型（mbd-model/1：7 个刚体在 z = 0 平面，转动副绕 z 轴），用问渠 CAD 的求解器算，再从各构件的欧拉参数还原出这 7 个角
与参考解逐项比。质心方向：参考模型里只用到构件 1、3、5、7 质心到各自固定铰的距离（无重力时方向不影响运动），这里按距离取。
"""

from __future__ import annotations

import math

import numpy as np

# 测试集参数（SI 单位）
P = {"m1": .04325, "m2": .00365, "m3": .02373, "m4": .00706, "m5": .07050, "m6": .00706, "m7": .05498,
     "xa": -.06934, "ya": -.00227, "xb": -0.03635, "yb": .03273, "xc": .014, "yc": .072, "c0": 4530,
     "i1": 2.194e-6, "i2": 4.410e-7, "i3": 5.255e-6, "i4": 5.667e-7, "i5": 1.169e-5, "i6": 5.667e-7,
     "i7": 1.912e-5, "d": 28e-3, "da": 115e-4, "e": 2e-2, "ea": 1421e-5, "rr": 7e-3, "ra": 92e-5,
     "l0": 7785e-5, "ss": 35e-3, "sa": 1874e-5, "sb": 1043e-5, "sc": 18e-3, "sd": 2e-2, "ta": 2308e-5,
     "tb": 916e-5, "u": 4e-2, "ua": 1228e-5, "ub": 449e-5, "zf": 2e-2, "zt": 4e-2, "fa": 1421e-5,
     "mom": 33e-3}

Q0 = (-0.0617138900142764496358948458001, 0.0, 0.455279819163070380255912382449, 0.222668390165885884674473185609,
      0.487364979543842550225598953530, -0.222668390165885884674473185609, 1.23054744454982119249735015568)

# 参考解 t = 0.03 s（测试集表 II.13.2）
REF_T = 0.03
REF_Q = (0.1581077119629904e2, -0.1575637105984298e2, 0.4082224013073101e-1, -0.5347301163226948,
         0.5244099658805304, 0.5347301163226948, 0.1048080741042263e1)
NAMES = ("β", "Θ", "γ", "Φ", "δ", "Ω", "ε")


def _u(a):
    return np.array([math.cos(a), math.sin(a)])


def _n(a):                                  # (sin a, −cos a)
    return np.array([math.sin(a), -math.cos(a)])


def geometry(q=Q0):
    """t = 0 各点、质心（m）与各构件绝对角"""
    p = P
    be, th, ga, ph, de, om, ep = q
    O = np.zeros(2)
    Pp = p["rr"] * _u(be)
    E = Pp - p["d"] * _u(be + th)
    B, A, C = np.array([p["xb"], p["yb"]]), np.array([p["xa"], p["ya"]]), np.array([p["xc"], p["yc"]])
    Z = A + p["zt"] * _u(de)
    W = A + p["u"] * _n(ep)
    D = B + p["sd"] * _u(ga) + p["sc"] * _n(ga)
    cm = {
        "b1": O + p["ra"] * _u(be),
        "b2": Pp - p["da"] * _u(be + th),
        "b3": B + math.hypot(p["sa"], p["sb"]) * _u(ga),
        "b4": Z + (p["e"] - p["ea"]) * _n(ph + de),
        "b5": A + math.hypot(p["ta"], p["tb"]) * _u(de),
        "b6": W + (p["zf"] - p["fa"]) * _u(om + ep),
        "b7": A + math.hypot(p["ua"], p["ub"]) * _u(ep),
    }
    angles = {"b1": be, "b2": be + th, "b3": ga, "b4": ph + de, "b5": de, "b6": om + ep, "b7": ep}
    pts = {"O": O, "P": Pp, "E": E, "A": A, "B": B, "C": C, "D": D, "Z": Z, "W": W}
    return pts, cm, angles


def closure(q=Q0):
    """三个闭环在起始角上的残差（m）：E 点从三条支路算出来应重合"""
    p = P
    pts, _cm, _a = geometry(q)
    _be, _th, ga, ph, de, om, ep = q
    E = pts["E"]
    e3 = pts["B"] + p["ss"] * _n(ga)
    e4 = pts["Z"] + p["e"] * _n(ph + de)
    e6 = pts["W"] + p["zf"] * _u(om + ep)
    return max(float(np.abs(E - x).max()) for x in (e3, e4, e6))


def model(end_time_s=REF_T, output_steps=3000, integrator=None, rtol=None, atol=None):
    """mbd-model/1 实例（mm、kg、kg·m²、N/mm）"""
    p = P
    pts, cm, _ang = geometry()

    def mm(v):
        return [float(v[0] * 1000), float(v[1] * 1000), 0.0]

    bodies = []
    for k in range(1, 8):
        izz = p[f"i{k}"]
        bodies.append({"id": f"b{k}", "mass_kg": p[f"m{k}"], "cm_mm": mm(cm[f"b{k}"]),
                       "inertia_kg_m2": {"ixx": izz, "iyy": izz, "izz": izz}})
    z = [0, 0, 1]
    joints = [
        {"id": "O", "type": "revolute", "body_i": "ground", "body_j": "b1", "point_mm": mm(pts["O"]), "axis": z},
        {"id": "P", "type": "revolute", "body_i": "b1", "body_j": "b2", "point_mm": mm(pts["P"]), "axis": z},
        {"id": "E3", "type": "revolute", "body_i": "b2", "body_j": "b3", "point_mm": mm(pts["E"]), "axis": z},
        {"id": "E4", "type": "revolute", "body_i": "b2", "body_j": "b4", "point_mm": mm(pts["E"]), "axis": z},
        {"id": "E6", "type": "revolute", "body_i": "b2", "body_j": "b6", "point_mm": mm(pts["E"]), "axis": z},
        {"id": "B", "type": "revolute", "body_i": "ground", "body_j": "b3", "point_mm": mm(pts["B"]), "axis": z},
        {"id": "A5", "type": "revolute", "body_i": "ground", "body_j": "b5", "point_mm": mm(pts["A"]), "axis": z},
        {"id": "Z", "type": "revolute", "body_i": "b5", "body_j": "b4", "point_mm": mm(pts["Z"]), "axis": z},
        {"id": "A7", "type": "revolute", "body_i": "ground", "body_j": "b7", "point_mm": mm(pts["A"]), "axis": z},
        {"id": "W", "type": "revolute", "body_i": "b7", "body_j": "b6", "point_mm": mm(pts["W"]), "axis": z},
    ]
    forces = [
        {"id": "mom", "type": "torque", "body": "b1", "tz_n_m": str(p["mom"])},
        {"id": "spring", "type": "spring_damper", "body_i": "ground", "point_i_mm": mm(pts["C"]),
         "body_j": "b3", "point_j_mm": mm(pts["D"]), "stiffness_n_per_mm": p["c0"] / 1000,
         "damping_n_s_per_mm": 0, "free_length_mm": p["l0"] * 1000},
    ]
    an = {"type": "dynamic", "end_time_s": end_time_s, "output_steps": output_steps}
    if integrator:
        an["integrator"] = integrator
    if rtol:
        an["rtol"] = rtol
        an["atol"] = atol if atol is not None else rtol * 1e-2
    return {"format": "mbd-model/1", "name": "Andrews 挤压机构（IVP 测试集基准）", "bodies": bodies, "joints": joints,
            "forces": forces, "analysis": an}


def angles(result):
    """求解结果 → 7 个测试集角（rad，展开成连续），形状 (输出点数, 7)"""
    _pts, _cm, a0 = geometry()
    absang = {}
    for k in range(1, 8):
        ep = np.asarray(result["bodies"][f"b{k}"]["euler_parameters"])
        rot = np.unwrap(2 * np.arctan2(ep[:, 3], ep[:, 0]))          # 绕 z 的转角
        absang[k] = a0[f"b{k}"] + rot - rot[0]
    be, b2, ga, b4, de, b6, ep_ = (absang[k] for k in range(1, 8))
    return np.column_stack([be, b2 - be, ga, b4 - de, de, b6 - ep_, ep_])


def compare(result):
    """t = 0.03 s 七个角与参考解之差（rad）"""
    t = np.asarray(result["times_s"])
    k = int(np.argmin(np.abs(t - REF_T)))
    got = angles(result)[k]
    return [{"name": n, "ref": r, "got": float(g), "err": float(g - r)} for n, r, g in zip(NAMES, REF_Q, got, strict=True)]
