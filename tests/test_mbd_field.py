"""场力（ADR-0221，对标 Adams FIELD）的标准题。

1. 只填对角的场力与同参数衬套的静变形逐分量相同；
2. 加耦合项（Fx 随 θy、Ty 随 dx，对称）：静变形 x = K⁻¹F，F 为重力及其对作用点的力矩，对 numpy 解的线性方程组；
3. 不对称刚度：结果里有提示；动力学阻尼：阻尼矩阵对角时与衬套阻尼一致。
"""
from __future__ import annotations

import copy

import numpy as np
import pytest

from analysis.mbd.dae.run import run_model

G = 9806.65
M = 7.8
CM = [20.0, 0.0, 0.0]          # 质心在作用点 +x 20 mm：重力（−z）对作用点有力矩 r × F（沿 +y）


def _model(force, kind="static", g=(0.0, 0.0, -G)):
    an = {"type": kind, "end_time_s": 0.3, "output_steps": 300} if kind != "static" else {"type": "static", "end_time_s": 1, "output_steps": 10}
    return {"format": "mbd-model/1", "name": "场力", "gravity_mm_s2": list(g),
            "bodies": [{"id": "e", "mass_kg": M, "cm_mm": CM, "inertia_kg_m2": {"ixx": 0.013, "iyy": 0.013, "izz": 0.013}}],
            "joints": [], "forces": [force], "analysis": an}


KD = [2000.0, 3000.0, 5000.0, 400.0, 500.0, 600.0]           # N/mm ×3，N·m/° ×3


def _diag(v):
    return [[float(v[r]) if r == c else 0.0 for c in range(6)] for r in range(6)]


def _final(d):
    cm = np.asarray(d["bodies"]["e"]["cm_mm"][-1])
    return cm


def test_diagonal_field_equals_bushing():
    bush = {"id": "b", "type": "bushing", "body_i": "ground", "body_j": "e", "point_mm": [0, 0, 0],
            "stiffness_n_per_mm": KD[:3], "rot_stiffness_n_m_per_deg": KD[3:]}
    fld = {"id": "b", "type": "field", "body_i": "ground", "body_j": "e", "point_mm": [0, 0, 0], "stiffness_matrix": _diag(KD)}
    for g in ((0, 0, -G), (-G, 0, 0), (0, -G, 0)):
        a, _ = run_model(_model(bush, g=g))
        b, _ = run_model(_model(fld, g=g))
        assert np.allclose(_final(a), _final(b), rtol=0, atol=1e-12)
        assert np.allclose(a["bodies"]["e"]["euler_parameters"][-1], b["bodies"]["e"]["euler_parameters"][-1], rtol=0, atol=1e-12)


def test_coupled_field_static_is_k_inverse_f():
    K = np.array(_diag(KD))
    K[0, 4] = K[4, 0] = 900.0          # Fx 随 θy（N/°）、Ty 随 dx（N·m/mm）；K₀₀K₄₄ = 1e6 > 900²，仍正定
    fld = {"id": "f", "type": "field", "body_i": "ground", "body_j": "e", "point_mm": [0, 0, 0], "stiffness_matrix": K.tolist()}
    d, _ = run_model(_model(fld))
    # 小变形：平衡 K x = 外载（重力 m g 在作用点的力和力矩，x 的单位 mm、°）
    W = M * G / 1000                                     # N
    F = np.array([0, 0, -W, 0, 0, 0], float)
    r = np.array(CM) / 1000
    F[3:] = np.cross(r, F[:3])
    x = np.linalg.solve(K, F)
    cm = _final(d)
    # 质心位移 = 平移 + 小转角 × 质心臂
    th = np.radians(x[3:])
    exp = np.array(CM) + x[:3] + np.cross(th, np.array(CM))
    assert cm == pytest.approx(exp, abs=1e-5)          # 小转角线性化误差 ~1e-6 mm
    assert abs(x[0]) > 1e-3 and abs(cm[0] - CM[0]) > 1e-3     # 耦合真的起作用：没有耦合时 dx = 0


def test_asymmetric_field_warns():
    K = np.array(_diag(KD))
    K[0, 4] = 150.0
    fld = {"id": "f", "type": "field", "body_i": "ground", "body_j": "e", "point_mm": [0, 0, 0], "stiffness_matrix": K.tolist()}
    _, msgs = run_model(_model(fld))
    assert any("不对称" in m for m in msgs)


def test_reference_and_preload():
    # 零力位置 x₀ = 2 mm（z），无重力：静平衡就在 x₀；预载 +100 N（z）：位移 = x₀ + 100 / k
    fld = {"id": "f", "type": "field", "body_i": "ground", "body_j": "e", "point_mm": [0, 0, 0], "stiffness_matrix": _diag(KD),
           "reference": [0, 0, 2.0, 0, 0, 0], "preload": [0, 0, 100.0, 0, 0, 0]}
    d, _ = run_model(_model(fld, g=(0, 0, 0)))
    assert _final(d)[2] == pytest.approx(2.0 + 100.0 / KD[2], abs=1e-9)


def test_diagonal_damping_equals_bushing():
    C = [3.0, 3.0, 3.0, 0.02, 0.02, 0.02]
    bush = {"id": "b", "type": "bushing", "body_i": "ground", "body_j": "e", "point_mm": [0, 0, 0],
            "stiffness_n_per_mm": KD[:3], "rot_stiffness_n_m_per_deg": KD[3:],
            "damping_n_s_per_mm": C[:3], "rot_damping_n_m_s_per_deg": C[3:]}
    fld = {"id": "b", "type": "field", "body_i": "ground", "body_j": "e", "point_mm": [0, 0, 0],
           "stiffness_matrix": _diag(KD), "damping_matrix": _diag(C)}
    a, _ = run_model(_model(bush, kind="dynamic"))
    b, _ = run_model(_model(copy.deepcopy(fld), kind="dynamic"))
    assert np.allclose(a["bodies"]["e"]["cm_mm"], b["bodies"]["e"]["cm_mm"], rtol=0, atol=1e-9)
    assert np.allclose(a["force_elements"]["b"]["force_n"], b["force_elements"]["b"]["force_n"], rtol=0, atol=1e-6)
