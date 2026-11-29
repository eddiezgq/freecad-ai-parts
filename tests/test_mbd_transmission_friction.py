"""传动件摩擦：丝杠、蜗杆的正驱 / 反驱效率与自锁，齿轮系每对啮合的效率（ADR-0136，《多体动力学》书第 24 章线索第 36 条）。
不联网、不调用 LLM。

参考值（书 mini-mbd/ch24_trans/trans.py 的 Screw，斜面模型、摩擦与螺纹法向力成正比）：
- Tr16×4（导程 4 mm、中径 14 mm、牙型角 30°）μ 0.1：λ = 5.197°，ρ′ = 5.911°，η正 0.4632，η反 −0.1371（自锁）；
  滚珠（μ 0.005）η正 0.9457、η反 0.9426。
- 断电滑行：丝杠 + 转子 1.2e-4 kg·m²、滑台 2 kg、负载 500 N，从 100 rad/s 举升中断电：
  Tr 举升段角加速度 −5643.76 rad/s²，17.72 ms 停转后锁住；滚珠 −2784.99 rad/s²，35.91 ms 停转后反转，
  下放段 −2484.61 rad/s²（无摩擦时 −2634.79）。
- 单头蜗杆（z₁ 1、直径系数 10，αₙ 20°）：μ 0.05 η正 0.649231；μ 0.1 自锁。
- 两级齿轮每对啮合效率 η：匀速时输入力矩 = T_out / (i·η²)。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import analysis
from analysis import mbd
from analysis.mbd import core, mechanisms
from tests.verification import record

TR = {"friction_coefficient": 0.1, "thread_angle_deg": 30, "pitch_diameter_mm": 14}


def test_screw_and_worm_efficiencies_match_inclined_plane():
    p = mechanisms.params("C-SCN-LEAD")
    tr = mechanisms.transmission_efficiency("C-SCN-LEAD", p, TR)[0]
    assert math.degrees(tr["lead_angle"]) == pytest.approx(5.1966, abs=1e-4)
    assert tr["eta_f"] == pytest.approx(0.463248, abs=1e-6)
    assert tr["eta_b"] == pytest.approx(-0.137055, abs=1e-6)
    ball = mechanisms.transmission_efficiency("C-SCN-LEAD", p, dict(TR, friction_coefficient=0.005))[0]
    assert (ball["eta_f"], ball["eta_b"]) == (pytest.approx(0.945702, abs=1e-6), pytest.approx(0.942639, abs=1e-6))
    pw = mechanisms.params("C-WRM-WORM")
    w05 = mechanisms.transmission_efficiency("C-WRM-WORM", pw, {"friction_coefficient": 0.05, "pressure_angle_deg": 20})[0]
    w10 = mechanisms.transmission_efficiency("C-WRM-WORM", pw, {"friction_coefficient": 0.1, "pressure_angle_deg": 20})[0]
    record(("单头蜗杆 μ 0.05 正驱效率", "single-start worm forward efficiency at mu 0.05"), w05["eta_f"], 0.649231, tol=1e-3,
           formula="tanλ / tan(λ + ρ′)，ρ′ = atan(μ / cos αₙ)")
    assert w05["eta_f"] == pytest.approx(0.649231, abs=1e-6)
    assert w05["eta_b"] == pytest.approx(0.465435, abs=1e-6)
    assert w10["eta_b"] == pytest.approx(-0.063502, abs=1e-6)
    assert w05["eta_b"] > 0 and w10["eta_b"] <= 0


def coast(mu):
    """书第 24 章断电滑行：内部路线（要给初速度），与书里的 ex24_3 同一用法"""
    import mujoco

    mid = "C-SCN-LEAD"
    m = mujoco.MjModel.from_xml_string(mechanisms.mjcf(mid))
    Js, mn = float(min(m.body("screw").inertia)), float(m.body("nut").mass[0])
    setup = {"model": {"kind": "mechanism", "id": mid}, "duration_s": 0.06, "sample_hz": 5000, "gravity": False,
             "drives": [{"joint": "screw", "kind": "torque", "value": 0.0}],
             "payloads": [{"body": "nut", "mass_kg": 2.0 - mn}], "armature": {"screw": 1.2e-4 - Js},
             "forces": [{"body": "nut", "force_n": [-500, 0, 0]}], "transmission": dict(TR, friction_coefficient=mu)}
    spec = mbd._spec(setup["model"])[0]
    it = mechanisms.prepare_setup(mid, None, mbd._internal(setup, mbd._slide_joints(spec)))
    it["initial_qd"] = {"screw": 100.0, "nut": 100.0 * 0.004 / (2 * math.pi)}
    it["dt"] = 2e-5
    _s, ch, _ = core.simulate(spec, it)
    return ch["t"], ch["qd.screw"]


def test_trapezoidal_screw_stops_and_locks_after_power_off():
    t, w = coast(0.1)
    sel = (t > 0.002) & (t < 0.012)
    a_up = float(np.polyfit(t[sel], w[sel], 1)[0])
    t_stop = float(t[np.argmax(w < 1.0)])             # 降到 1 rad/s（之后按摩擦约束的时间常数趋于 0）
    record(("Tr16×4 断电后举升段角加速度", "Tr16x4 deceleration after power-off"), a_up, -5643.76, tol=0.01,
           unit="rad/s²", formula="书第 24 章斜面模型")
    assert a_up == pytest.approx(-5643.76, rel=0.01)
    assert t_stop == pytest.approx(0.01772, rel=0.02)
    assert np.max(np.abs(w[t > 0.025])) < 0.05         # 自锁：停住后不被 500 N 倒拖


def test_ball_screw_is_back_driven_after_stopping():
    t, w = coast(0.005)
    i0 = int(np.argmax(w <= 0))
    t0 = float(t[i0 - 1] - w[i0 - 1] * (t[i0] - t[i0 - 1]) / (w[i0] - w[i0 - 1]))
    late = t > t0 + 0.005
    a_dn = float(np.polyfit(t[late], w[late], 1)[0])
    record(("滚珠丝杠被反驱的角加速度", "ball screw back-driven acceleration"), a_dn, -2484.61, tol=0.005,
           unit="rad/s²", formula="书第 24 章斜面模型（下放、σ = −1）")
    assert t0 == pytest.approx(0.03591, rel=0.01)
    assert a_dn == pytest.approx(-2484.61, rel=0.005)


def gear(eff=None, TL=50.0):
    setup = {"model": {"kind": "mechanism", "id": "C-GER-TRAIN"}, "duration_s": 0.5, "sample_hz": 1000,
             "drives": [{"joint": "shaft1", "kind": "speed", "value": 600}, {"joint": "shaft3", "kind": "torque", "value": -TL}]}
    if eff is not None:
        setup["transmission"] = {"efficiency": eff}
    return analysis.run("mbd", setup)


def test_gear_train_mesh_efficiency_raises_input_torque():
    i = mechanisms.ratio("C-GER-TRAIN")
    res = gear(0.97)
    assert res["status"] == "ok", res.get("messages")
    ser = res["data"]["series"]
    t = np.asarray(ser["t_s"])
    mean = float(np.mean(np.asarray(ser["shaft1"]["drive"])[t > 0.1]))
    ref = 50.0 / abs(i) / 0.97 ** 2
    record(("两级齿轮 η = 0.97 输入力矩", "two-stage gear input torque at 0.97 per mesh"), abs(mean), ref, tol=0.01,
           unit="N·m", formula="T_out / (i·η²)")
    assert abs(mean) == pytest.approx(ref, rel=0.01)
    tr = res["data"]["transmission"]
    assert [x["efficiency_forward"] for x in tr] == [0.97, 0.97]
    assert not any("无损可逆" in m for m in res["messages"])


def test_without_transmission_says_lossless():
    res = gear()
    assert any("传动件按无损可逆算" in m for m in res["messages"])
    assert "transmission" not in res["data"]


def test_missing_screw_parameter_is_a_setup_error_not_a_guess():
    res = analysis.run("mbd", {"model": {"kind": "mechanism", "id": "C-SCN-LEAD"}, "duration_s": 0.1,
                               "drives": [{"joint": "screw", "kind": "speed", "value": 120}],
                               "transmission": {"friction_coefficient": 0.1}})
    assert res["status"] == "failed"
    assert any("thread_angle_deg" in m for m in res["messages"])
