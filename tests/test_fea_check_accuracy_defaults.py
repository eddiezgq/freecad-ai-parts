"""ADR-0208 细则 F2-3（绑定从面取细侧）、F2-4（轴承支承缺省写法）、F2-9（迭代求解器）的回归题。

- F2-3（线索 #50，《有限元》第 40 章）：两块网格粗细不同的零件绑成悬臂，交换连接的 a、b，交界附近应力应不变；
  修复前从面固定取 a，粗网格作从面时细侧节点不受约束，交界应力可差 2.6 倍。
- F2-4（线索 #51，第 26 章 LS-101 上轴）：柱面支承当轴承用（不限切向）时缺省只限中间 1 mm 一圈；整个面夹死时一阶偏高约 41 %。
- F2-9（线索 #48，第 22、51 章）：迭代法改用 ITERATIVE SCALING；与直接法比应力（不只比挠度）。"""
from __future__ import annotations

import math
import os

import gmsh
import pytest

import analysis
from analysis.fea import solve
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


def _plane(fl, axis, at):
    return [f["id"] for f in fl if f["kind"] == "plane" and abs(f["center"][axis] - at) < 1e-6]


def _bonded_cantilever(tmp_path, swap):
    """短块 A（20³，网格细）在根部，长杆 B（160 × 20 × 20，网格粗）接在 A 的 x = 20 面上；A 的 x = 0 固定，B 端部向下 500 N"""
    sa, fa = _write(tmp_path, "A", lambda o: o.addBox(0, 0, 0, 20, 20, 20))
    sb, fb = _write(tmp_path, "B", lambda o: o.addBox(20, 0, 0, 160, 20, 20))
    ca = {"body": "A", "faces": _plane(fa, 0, 20.0)}
    cb = {"body": "B", "faces": _plane(fb, 0, 20.0)}
    a, b = (cb, ca) if swap else (ca, cb)
    return analysis.run("fea", {
        "format": "fea-study/1", "name": "tie",
        "bodies": [{"id": "A", "step_path": sa, "material": "45-QT"}, {"id": "B", "step_path": sb, "material": "45-QT"}],
        "connections": [{"type": "bonded", "a": a, "b": b}],
        "supports": [{"type": "fixed", "body": "A", "faces": _plane(fa, 0, 0.0)}],
        "loads": [{"type": "force", "body": "B", "faces": _plane(fb, 0, 180.0), "vector_n": [0, 0, -500.0]}],
        "steps": [{"id": "s1", "type": "static"}], "checks": {"convergence": False}})


def test_bonded_slave_is_finer_side(tmp_path):
    _need_fea()
    r1, r2 = _bonded_cantilever(tmp_path, False), _bonded_cantilever(tmp_path, True)
    assert r1["status"] == "ok" and r2["status"] == "ok", (r1["messages"], r2["messages"])
    s1, s2 = r1["data"]["steps"][0], r2["data"]["steps"][0]
    assert s2["u_max_mm"] == pytest.approx(s1["u_max_mm"], rel=1e-6)
    assert s2["vm_max_mpa"] == pytest.approx(s1["vm_max_mpa"], rel=1e-6)
    # 梁理论：根部（x = 20）弯曲应力 σ = M·c/I，M = 500 × 160，c = 10，I = 20⁴/12
    sigma = 500 * 160 * 10 / (20 ** 4 / 12)
    assert s1["vm_max_mpa"] == pytest.approx(sigma, rel=0.25)
    record_verdict(("绑定连接交换 a、b：结果不变（从面取细侧）", "bonded connection with a and b swapped: same result (finer side is slave)"),
                   "pass" if abs(s2["vm_max_mpa"] / s1["vm_max_mpa"] - 1) < 1e-6 else "fail", "pass")


def test_bearing_band_default():
    assert solve.bearing_band({"dofs": ["radial"]}) == 1.0
    assert solve.bearing_band({"dofs": ["radial", "axial"]}) == 1.0
    assert solve.bearing_band({"dofs": ["radial", "tangential"]}) is None
    assert solve.bearing_band({"dofs": ["radial"], "band_mm": 0}) == 0          # 显式写 0：整个面


def test_bearing_support_lowers_first_frequency(tmp_path):
    """两轴承位的轴：缺省（1 mm 一圈）比整个面夹死低；写法写进模态结果说明"""
    _need_fea()
    L, d = 300.0, 12.0
    def build(o):
        parts = [(3, o.addCylinder(0, 0, 0, 0, 0, 20, d / 2)), (3, o.addCylinder(0, 0, 280, 0, 0, 20, d / 2))]
        o.fuse([(3, o.addCylinder(0, 0, 20, 0, 0, 260, d / 2 - 1))], parts)
    step, fl = _write(tmp_path, "shaft", build)
    seats = [f["id"] for f in fl if f["kind"] == "cylinder" and abs(f.get("radius_mm", 0) - d / 2) < 1e-6]
    assert len(seats) >= 2

    def run(band):
        sup = [{"type": "cyl_support", "body": "b1", "faces": [f], "axis": {"origin_mm": [0, 0, 0], "dir": [0, 0, 1]}, "dofs": ["radial"],
                **({} if band is None else {"band_mm": band})} for f in seats]
        sup.append({"type": "fixed", "body": "b1", "faces": _plane(fl, 2, L)})
        return analysis.run("fea", {"format": "fea-study/1", "name": "brg", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
                                    "supports": sup, "loads": [], "steps": [{"id": "m", "type": "modal", "n_modes": 2}]})
    clamp, brg = run(0), run(None)
    assert clamp["status"] == "ok" and brg["status"] == "ok", (clamp["messages"], brg["messages"])
    f_clamp = clamp["data"]["steps"][0]["freqs"][0]["hz"]
    f_brg = brg["data"]["steps"][0]["freqs"][0]["hz"]
    assert f_brg < f_clamp
    notes = brg["data"]["steps"][0]["trust"]["notes"]
    assert any("按轴承写" in n for n in notes) and any("附加质量" in n for n in notes)
    assert math.isfinite(f_brg)
    record_verdict(("两轴承位的轴：缺省 1 mm 一圈的一阶低于整面夹死，说明里写明支承写法",
                    "shaft on two bearing seats: 1 mm ring default gives a lower first mode than a clamped face, note states it"),
                   "pass" if f_brg < f_clamp else "fail", "pass")


@pytest.mark.parametrize("solver", ["ITERATIVE SCALING"])
def test_iterative_solver_matches_direct_in_stress(tmp_path, monkeypatch, solver):
    """线索 #48(4)：同题直接法与迭代法比应力；SCALING 与 SPOOLES 差 < 1e-4"""
    _need_fea()
    assert solve.ITERATIVE == "ITERATIVE SCALING"
    step, fl = _write(tmp_path, "blk", lambda o: o.addBox(0, 0, 0, 60, 20, 20))

    def run():
        return analysis.run("fea", {"format": "fea-study/1", "name": "it", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
                                    "supports": [{"type": "fixed", "body": "b1", "faces": _plane(fl, 0, 0.0)}],
                                    "loads": [{"type": "force", "body": "b1", "faces": _plane(fl, 0, 60.0), "vector_n": [0, 0, -2000.0]}],
                                    "steps": [{"id": "s1", "type": "static"}], "checks": {"convergence": False}})["data"]["steps"][0]
    monkeypatch.setenv("FAP_CCX_SOLVER", "SPOOLES")
    a = run()
    monkeypatch.setenv("FAP_CCX_SOLVER", solver)
    b = run()
    assert b["vm_max_mpa"] == pytest.approx(a["vm_max_mpa"], rel=1e-4)
    assert b["u_max_mm"] == pytest.approx(a["u_max_mm"], rel=1e-4)
    record(("迭代法（ITERATIVE SCALING）最大应力对直接法", "iterative solver (ITERATIVE SCALING) max stress vs direct"),
           b["vm_max_mpa"], a["vm_max_mpa"], tol=1e-4, unit="MPa", formula="同题直接法 SPOOLES / same problem, direct SPOOLES")
    assert os.environ["FAP_CCX_SOLVER"] == solver
