"""螺旋副的螺纹摩擦、效率与自锁（ADR-0144 第二步；问渠 CAD 0.6 细则第 2 项；《多体动力学》书第 24 章线索第 36、41 条）。

书第 24 章断电滑行（mini-mbd/ch24_trans/trans.py 的 Screw，斜面模型）：丝杠 + 转子 1.2e-4 kg·m²、滑台 2 kg、负载 500 N，
从 100 rad/s 举升中断电。Tr16×4（导程 4、中径 14、牙型角 30°）μ 0.1：举升段角加速度 −5643.76 rad/s²，17.72 ms 停转后锁住；
滚珠（μ 0.005）−2784.99 rad/s²，35.91 ms 停转后反转，下放段 −2484.61 rad/s²。
这里写成一个螺母构件（转动惯量 1.2e-4、质量 2 kg）以螺旋副连地面，与书的“转子 + 滑台”动力学相同。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae.model import ModelError
from analysis.mbd.dae.run import run_model

P = 0.004 / (2 * math.pi)


def coast(mu, end=0.06, steps=600, integrator="DOP853"):
    w0 = 100.0
    return {"format": "mbd-model/1", "name": "coast", "gravity_mm_s2": [0, 0, 0],
            "bodies": [{"id": "nut", "mass_kg": 2.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1.2e-4, "iyy": 1e-3, "izz": 1e-3},
                        "w0_deg_s": [math.degrees(w0), 0, 0], "v0_mm_s": [P * w0 * 1000, 0, 0]}],
            "joints": [{"id": "S", "type": "screw", "body_i": "ground", "body_j": "nut", "point_mm": [0, 0, 0], "axis": [1, 0, 0],
                        "lead_mm": 4, "thread_friction": {"friction_coefficient": mu, "thread_angle_deg": 30, "pitch_diameter_mm": 14}}],
            "forces": [{"id": "F", "type": "force", "body": "nut", "point_mm": [0, 0, 0], "fx_n": -500}],
            "measures": [{"id": "w", "type": "joint_speed", "joint": "S"}],
            "analysis": {"type": "dynamic", "end_time_s": end, "output_steps": steps, "integrator": integrator}}


def _w(d):
    return np.asarray(d["times_s"]), np.radians(np.asarray(d["measures"]["w"]["values"]))


def test_trapezoidal_screw_stops_and_locks():
    d, msgs = run_model(coast(0.1))
    t, w = _w(d)
    assert (w[1] - w[0]) / (t[1] - t[0]) == pytest.approx(-5643.76, rel=1e-5)
    t_stop = t[np.flatnonzero(w < 0.01)[0]]
    assert t_stop == pytest.approx(0.01772, abs=1e-4)
    late = w[t > t_stop]
    assert late.min() > -1e-9 and abs(w[-1]) < 1e-5                         # 锁住：进静摩擦带后被拉到 0，不反转
    assert any("自锁" in m and "反驱效率 -0.137" in m for m in msgs)


def test_ball_screw_stops_then_back_drives():
    d, msgs = run_model(coast(0.005))
    t, w = _w(d)
    assert (w[1] - w[0]) / (t[1] - t[0]) == pytest.approx(-2784.99, rel=1e-5)
    k = np.flatnonzero(np.diff(np.sign(w)) != 0)[0]
    assert t[k] == pytest.approx(0.03591, abs=2e-4)
    assert (w[-1] - w[-11]) / (t[-1] - t[-11]) == pytest.approx(-2484.61, rel=1e-4)
    assert any("不自锁" in m for m in msgs)


def test_hht_refused_with_thread_friction():
    with pytest.raises(ModelError, match="stick_slip"):
        run_model(coast(0.1, end=0.01, integrator="HHT"))
