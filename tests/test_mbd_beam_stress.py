"""梁应力（ADR-0221，对标 Adams 3.6 梁应力云图）的标准题：悬臂梁端部挂质量块，静平衡。

- 端部挠度 P·L³/(3EI)（已有梁的标准题；这里只确认模型对）；
- 弯矩沿梁线性：根部 P·L、中点 P·L/2、端部 0；
- 正应力 σ = M·c/I：根部 P·L·c/I，中点一半，端部 0（矩形 c = h/2，圆 c = d/2）；轴力 0。
"""
from __future__ import annotations

import math

import pytest

from analysis.mbd.dae.run import run_model

G = 9806.65
L = 200.0
M = 0.5


def _model(section, iz, iy, area, j_end_ground=False):
    beam = {"id": "b", "type": "beam", "body_i": "ground", "point_i_mm": [-L, 0, 0], "body_j": "m", "point_j_mm": [0, 0, 0],
            "y_axis": [0, 0, 1], "youngs_modulus_mpa": 210000, "shear_modulus_mpa": 80769, "area_mm2": area,
            "iyy_mm4": iy, "izz_mm4": iz, "ixx_mm4": iy + iz}
    if section:
        beam["section"] = section
    if j_end_ground:                     # 反过来：i 端是质量块、j 端是地面
        beam.update(body_i="m", point_i_mm=[0, 0, 0], body_j="ground", point_j_mm=[-L, 0, 0])
    return {"format": "mbd-model/1", "name": "悬臂梁", "gravity_mm_s2": [0, 0, -G],
            "bodies": [{"id": "m", "mass_kg": M, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1e-4, "iyy": 1e-4, "izz": 1e-4}}],
            "joints": [], "forces": [beam], "analysis": {"type": "static", "end_time_s": 1, "output_steps": 10}}


@pytest.mark.parametrize("flip", [False, True])
def test_rect_cantilever_stress_line(flip):
    b = h = 10.0
    I = b * h ** 3 / 12
    d, msgs = run_model(_model({"kind": "rect", "b": b, "h": h}, I, I, b * h, j_end_ground=flip))
    P = M * G / 1000                                            # N
    # 挠度确认（截面 y 轴竖直：z 向弯曲用 izz）
    assert -d["bodies"]["m"]["cm_mm"][-1][2] == pytest.approx(P * L ** 3 / (3 * 210000 * I), rel=1e-6)
    r = d["beams"]["b"]
    st = r["stations"]
    mb, sig, ax = r["bending_n_m"][-1], r["stress_mpa"][-1], r["axial_n"][-1]
    root = 0 if not flip else len(st) - 1                       # 根部在地面那一端
    tip = len(st) - 1 - root
    mid = len(st) // 2
    # 反过来时梁坐标系跟着 i 端（质量块）转了端部转角 θ ≈ 5.6e-4 rad：重力在梁轴上的分量 P·sinθ 记成轴力，
    # 应力多出 P·θ/A ≈ 3e-5 MPa（小转角线性梁本身的近似，量级 θ），所以放宽到 1e-4
    tol = 1e-4 if flip else 1e-6
    assert mb[root] == pytest.approx(P * L / 1000, rel=1e-6)        # N·m
    assert mb[mid] == pytest.approx(P * L / 2000, rel=1e-6)
    assert abs(mb[tip]) < 1e-9
    assert sig[root] == pytest.approx(P * L * (h / 2) / I, rel=tol)     # N·mm·mm/mm⁴ = MPa
    assert sig[mid] == pytest.approx(P * L * (h / 2) / I / 2, rel=tol)
    assert abs(sig[tip]) < (1e-9 if not flip else P * 1e-3 / (b * h))
    assert max(abs(x) for x in ax) < (1e-9 if not flip else P * 1e-3)
    assert r["max_stress_mpa"] == pytest.approx(sig[root]) and r["max_station"] == st[root]
    assert any("最大正应力" in m for m in msgs)


def test_round_section_and_no_section():
    dd = 12.0
    I = math.pi * dd ** 4 / 64
    d, _ = run_model(_model({"kind": "circle", "d": dd}, I, I, math.pi * dd * dd / 4))
    P = M * G / 1000
    assert d["beams"]["b"]["stress_mpa"][-1][0] == pytest.approx(P * L * (dd / 2) / I, rel=1e-6)
    d2, msgs = run_model(_model(None, I, I, math.pi * dd * dd / 4))
    assert "stress_mpa" not in d2["beams"]["b"] and d2["beams"]["b"]["bending_n_m"][-1][0] == pytest.approx(P * L / 1000, rel=1e-6)
    assert not any("最大正应力" in m for m in msgs)
