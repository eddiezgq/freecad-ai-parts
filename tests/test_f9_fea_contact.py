"""F9 零件变形的有限元点弹簧（ADR-0184 第 1 节）：对照静定解、刚体弹性接触解（engine/workholding/elastic.py）、预载两步法。
要 gmsh + CalculiX；块体 200 × 120 × 40 钢，弹簧刚度取软（1000 N/mm），块体本身的变形可以忽略，结果应与刚体模型一致。"""

from __future__ import annotations

import numpy as np
import pytest

from engine.workholding.elastic import Spring, solve
from tests.test_fea_bench import _need_fea, _write

K = 1000.0


def block(tmp_path):
    return _write(tmp_path / "block.step", lambda o: o.addBox(0, 0, 0, 200, 120, 40))      # 面 5 底、6 顶


def study(step, pts, loads, ks=None, preload=None, mesh=12):
    sup = [{"type": "point_spring", "body": "b", "faces": [5], "name": n, "point_mm": p, "direction": [0, 0, 1], "radius_mm": 6,
            "normal_stiffness_n_per_mm": (ks or {}).get(n, K), "tangential_stiffness_n_per_mm": K} for n, p in pts.items()]
    for s in sup:
        if preload and s["name"] in preload:
            s["preload_n"] = preload[s["name"]]
    return {"format": "fea-study/1", "name": "t", "bodies": [{"id": "b", "step_path": step, "material": "45-QT"}],
            "supports": sup, "loads": loads, "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": mesh}}


def force(name, p, v, face=6):
    return {"type": "patch_force", "body": "b", "faces": [face], "name": name, "point_mm": p, "radius_mm": 6, "vector_n": v}


def ccx():
    from analysis.common.solvers import find_ccx

    return find_ccx()


def test_three_springs_statically_determinate(tmp_path):
    """三点支承、载荷在三点形心正上方：各 F/3（片上权重调到合力正好落在给定点，静定反力误差 < 0.1 %）"""
    _need_fea()
    from analysis.fea import fixture_contact as FC

    pts = {"A1": [20, 15, 0], "A2": [180, 15, 0], "A3": [100, 105, 0]}
    r = FC.solve(study(block(tmp_path), pts, [force("P", [100, 45, 40], [0, 0, -300])]), ccx())
    assert r["status"] == "ok" and not r["removed"]
    for n in pts:
        assert r["points"][n]["normal_n"] == pytest.approx(100.0, rel=1e-3)
    d = FC.face_displacement(r["surface"], [5], (0, 0, 1))
    assert d["min_mm"] == pytest.approx(-0.1, rel=0.05)                  # 软弹簧压下 F/(3k) = 0.1 mm


def test_lift_off_matches_rigid_elastic_model(tmp_path):
    """四角支承、A1 刚度加倍、压在 A3 附近：A1 受拉离开；其余三点与刚体弹性接触解相差不到总载荷的 1 %"""
    _need_fea()
    from analysis.fea import fixture_contact as FC

    pts = {"A1": [20, 15, 0], "A2": [180, 15, 0], "A3": [180, 105, 0], "A4": [20, 105, 0]}
    ks = {"A1": 2 * K}
    r = FC.solve(study(block(tmp_path), pts, [force("P", [170, 100, 40], [0, 0, -400])], ks), ccx())
    sp = [Spring(n, tuple(p), (0, 0, 1), 0.0, k_t=K, k_n=ks.get(n, K)) for n, p in pts.items()]
    e = solve(sp, [((0, 0, -400.0), (170, 100, 40))])
    assert r["status"] == "ok" and r["removed"] == ["A1"] and e.separated == ("A1",)
    for n in pts:
        assert abs(r["points"][n]["normal_n"] - e.normal[n]) < 0.01 * 400


def test_preload_two_steps_matches_rigid_model(tmp_path):
    """顶面锁住的支承带 300 N 预载（推零件向下），之后在中心再压 400 N：
    刚体模型（先力控平衡出锁住位置、再锁成弹簧）给的分力，有限元两步叠加要对上"""
    _need_fea()
    from analysis.fea import fixture_contact as FC

    pts = {"A1": [20, 15, 0], "A2": [180, 15, 0], "A3": [180, 105, 0], "A4": [20, 105, 0]}
    st = study(block(tmp_path), pts, [force("P", [100, 60, 40], [0, 0, -400])])
    st["supports"].append({"type": "point_spring", "body": "b", "faces": [6], "name": "W", "point_mm": [100, 60, 40],
                           "direction": [0, 0, -1], "radius_mm": 6, "normal_stiffness_n_per_mm": K, "preload_n": 300.0})
    st["loads"] = [force("P", [60, 30, 40], [0, 0, -400])]
    r = FC.solve(st, ccx())
    sp = [Spring(n, tuple(p), (0, 0, 1), 0.0, k_t=K, k_n=K) for n, p in pts.items()]
    sp.append(Spring("W", (100, 60, 40), (0, 0, -1), 0.0, k_n=K, preload=300.0))
    e = solve(sp, [((0, 0, -400.0), (60, 30, 40))])
    assert r["status"] == "ok"
    for n in [*pts, "W"]:
        assert abs(r["points"][n]["normal_n"] - e.normal[n]) < 0.01 * 700, (n, r["points"][n]["normal_n"], e.normal[n])


def test_face_displacement_rigid_part_removed():
    """面上位移：极差含刚体转动，扣掉最小二乘平面后的形状误差为 0（纯刚体）；再加一个中间凸起就看得出来"""
    from analysis.fea.fixture_contact import face_displacement

    xs, ys = np.meshgrid(np.linspace(0, 100, 5), np.linspace(0, 50, 3))
    P = np.c_[xs.ravel(), ys.ravel(), np.zeros(xs.size)]
    U = np.zeros_like(P)
    U[:, 2] = 0.001 * P[:, 0] + 0.002
    tri = np.array([[0, 1, 5], [1, 6, 5], [6, 7, 11]], np.int32)
    surf = {"positions": P, "u": U, "triangles": tri, "face_of_triangle": np.array([3, 3, 3], np.int32)}
    d = face_displacement(surf, [3], (0, 0, 1))
    assert d["form_mm"] == pytest.approx(0.0, abs=1e-12) and d["range_mm"] > 0
    U[6, 2] += 0.01
    assert face_displacement(surf, [3], (0, 0, 1))["form_mm"] > 0.005
    with pytest.raises(ValueError, match="没有面"):
        face_displacement(surf, [9])
