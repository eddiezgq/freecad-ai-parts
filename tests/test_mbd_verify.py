"""计算前检查模型（analysis/mbd/dae/verify.py；wenquest-cad 细则-0.7.6 第九节第 1 项，对标 Adams 1.18 Model Verify）。

标准题（手算）：
- 平面四连杆、四个转动副：Grübler 6×3 − 5×4 = −2，实际自由度 1 → 冗余 3 条（空间里平面机构的经典过约束）；
- 同一机构 B 转动、C 换球铰、D 换圆柱副：6×3 − 5 − 5 − 3 − 4 = 1，自由度 1、冗余 0；
- 多加一个与 A 同轴的转动副：冗余多 5 条；
- 零件没连运动副：报出名字；质量为 0、惯量不正定：报出是哪个零件；
- 两个驱动加在自由度 1 的机构上：锁死；运动学分析驱动不够：提示还剩几个自由度。
"""

from __future__ import annotations

import math

import pytest

from analysis.mbd.dae.verify import check_model
from tests.test_mbd_dae import box, model, rev

A_, B_, C_, D_ = 40.0, 120.0, 80.0, 100.0


def _pts():
    th0 = math.radians(60)
    Bx, By = A_ * math.cos(th0), A_ * math.sin(th0)
    dd = math.hypot(D_ - Bx, -By)
    al = math.acos((B_ * B_ + dd * dd - C_ * C_) / (2 * B_ * dd))
    base = math.atan2(-By, D_ - Bx)
    return Bx, By, Bx + B_ * math.cos(base + al), By + B_ * math.sin(base + al)


def _bodies():
    Bx, By, Cx, Cy = _pts()
    return [box("crank", 0.1, (Bx / 2, By / 2, 0)), box("coupler", 0.2, ((Bx + Cx) / 2, (By + Cy) / 2, 0)),
            box("rocker", 0.15, ((Cx + D_) / 2, Cy / 2, 0))]


def _sph(i, a, b, p):
    return {"id": i, "type": "spherical", "body_i": a, "body_j": b, "point_mm": list(p)}


def _cyl(i, a, b, p):
    return {"id": i, "type": "cylindrical", "body_i": a, "body_j": b, "point_mm": list(p), "axis": [0, 0, 1]}


DRIVE = [{"id": "m", "joint": "A", "dof": "rotation", "speed": 60}]
KIN = {"type": "kinematic", "end_time_s": 1}


def _all_rev():
    Bx, By, Cx, Cy = _pts()
    return [rev("A", "ground", "crank", (0, 0, 0)), rev("B", "crank", "coupler", (Bx, By, 0)),
            rev("C", "coupler", "rocker", (Cx, Cy, 0)), rev("D", "ground", "rocker", (D_, 0, 0))]


def _rrsc():
    Bx, By, Cx, Cy = _pts()
    return [rev("A", "ground", "crank", (0, 0, 0)), rev("B", "crank", "coupler", (Bx, By, 0)),
            _sph("C", "coupler", "rocker", (Cx, Cy, 0)), _cyl("D", "ground", "rocker", (D_, 0, 0))]


def _levels(r, level):
    return [i for i in r["items"] if i["level"] == level]


def test_planar_four_bar_with_four_revolutes_has_three_redundant():
    r = check_model(model(_bodies(), _all_rev(), DRIVE, analysis_=KIN))
    assert (r["dof"], r["grubler"], r["redundant"], r["free_dof"]) == (1, -2, 3, 0)
    assert r["ok"] and r["redundant_joints"]
    assert _levels(r, "warning")[0]["joints"] == r["redundant_joints"]


def test_rrsc_four_bar_has_no_redundancy():
    r = check_model(model(_bodies(), _rrsc(), DRIVE, analysis_=KIN))
    assert (r["dof"], r["grubler"], r["redundant"], r["free_dof"]) == (1, 1, 0, 0)
    assert r["ok"] and not _levels(r, "warning") and not _levels(r, "error")


def test_extra_coaxial_revolute_adds_five_redundant():
    J = _rrsc() + [rev("A2", "ground", "crank", (0, 0, 5))]
    r = check_model(model(_bodies(), J, DRIVE, analysis_=KIN))
    assert (r["dof"], r["redundant"]) == (1, 5)


def test_loose_body_is_named():
    bodies = _bodies() + [box("lid", 0.05, (0, 0, 80))]
    r = check_model(model(bodies, _rrsc(), DRIVE, analysis_=KIN))
    assert r["loose_bodies"] == ["lid"]
    w = [i for i in _levels(r, "warning") if "lid" in i["bodies"]]
    assert w and "lid" in w[0]["text"]


def test_two_drives_on_one_dof_is_locked():
    drives = DRIVE + [{"id": "m2", "joint": "D", "dof": "rotation", "speed": 30}]
    r = check_model(model(_bodies(), _rrsc(), drives, analysis_=KIN))
    assert not r["ok"]
    assert any("锁死" in i["text"] for i in _levels(r, "error"))


def test_kinematic_without_enough_drives_warns():
    r = check_model(model(_bodies(), _rrsc(), [], analysis_=KIN))
    assert r["free_dof"] == 1
    assert any("还剩 1 个自由度" in i["text"] for i in _levels(r, "warning"))


@pytest.mark.parametrize("bad", [{"mass_kg": 0.0}, {"inertia_kg_m2": {"ixx": 1e-4, "iyy": 1e-4, "izz": -1e-4}}])
def test_bad_mass_or_inertia_is_an_error(bad):
    bodies = _bodies()
    bodies[1].update(bad)
    r = check_model(model(bodies, _rrsc(), DRIVE, analysis_=KIN))
    assert not r["ok"]
    assert any(i["bodies"] == ["coupler"] or "coupler" in i["text"] for i in _levels(r, "error"))
