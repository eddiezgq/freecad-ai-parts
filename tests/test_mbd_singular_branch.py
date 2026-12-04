"""过奇异位形不跳支路（问渠 CAD 0.7.3 性能第二轮查出）：等长曲柄滑块（IFToMM 基准库同一题，L1 = L2 = 1 m，滑块无质量，
θ₀ = π/4，ẋ_Q = −4 m/s，重力）每转经过两次“连杆盖在曲柄上”的奇异位形。0.7.3 第一轮加的约束线性化预测在这里外推过头，
牛顿收到另一支上去，机械能差几焦耳；自动刚性识别也把近奇异的数值假象当成快衰减换了 Radau。保守系统，机械能应守恒。"""

import math

import numpy as np

from analysis.mbd.dae.run import run_model

TH0, W0 = math.pi / 4, 4.0 / (2 * math.sin(math.pi / 4))


def _model(end):
    c, s = math.cos(TH0), math.sin(TH0)
    ig = {"ixx": 1 / 12, "iyy": 1 / 12, "izz": 1 / 12}
    return {"format": "mbd-model/1", "name": "等长曲柄滑块", "gravity_mm_s2": [0, -9810, 0],
            "bodies": [{"id": "crank", "mass_kg": 1.0, "cm_mm": [500 * c, 500 * s, 0], "inertia_kg_m2": dict(ig),
                        "v0_mm_s": [-500 * W0 * s, 500 * W0 * c, 0], "w0_deg_s": [0, 0, math.degrees(W0)]},
                       {"id": "rod", "mass_kg": 1.0, "cm_mm": [1500 * c, 500 * s, 0], "inertia_kg_m2": dict(ig),
                        "v0_mm_s": [-1500 * W0 * s, 500 * W0 * c, 0], "w0_deg_s": [0, 0, -math.degrees(W0)]}],
            "joints": [{"id": "O", "type": "revolute", "body_i": "ground", "body_j": "crank", "point_mm": [0, 0, 0],
                        "axis": [0, 0, 1]},
                       {"id": "A", "type": "revolute", "body_i": "crank", "body_j": "rod",
                        "point_mm": [1000 * c, 1000 * s, 0], "axis": [0, 0, 1]},
                       {"id": "Q", "type": "point_on_line", "body_i": "ground", "body_j": "rod", "point_mm": [2000 * c, 0, 0],
                        "axis": [1, 0, 0]}],
            "analysis": {"type": "dynamic", "end_time_s": end, "output_steps": int(end * 100)}}


def test_energy_is_kept_through_the_singular_positions():
    d, _ = run_model(_model(10.0))
    assert d["solver"]["integrator"] == "DOP853"            # 保守系统：不自动换隐式积分器
    e = None
    for b in ("crank", "rod"):
        v = np.asarray(d["bodies"][b]["v_mm_s"]) * 1e-3
        w = np.radians(np.asarray(d["bodies"][b]["w_deg_s"]))[:, 2]
        y = np.asarray(d["bodies"][b]["cm_mm"])[:, 1] * 1e-3
        eb = 0.5 * (v ** 2).sum(axis=1) + 0.5 / 12 * w ** 2 + 9.81 * y
        e = eb if e is None else e + eb
    assert np.abs(e - e[0]).max() < 2e-5                     # 实测 5e-6 J（总机械能 13.6 J）；出错时差 2.7–7 J
