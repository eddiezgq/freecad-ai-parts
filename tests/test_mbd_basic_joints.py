"""五种基本副（ADR-0149；问渠 CAD 0.6 细则第 1 项；《多体动力学》书第 4 章线索第 12 条）。

一面两销：面（planar）+ 圆柱销（point_on_line，线沿台面法向）+ 菱形销（point_on_plane，法向垂直于两销连线）
= 3 + 2 + 1 = 6 行，冗余 0、自由度 0；面 + 两个圆柱销 = 7 行，冗余 1。
"""

from __future__ import annotations

import math

import pytest

from analysis.mbd.dae.model import ModelError
from analysis.mbd.dae.run import run_model

INERT = {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}


def model(joints, *, gravity=(0, 0, -9810), kind="kinematic", end=0.1, bodies=("plate",), motions=()):
    return {"format": "mbd-model/1", "name": "basic joints", "gravity_mm_s2": list(gravity),
            "bodies": [{"id": b, "mass_kg": 1.0, "cm_mm": [50, 0, 0], "inertia_kg_m2": INERT} for b in bodies],
            "joints": joints, "motions": list(motions),
            "requests": [{"id": "r", "type": "point", "body": bodies[0], "point_mm": [50, 0, 0]}],
            "analysis": {"type": kind, "end_time_s": end, "output_steps": 10}}


def dof(d):
    return next(v for v in d["verification"] if v["key"] == "dof")


FACE = {"id": "face", "type": "planar", "body_i": "ground", "body_j": "plate", "point_mm": [50, 0, 0], "axis": [0, 0, 1]}
PIN1 = {"id": "pin1", "type": "point_on_line", "body_i": "ground", "body_j": "plate", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}
DIAMOND = {"id": "pin2", "type": "point_on_plane", "body_i": "ground", "body_j": "plate", "point_mm": [100, 0, 0], "axis": [0, 1, 0]}
PIN2 = dict(PIN1, id="pin2", point_mm=[100, 0, 0])


def test_face_round_pin_diamond_pin_is_exactly_constrained():
    d, _ = run_model(model([FACE, PIN1, DIAMOND]))
    v = dof(d)
    assert d["redundant_constraints"] == [] and v["value"] == 0 and v["grubler"] == 0 and v["status"] == "pass"


def test_face_and_two_round_pins_has_one_redundant():
    d, _ = run_model(model([FACE, PIN1, PIN2]))
    assert len(d["redundant_constraints"]) == 1 and dof(d)["value"] == 0


@pytest.mark.parametrize(("typ", "rows", "extra"), [
    ("point_on_plane", 1, {"axis": [0, 0, 1]}), ("point_on_line", 2, {"axis": [0, 0, 1]}), ("planar", 3, {"axis": [0, 0, 1]}),
    ("parallel_axes", 2, {"axis": [0, 0, 1]}), ("perpendicular_axes", 1, {"axis_i": [1, 0, 0], "axis_j": [0, 1, 0]})])
def test_each_joint_removes_its_rows(typ, rows, extra):
    j = {"id": "j", "type": typ, "body_i": "ground", "body_j": "plate", "point_mm": [50, 0, 0], **extra}
    d, _ = run_model(model([j], gravity=(0, 0, 0), kind="dynamic"))
    v = dof(d)
    assert v["value"] == 6 - rows and v["redundant"] == 0


def test_block_on_incline_slides_with_g_sin_theta():
    th = math.radians(20)
    j = {"id": "P", "type": "planar", "body_i": "ground", "body_j": "plate", "point_mm": [50, 0, 0],
         "axis": [0, -math.sin(th), math.cos(th)]}
    d, _ = run_model(model([j], kind="dynamic", end=1.0))
    p0, p1 = d["requests"]["r"]["pos_mm"][0], d["requests"]["r"]["pos_mm"][-1]
    s = math.dist(p0, p1)
    assert s == pytest.approx(0.5 * 9810 * math.sin(th), rel=1e-6)


def test_driving_a_basic_joint_is_a_model_error():
    with pytest.raises(ModelError, match="不能加"):
        run_model(model([FACE], motions=[{"id": "m", "joint": "face", "dof": "rotation", "speed": 10}]))


def test_perpendicular_axes_must_start_perpendicular():
    j = {"id": "pp", "type": "perpendicular_axes", "body_i": "ground", "body_j": "plate", "point_mm": [0, 0, 0],
         "axis_i": [1, 0, 0], "axis_j": [1, 1, 0]}
    with pytest.raises(ModelError, match="要垂直"):
        run_model(model([j]))
