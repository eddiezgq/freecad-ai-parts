"""Adams 公开算例（对标表 6.3）：MSC Software《Adams Tutorial Kit for Mechanical Engineering Courses》第二版里，
模型参数和 Adams 结果数都写全了的题。在问渠 CAD 里建同一个模型、算、和 Adams 公布的数比。

来源：MSC Software, Adams Tutorial Kit for Mechanical Engineering Courses (Second Edition)，
https://www.uni-ulm.de/fileadmin/website_uni_ulm/uzwr/lehre-seminare/CompBiom_2016/ADAMS-Tutorial.pdf
（只引用题目参数和结果数字。）

逐题核过，能完整复现的三题：
- 例 1 落石：1 kg 球、重力 9810 mm/s²、静止释放，Adams 报 t = 1 s 时 Y 位移 −4903 mm（教程写手算 −4905 mm，差 0.04%）；
- 例 2 斜面：100 lbm 木箱、μs = 0.3、μd = 0.25、g = 32.2 ft/s²，Adams 报 20° 时加速度 −41.35 in/s²，15° 时 0（静摩擦拉得住），
  刚开始滑的 16.8° 时 −19.19 in/s²；
- 例 7 弹簧阻尼：187.224 kg 方块挂在弹簧上（K = 5、C = 0.05），Adams 报静平衡时弹簧力 1836.04 N。
其余题没有结果数（例 3–6、9–12、14–16 等），或缺参数（例 13 曲柄滑块缺几何、例 19 圆环“中心距”的定义与输出步不明、
例 24 步进梁只有设计点、没有连接关系），不做，记在细则里（不猜）。
"""

from __future__ import annotations

import math

LBM_KG = 0.45359237
IN_MM = 25.4
FT_MM = 304.8

ADAMS = {"falling_stone_y_mm": -4903.0, "incline_in_s2": {15: 0.0, 16.8: -19.19, 20: -41.35}, "spring_static_n": 1836.04}


# ---------------------------------------------------------------- 例 1 落石
def falling_stone(output_steps=100):
    """1 kg 球（半径 50 mm），重力 −y 9810 mm/s²，静止释放，算 1 s"""
    r = 50.0
    i = 0.4 * 1.0 * (r * 1e-3) ** 2
    return {"format": "mbd-model/1", "name": "Adams 教程例 1：落石", "gravity_mm_s2": [0, -9810.0, 0],
            "bodies": [{"id": "stone", "mass_kg": 1.0, "cm_mm": [0.0, 0.0, 0.0], "inertia_kg_m2": {"ixx": i, "iyy": i, "izz": i}}],
            "joints": [], "analysis": {"type": "dynamic", "end_time_s": 1.0, "output_steps": output_steps}}


def falling_stone_compare(result):
    y = result["bodies"]["stone"]["cm_mm"][-1][1]
    exact = -0.5 * 9810.0 * 1.0 ** 2
    return {"y_mm": y, "exact_mm": exact, "adams_mm": ADAMS["falling_stone_y_mm"], "diff_exact_mm": y - exact,
            "diff_adams_mm": y - ADAMS["falling_stone_y_mm"]}


# ---------------------------------------------------------------- 例 2 斜面
def incline(theta_deg, end_time_s=1.0, output_steps=200):
    """100 lbm 木箱放在 θ 度的斜面上（移动副沿斜面，带库仑摩擦 μs 0.3、μd 0.25），g = 32.2 ft/s² 沿 −y，静止释放"""
    th = math.radians(theta_deg)
    m = 100 * LBM_KG
    g = 32.2 * FT_MM
    a, b, c = 12 * IN_MM, 8 * IN_MM, 4 * IN_MM                   # 木箱 12 × 8 × 4 in
    I = {"ixx": m * (b * b + c * c) / 12e6, "iyy": m * (a * a + c * c) / 12e6, "izz": m * (a * a + b * b) / 12e6}
    down = [-math.cos(th), -math.sin(th), 0.0]                     # 沿斜面向下（x 向左、y 向下）
    return {"format": "mbd-model/1", "name": f"Adams 教程例 2：斜面 {theta_deg:g}°", "gravity_mm_s2": [0, -g, 0],
            "bodies": [{"id": "crate", "mass_kg": m, "cm_mm": [0.0, 0.0, 0.0], "inertia_kg_m2": I}],
            "joints": [{"id": "slide", "type": "translational", "body_i": "ground", "body_j": "crate", "point_mm": [0, 0, 0],
                        "axis": down,
                        # 摩擦：μs、μd 按题；过渡速度取得很小（0.1 mm/s），接近库仑摩擦（Adams 缺省 0.1 / 1 mm/s 量级）
                        "friction": {"mu_static": 0.3, "mu_dynamic": 0.25, "stiction_speed": 0.1, "transition_speed": 1.0}}],
            "measures": [{"id": "s", "type": "joint_displacement", "joint": "slide"},
                         {"id": "v", "type": "joint_velocity", "joint": "slide"}],
            "analysis": {"type": "dynamic", "end_time_s": end_time_s, "output_steps": output_steps, "rtol": 1e-9, "atol": 1e-11}}


def incline_exact_in_s2(theta_deg):
    """手算：滑动时 a = g(sin θ − μd cos θ)（沿斜面向下为正）；tan θ ≤ μs 时不动"""
    th = math.radians(theta_deg)
    if math.tan(th) <= 0.3:
        return 0.0
    return 32.2 * 12 * (math.sin(th) - 0.25 * math.cos(th))


def incline_compare(result, theta_deg):
    """后半段（已经稳定滑动）的平均加速度：位移二次拟合；单位 in/s²，沿斜面向下为负（同 Adams 题里的号）"""
    import numpy as np

    t = np.asarray(result["times_s"])
    s = np.asarray(result["measures"]["s"]["values"])            # 沿 axis（向下）为正，mm
    half = t >= 0.5 * t[-1]
    a_mm = 2 * np.polyfit(t[half], s[half], 2)[0]
    a_in = -a_mm / IN_MM
    exact = -incline_exact_in_s2(theta_deg)
    adams = ADAMS["incline_in_s2"].get(theta_deg)
    return {"a_in_s2": float(a_in), "exact_in_s2": exact, "adams_in_s2": adams, "max_disp_mm": float(np.abs(s).max())}


# ---------------------------------------------------------------- 例 7 弹簧阻尼静平衡
def spring_static():
    """187.224 kg 方块挂在弹簧上（K = 5 N/mm、C = 0.05 N·s/mm），重力 −y 9806.65 mm/s²，静平衡时弹簧力"""
    m = 187.224
    i = m * (0.4 ** 2 + 0.4 ** 2) / 12
    return {"format": "mbd-model/1", "name": "Adams 教程例 7：弹簧阻尼", "gravity_mm_s2": [0, -9806.65, 0],
            "bodies": [{"id": "block", "mass_kg": m, "cm_mm": [0.0, 0.0, 0.0], "inertia_kg_m2": {"ixx": i, "iyy": i, "izz": i}}],
            "joints": [{"id": "guide", "type": "translational", "body_i": "ground", "body_j": "block", "point_mm": [0, 0, 0],
                        "axis": [0, 1, 0]}],
            "forces": [{"id": "spring", "type": "spring_damper", "body_i": "ground", "point_i_mm": [0, 500.0, 0], "body_j": "block",
                        "point_j_mm": [0, 0.0, 0], "stiffness_n_per_mm": 5.0, "damping_n_s_per_mm": 0.05, "free_length_mm": 500.0}],
            "analysis": {"type": "static", "end_time_s": 1.0, "output_steps": 1}}


def spring_static_compare(result):
    f = result["force_elements"]["spring"]["force_n"][-1]
    mag = math.sqrt(sum(x * x for x in f))
    return {"force_n": mag, "exact_n": 187.224 * 9.80665, "adams_n": ADAMS["spring_static_n"]}
