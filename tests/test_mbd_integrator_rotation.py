"""高速转动与 HHT 的转动精度（ADR-0139，《多体动力学》书第 3 章线索第 2 条、第 7 章线索第 10 条）。不联网、不调用 LLM。

- 重陀螺规则进动（书 mini-mbd/ch03_rot 的 Top：1 kg、质心离固定点 40 mm、I₁ 8e-4、I₃ 4e-4 kg·m²，自转 200 rad/s）：
  对称轴 = Rz(Ωt)·Rx(θ₀)·e₃（Ω 取慢进动根）。tilt30（θ₀ = 30°）、horiz90（θ₀ = 90°）积 1 s、DOP853、rtol 1e-8：
  对称轴误差 ≤ 1e-6 rad，能量核查通过（线索第 2 条验证题）。
- 自由刚体（主惯量 0.01 kg·m² 三个相等）ω = (0.4, −1.1, 2.3) rad/s，精确解 exp(t ω̃)：
  HHT α = −0.1 时精度一阶，报告要写明；α = 0 时二阶，能量核查限值随积分器精度档（10·rtol）。
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from scipy.linalg import expm

from analysis.mbd.dae import run as R
from analysis.mbd.dae.system import A_of
from tests.verification import record

M_, L_, I1_, I3_, G_ = 1.0, 0.04, 8e-4, 4e-4, 9.81
W3, T = 200.0, 1.0
A_FIX = I1_ + M_ * L_ * L_


def Rz(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.0]])


def Rx(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


def slow_precession(th0):
    a, b, c = A_FIX * math.cos(th0), -I3_ * W3, M_ * G_ * L_
    if abs(a) < 1e-15:
        return c / (I3_ * W3)
    return (-b - math.sqrt(b * b - 4 * a * c)) / (2 * a)


def top(th0, steps=200):
    Om = slow_precession(th0)
    A0 = Rx(th0)
    r = A0 @ np.array([0, 0, L_])
    J = A0 @ np.diag([I1_, I1_, I3_]) @ A0.T
    wg = A0 @ np.array([0.0, Om * math.sin(th0), W3])
    model = {"format": "mbd-model/1", "name": "重陀螺", "gravity_mm_s2": [0, 0, -G_ * 1000],
             "bodies": [{"id": "top", "mass_kg": M_, "cm_mm": (r * 1000).tolist(),
                         "inertia_kg_m2": {"ixx": J[0, 0], "iyy": J[1, 1], "izz": J[2, 2], "ixy": J[0, 1], "ixz": J[0, 2], "iyz": J[1, 2]},
                         "w0_deg_s": np.degrees(wg).tolist(), "v0_mm_s": (np.cross(wg, r) * 1000).tolist()}],
             "joints": [{"id": "tip", "type": "spherical", "body_i": "ground", "body_j": "top", "point_mm": [0, 0, 0]}],
             "analysis": {"type": "dynamic", "end_time_s": T, "output_steps": steps}}
    return model, Om, A0


@pytest.mark.parametrize("deg", [30.0, 90.0])
def test_fast_heavy_top_axis_error_and_energy(deg):
    th0 = math.radians(deg)
    model, Om, A0 = top(th0)
    data, _msgs = R.run_model(model)
    t = np.asarray(data["times_s"])
    ps = np.asarray(data["bodies"]["top"]["euler_parameters"])
    err = max(float(np.arccos(np.clip((A_of(p) @ A0 @ [0, 0, 1]) @ (Rz(Om * tt) @ Rx(th0) @ [0, 0, 1]), -1, 1)))
              for p, tt in zip(ps, t, strict=True))
    record((f"重陀螺规则进动（θ₀ = {deg:g}°、200 rad/s、1 s）对称轴误差", f"fast heavy top (theta0 = {deg:g} deg) axis error"),
           err, 0.0, tol=1e-6, rel=False, unit="rad", formula="对称轴 Rz(Ωt)·Rx(θ₀)·e₃")
    assert err <= 1e-6
    ver = {v["key"]: v for v in data["verification"]}
    assert ver["energy_drift"]["status"] == "pass"


W = np.array([0.4, -1.1, 2.3])


def free(rtol, alpha):
    return {"format": "mbd-model/1", "name": "自由刚体", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "b", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 0.01, "iyy": 0.01, "izz": 0.01},
                        "w0_deg_s": list(np.degrees(W))}],
            "analysis": {"type": "dynamic", "end_time_s": 10.0, "output_steps": 10, "integrator": "HHT", "hht_alpha": alpha,
                         "rtol": rtol, "atol": rtol * 1e-3}}


def att_err(data):
    wx = np.array([[0, -W[2], W[1]], [W[2], 0, -W[0]], [-W[1], W[0], 0]])
    Rex = expm(10 * wx)
    Rr = A_of(np.asarray(data["bodies"]["b"]["euler_parameters"][-1]))
    return float(np.arccos(np.clip((np.trace(Rr.T @ Rex) - 1) / 2, -1, 1)))


def test_hht_default_alpha_is_second_order_on_rotating_body():
    """ADR-0140：欧拉参数质量阵加 k·p pᵀ 以后，缺省 α = −0.1 也是二阶（原来一阶，10 s 错 15°）"""
    errs, steps = [], []
    for rtol in (1e-5, 1e-6, 1e-7):
        data, _msgs = R.run_model(free(rtol, -0.1))
        errs.append(att_err(data))
        steps.append(data["solver"]["steps"])
    order = math.log(errs[0] / errs[-1]) / math.log(steps[-1] / steps[0])
    record(("HHT 缺省 α 自由刚体 10 s 姿态误差（rtol 1e-6）", "HHT default alpha free rigid body attitude error (rtol 1e-6)"),
           errs[1], 0.0, tol=1e-3, rel=False, unit="rad", formula="精确解 exp(t ω̃)")
    assert errs[1] <= 1e-3
    assert order >= 1.8, (errs, steps)


def test_hht_alpha_zero_is_second_order_and_energy_limit_follows_rtol():
    e5 = att_err(R.run_model(free(1e-5, 0.0))[0])
    data, _msgs = R.run_model(free(1e-7, 0.0))
    e7 = att_err(data)
    record(("HHT α = 0 自由刚体 10 s 姿态误差（rtol 1e-7）", "HHT alpha 0 free rigid body attitude error (rtol 1e-7)"),
           e7, 0.0, tol=1e-3, rel=False, unit="rad", formula="精确解 exp(t ω̃)")
    assert e7 < 1e-3 and e5 / e7 > 10                   # 容差收紧两个量级，误差小一个量级以上
    ver = {v["key"]: v for v in data["verification"]}
    assert ver["energy_drift"]["limit"] == pytest.approx(1e-5)      # HHT 的精度档（DOP853 是 1e-6）
    assert ver["energy_drift"]["status"] == "pass"
