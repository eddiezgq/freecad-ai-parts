"""基准题：偏心圆凸轮 + 平底从动件 + 回位弹簧——接触力与“跳离”转速（教材解析解）。

偏心圆凸轮（半径 R、偏心 e）推平底从动件，从动件的平底位置恰好是简谐运动：y = R − e cos ωt（t = 0 在最低点）。
从动件质量 m、弹簧刚度 k、最低点弹簧力 F_low（无重力）：
    N(t) = m e ω² cos ωt + F_low + k e (1 − cos ωt)
最高点 N 最小：N_top = −m e ω² + F_low + 2 k e；ω 超过 ω_c = √((F_low + 2ke)/(m e)) 从动件跳离凸轮，
跳离开始的转角 ωt* = arccos(−(F_low + k e)/(m e ω² − k e))（任何凸轮机构教材的“从动件跳离”一节）。

问渠 CAD 模型：凸轮是绕 x 轴匀速转的刚体，接触几何用圆柱（轴线偏心 e）；从动件沿 z 移动副，底面是平面；
接触用 Adams 式冲击力（刚度 1e5 N/mm、指数 1、小阻尼），所以算出的位置比刚性解多一个穿透量（圆柱两端各一个接触点，δ = N / 2k_c，约 2e-4 mm）。
"""

from __future__ import annotations

import math

import numpy as np

R, E = 30.0, 10.0                   # mm
M, K, F_LOW = 0.5, 2.0, 20.0        # kg、N/mm、N
KC = 1e5                            # 接触刚度 N/mm


def omega_c():
    """跳离转速（rad/s）"""
    return math.sqrt((F_LOW + 2 * K * E) / (M * E * 1e-3))


def normal_force(t, rpm):
    w = rpm * 2 * math.pi / 60
    c = np.cos(w * np.asarray(t))
    return M * E * 1e-3 * w * w * c + F_LOW + K * E * (1 - c)


def lift_off_angle_deg(rpm):
    w = rpm * 2 * math.pi / 60
    return math.degrees(math.acos(-(F_LOW + K * E) / (M * E * 1e-3 * w * w - K * E)))


def model(rpm, turns=1.0, output_steps=720):
    w = rpm * 2 * math.pi / 60
    y0 = R - E                                          # 最低点平底高度（z）
    free = 100 + F_LOW / K                               # 弹簧上端 z = y0 + 100，最低点压缩 F_LOW / K
    # 起始就压进 t = 0 接触力对应的穿透量，免得一开始弹一下。躺着的圆柱对平面在两端圆边各算一个接触点（contact.plane_cylinder），
    # 两点并联，总刚度是 2·KC
    d0 = float(normal_force(0.0, rpm)) / (2 * KC)
    return {
        "format": "mbd-model/1", "name": "偏心凸轮跳离", "gravity_mm_s2": [0, 0, 0],
        "bodies": [
            {"id": "cam", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}},
            {"id": "follower", "mass_kg": M, "cm_mm": [0, 0, y0 + 10], "inertia_kg_m2": {"ixx": 1e-4, "iyy": 1e-4, "izz": 1e-4}},
        ],
        "joints": [
            {"id": "rc", "type": "revolute", "body_i": "ground", "body_j": "cam", "point_mm": [0, 0, 0], "axis": [1, 0, 0]},
            {"id": "tf", "type": "translational", "body_i": "ground", "body_j": "follower", "point_mm": [0, 0, y0 + 10],
             "axis": [0, 0, 1]},
        ],
        "motions": [{"id": "mc", "joint": "rc", "dof": "rotation", "speed": rpm}],
        "geometries": [
            {"id": "disk", "body": "cam", "type": "cylinder", "center_mm": [0, 0, -E + d0], "axis": [1, 0, 0], "radius_mm": R,
             "length_mm": 20},
            {"id": "face", "body": "follower", "type": "plane", "point_mm": [0, 0, y0], "normal": [0, 0, -1],
             "x_axis": [1, 0, 0], "half_size_mm": [30, 30]},
        ],
        "contacts": [{"id": "c", "geometry_i": "face", "geometry_j": "disk", "stiffness_n_per_mm": KC, "exponent": 1.0,
                      "damping_n_s_per_mm": 0.5, "penetration_mm": 1e-4}],
        "forces": [{"id": "spring", "type": "spring_damper", "body_i": "ground", "point_i_mm": [0, 0, y0 + 100],
                    "body_j": "follower", "point_j_mm": [0, 0, y0], "stiffness_n_per_mm": K, "damping_n_s_per_mm": 0,
                    "free_length_mm": free}],
        "analysis": {"type": "dynamic", "end_time_s": turns * 2 * math.pi / w, "output_steps": output_steps,
                     "integrator": "Radau"},          # 接触刚度 1e5 N/mm 让系统刚（接触振动约 2 万 rad/s），同 Adams 用隐式积分器
    }


def compare(result, rpm):
    """接触力与解析解之差（只比跳离之前，N）、第一次跳离的转角（°，两个输出点之间按穿透量线性插值）"""
    w = rpm * 2 * math.pi / 60
    t = np.asarray(result["times_s"])
    fn = np.asarray(result["contacts"]["c"]["normal_force_n"])
    off = np.flatnonzero(fn <= 0)
    k = int(off[0]) if off.size else len(t)
    err = float(np.abs(fn[:k] - normal_force(t[:k], rpm)).max())
    lift = None
    if off.size:
        a, b = t[k - 1], t[k]
        # 力是 0 以前按 N ∝ 穿透量线性下降：用最后两个有力的点外推到 0
        f1, f2 = fn[k - 2], fn[k - 1]
        tz = t[k - 1] + f2 / (f1 - f2) * (t[k - 1] - t[k - 2]) if f1 > f2 else b
        lift = math.degrees(w * min(max(tz, a), b))
    return {"force_err_n": err, "force_max_n": float(fn[:k].max()), "lift_off_deg": lift}
