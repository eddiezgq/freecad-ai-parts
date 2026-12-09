"""力、力矩的参考零件 ref_body（ADR-0204，wenquest-cad 细则-0.7.6 第九节第 5 项，对标 Adams 1.10）。

标准题（手算）：转盘绕 z 轴匀速 ω 转，盘上滑块沿盘的径向移动副滑动，受沿盘径向的恒力 F（ref_body = 转盘）。
相对转盘：r̈ = F/m + ω²r，r(0) = r0、ṙ(0) = 0 → r(t) = (r0 + F/(mω²))·cosh(ωt) − F/(mω²)。
同一个力写成 frame: ground（方向不跟转）结果就不同；ref_body = 受力零件与 frame: body 一样；力矩同理。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae import run as R
from tests.test_mbd_dae import box, model, rev

W = 2 * math.pi          # 60 rpm
R0, M_, F = 0.05, 0.1, 0.05


def _disk_slider(force):
    md = model([box("disk", 1.0, (0, 0, 0), iz=1e-2), box("slider", M_, (R0 * 1000, 0, 0), iz=1e-5)],
               [rev("A", "ground", "disk", (0, 0, 0)),
                {"id": "P", "type": "translational", "body_i": "disk", "body_j": "slider", "point_mm": [R0 * 1000, 0, 0],
                 "axis": [1, 0, 0]}],
               [{"id": "m", "joint": "A", "dof": "rotation", "speed": 60}],
               forces=[force], analysis_={"type": "dynamic", "end_time_s": 0.5, "output_steps": 50}, gravity=[0, 0, 0])
    d, _ = R.run_model(md)
    t = np.array(d["times_s"])
    c = np.array(d["bodies"]["slider"]["cm_mm"]) / 1000
    return t, np.hypot(c[:, 0], c[:, 1]), d


def test_radial_force_following_the_disk_matches_hand_solution():
    t, r, _ = _disk_slider({"id": "F", "type": "force", "body": "slider", "point_mm": [R0 * 1000, 0, 0], "ref_body": "disk",
                            "fx_n": F, "fy_n": 0, "fz_n": 0})
    a = F / (M_ * W * W)
    hand = (R0 + a) * np.cosh(W * t) - a
    assert np.max(np.abs(r - hand)) < 1e-8


def test_same_force_fixed_in_ground_differs():
    t, r, _ = _disk_slider({"id": "F", "type": "force", "body": "slider", "point_mm": [R0 * 1000, 0, 0], "frame": "ground",
                            "fx_n": F, "fy_n": 0, "fz_n": 0})
    a = F / (M_ * W * W)
    hand = (R0 + a) * np.cosh(W * t) - a
    assert np.max(np.abs(r - hand)) > 1e-3


@pytest.mark.parametrize("kind", ["force", "torque"])
def test_ref_body_equal_to_loaded_body_is_frame_body(kind):
    """ref_body = 受力零件 ⇔ frame: body；ref_body = ground ⇔ frame: ground（力看滑块径向位置，力矩看移动副的反力矩）"""
    if kind == "force":
        base = {"id": "F", "type": "force", "body": "slider", "point_mm": [R0 * 1000, 0, 0], "fx_n": 0.0, "fy_n": 0.02, "fz_n": 0}
    else:
        base = {"id": "F", "type": "torque", "body": "slider", "tx_n_m": 0.01, "ty_n_m": 0.0, "tz_n_m": 0.0}

    def out(f):
        _, r, d = _disk_slider(f)
        return np.r_[r, np.ravel(d["joints"]["P"]["torque_n_m"])]

    assert np.max(np.abs(out({**base, "frame": "body"}) - out({**base, "ref_body": base["body"]}))) < 1e-12
    assert np.max(np.abs(out({**base, "frame": "ground"}) - out({**base, "ref_body": "ground"}))) < 1e-12
    if kind == "torque":                           # 力矩跟着滑块转和不转，移动副的反力矩确实不同
        assert np.max(np.abs(out({**base, "frame": "body"}) - out({**base, "frame": "ground"}))) > 1e-3
