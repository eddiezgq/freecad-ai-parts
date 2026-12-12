"""HHT 的 α（wenquest-cad 细则-0.7.6 第十一节 ②，对标 Adams 2.3 求解器设置）：在面板里填 α，算无阻尼弹簧振子。

手算：α = 0 是梯形法，不耗散，振幅 10 个周期不变；α < 0 时每步振幅乘 HHT 的谱半径 ρ(α, ωh)
（Hilber–Hughes–Taylor 1977 的放大矩阵，步长 h 固定时）。步长取周期的 1/4，开头步长要从小涨上来，
所以只看后一半（步长已到上限）每一步的衰减。
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad

M_KG, K_N_MM = 1.0, 1.0
W = np.sqrt(K_N_MM * 1000 / M_KG)
T = 2 * np.pi / W


def rho(alpha, om):
    """HHT-α 无阻尼单自由度的放大矩阵谱半径（状态 x、h·v、h²·a）"""
    g, b = 0.5 - alpha, (1 - alpha) ** 2 / 4
    d = 1 + (1 + alpha) * b * om ** 2
    ax, av, aa = -om ** 2 / d, -om ** 2 * (1 + alpha) / d, -om ** 2 * (1 + alpha) * (0.5 - b) / d
    a = np.array([[1 + b * ax, 1 + b * av, 0.5 - b + b * aa], [g * ax, 1 + g * av, 1 - g + g * aa], [ax, av, aa]])
    return max(abs(np.linalg.eigvals(a)))


def oscillator(h, n):
    """1 kg 滑块挂在 1 N/mm 弹簧上（移动副），初始离平衡 0.1 mm"""
    return {"format": "mbd-model/1", "name": "oscillator", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "b", "mass_kg": M_KG, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1e-4, "iyy": 1e-4, "izz": 1e-4}}],
            "joints": [{"id": "S", "type": "translational", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}],
            "forces": [{"id": "k", "type": "spring_damper", "body_i": "ground", "point_i_mm": [0, 0, -100], "body_j": "b",
                        "point_j_mm": [0, 0, 0], "stiffness_n_per_mm": K_N_MM, "damping_n_s_per_mm": 0, "free_length_mm": 99.9,
                        "preload_n": 0}],
            "analysis": {"type": "dynamic", "end_time_s": n * h, "output_steps": n, "max_step_s": h, "rtol": 0.01, "atol": 0.01}}


def _amp(d):
    z = np.asarray(d["bodies"]["b"]["cm_mm"])[:, 2] + 0.1
    v = np.asarray(d["bodies"]["b"]["v_mm_s"])[:, 2]
    return np.sqrt(z ** 2 + (v / W) ** 2)


def test_ui_hht_alpha_matches_spectral_radius(gui, tmp_path):  # noqa: F811
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    path = tmp_path / "osc.json"
    path.write_text(json.dumps(oscillator(T / 4, 200)), encoding="utf-8")
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_model_file(str(path)) is True, panel.status.text()
        panel.integ.setCurrentIndex(panel.integ.findData("HHT"))
        got = {}
        for a in (0.0, -0.1, -0.3):
            panel.alpha.setText(f"{a:g}")
            assert panel.compute() is True, panel.status.text()
            _pump(gui, lambda: not panel.busy)
            assert panel.data is not None, panel.status.text()
            got[a] = _amp(panel.data)
        assert got[0.0][-1] == pytest.approx(0.1, rel=1e-6)                       # 不耗散：50 个周期振幅不变
        for a in (-0.1, -0.3):
            per_step = (got[a][200] / got[a][100]) ** (1 / 100)
            assert per_step == pytest.approx(rho(a, W * T / 4), rel=2e-4)
        assert got[-0.3][-1] < got[-0.1][-1] < got[0.0][-1]
    finally:
        panel.close()
