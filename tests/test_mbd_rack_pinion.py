"""齿轮齿条（wenquest-cad 细则-0.7.6 第十节 ①，对标 Adams 1.6）：FreeCAD 装配的 RackPinion 关节 → 传动比约束。

方向按纯滚动定：齿条速度 = ω × n（n 从小齿轮中心垂直指向齿条节线），与关节两侧谁先选、移动副轴朝哪无关。
标准题（手算）：节圆半径 20 mm，小齿轮绕 +z 以 60 rpm 转：
- 齿条在小齿轮上方（y = +20）：ω × n = 2π·(k × 20 j) = −125.66 i mm/s；在下方（y = −20）：+125.66 i；
- 齿条上加 100 N 沿 +x：小齿轮驱动力矩大小 = 100 × 0.020 = 2 N·m；
- 齿条节线离小齿轮中心和关节的节圆半径不一样时，按节圆半径算并提示。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd import assembly as A
from analysis.mbd.dae.run import run_model
from tests.test_mbd_assembly import asm, cube_solid, frame

R = 20.0


def _rp_asm(side=1.0, slider_z=(1, 0, 0), rack_first=True, dist=R):
    parts = [{"id": "Pinion", "label": "Pinion", "solids": [cube_solid((0, 0, 0))]},
             {"id": "Rack", "label": "Rack", "solids": [cube_solid((0, side * R, 0))]}]
    js = [{"id": "RP", "type": "Revolute", "part1": "Frame", "part2": "Pinion", "frame1": frame((0, 0, 0)), "frame2": frame((0, 0, 0))},
          {"id": "SL", "type": "Slider", "part1": "Frame", "part2": "Rack", "frame1": frame((0, side * R, 0), slider_z),
           "frame2": frame((0, side * R, 0), slider_z)}]
    fr_rack, fr_pin = frame((0, side * R, 0), (1, 0, 0)), frame((0, 0, 0))
    g = {"id": "G", "label": "齿轮齿条", "type": "RackPinion", "distance_mm": dist}
    if rack_first:
        g.update(part1="Rack", part2="Pinion", frame1=fr_rack, frame2=fr_pin)
    else:
        g.update(part1="Pinion", part2="Rack", frame1=fr_pin, frame2=fr_rack)
    return asm(parts, js + [g])


def _run(model, force=None):
    model["gravity_mm_s2"] = [0, 0, 0]
    model["motions"] = [{"id": "m", "joint": "RP", "dof": "rotation", "speed": 60}]
    if force:
        model["forces"] = [{"id": "F", "type": "force", "body": "Rack", "point_mm": [0, 0, 0], "fx_n": force, "fy_n": 0, "fz_n": 0}]
    model["analysis"] = {"type": "kinematic", "end_time_s": 0.1, "output_steps": 10}
    d, _ = run_model(model)
    return d


@pytest.mark.parametrize("side", [1.0, -1.0])
@pytest.mark.parametrize("slider_z", [(1, 0, 0), (-1, 0, 0)])
@pytest.mark.parametrize("rack_first", [True, False])
def test_rack_speed_follows_rolling(side, slider_z, rack_first):
    model, msgs = A.to_model(_rp_asm(side, slider_z, rack_first))
    assert len(model["couplers"]) == 1 and any("齿轮齿条" in m and "纯滚动" in m for m in msgs)
    d = _run(model)
    v = np.array(d["bodies"]["Rack"]["v_mm_s"])[:, 0] if "v_mm_s" in d["bodies"]["Rack"] else \
        np.gradient(np.array(d["bodies"]["Rack"]["cm_mm"])[:, 0], d["times_s"])
    want = -side * 2 * math.pi * R
    assert np.max(np.abs(v - want)) < 1e-6 * abs(want)


def test_rack_load_gives_pinion_torque():
    model, _ = A.to_model(_rp_asm())
    d = _run(model, force=100.0)
    eff = np.abs(np.array(d["motions"]["m"]["effort"]))
    assert np.max(np.abs(eff - 100.0 * R / 1000)) < 1e-9


def test_pitch_radius_from_joint_and_warning_when_geometry_differs():
    model, msgs = A.to_model(_rp_asm(dist=25.0))
    assert model["couplers"][0]["ratio"] == pytest.approx(-25.0 * math.pi / 180)
    assert any("不一样" in m for m in msgs)


def test_rack_pinion_needs_one_revolute_and_one_slider():
    a = _rp_asm()
    for j in a["joints"]:
        if j["id"] == "SL":
            j["type"] = "Revolute"
    with pytest.raises(A.AssemblyError) as e:
        A.to_model(a)
    assert any("齿轮齿条" in p for p in e.value.problems)
