"""转动副间隙的静平衡（wenquest-cad 细则-0.7.6 第十三节 1）：零件挂在水平销上、销过质心，绕销轴不受力矩（这个方向刚度 0）。
原来 hybr 停在残差 1.3e-5 N、牛顿法因矩阵奇异放弃，报“静平衡没找到”；改成最小二乘步后：偏心 = 间隙 + (W/k)^(1/e)。"""
from __future__ import annotations

import pytest

from analysis.mbd.dae.run import run_model

G = 9806.65


def _model(m, k, e=None):
    cl = {"radial_mm": 0.05, "stiffness_n_per_mm": k}
    if e is not None:
        cl["exponent"] = e
    return {"format": "mbd-model/1", "name": "间隙销", "gravity_mm_s2": [0, 0, -G],
            "bodies": [{"id": "b", "mass_kg": m, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1.3312e-4, "iyy": 1.3312e-4, "izz": 1.3312e-4}}],
            "joints": [{"id": "pin", "type": "revolute", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [0, 1, 0],
                        "clearance": cl}],
            "analysis": {"type": "static", "end_time_s": 1, "output_steps": 10}}


@pytest.mark.parametrize("m,k,e", [(0.4992, 20000.0, None), (0.4992, 20000.0, 1.5), (2.0, 10000.0, None)])
def test_clearance_static_eccentricity(m, k, e):
    d, _ = run_model(_model(m, k, e))
    W = m * G / 1000
    hand = 0.05 + (W / k) ** (1 / (e or 1.0))
    assert -d["bodies"]["b"]["cm_mm"][-1][2] == pytest.approx(hand, abs=1e-9)
