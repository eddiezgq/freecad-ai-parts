"""整机装配的零件放置用刚体变换（ADR-0203）。

标准题：
- 带倒圆的圆盘 + 套管（舵盘法兰）放到任意位姿（含转 180°）后：
  - 面仍是平面、圆柱、圆环等解析面，没有 B 样条；
  - 体积与放置前相同（差 < 1e-6 相对）；
  - 重心 = R·c + t。
- 位姿不是刚体（带缩放）就报错。
- 教学臂案例：j1 舵盘法兰体积 = 自适应积分的准值 18120.3 mm³（wenquest-cad docs/诊断/OCCT读回STEP体积.md），
  改前的一般仿射放置记成 18268.7（偏大 0.82 %）。
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np
import pytest

if os.environ.get("CI"):
    import gmsh  # noqa: F401 — CI 中必须装（ADR-0056）
else:
    pytest.importorskip("gmsh")

from assist import robot_cad as RC

ROOT = Path(__file__).resolve().parents[1]


def _rot(axis, ang):
    a = np.asarray(axis, float) / np.linalg.norm(axis)
    K = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    return np.eye(3) + math.sin(ang) * K + (1 - math.cos(ang)) * K @ K


def _pose(R, t):
    A = np.eye(4)
    A[:3, :3], A[:3, 3] = R, t
    return A


def _surface_types(tag):
    import gmsh

    faces = gmsh.model.getBoundary([(3, tag)], combined=False, oriented=False)
    return {gmsh.model.getType(2, abs(t)) for _d, t in faces}


@pytest.mark.parametrize("R", [
    _rot([0.3, -0.5, 0.8], 1.234),
    _rot([1, 1, 0], math.pi),               # 转 180°
    _rot([0, 0, 1], 0.0),                   # 只平移
])
def test_rigid_placement_keeps_analytic_faces_volume_and_cog(R):
    import gmsh

    from analysis.fea.geometry import _gmsh

    _gmsh()
    gmsh.clear()
    gmsh.model.add("place")
    sec = {"shape": "circle", "outer": 25.0, "inner": 21.0}
    tag, _info = RC.flange(sec)
    occ = RC._occ()
    occ.synchronize()
    v0 = occ.getMass(3, tag)
    c0 = np.array(occ.getCenterOfMass(3, tag))
    t = np.array([12.5, -40.0, 230.0])
    RC._place(tag, _pose(R, t))
    occ.synchronize()
    types = _surface_types(tag)
    assert not any("BSpline" in s for s in types), types
    assert abs(occ.getMass(3, tag) - v0) < 1e-6 * v0
    assert np.allclose(occ.getCenterOfMass(3, tag), R @ c0 + t, atol=1e-6)
    gmsh.clear()


def test_non_rigid_pose_is_rejected():
    import gmsh

    from analysis.fea.geometry import _gmsh

    _gmsh()
    gmsh.clear()
    gmsh.model.add("place")
    tag = RC._box(0, 10, 0, 10, 0, 10)
    with pytest.raises(RC.CadError):
        RC._place(tag, _pose(np.diag([1.0, 1.0, 1.01]), np.zeros(3)))
    gmsh.clear()


def test_teaching_arm_j1_flange_volume_is_exact():
    cad = json.loads((ROOT / "examples/robots/teaching-arm/out/cad/cad-result.json").read_text(encoding="utf-8"))
    j1 = next(p for p in cad["parts"] if p["name"] == "j1 舵盘法兰")
    assert abs(j1["volume_mm3"] - 18120.3) <= 0.5
