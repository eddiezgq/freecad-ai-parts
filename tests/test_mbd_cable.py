"""绳索与滑轮（ADR-0230，wenquest-cad 细则-0.7.6 第十四节 6，对标 Adams Machinery 绳索）。不联网、不调用 LLM。

标准题（手算）：重物 m 挂在两股竖直绳上（动滑轮，n = 2），绳抗拉刚度 EA、自由长度 L0（两股 + 滑轮上那一段）：
- 静平衡：每股拉力 T = W / n，重物下降 y = W·L0 / (n²·EA)；
- 上下振动：等效刚度 n²·EA / L0，频率 f = √(n²·EA / (L0·m)) / (2π)；
- 向上推过 W：绳松弛，拉力为零。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae import run as R
from kb.validation import errors
from tests.verification import record

M, EA, H, D = 10.0, 2.0e5, 1000.0, 50.0
W = M * 9.81


def _model(analysis=None, push=0.0):
    pts = [{"body": "ground", "point_mm": [-D, 0, H]}, {"body": "block", "point_mm": [-D, 0, 0]},
           {"body": "block", "point_mm": [D, 0, 0]}, {"body": "ground", "point_mm": [D, 0, H]}]
    m = {"format": "mbd-model/1", "name": "滑轮组", "gravity_mm_s2": [0, 0, -9810.0],
         "bodies": [{"id": "block", "mass_kg": M, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 0.1, "iyy": 0.1, "izz": 0.1}}],
         "joints": [{"id": "S", "type": "translational", "body_i": "ground", "body_j": "block", "point_mm": [0, 0, 0],
                     "axis": [0, 0, 1]}],
         "forces": [{"id": "W1", "type": "cable", "points": pts, "axial_stiffness_n": EA},
                    {"id": "P", "type": "force", "body": "block", "point_mm": [0, 0, 0], "frame": "ground", "fx_n": 0, "fy_n": 0,
                     "fz_n": push}],
         "measures": [{"id": "z", "type": "joint_displacement", "joint": "S"}],
         "analysis": analysis or {"type": "static"}}
    assert not errors("mbd-model.schema.json", m)
    return m


L0 = 2 * H + 2 * D


def test_static_two_falls():
    data, _ = R.run_model(_model())
    y = -data["measures"]["z"]["values"][-1]
    want = W * L0 / (4 * EA)
    record(("滑轮组静伸长（两股）", "block-and-tackle static drop (two falls)"), y, want, tol=1e-6, unit="mm",
           formula="y = W·L0 / (n²·EA)")
    assert y == pytest.approx(want, rel=1e-6)
    assert data["machinery"]["W1"]["tension_n"][-1] == pytest.approx(W / 2, rel=1e-6)


def test_vibration_frequency():
    data, _ = R.run_model(_model({"type": "dynamic", "end_time_s": 1.0, "output_steps": 2000}))
    t = np.asarray(data["times_s"])
    z = np.asarray(data["measures"]["z"]["values"])
    x = z - z.mean()
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    fr = np.fft.rfftfreq(len(x), t[1] - t[0])
    k = int(np.argmax(spec[1:])) + 1
    a, b, c = spec[k - 1], spec[k], spec[k + 1]
    peak = (k + 0.5 * (a - c) / (a - 2 * b + c)) * (fr[1] - fr[0])
    want = math.sqrt(4 * EA / (L0 / 1000 * M)) / (2 * math.pi)
    assert peak == pytest.approx(want, rel=5e-3)


def test_slack_when_pushed_up():
    data, _ = R.run_model(_model({"type": "dynamic", "end_time_s": 0.2, "output_steps": 40}, push=3 * W))
    T = data["machinery"]["W1"]["tension_n"]
    assert T[-1] == 0.0 and data["machinery"]["W1"]["slack"][-1] is True
    z = data["measures"]["z"]["values"][-1] / 1000
    assert z == pytest.approx(0.5 * (3 * W - W) / M * 0.2 ** 2, rel=1e-6)          # 松了以后只受推力和重力
