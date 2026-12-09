"""ADR-0201 细则 F1-1（受压附带屈曲）、F1-2（小变形越界）的回归题。

算例取自《有限元》书：第 31 章 ex31_4_wqfea.py（悬臂柱 10 × 10 × 200 mm、45-QT，底面固定、顶面轴向压力，
P_cr = π²EI/(4L²)）与第 30 章 ex30_4_wqfea.py（悬臂 200 × 10 × 10 mm，端部横向力 P = k·EI/L²）。
修复前：小变形静力 1.5 P_cr 判“通过”并给出安全系数；k = 5 的小变形解位移是 elastica 的 2 倍，仍判“通过”、没有提示。"""
from __future__ import annotations

import math

import gmsh
import numpy as np
import pytest

import analysis
from analysis.common import materials
from analysis.fea import safety
from tests.test_fea_bench import _faces, _need_fea
from tests.verification import record_verdict

L, B = 200.0, 10.0


def _box(tmp_path, dx, dy, dz, name):
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("m")                                   # 新模型：别的测试留下的 Gmsh 会话里可能还有零件
    gmsh.model.occ.addBox(0, 0, 0, dx, dy, dz)
    gmsh.model.occ.synchronize()
    step = str(tmp_path / f"{name}.step")
    gmsh.write(step)
    gmsh.finalize()
    return step, _faces(step)


def _E():
    return float(materials.get("45-QT")["elastic_modulus_mpa"])


def _study(step, f0, f1, vec, st):
    return {"format": "fea-study/1", "name": "f1", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
            "supports": [{"type": "fixed", "body": "b1", "faces": f0}],
            "loads": [{"type": "force", "body": "b1", "faces": f1, "vector_n": vec}], "steps": [st],
            "checks": {"convergence": False}}


def _column(tmp_path, ratio):
    step, fl = _box(tmp_path, B, B, L, f"col{ratio}")
    f0 = [f["id"] for f in fl if abs(f["center"][2]) < 1e-6]
    f1 = [f["id"] for f in fl if abs(f["center"][2] - L) < 1e-6]
    pcr = math.pi ** 2 * _E() * B ** 4 / 12 / (4 * L * L)
    return analysis.run("fea", _study(step, f0, f1, [0, 0, -ratio * pcr], {"id": "s1", "type": "static"}))


def _cantilever(tmp_path, k, large=False):
    step, fl = _box(tmp_path, L, B, B, f"beam{k}{large}")
    f0 = [f["id"] for f in fl if abs(f["center"][0]) < 1e-6]
    f1 = [f["id"] for f in fl if abs(f["center"][0] - L) < 1e-6]
    P = k * _E() * B ** 4 / 12 / L ** 2
    st = {"id": "s1", "type": "static", **({"large_deformation": True} if large else {})}
    return analysis.run("fea", _study(step, f0, f1, [0, -P, 0], st))


def _items(r):
    return {i["name"]: i for i in r["data"]["steps"][0]["trust"]["items"]}


def test_principal_min_and_rotation_helpers():
    s = {1: (-50.0, 10.0, 0, 0, 0, 0), 2: (0, 0, 0, 30.0, 0, 0)}
    assert safety.principal_min(s, [1, 2]) == pytest.approx([-50.0, -30.0])
    P = {1: np.zeros(3), 2: np.array([1.0, 0, 0]), 3: np.array([0, 1.0, 0]), 4: np.array([0, 0, 1.0])}
    th = 0.05                                             # 绕 z 轴小转角 θ：u = θ·(−y, x, 0)
    disp = {n: (-th * p[1], th * p[0], 0.0) for n, p in P.items()}
    assert safety.max_rotation(np.array([[1, 2, 3, 4]]), P, disp) == pytest.approx(th)
    assert safety.buckling_item([0.5])["verdict"] == "fail"
    assert safety.buckling_item([2.0])["verdict"] == "unknown"
    assert safety.buckling_item([-0.4, 5.0])["verdict"] == "pass"


def test_column_above_euler_load_fails(tmp_path):
    _need_fea()
    r = _column(tmp_path, 1.5)
    assert r["status"] == "ok", r["messages"]
    it = _items(r)["屈曲"]
    assert it["verdict"] == "fail" and it["buckling_factor"] == pytest.approx(1 / 1.5, rel=0.05)
    s = r["data"]["steps"][0]
    assert s["trust"]["verdict"] == "fail" and s.get("safety_factor") is None
    record_verdict(("悬臂柱 1.5 P_cr 小变形静力：附带屈曲判不通过", "cantilever column at 1.5 P_cr, linear static: buckling fail"),
                   it["verdict"], "fail")


def test_column_low_load_passes(tmp_path):
    _need_fea()
    r = _column(tmp_path, 0.2)
    it = _items(r)["屈曲"]
    assert it["verdict"] == "pass" and it["buckling_factor"] == pytest.approx(5.0, rel=0.05)
    assert "小变形假设" not in _items(r)
    record_verdict(("悬臂柱 0.2 P_cr：屈曲裕量 5 倍判通过", "cantilever column at 0.2 P_cr: buckling margin 5, pass"),
                   it["verdict"], "pass")


@pytest.mark.parametrize("k", [0.5, 1.0, 5.0])
def test_large_rotation_linear_flags_small_deformation(tmp_path, k):
    _need_fea()
    r = _cantilever(tmp_path, k)
    assert r["status"] == "ok", r["messages"]
    it = _items(r)["小变形假设"]
    assert it["verdict"] == "unknown" and "large_deformation" in it["text"]
    assert it["rotation_max_rad"] > 0.1
    assert r["data"]["steps"][0]["trust"]["verdict"] == ("fail" if k == 5.0 else "unknown")
    if k == 5.0:                                          # 方截面悬臂端部横向力的侧向扭转屈曲 P ≈ 3.2 EI/L²（4.013√(EI·GJ)/L²）
        assert _items(r)["屈曲"]["verdict"] == "fail"
    if k == 1.0:
        record_verdict(("悬臂 k = 1 小变形静力：提示打开大变形", "cantilever k = 1, small-deformation static: switch to large deformation"),
                       it["verdict"], "unknown")


def test_small_load_has_no_small_deformation_item(tmp_path):
    _need_fea()
    r = _cantilever(tmp_path, 0.02)
    assert "小变形假设" not in _items(r)


def test_large_deformation_matches_elastica_without_flag(tmp_path):
    _need_fea()
    r = _cantilever(tmp_path, 1.0, large=True)
    assert r["status"] == "ok", r["messages"]
    assert "小变形假设" not in _items(r) and "屈曲" not in _items(r)
    el_u = 61.39                                         # elastica k = 1 端部总位移 √(Δx² + δ²)，mm（《有限元》第 30 章 ex30_4 结果）
    assert r["data"]["steps"][0]["u_max_mm"] == pytest.approx(el_u, rel=0.01)
