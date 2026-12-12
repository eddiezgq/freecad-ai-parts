"""皮带（ADR-0230，wenquest-cad 细则-0.7.6 第十四节 2，对标 Adams Machinery 带传动）。不联网、不调用 LLM。

标准题（手算）：两个同径带轮 r = 50 mm、中心距 300 mm，初拉力 F0 = 200 N，每段带 k = 500 N/mm，摩擦系数 μ = 0.3：
- 主动轮锁住、从动轮负载 T：静平衡时紧边 − 松边 = T / r，紧边 + 松边 = 2F0，从动轮转角 = T / (2k·r²)；
- 打滑极限（欧拉公式，包角 π）：F1 − F2 ≤ 2F0(e^{μθ} − 1)/(e^{μθ} + 1)，负载超过 T_slip = 这个值 × r 时从动轮以
  α = (T − T_slip)/J 加速；
- 大小轮 40 / 80 mm、主动轮匀速转几圈：稳态转速比 = r1 / r2（多圈转角不跳）；交叉带反向转。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae import run as R
from kb.validation import errors
from tests.verification import record

F0, K, MU = 200.0, 500.0, 0.3
J = 2e-3


def _model(r1=50.0, r2=50.0, load=0.0, motion="0", analysis=None, crossed=False, damping=0.0, a=300.0):
    body = {"mass_kg": 1.0, "inertia_kg_m2": {"ixx": J, "iyy": J, "izz": J}}
    belt = {"id": "BT", "type": "belt", "joint_i": "RA", "joint_j": "RB", "radius_i_mm": r1, "radius_j_mm": r2,
            "span_stiffness_n_per_mm": K, "preload_n": F0, "friction_coefficient": MU}
    if crossed:
        belt["crossed"] = True
    if damping:
        belt["damping_n_s_per_mm"] = damping
    m = {"format": "mbd-model/1", "name": "皮带", "gravity_mm_s2": [0, 0, 0],
         "bodies": [{"id": "A", "cm_mm": [0, 0, 0], **body}, {"id": "B", "cm_mm": [a, 0, 0], **body}],
         "joints": [{"id": "RA", "type": "revolute", "body_i": "ground", "body_j": "A", "point_mm": [0, 0, 0], "axis": [0, 0, 1]},
                    {"id": "RB", "type": "revolute", "body_i": "ground", "body_j": "B", "point_mm": [a, 0, 0], "axis": [0, 0, 1]}],
         "motions": [{"id": "drv", "joint": "RA", "dof": "rotation", "function": motion}],
         "forces": [belt, {"id": "L", "type": "torque", "body": "B", "tz_n_m": load}],
         "measures": [{"id": "wA", "type": "joint_speed", "joint": "RA"}, {"id": "wB", "type": "joint_speed", "joint": "RB"},
                      {"id": "thB", "type": "joint_angle", "joint": "RB"}],
         "analysis": analysis or {"type": "static"}}
    assert not errors("mbd-model.schema.json", m)
    return m


def test_static_tension_difference_and_rotation():
    T, r = 5.0, 0.05
    data, _ = R.run_model(_model(load=T))
    mc = data["machinery"]["BT"]
    assert mc["tight_n"][-1] - mc["slack_n"][-1] == pytest.approx(T / r, rel=1e-6)
    assert mc["tight_n"][-1] + mc["slack_n"][-1] == pytest.approx(2 * F0, rel=1e-6)
    th = abs(math.radians(data["measures"]["thB"]["values"][-1]))
    want = T / (2 * K * 1000 * r * r)
    record(("皮带静载从动轮转角", "belt static driven-pulley rotation"), th, want, tol=1e-6, unit="rad", formula="T/(2k·r²)")
    assert th == pytest.approx(want, rel=1e-6)
    assert mc["slip"][-1] is False and mc["wrap_angle_deg"] == pytest.approx(180.0)


def test_slip_above_euler_limit():
    e = math.exp(MU * math.pi)
    fmax = 2 * F0 * (e - 1) / (e + 1)
    T = 12.0
    t_slip = fmax * 0.05
    assert T > t_slip
    data, _ = R.run_model(_model(load=T, analysis={"type": "dynamic", "end_time_s": 0.2, "output_steps": 40,
                                                       "rtol": 1e-9, "atol": 1e-12}, damping=0.05))
    t = np.asarray(data["times_s"])
    w = np.radians(data["measures"]["wB"]["values"])
    late = t >= 0.1
    alpha = np.polyfit(t[late], w[late], 1)[0]
    want = (T - t_slip) / J
    record(("皮带打滑后从动轮角加速度", "belt slip driven-pulley angular acceleration"), abs(alpha), want, tol=1e-4,
           unit="rad/s²", formula="(T − F_max·r)/J，F_max = 2F0(e^{μθ}−1)/(e^{μθ}+1)")
    assert abs(alpha) == pytest.approx(want, rel=1e-4)
    mc = data["machinery"]["BT"]
    assert mc["slip_limit_n"] == pytest.approx(fmax, rel=1e-12) and any(mc["slip"])
    from analysis.mbd.dae import machinery as MACH

    assert any("打滑" in n for n in MACH.notes(data))


@pytest.mark.parametrize("crossed", [False, True])
def test_speed_ratio_over_several_turns(crossed):
    data, _ = R.run_model(_model(40.0, 80.0, load=0.5, motion="360*time", crossed=crossed, damping=0.2,
                                 analysis={"type": "dynamic", "end_time_s": 3.0, "output_steps": 60, "rtol": 1e-8, "atol": 1e-11}))
    wa = data["measures"]["wA"]["values"][-1]
    wb = data["measures"]["wB"]["values"][-1]
    assert wb / wa == pytest.approx(-0.5 if crossed else 0.5, rel=1e-3)
    assert not any(data["machinery"]["BT"]["slip"])


def test_bad_geometry_rejected():
    from analysis.mbd.dae.model import ModelError

    with pytest.raises(ModelError, match="半径之和"):
        R.run_model(_model(200.0, 200.0, crossed=True))
