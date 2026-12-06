"""静平衡：刚的衬套挂在质心偏一点点的零件上（问渠 CAD 0.7.6 第 5 步发现）。

FreeCAD 算出的质心带 1e-16 mm 的舍入（三个方向都有），衬套点在名义质心上，刚度 2000 / 3000 / 5000 N/mm：
scipy 的 hybr 停在残差 0.2 N 不动、报“静平衡没找到”；现在改用分组差分牛顿法再解。标准题：静变形 = m·g/k。
"""
import pytest

from analysis.mbd.dae.run import run_model

CM = [2.1991297671775105e-16, -9.094947017729284e-17, 9.313225746154787e-16]
K = [2000.0, 3000.0, 5000.0]
G = 9806.65


def _model(axis):
    g = [0.0, 0.0, 0.0]
    g[axis] = -G
    return {"format": "mbd-model/1", "name": "发动机悬置", "gravity_mm_s2": g,
            "bodies": [{"id": "e", "mass_kg": 7.8, "cm_mm": CM, "inertia_kg_m2": {"ixx": 0.013, "iyy": 0.013, "izz": 0.013}}],
            "joints": [], "forces": [{"id": "b1", "type": "bushing", "body_i": "ground", "body_j": "e", "point_mm": [0, 0, 0],
                                      "stiffness_n_per_mm": K, "rot_stiffness_n_m_per_deg": [50.0] * 3}],
            "analysis": {"type": "static", "end_time_s": 1, "output_steps": 100}}


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_stiff_bushing_static_deflection(axis):
    d, _ = run_model(_model(axis))
    cm = d["bodies"]["e"]["cm_mm"][-1]
    assert CM[axis] - cm[axis] == pytest.approx(7.8 * G / 1000 / K[axis], rel=1e-9)
