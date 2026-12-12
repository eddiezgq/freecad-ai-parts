"""IFToMM 多体基准库（对标表 6.2）的两题，对公开参考解（wenquest-cad 细则-0.7.6 第十三节 6）。

来源：IFToMM Technical Committee for Multibody Dynamics, Library of Computational Benchmark Problems,
https://www.iftomm-multibody.org/benchmark/browse/ （只引用题目参数和参考解里的几个数）。

- Rectangular Bricard mechanism（F. González、M. González）：6 根杆、6 个转动副，过约束（按公式自由度 0，实际 1）。
  杆长 1 m、方截面 0.1 m、质量 1 kg 均布；重力 −y 9.81；从表 1 的位形静止释放，算 10 s；输出 P2 的坐标。
  参考解：L. Tagliapietra 提交的 results.txt（能量漂移 9.6e-7 J，库里最准），另一份 F. González 的与它差 < 1e-4 m。
- Double four bar mechanism（J. Cuadrado）：三根竖曲柄 + 两根横连杆，杆长 1 m、质量 1 kg 均布（细杆），
  重力 −竖直 9.81；初始各铰点 1 m/s 向右；10 s 内多次经过奇异位形（曲柄水平时）；输出点 1 的 x。
  参考解：L. Tagliapietra 的 results.txt（能量漂移 3.2e-7 J），M. Burkhardt 的与它差 < 2e-6 m。

原计划的“N 四杆”库里没有这道题、找不到公开参考解，换成同样多次过奇异位形的双四杆（细则偏差记录）。
"""

from __future__ import annotations

import math

import numpy as np

L_MM = 1000.0

# P2 = (x, y, z) m，Tagliapietra，results.txt 第 2–4 列
BRICARD_REF = {1: (0.274480821502606, -0.886709422248341, -0.462326344954931),
               2: (-0.778131913655605, -0.980351196006116, -0.197253194476456),
               5: (0.999926563674175, -0.999999997112423, -7.34334380210000e-05),
               10: (0.999731013813967, -0.999999963832946, -0.000268950009249000)}
# 点 1 的 x（m），Tagliapietra，results.txt 第 2 列
DOUBLE_FOUR_BAR_REF = {0.5: 0.695286634518431, 1: -0.195020309133050, 2: 0.0578158047047340, 5: -0.811310606894511,
                       10: 0.328458370408902}

BRICARD_P = [(0, 0, 0), (1, 0, 0), (1, -1, 0), (1, -1, 1), (0, -1, 1), (0, 0, 1)]     # × l
BRICARD_AXES = [(0, 1, 0), (0, 0, 1), (1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 0, 0)]


def _bar_inertia(d, m=1.0, l_m=1.0, r_m=0.1):
    """沿 d 的方截面均质杆对质心的惯量（kg·m²）：轴向 m r²/6，横向 m(l² + r²)/12"""
    d = np.asarray(d, float) / np.linalg.norm(d)
    ia, it = m * r_m * r_m / 6, m * (l_m * l_m + r_m * r_m) / 12
    I = it * np.eye(3) + (ia - it) * np.outer(d, d)
    return {"ixx": I[0, 0], "iyy": I[1, 1], "izz": I[2, 2], "ixy": I[0, 1], "ixz": I[0, 2], "iyz": I[1, 2]}


def bricard(output_steps=1000):
    """杆 k 从 P_k 到 P_{k+1}（k = 0…4 运动，P5 → P0 是机架）；转动副 J_k 在 P_k，轴见表 1"""
    P = [np.asarray(p, float) * L_MM for p in BRICARD_P]
    bodies, joints = [], []
    for k in range(5):
        a, b = P[k], P[k + 1]
        bodies.append({"id": f"L{k}", "mass_kg": 1.0, "cm_mm": ((a + b) / 2).tolist(), "inertia_kg_m2": _bar_inertia(b - a)})

    def link(k):
        return "ground" if k == 5 else f"L{k}"

    for k in range(6):
        joints.append({"id": f"J{k}", "type": "revolute", "body_i": link((k - 1) % 6), "body_j": link(k),
                       "point_mm": P[k].tolist(), "axis": list(BRICARD_AXES[k])})
    return {"format": "mbd-model/1", "name": "IFToMM 矩形 Bricard 机构", "gravity_mm_s2": [0, -9810.0, 0],
            "bodies": bodies, "joints": joints,
            "analysis": {"type": "dynamic", "end_time_s": 10.0, "output_steps": output_steps, "rtol": 1e-10, "atol": 1e-12}}


def double_four_bar(output_steps=1000):
    """x 向右、z 向上、转动轴 y；曲柄 C1、C2、C3 立在 x = 0、1、2 m，连杆 K1、K2 在 z = 1 m；左曲柄初速 1 rad/s（顶点 1 m/s 向右）"""
    I = 1.0 * 1.0 / 12

    def bar(i, c, horiz):
        return {"id": i, "mass_kg": 1.0, "cm_mm": c,
                "inertia_kg_m2": {"ixx": 1e-9, "iyy": I, "izz": I} if horiz else {"ixx": I, "iyy": I, "izz": 1e-9}}

    def J(i, a, b, p):
        return {"id": i, "type": "revolute", "body_i": a, "body_j": b, "point_mm": p, "axis": [0, 1, 0]}

    bodies = [bar("C1", [0, 0, 500], False), bar("C2", [1000, 0, 500], False), bar("C3", [2000, 0, 500], False),
              bar("K1", [500, 0, 1000], True), bar("K2", [1500, 0, 1000], True)]
    joints = [J("A", "ground", "C1", [0, 0, 0]), J("B", "ground", "C2", [1000, 0, 0]), J("C", "ground", "C3", [2000, 0, 0]),
              J("P1", "C1", "K1", [0, 0, 1000]), J("P2a", "K1", "C2", [1000, 0, 1000]), J("P2b", "C2", "K2", [1000, 0, 1000]),
              J("P3", "K2", "C3", [2000, 0, 1000])]
    joints[0]["initial_speed"] = math.degrees(1.0)
    return {"format": "mbd-model/1", "name": "IFToMM 双四杆机构", "gravity_mm_s2": [0, 0, -9810.0], "bodies": bodies, "joints": joints,
            "analysis": {"type": "dynamic", "end_time_s": 10.0, "output_steps": output_steps, "rtol": 1e-10, "atol": 1e-12}}


def body_point(result, model, bid, p0_mm, k):
    """构件 bid 上装配时位于 p0 的点在第 k 帧的位置（mm）"""
    b = result["bodies"][bid]
    c = np.asarray(b["cm_mm"][k])
    e0, e1, e2, e3 = b["euler_parameters"][k]
    A = 2 * np.array([[e0 * e0 + e1 * e1 - .5, e1 * e2 - e0 * e3, e1 * e3 + e0 * e2],
                      [e1 * e2 + e0 * e3, e0 * e0 + e2 * e2 - .5, e2 * e3 - e0 * e1],
                      [e1 * e3 - e0 * e2, e2 * e3 + e0 * e1, e0 * e0 + e3 * e3 - .5]])
    c0 = np.asarray(next(x for x in model["bodies"] if x["id"] == bid)["cm_mm"])
    return c + A @ (np.asarray(p0_mm, float) - c0)


def _frame(result, t):
    ts = np.asarray(result["times_s"])
    return int(np.argmin(np.abs(ts - t)))


def bricard_compare(result, model):
    """P2（杆 L1 的末端）各时刻与参考解之差（m）"""
    out = {}
    for t, ref in BRICARD_REF.items():
        p = body_point(result, model, "L1", np.asarray(BRICARD_P[2]) * L_MM, _frame(result, t)) / 1000
        out[t] = {"got": p.tolist(), "ref": list(ref), "err_m": float(np.max(np.abs(p - np.asarray(ref))))}
    return out


def double_four_bar_compare(result, model):
    """点 1（左曲柄顶端）x 各时刻与参考解之差（m）"""
    out = {}
    for t, ref in DOUBLE_FOUR_BAR_REF.items():
        x = body_point(result, model, "C1", [0, 0, 1000], _frame(result, t))[0] / 1000
        out[t] = {"got": float(x), "ref": ref, "err_m": abs(float(x) - ref)}
    return out
