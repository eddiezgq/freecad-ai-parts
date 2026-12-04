"""问渠 CAD 0.7.3 性能第二轮：结果不变。
- 驱动行（转动、移动驱动）和传动比联动行改由成批的点积行合成：与逐行射流（原来的算法）比，值、一阶、二阶系数和雅可比差在舍入以内；
- 实体接触的“点在不在实体里、最近点”编译版与 numpy 版逐点相同。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from analysis.mbd.dae import contact as C
from analysis.mbd.dae import fast as FA
from analysis.mbd.dae import model as M

FIX = sorted((Path(__file__).resolve().parent / "fixtures" / "mbd-model" / "valid").glob("*.json"))

DRIVES = {"format": "mbd-model/1", "name": "drives", "gravity_mm_s2": [0, 0, -9810],
          "bodies": [{"id": "a", "mass_kg": 1, "cm_mm": [50, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}},
                     {"id": "b", "mass_kg": 1, "cm_mm": [150, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}},
                     {"id": "c", "mass_kg": 1, "cm_mm": [0, 200, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}},
                     {"id": "d", "mass_kg": 1, "cm_mm": [100, 200, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 1e-3}}],
          "joints": [{"id": "r1", "type": "revolute", "body_i": "ground", "body_j": "a", "point_mm": [0, 0, 0], "axis": [0, 0, 1]},
                     {"id": "r2", "type": "revolute", "body_i": "a", "body_j": "b", "point_mm": [100, 0, 0], "axis": [0, 1, 0]},
                     {"id": "t1", "type": "translational", "body_i": "ground", "body_j": "c", "point_mm": [0, 200, 0],
                      "axis": [1, 0, 0]},
                     {"id": "t2", "type": "translational", "body_i": "c", "body_j": "d", "point_mm": [100, 200, 0],
                      "axis": [0, 0, 1]}],
          "motions": [{"id": "m1", "joint": "r1", "dof": "rotation", "function": "30*SIN(2*PI*time)"},
                      {"id": "m3", "joint": "t1", "dof": "translation", "function": "5*time*time"}],
          "couplers": [{"id": "k1", "joint_i": "r1", "joint_j": "r2", "ratio": -2.5},
                       {"id": "k2", "joint_i": "t1", "joint_j": "t2", "ratio": 0.5}],
          "analysis": {"type": "dynamic", "end_time_s": 0.1}}


def _models():
    out = [(p.name, json.loads(p.read_text(encoding="utf-8"))["instance"], p.parent) for p in FIX]
    return out + [("drives", DRIVES, None)]


@pytest.mark.parametrize("flag", ["0", "1"])
@pytest.mark.parametrize("case", _models(), ids=lambda c: c[0])
def test_derived_rows_equal_row_jets(case, flag, monkeypatch):
    monkeypatch.setenv("FAP_MBD_FAST", flag)
    _name, m, base = case
    s = M.build(m, base)
    rng = np.random.default_rng(3)
    q = s.q0() + 1e-3 * rng.standard_normal(s.n)
    qd = rng.standard_normal(s.n)
    a = s._phi3(q, qd, 0.37, 1.0, s.rows, 3)
    b = np.array([[j.v, j.d, j.dd] for j in s.phi_jets(q, qd, 0.37, 1.0, s.rows)]).T
    assert np.abs(a - b).max(initial=0.0) < 1e-12
    assert np.abs(s.jac(q, 0.37) - s._jac_rows(q, 0.37, s.rows)).max(initial=0.0) < 1e-12


def test_drive_model_uses_the_batched_path():
    s = M.build(DRIVES)
    kinds = sorted(r.kind for _n, r, _i in s._plan(s.rows)["derived"])
    assert kinds == ["couple", "couple", "rdrive", "tdrive"]


def _l_block():
    """不凸 L 形实体，闭合三角网格（单位 mm → m，与模型里的实体一致）"""
    from tests.test_mbd_solid_contact import extrude

    v, f = extrude([(-60, -40), (60, -40), (60, 40), (20, 40), (20, 0), (-60, 0)], -20, 0)
    return np.asarray(v, float) * 1e-3, f


@pytest.mark.skipif(not FA.AVAILABLE, reason="没装 numba")
def test_compiled_points_in_solid_equal_numpy(monkeypatch):
    v, f = _l_block()
    so = C.Solid("L", 0, v, f, None).placed(np.zeros(3), np.eye(3))
    rng = np.random.default_rng(5)
    P = so["lo"] - 0.005 + (so["hi"] - so["lo"] + 0.01) * rng.random((400, 3))
    got = {}
    for flag in ("0", "1"):
        monkeypatch.setenv("FAP_MBD_FAST", flag)
        got[flag] = C._points_in_solid(P, so)
    assert len(got["0"]) == len(got["1"]) > 20
    for (p0, q0, d0), (p1, q1, d1) in zip(got["0"], got["1"], strict=True):
        assert np.abs(p0 - p1).max() == 0 and np.abs(q0 - q1).max() < 1e-12 and abs(d0 - d1) < 1e-12
