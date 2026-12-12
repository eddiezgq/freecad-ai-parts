"""滚动轴承（ADR-0230，wenquest-cad 细则-0.7.6 第十四节 4，对标 Adams Machinery 轴承）。不联网、不调用 LLM。

标准题：
- 寿命（ISO 281）：NSK 6000（零件库，C = 5050 N）装在转动副上，轴 1000 rpm、径向载荷 1000 N：
  L10 = (C/P)³ × 10⁶ 转 = 1.28788e8 转，L10h = L10 / (60 × 1000) = 2146.5 h；
- 弹性支承：径向 F = k·δ^1.5（球轴承赫兹接触），静载 W 时 δ = (W/k)^(1/1.5)；
- 当量动载荷：深沟球有轴向力时按 ISO 281 表 3 查 e、Y（X = 0.56）；缺 f0 记 unknown，不估。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae import machinery as MACH
from analysis.mbd.dae import run as R
from kb.validation import errors
from tests.verification import record

C, C0 = 5050.0, 1970.0


def _shaft_model(bearing, extra_joints=(), forces=(), analysis=None, motions=()):
    m = {"format": "mbd-model/1", "name": "轴承", "gravity_mm_s2": [0, 0, 0],
         "bodies": [{"id": "shaft", "mass_kg": 0.5, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1e-4, "iyy": 1e-4, "izz": 2e-5}}],
         "joints": list(extra_joints), "motions": list(motions),
         "forces": [bearing, *forces], "analysis": analysis or {"type": "static"}}
    assert not errors("mbd-model.schema.json", m)
    return m


def test_joint_mode_life_matches_iso281():
    jr = {"id": "R", "type": "revolute", "body_i": "ground", "body_j": "shaft", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}
    b = {"id": "B", "type": "bearing", "joint": "R", "bearing_kind": "deep_groove", "dynamic_load_rating_n": C,
         "static_load_rating_n": C0, "part": "bearing.nsk-ltd.6000"}
    load = {"id": "W", "type": "force", "body": "shaft", "point_mm": [0, 0, 0], "frame": "ground", "fx_n": 0, "fy_n": 1000.0, "fz_n": 0}
    m = _shaft_model(b, [jr], [load], {"type": "kinematic", "end_time_s": 0.06, "output_steps": 60},
                     [{"id": "spin", "joint": "R", "dof": "rotation", "function": "6000*time"}])
    data, _ = R.run_model(m)
    mc = data["machinery"]["B"]
    assert mc["radial_n"][10] == pytest.approx(1000.0, rel=1e-9) and mc["axial_n"][10] == pytest.approx(0.0, abs=1e-9)
    life = mc["life"]
    want = (C / 1000.0) ** 3 * 1e6
    record(("深沟球轴承 L10 寿命", "deep-groove ball bearing L10 life"), life["l10_rev"], want, tol=1e-9, unit="rev",
           formula="L10 = (C/P)³ × 10⁶")
    assert life["status"] == "ok"
    assert life["l10_rev"] == pytest.approx(want, rel=1e-9)
    assert life["mean_speed_rpm"] == pytest.approx(1000.0, rel=1e-9)
    assert life["l10_h"] == pytest.approx(want / 60000.0, rel=1e-9)


def test_elastic_bearing_hertz_static_deflection():
    k, W = 3.0e4, 500.0
    b = {"id": "B", "type": "bearing", "body_i": "ground", "body_j": "shaft", "point_mm": [0, 0, 0], "axis": [0, 0, 1],
         "bearing_kind": "deep_groove", "dynamic_load_rating_n": C, "radial_stiffness_n_per_mm": k, "radial_exponent": 1.5,
         "axial_stiffness_n_per_mm": 1.0e4, "tilt_stiffness_n_m_per_deg": 100.0}
    stop = {"id": "S", "type": "rotational_spring_damper", "body_i": "ground", "body_j": "shaft", "axis": [0, 0, 1],
            "stiffness_n_m_per_deg": 1.0}
    load = {"id": "W", "type": "force", "body": "shaft", "point_mm": [0, 0, 0], "frame": "ground", "fx_n": W, "fy_n": 0, "fz_n": 0}
    data, _ = R.run_model(_shaft_model(b, forces=[stop, load]))
    dx = data["bodies"]["shaft"]["cm_mm"][-1][0]
    want = (W / k) ** (1 / 1.5)
    record(("球轴承赫兹径向变形", "ball bearing Hertz radial deflection"), dx, want, tol=1e-6, unit="mm", formula="δ = (W/k)^(1/1.5)")
    assert dx == pytest.approx(want, rel=1e-6)
    mc = data["machinery"]["B"]
    assert mc["radial_n"][-1] == pytest.approx(W, rel=1e-6)
    assert mc["radial_deflection_mm"][-1] == pytest.approx(want, rel=1e-6)
    assert mc["life"]["status"] == "unknown"                       # 静平衡：轴没转，不算疲劳寿命


def test_equivalent_load_iso281_table():
    b = {"kind_b": "deep_groove", "C": C, "C0": C0, "f0": 12.3, "p": 3.0}
    x = 12.3 * 500 / C0
    e = 0.34 + (x - 2.07) / (3.45 - 2.07) * (0.38 - 0.34)
    Y = 1.31 + (x - 2.07) / (3.45 - 2.07) * (1.15 - 1.31)
    assert 500 / 1000 > e
    assert MACH.equivalent_load(b, 1000.0, 500.0) == pytest.approx(0.56 * 1000 + Y * 500, rel=1e-12)
    assert MACH.equivalent_load(b, 1000.0, 50.0) == 1000.0                     # Fa/Fr ≤ e：P = Fr
    assert MACH.equivalent_load({**b, "f0": None}, 1000.0, 500.0) is None       # 缺 f0：unknown，不估
    assert MACH.equivalent_load({**b, "kind_b": "angular_contact"}, 1000.0, 500.0) is None
    assert MACH.equivalent_load({**b, "kind_b": "cylindrical_roller"}, 1000.0, 0.0) == 1000.0


def test_life_variable_load_weighted_by_revolutions():
    b = {"kind_b": "deep_groove", "C": C, "C0": C0, "f0": None, "p": 3.0}
    t = np.linspace(0, 2, 2001)
    Fr = np.where(t < 1, 1000.0, 2000.0)
    w = np.full_like(t, 1000 * 2 * math.pi / 60)
    life = MACH.bearing_life(b, t, Fr, np.zeros_like(t), w)
    Pm = ((1000 ** 3 + 2000 ** 3) / 2) ** (1 / 3)
    assert life["equivalent_load_n"] == pytest.approx(Pm, rel=1e-3)          # 1 ms 一格，跳变那一格按梯形平均
    life = MACH.bearing_life({**b, "f0": None}, t, Fr, np.full_like(t, 100.0), w)
    assert life["status"] == "unknown" and "f0" in life["reason"]


def test_bad_bearing_rejected():
    from analysis.mbd.dae.model import ModelError

    b = {"id": "B", "type": "bearing", "joint": "nope", "bearing_kind": "deep_groove", "dynamic_load_rating_n": C}
    with pytest.raises(ModelError, match="转动副"):
        R.run_model(_shaft_model(b))
