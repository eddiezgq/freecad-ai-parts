"""基准题：IFToMM 多体基准库的曲柄滑块（slider-crank with singular positions）——曲柄、连杆一样长，每转经过两次奇异位形。

题目（IFToMM Multibody Benchmark Library；参数见 Cagliari 大学 MUBO 论文表 1 第 1 种情况，
https://iris.unica.it/bitstream/11584/365985/5/MUBO_Revision_2_Main_with_Cover_corrected.pdf ）：
L1 = L2 = 1 m，m1 = m2 = 1 kg，I_G = 1/12 kg·m²，滑块质量 0，重力 9.81 m/s² 沿 −y，θ₀ = π/4，滑块初速 ẋ_Q = −4 m/s，算 10 s，保守系统。

参考解：同一机构的单自由度拉格朗日方程（曲柄角 θ，滑块 x_Q = 2 cos θ，连杆角 = −θ）：
    M(θ) θ̈ + ½ M′(θ) θ̇² + g cos θ = 0，M(θ) = 2/3 + 2 sin²θ，
用 DOP853、rtol = atol = 1e-13 积分（MUBO 论文也是用单自由度方程核对参考解）。机械能 E = ½ M θ̇² + g sin θ 守恒。

问渠 CAD 模型：两个刚体在 z = 0 平面，两个转动副（z 轴），连杆端点 Q 用“点在直线上”（x 轴）——滑块无质量，所以不建滑块。
θ = π/2 时 Q 与 O 重合、连杆盖在曲柄上：约束雅可比降秩（奇异位形），解在这里可能拐到另一条支路（连杆绕 O 转、Q 不动），
这正是这道题要考的：能不能稳定地穿过奇异位形、留在原来的支路上。
"""

from __future__ import annotations

import math

import numpy as np
from scipy.integrate import solve_ivp

G = 9.81
TH0 = math.pi / 4
XQD0 = -4.0
T_END = 10.0
TH_D0 = XQD0 / (-2 * math.sin(TH0))         # ẋ_Q = −2 sin θ θ̇


def mass(th):
    return 2 / 3 + 2 * math.sin(th) ** 2


def energy(th, thd):
    return 0.5 * mass(th) * thd ** 2 + G * math.sin(th)


def reference(times):
    """单自由度方程的 θ(t)、θ̇(t)（rtol = atol = 1e-13）"""
    def rhs(_t, y):
        th, w = y
        dm = 4 * math.sin(th) * math.cos(th)
        return [w, -(0.5 * dm * w * w + G * math.cos(th)) / mass(th)]

    sol = solve_ivp(rhs, (0, float(times[-1])), [TH0, TH_D0], method="DOP853", rtol=1e-13, atol=1e-13, t_eval=times)
    return sol.y[0], sol.y[1]


def model(end_time_s=T_END, output_steps=1000, integrator=None, rtol=None, max_step_s=None):
    """mbd-model/1 实例（mm、kg、kg·m²、s）"""
    c, s = math.cos(TH0), math.sin(TH0)
    w = TH_D0
    ig = 1 / 12
    inertia = {"ixx": ig, "iyy": ig, "izz": ig}
    bodies = [
        {"id": "crank", "mass_kg": 1.0, "cm_mm": [500 * c, 500 * s, 0.0], "inertia_kg_m2": dict(inertia),
         "v0_mm_s": [-500 * w * s, 500 * w * c, 0.0], "w0_deg_s": [0.0, 0.0, math.degrees(w)]},
        {"id": "rod", "mass_kg": 1.0, "cm_mm": [1500 * c, 500 * s, 0.0], "inertia_kg_m2": dict(inertia),
         "v0_mm_s": [-1500 * w * s, 500 * w * c, 0.0], "w0_deg_s": [0.0, 0.0, -math.degrees(w)]},
    ]
    joints = [
        {"id": "O", "type": "revolute", "body_i": "ground", "body_j": "crank", "point_mm": [0, 0, 0], "axis": [0, 0, 1]},
        {"id": "A", "type": "revolute", "body_i": "crank", "body_j": "rod", "point_mm": [1000 * c, 1000 * s, 0.0],
         "axis": [0, 0, 1]},
        {"id": "Q", "type": "point_on_line", "body_i": "ground", "body_j": "rod", "point_mm": [2000 * c, 0.0, 0.0],
         "axis": [1, 0, 0]},
    ]
    an = {"type": "dynamic", "end_time_s": end_time_s, "output_steps": output_steps}
    if integrator:
        an["integrator"] = integrator
    if rtol:
        an["rtol"], an["atol"] = rtol, rtol * 1e-2
    if max_step_s:
        an["max_step_s"] = max_step_s
    return {"format": "mbd-model/1", "name": "IFToMM 曲柄滑块（过奇异位形）", "gravity_mm_s2": [0, -9810, 0],
            "bodies": bodies, "joints": joints, "analysis": an}


def compare(result):
    """问渠 CAD 的 x_Q(t)、θ(t)、机械能 与参考解比：最大差（m、rad、J）"""
    t = np.asarray(result["times_s"])
    ep = np.asarray(result["bodies"]["crank"]["euler_parameters"])
    th = TH0 + np.unwrap(2 * np.arctan2(ep[:, 3], ep[:, 0]))
    cm_rod = np.asarray(result["bodies"]["rod"]["cm_mm"]) / 1000
    cm_crank = np.asarray(result["bodies"]["crank"]["cm_mm"]) / 1000
    xq = 2 * cm_rod[:, 0] - 2 * cm_crank[:, 0]          # Q = 连杆质心 + (连杆质心 − A)，A = 2·曲柄质心
    th_ref, _thd_ref = reference(t)
    xq_ref = 2 * np.cos(th_ref)
    wz = np.radians(np.asarray(result["bodies"]["crank"]["w_deg_s"])[:, 2])
    e = np.array([energy(a, b) for a, b in zip(th, wz, strict=True)])
    e0 = energy(TH0, TH_D0)
    return {"x_q_m": float(np.abs(xq - xq_ref).max()), "theta_rad": float(np.abs(th - th_ref).max()),
            "energy_j": float(np.abs(e - e0).max()), "turns": float((th_ref[-1] - TH0) / (2 * math.pi)),
            "branch_ok": bool(np.abs(xq - 2 * np.cos(th)).max() < 1e-3)}
