"""凸轮：运动规律生成轮廓、跳动转速、点表精度（ADR-0147；问渠 CAD 0.6 细则第 4 项；《多体动力学》书第 23 章线索第 35、39 条）。

书里的凸轮：基圆 40、滚子 10、摆线升程 20 mm，升 120° / 远停 60° / 回 120° / 近停 60°，从动件 0.5 kg、弹簧 2000 N/m、
s = 0 时预压 20 N，不计重力：跳动转速 62.50 rad/s。常用机构库 C-CAM-DISC（简谐、只靠重力）：20.88 rad/s（199 rpm），
300 rpm 时 24 % 的时间接触力为负（最小 −1.29 N）。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import analysis
from analysis.mbd import cam as CAM
from analysis.mbd.dae.run import run_model

BOOK = {"base_radius_m": 0.040, "roller_radius_m": 0.010, "lift_m": 0.020, "segments_deg": (120, 60, 120, 60)}


def test_book_jump_speed():
    assert CAM.Cam("cycloidal", **BOOK).jump_speed(0.5, 2000.0, 20.0) == pytest.approx(62.50, abs=0.01)


def test_library_cam_gravity_only_jump_speed():
    c = CAM.Cam("harmonic", 0.04, 0.008, 0.02, (120, 60, 120, 60))
    assert c.jump_speed(1.0, gravity_axial_m_s2=9.81) == pytest.approx(20.88, abs=0.01)    # 只靠重力：与质量无关


@pytest.mark.parametrize("law", CAM.LAWS)
def test_laws_start_and_end_right(law):
    c = CAM.Cam(law, **BOOK)
    b1, b2, b3 = (math.radians(x) for x in (120, 60, 120))
    assert c.motion(0.0)[0] == pytest.approx(0.0, abs=1e-12)
    assert c.motion(b1 - 1e-9)[0] == pytest.approx(0.02, abs=1e-9)
    assert c.motion(b1 + b2 + b3 - 1e-9)[0] == pytest.approx(0.0, abs=1e-9)
    assert abs(c.motion(b1 - 1e-9)[1]) < 1e-6                                   # 速度连续
    # 加速度在分界处：只有简谐跳变
    a_end = abs(c.motion(b1 - 1e-9)[2])
    assert (a_end > 1e-3) == (law == "harmonic")


def test_point_table_accuracy_estimate_tracks_the_true_error():
    """N = 36 时书里实测加速度误差 3.1 %–3.6 %；估计要落在 2 %–6 %，并给出 1 % 以内所需点数；点多了估计变小"""
    c = CAM.Cam("cycloidal", **BOOK)
    e36 = CAM.spline_accuracy(c.profile(36), 0.010)
    assert 0.02 < e36["accel_error_rel"] < 0.06 and 60 <= e36["points_needed"] <= 100
    e360 = CAM.spline_accuracy(c.profile(360), 0.010)
    assert e360["accel_error_rel"] < 1e-3 and e360["points_needed"] == 360


def test_profile_undercut_is_reported():
    s = CAM.Cam("cycloidal", 0.010, 0.020, 0.030, (40, 140, 40, 140)).summary()     # 小基圆、大滚子、升程快
    assert s["undercut"]
    assert not CAM.Cam("cycloidal", **BOOK).summary()["undercut"]


# ---------------------------------------------------------------- DAE：由运动规律生成的凸轮 + 滚子从动件
KC = 1e4          # 接触刚度 N/mm（书 1e7 N/m）


def cam_model(rpm, end=0.15, steps=1500, law="cycloidal"):
    r0 = 50.0
    I = {"ixx": 1e-4, "iyy": 1e-4, "izz": 1e-4}
    return {"format": "mbd-model/1", "name": "cam", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "cam", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": I},
                       {"id": "fol", "mass_kg": 0.5, "cm_mm": [0, 0, r0], "inertia_kg_m2": I}],
            "joints": [{"id": "rc", "type": "revolute", "body_i": "ground", "body_j": "cam", "point_mm": [0, 0, 0], "axis": [1, 0, 0]},
                       {"id": "tf", "type": "translational", "body_i": "ground", "body_j": "fol", "point_mm": [0, 0, r0], "axis": [0, 0, 1]}],
            "motions": [{"id": "drive", "joint": "rc", "dof": "rotation", "speed": rpm}],
            "forces": [{"id": "spr", "type": "spring_damper", "body_i": "ground", "point_i_mm": [0, 0, -200], "body_j": "fol",
                        "point_j_mm": [0, 0, r0], "stiffness_n_per_mm": 2.0, "free_length_mm": 250 - 20 / 2.0}],
            "geometries": [{"id": "cam_c", "body": "cam", "type": "cam", "origin_mm": [0, 0, 0], "normal": [1, 0, 0], "x_axis": [0, 0, 1],
                            "law": law, "base_radius_mm": 40, "roller_radius_mm": 10, "lift_mm": 20, "segments_deg": [120, 60, 120, 60]},
                           {"id": "roller", "body": "fol", "type": "cylinder", "center_mm": [0, 0, r0], "axis": [1, 0, 0],
                            "radius_mm": 10, "length_mm": 10}],
            "contacts": [{"id": "c", "geometry_i": "cam_c", "geometry_j": "roller", "stiffness_n_per_mm": KC, "exponent": 1.0,
                          "damping_n_s_per_mm": 0.2, "penetration_mm": 1e-5}],
            "requests": [{"id": "f", "type": "point", "body": "fol", "point_mm": [0, 0, r0]}],
            "analysis": {"type": "dynamic", "end_time_s": end, "output_steps": steps, "integrator": "DOP853", "rtol": 1e-8, "atol": 1e-11}}


def test_generated_cam_follower_tracks_the_law_below_jump_speed():
    w = 0.8 * 62.50
    d, msgs = run_model(cam_model(w * 60 / (2 * math.pi)))
    assert any("凸轮 cam_c（cycloidal）" in m and "最大压力角" in m for m in msgs)
    c = CAM.Cam("cycloidal", **BOOK)
    t = np.asarray(d["times_s"])
    z = np.asarray(d["requests"]["f"]["pos_mm"])[:, 2]
    N = np.asarray(d["contacts"]["c"]["normal_force_n"])
    lift = np.array([50.0 + 1000 * c.motion(w * x)[0] for x in t]) - N / KC
    late = t > 0.02
    assert N[late].min() > 0                                                     # 0.8 ω_jump：不脱离
    assert np.max(np.abs(z[late] - lift[late])) < 2e-3                           # 位置误差在接触压入、样条误差量级


def test_point_table_curve_gets_an_accuracy_note():
    m = cam_model(60, end=0.01, steps=5)
    g = m["geometries"][0]
    pts = CAM.Cam("cycloidal", **BOOK).profile(36) * 1000
    m["geometries"][0] = {"id": "cam_c", "body": "cam", "type": "curve", "origin_mm": g["origin_mm"], "normal": g["normal"],
                          "x_axis": g["x_axis"], "points_mm": pts.tolist()}
    _, msgs = run_model(m)
    assert any("曲线 cam_c 只有 36 个点" in x and "约需" in x for x in msgs)


def test_library_cam_reports_jump_and_negative_contact():
    r = analysis.run("mbd", {"model": {"kind": "mechanism", "id": "C-CAM-DISC"}, "duration_s": 1.0, "sample_hz": 2000,
                             "drives": [{"joint": "cam", "kind": "speed", "value": 300}]})
    cam = r["data"]["cam"]
    assert cam["law"] == "harmonic" and cam["jump_speed_rad_s"] == pytest.approx(20.88, abs=0.01)
    assert cam["contact_force_min_n"] == pytest.approx(-1.29, abs=0.01)
    assert cam["contact_negative_fraction"] == pytest.approx(0.24, abs=0.01)
    assert any("形封闭" in m for m in r["messages"]) and any("简谐" in m for m in r["messages"])


def test_library_cam_with_spring_and_cycloidal_law_holds():
    r = analysis.run("mbd", {"model": {"kind": "mechanism", "id": "C-CAM-DISC",
                                       "params": {"cam_law": "cycloidal", "follower_spring_n_per_m": 2000, "follower_preload_n": 20}},
                             "duration_s": 1.0, "sample_hz": 2000, "drives": [{"joint": "cam", "kind": "speed", "value": 300}]})
    cam = r["data"]["cam"]
    assert cam["contact_negative_fraction"] == 0 and cam["jump_speed_rad_s"] > 2 * math.pi * 300 / 60
    assert not any("简谐" in m for m in r["messages"])


def test_bad_law_is_a_setup_error():
    r = analysis.run("mbd", {"model": {"kind": "mechanism", "id": "C-CAM-DISC", "params": {"cam_law": "parabolic"}},
                             "duration_s": 0.1, "drives": [{"joint": "cam", "kind": "speed", "value": 60}]})
    assert r["status"] == "failed" and "cam_law" in r["messages"][0]
