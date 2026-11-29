"""运动副摩擦的导轨长度、销长度（ADR-0135，《多体动力学》书第 20 章线索第 28 条）。不联网、不调用 LLM。

参考值：
- 抽屉（偏心 h 推、导轨长 l、阻力 R）：两角接触力各 P·h/l，摩擦 2μPh/l；P = 20 N、h = 100 mm、l = 100 mm、R = 10 N，
  a = (P − R − 2μPh/l)/m，μ = 0.25 时刚好推不动（a = 0），μ ≥ 0.5 卡死。
- 曲柄滑块（r 50 mm、L 150 mm、0.5 / 0.8 / 1.0 kg、600 rpm、阻力 200 N、销半径 10 mm、μ = 0.5、滑块长 40 mm）：
  书 mini-mbd/ch20_fric/fric.py 的 SliderCrank.inverse（正压力 |N| + 2|M|/l，不动点迭代 4000 次）。
  θ = 85° 时 14.2145 N·m（不计反力矩 11.4800），θ = 60° 时 29.2018 N·m（不计 24.7126）。
  书里线索写的 θ = 90°（11.33 N·m）正好在连杆角速度过零处：B 销摩擦方向在这里跳变（89.9° 11.387、90.1° 10.468），
  90° 的值取决于 sign(−1.4e-15)，这里改在两边的连续点上核对。
- 转动副销长度：飞轮绕 x 轴，质心沿轴偏 a，重力 mg 产生垂直于轴的弯矩 mg·a，正压力 mg(1 + 2a/l)，
  匀减速 α = μ R N / I。
"""

from __future__ import annotations

import math

import pytest

from analysis.mbd.dae import model as M
from analysis.mbd.dae import run as R
from tests.verification import record

G = 9.81
I3 = {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}


def fr(mu, vs=1.0, vt=2.0, **kw):
    f = {"mu_static": mu, "mu_dynamic": mu, "stiction_speed": vs, "transition_speed": vt}
    f.update(kw)
    return f


def drawer(mu, guide=None):
    f = fr(mu) if guide is None else fr(mu, guide_length_mm=guide)
    return {"format": "mbd-model/1", "name": "抽屉", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "d", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": I3}],
            "joints": [{"id": "g", "type": "translational", "body_i": "ground", "body_j": "d", "point_mm": [0, 0, 0],
                        "axis": [1, 0, 0], "initial_speed": 100.0, "friction": f}],
            "forces": [{"id": "P", "type": "force", "body": "d", "point_mm": [0, 100, 0], "fx_n": 20.0},
                       {"id": "R", "type": "force", "body": "d", "point_mm": [0, 0, 0], "fx_n": -10.0}],
            "measures": [{"id": "v", "type": "joint_velocity", "joint": "g"}],
            "analysis": {"type": "dynamic", "end_time_s": 0.1, "output_steps": 10, "rtol": 1e-9, "atol": 1e-11}}


def accel(data):
    v = data["measures"]["v"]["values"]
    return (v[-1] - v[0]) / 1000 / (data["times_s"][-1] - data["times_s"][0])


@pytest.mark.parametrize("mu", [0.0, 0.1, 0.25])
def test_drawer_two_corner_contact(mu):
    data, msgs = R.run_model(drawer(mu, guide=100.0))
    ref = 20.0 - 10.0 - 2 * mu * 20.0 * 0.1 / 0.1
    record((f"抽屉 μ = {mu} 加速度", f"drawer acceleration at mu = {mu}"), accel(data), ref, tol=1e-3, rel=False,
           unit="m/s²", formula="(P − R − 2μPh/l)/m")
    assert accel(data) == pytest.approx(ref, abs=1e-3)
    assert not any("guide_length_mm" in m for m in msgs)


def test_drawer_jams_when_mu_above_half_length_ratio():
    data, _ = R.run_model(drawer(0.6, guide=100.0))
    v = data["measures"]["v"]["values"]
    assert v[0] == pytest.approx(100.0)
    assert abs(v[-1]) < 1.0            # 卡住：停在静摩擦过渡速度以内


def test_drawer_without_guide_length_keeps_old_result_and_says_so():
    data, msgs = R.run_model(drawer(0.6))
    assert accel(data) == pytest.approx(10.0, abs=1e-6)          # 只按横向反力（这里是 0）：照旧
    assert any("移动副 g 的摩擦没给导轨长度 guide_length_mm" in m for m in msgs)


# ---------------------------------------------------------------- 曲柄滑块
r, L = 50.0, 150.0
W = 3600.0                                                       # °/s（600 rpm）


def crank(gl, deg):
    def f(pin=None, **kw):
        return fr(0.5, 1e-3, 2e-3, **({"pin_radius_mm": pin} if pin else {}), **kw)

    def ii(z):
        return {"ixx": 1e-4, "iyy": 1e-4, "izz": z}

    P = {"id": "P", "type": "translational", "body_i": "ground", "body_j": "sl", "point_mm": [r + L, 0, 0], "axis": [1, 0, 0],
         "friction": f(**({"guide_length_mm": gl} if gl else {}))}
    return {"format": "mbd-model/1", "name": "曲柄滑块", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "crank", "mass_kg": 0.5, "cm_mm": [r / 2, 0, 0], "inertia_kg_m2": ii(0.5 * 0.05 ** 2 / 12)},
                       {"id": "rod", "mass_kg": 0.8, "cm_mm": [r + L / 2, 0, 0], "inertia_kg_m2": ii(0.8 * 0.15 ** 2 / 12)},
                       {"id": "sl", "mass_kg": 1.0, "cm_mm": [r + L, 0, 0], "inertia_kg_m2": ii(1e-4)}],
            "joints": [{"id": "O", "type": "revolute", "body_i": "ground", "body_j": "crank", "point_mm": [0, 0, 0],
                        "axis": [0, 0, 1], "friction": f(10.0)},
                       {"id": "A", "type": "revolute", "body_i": "crank", "body_j": "rod", "point_mm": [r, 0, 0],
                        "axis": [0, 0, 1], "friction": f(10.0)},
                       {"id": "B", "type": "revolute", "body_i": "rod", "body_j": "sl", "point_mm": [r + L, 0, 0],
                        "axis": [0, 0, 1], "friction": f(10.0)}, P],
            "measures": [{"id": "v", "type": "joint_velocity", "joint": "P"}],
            "forces": [{"id": "F", "type": "force", "body": "sl", "point_mm": [r + L, 0, 0], "fx_n": "-200.0*sign(v)"}],
            "motions": [{"id": "mo", "joint": "O", "dof": "rotation", "function": f"{W!r}*time"}],
            "analysis": {"type": "kinematic", "end_time_s": deg / W, "output_steps": 10, "rtol": 1e-10, "atol": 1e-12}}


@pytest.mark.parametrize("deg,gl,ref", [(85.0, 40.0, 14.2145051), (85.0, None, 11.4799823),
                                        (60.0, 40.0, 29.2017632), (60.0, None, 24.7126018)])
def test_slider_crank_drive_torque_with_guide_moment(deg, gl, ref):
    data, _ = R.run_model(crank(gl, deg))
    tau = data["motions"]["mo"]["effort"][-1]
    record((f"曲柄滑块 θ = {deg:g}° 驱动力矩（导轨长 {gl or '未给'}）", f"slider-crank drive torque at {deg:g} deg (guide {gl or 'none'})"),
           tau, ref, tol=1e-4, unit="N·m", formula="书第 20 章 mini-mbd SliderCrank.inverse，μ = 0.5")
    assert tau == pytest.approx(ref, rel=1e-4)


# ---------------------------------------------------------------- 转动副销长度
def test_pin_length_converts_bending_moment_to_end_contacts():
    m, I, Rp, mu, a, lp = 1.0, 0.01, 10.0, 0.1, 50.0, 20.0
    w0 = 360.0
    data, _ = R.run_model({
        "format": "mbd-model/1", "name": "飞轮", "gravity_mm_s2": [0, 0, -G * 1000],
        "bodies": [{"id": "disc", "mass_kg": m, "cm_mm": [a, 0, 0], "inertia_kg_m2": {"ixx": I, "iyy": 0.02, "izz": 0.02},
                    "w0_deg_s": [w0, 0, 0]}],
        "joints": [{"id": "r", "type": "revolute", "body_i": "ground", "body_j": "disc", "point_mm": [0, 0, 0], "axis": [1, 0, 0],
                    "friction": fr(mu, pin_radius_mm=Rp, pin_length_mm=lp)}],
        "analysis": {"type": "dynamic", "end_time_s": 1.0, "output_steps": 10, "rtol": 1e-10, "atol": 1e-12}})
    N = m * G * (1 + 2 * a / lp)
    alpha = mu * N * Rp / 1000 / I
    w_end = math.radians(data["bodies"]["disc"]["w_deg_s"][-1][0])
    record(("销长度：t = 1 s 时角速度", "pin length: angular velocity at t = 1 s"), w_end, math.radians(w0) - alpha,
           tol=1e-6, unit="rad/s", formula="ω₀ − μR·mg(1 + 2a/l)/I·t")
    assert w_end == pytest.approx(math.radians(w0) - alpha, rel=1e-6)


@pytest.mark.parametrize("typ,key", [("revolute", "guide_length_mm"), ("translational", "pin_length_mm")])
def test_length_on_wrong_joint_type_is_an_error(typ, key):
    extra = {"pin_radius_mm": 10.0} if typ == "revolute" else {}
    mdl = drawer(0.2)
    mdl["joints"][0]["type"] = typ
    mdl["joints"][0].pop("initial_speed")
    mdl["joints"][0]["friction"] = fr(0.2, **extra, **{key: 50.0})
    with pytest.raises(M.ModelError, match=key):
        R.run_model(mdl)
