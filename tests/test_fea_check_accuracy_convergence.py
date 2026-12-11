"""ADR-0208 细则 F2-1（光滑应力集中不再误判奇异）、F2-2（凹棱）、F2-10（收敛核查的盲区）的回归题。

算例取自《有限元》书第 42 章 ex42_3_wqfea_cases.py：带中心圆孔的板（200 × 40 × 5，孔径 8，W/d = 5）受拉 4000 N，
三层 61.0 / 62.0 / 63.2 MPa，差值比 1.19，修复前判“疑似应力奇异点”（理由错）；同一板加到 4 层即收敛（外推 63.6 MPa，
Heywood 近似 62.8 MPa）。L 形支架内角不倒圆（楔角 270°）仍应判奇异，并说出是凹棱。"""
from __future__ import annotations

import math

import gmsh
import pytest

import analysis
from analysis.fea import geometry, trust
from tests.test_fea_bench import _faces, _need_fea
from tests.verification import record, record_verdict


def _write(tmp_path, name, build):
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("m")                                   # 新模型：别的测试留下的 Gmsh 会话里可能还有零件
    build(gmsh.model.occ)
    gmsh.model.occ.synchronize()
    step = str(tmp_path / f"{name}.step")
    gmsh.write(step)
    gmsh.finalize()
    return step, _faces(step)


def _plate(o):
    o.cut([(3, o.addBox(0, 0, 0, 200, 40, 5))], [(3, o.addCylinder(100, 20, -1, 0, 0, 7, 4))])


def _plate_with_step(o):
    """带孔板 + 远端一块小凸台（凸台与板相接处是凹棱，离孔很远、应力很低）"""
    v, _ = o.fuse([(3, o.addBox(0, 0, 0, 200, 40, 5))], [(3, o.addBox(10, 10, 5, 10, 20, 5))])
    o.cut(v, [(3, o.addCylinder(100, 20, -1, 0, 0, 7, 4))])


def _L(o):
    o.fuse([(3, o.addBox(0, 0, 0, 30, 100, 10))], [(3, o.addBox(0, 70, 0, 100, 30, 10))])


def _run(step, fl, fix_axis, fix_at, load_axis, load_at, force):
    fx = [f["id"] for f in fl if f["kind"] == "plane" and abs(f["center"][fix_axis] - fix_at) < 1e-6]
    ld = [f["id"] for f in fl if f["kind"] == "plane" and abs(f["center"][load_axis] - load_at) < 1e-6]
    return analysis.run("fea", {"format": "fea-study/1", "name": "f2", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
                                "supports": [{"type": "fixed", "body": "b1", "faces": fx}],
                                "loads": [{"type": "force", "body": "b1", "faces": ld, "vector_n": force}],
                                "steps": [{"id": "s1", "type": "static"}]})


def _conv(r):
    return next(i for i in r["data"]["steps"][0]["trust"]["items"] if i["name"].startswith("网格收敛（最大应力"))


def test_concave_edges_found_only_at_sharp_inner_corner(tmp_path):
    step, _ = _write(tmp_path, "L", _L)
    ce = geometry.concave_edges(step)
    assert len(ce) == 1 and ce[0]["points"][1] == pytest.approx([30.0, 70.0, 5.0], abs=1e-3)
    for name, build in (("box", lambda o: o.addBox(0, 0, 0, 10, 10, 10)), ("plate", _plate)):
        s, _ = _write(tmp_path, name, build)
        assert geometry.concave_edges(s) == []
    assert geometry.distance_to_edges([30.0, 72.0, 5.0], ce) == pytest.approx(2.0, abs=1e-6)


def test_plate_hole_converges_with_fourth_level(tmp_path):
    _need_fea()
    step, fl = _write(tmp_path, "plate", _plate)
    r = _run(step, fl, 0, 0.0, 0, 200.0, [4000.0, 0, 0])
    assert r["status"] == "ok", r["messages"]
    it = _conv(r)
    lv = r["data"]["steps"][0]["trust"]["levels"]
    # Linux 上三层是 61.0 / 62.0 / 63.2（差值比 1.19）要加第 4 层；Windows 服务器的 Gmsh 网格略不同，三层就收敛——两种都对，
    # 要紧的是不再判“奇异”、收敛到 Heywood 附近
    assert len(lv) in (3, 4) and it["verdict"] == "pass" and "奇异" not in it["text"]
    heywood = 62.8                                       # 《有限元》第 42 章：Heywood 近似，K_t = 2.512
    assert lv[-1]["vm_checked_mpa"] == pytest.approx(heywood, rel=0.02)
    record(("带孔板受拉：第 4 层后收敛（不再误判奇异）", "plate with hole in tension: converges after a 4th level"),
           lv[-1]["vm_checked_mpa"], heywood, tol=0.02, unit="MPa", formula="Heywood K_t = 2.512")


def test_sharp_inner_corner_still_singular_with_reason(tmp_path):
    _need_fea()
    step, fl = _write(tmp_path, "L", _L)
    r = _run(step, fl, 1, 0.0, 0, 100.0, [0, -1000.0, 0])
    assert r["status"] == "ok", r["messages"]
    it = _conv(r)
    assert it["verdict"] == "fail" and "凹棱" in it["text"] and it["concave_edge_distance_mm"] < 1.0
    record_verdict(("L 形支架内角不倒圆：判奇异并说出凹棱", "L bracket with sharp inner corner: singular, concave edge named"),
                   it["verdict"], "fail")


def test_far_concave_edge_noted(tmp_path):
    _need_fea()
    step, fl = _write(tmp_path, "plate_step", _plate_with_step)
    r = _run(step, fl, 0, 0.0, 0, 200.0, [4000.0, 0, 0])
    assert r["status"] == "ok", r["messages"]
    notes = r["data"]["steps"][0]["trust"]["notes"]
    assert any("凹棱" in n for n in notes)


def test_slow_convergence_is_unknown_and_tolerance_matters():
    """F2-10（线索 #45(1)）：收敛慢、无奇异：容差 5 % 判未知；容差放宽 10 倍才通过——放宽容差的错误能被这道题抓住"""
    vals = [100.0, 110.0, 116.0]                         # 差值比 0.6，观察阶约 1.09，GCI 约 9.7 %
    strict, relaxed = trust.convergence(vals, 1.6, 0.05)["verdict"], trust.convergence(vals, 1.6, 0.5)["verdict"]
    assert strict == "unknown"
    assert relaxed == "pass"
    record_verdict(("收敛慢、无奇异，容差 5 %：判未知", "slow convergence without singularity, 5 % tolerance: unknown"), strict, "unknown")
    record_verdict(("同一组值，容差放宽 10 倍：通过（放宽容差的错误被这道题抓住）",
                    "same values, tolerance relaxed tenfold: pass (relaxed tolerance is caught)"), relaxed, "pass")


def test_torsion_shaft_von_mises_is_sqrt3_tau(tmp_path):
    """F2-10（线索 #45(3)）：纯剪——实心圆轴受扭，表面 von Mises = √3 τ，τ = 16T/(πd³)"""
    _need_fea()
    L, d, T = 120.0, 20.0, 100.0e3                       # mm、mm、N·mm
    step, fl = _write(tmp_path, "shaft", lambda o: o.addCylinder(0, 0, 0, L, 0, 0, d / 2))
    f0 = [f["id"] for f in fl if f["kind"] == "plane" and abs(f["center"][0]) < 1e-6]
    fL = [f["id"] for f in fl if f["kind"] == "plane" and abs(f["center"][0] - L) < 1e-6]
    r = analysis.run("fea", {"format": "fea-study/1", "name": "tor", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
                             "supports": [{"type": "fixed", "body": "b1", "faces": f0}],
                             "loads": [{"type": "torque", "body": "b1", "faces": fL, "value_nm": T / 1000,
                                        "axis": {"origin_mm": [L, 0, 0], "dir": [1, 0, 0]}}],
                             "steps": [{"id": "s1", "type": "static"}]})
    assert r["status"] == "ok", r["messages"]
    vm = r["data"]["steps"][0]["vm_max_mpa"]
    ref = math.sqrt(3) * 16 * T / (math.pi * d ** 3)
    assert vm == pytest.approx(ref, rel=0.03)
    record(("实心圆轴受扭：von Mises = √3 τ", "solid shaft in torsion: von Mises = √3 τ"), vm, ref, tol=0.03, unit="MPa",
           formula="√3 · 16T/(πd³)")
