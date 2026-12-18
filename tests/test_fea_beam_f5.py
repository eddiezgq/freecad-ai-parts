"""有限元梁补齐（细则-F5 PR ⑤，ADR-0267）：轴线量、截面内力、独立 Timoshenko 复核、箱形截面、扭转提示、截面方向检查。
不联网、不调用 LLM。

参考值（材料 45-QT，E = 210000 MPa、ν = 0.3）：
- 简支梁均布载荷（自重）：跨中挠度 5qL⁴/(384EI)（+ Timoshenko 剪切 qL²/(8κGA)）、支座转角 qL³/(24EI)、跨中弯矩 qL²/8、支座剪力 qL/2。
- 悬臂梁端部力 F：根部弯矩 FL、剪力 F；端部挠度 FL³/(3EI) + FL/(κGA)。
- 箱形截面：I = (a b³ − (a − 2t)(b − 2t)³)/12。
"""

from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from analysis.fea import frame
from tests.test_fea_bench import _need_fea, _write

MAT = "45-QT"
E, NU = 210000.0, 0.30


def _line(tmp_path, pts, name="beam.step"):
    def build(o):
        ids = [o.addPoint(*p) for p in pts]
        for a, b in itertools.pairwise(ids):
            o.addLine(a, b)
    return _write(tmp_path / name, build)


def _vertex(step, xyz) -> int:
    import gmsh
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(step)
        gmsh.model.occ.synchronize()
        gmsh.model.occ.removeAllDuplicates()
        gmsh.model.occ.synchronize()
        return next(t for _d, t in gmsh.model.getEntities(0)
                    if np.linalg.norm(np.asarray(gmsh.model.getValue(0, t, [])) - xyz) < 1e-6)
    finally:
        gmsh.finalize()


def _run(step, section, supports, loads, size=5.0):
    import analysis
    st = {"format": "fea-study/1", "name": "beam",
          "bodies": [{"id": "b", "step_path": step, "material": MAT, "kind": "beam", "section": section}],
          "supports": supports, "loads": loads, "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": size}}
    return analysis.run("fea", st)


RECT = {"shape": "rect", "width_mm": 10.0, "height_mm": 20.0, "orientation": [0.0, 1.0, 0.0]}     # 高 20 沿 z
PIPE = {"shape": "pipe", "outer_diameter_mm": 30.0, "wall_mm": 3.0}
BOX = {"shape": "box", "width_mm": 30.0, "height_mm": 50.0, "wall_mm": 3.0, "orientation": [0.0, 1.0, 0.0]}


def test_frame_solver_exact_on_cantilever():
    """独立程序本身：两节点 Timoshenko 单元节点上精确（与 CalculiX 无关）"""
    P = {i + 1: np.array([20.0 * i, 0, 0]) for i in range(11)}
    els = [[i + 1, i + 2] for i in range(10)]
    r = frame.solve(P, els, RECT, E, NU, [0, 1, 0], [({1}, [(d, 0.0) for d in range(1, 7)])], {11: np.array([0, 0, -100.0])})
    s = r["section"]
    G = E / (2 * (1 + NU))
    ref = 100 * 200 ** 3 / (3 * E * s["Iy"]) + 100 * 200 / (s["kz"] * G * s["A"])
    assert r["u"][11][2] == pytest.approx(-ref, rel=1e-9)
    a, _b, _R, f = r["end_forces"][0]
    assert a == 1 and f[2] == pytest.approx(-100.0) and abs(f[4]) == pytest.approx(100 * 200)


def test_simply_supported_beam_self_weight(tmp_path):
    _need_fea()
    L = 1000.0
    p = _line(tmp_path, [(0, 0, 0), (L, 0, 0)])
    g = 9.81 * 50                                              # 放大重力，让挠度够大（读数位数够）
    r = _run(p, RECT, [{"type": "displacement", "body": "b", "vertices": [1], "ux_mm": 0, "uy_mm": 0, "uz_mm": 0},
                       {"type": "displacement", "body": "b", "vertices": [2], "uy_mm": 0, "uz_mm": 0}],
             [{"type": "gravity", "body": "b", "acceleration_m_s2": [0, 0, -g]}], size=20.0)
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    b = s["beam"]
    sec = frame.section(RECT, NU)
    q = 7850e-12 * sec["A"] * g * 1000                        # N/mm
    G = E / (2 * (1 + NU))
    w = 5 * q * L ** 4 / (384 * E * sec["Iy"]) + q * L ** 2 / (8 * sec["kz"] * G * sec["A"])
    assert b["review_u_max_mm"] == pytest.approx(w, rel=0.01)
    assert b["axis_u_max_mm"] == pytest.approx(w, rel=0.01)
    assert abs(b["section_forces_max"]["My"]["value"]) == pytest.approx(q * L ** 2 / 8, rel=0.01)
    assert abs(b["section_forces_max"]["Vz"]["value"]) == pytest.approx(q * L / 2, rel=0.03)
    assert b["rotation_max_rad"] == pytest.approx(q * L ** 3 / (24 * E * sec["Iy"]), rel=0.02)
    names = {it["name"]: it["verdict"] for it in s["trust"]["items"]}
    assert names["梁复核"] == "pass"


@pytest.mark.parametrize("section", [PIPE, BOX], ids=["pipe", "box"])
def test_cantilever_tip_force_axis_and_forces(tmp_path, section):
    _need_fea()
    L, F = 400.0, 200.0
    p = _line(tmp_path, [(0, 0, 0), (L, 0, 0)])
    r = _run(p, section, [{"type": "fixed", "body": "b", "vertices": [1]}],
             [{"type": "force", "body": "b", "vertices": [2], "vector_n": [0, 0, -F]}], size=10.0)
    assert r["status"] == "ok", r["messages"]
    b = r["data"]["steps"][0]["beam"]
    s = frame.section(section, NU)
    G = E / (2 * (1 + NU))
    ref = F * L ** 3 / (3 * E * s["Iy"]) + F * L / (s["kz"] * G * s["A"])
    assert b["axis_u_max_mm"] == pytest.approx(ref, rel=0.01)
    assert abs(b["section_forces_max"]["My"]["value"]) == pytest.approx(F * L, rel=1e-3)
    assert b["section_forces_max"]["My"]["at_mm"][0] == pytest.approx(0.0, abs=1e-6)
    assert abs(b["section_forces_max"]["Vz"]["value"]) == pytest.approx(F, rel=1e-3)
    assert b["review_diff_ratio"] <= 0.01


def test_box_section_inertia():
    s = frame.section(BOX, NU)
    a, h, t = 30.0, 50.0, 3.0
    assert s["Iy"] == pytest.approx((a * h ** 3 - (a - 2 * t) * (h - 2 * t) ** 3) / 12)
    assert s["J"] == pytest.approx(2 * t * (a - t) ** 2 * (h - t) ** 2 / (a + h - 2 * t))


def test_square_section_torsion_dominant_is_flagged(tmp_path):
    """L 形框架、方截面：短的一段（50）被长臂（300）端部的力扭着，扭矩 30000 N·mm、弯矩不超过 5000 N·mm——以扭转为主
    （线索 #52）：提示 B32R 矩形截面扭转偏刚，这一项判“未知”"""
    _need_fea()
    sq = {"shape": "rect", "width_mm": 20.0, "height_mm": 20.0, "orientation": [0.0, 0.0, 1.0]}
    p = _line(tmp_path, [(0, 0, 0), (0, 50, 0), (300, 50, 0)])
    v0, vt = _vertex(p, (0, 0, 0)), _vertex(p, (300, 50, 0))
    r = _run(p, sq, [{"type": "fixed", "body": "b", "vertices": [v0]}],
             [{"type": "force", "body": "b", "vertices": [vt], "vector_n": [0, 0, -100]}], size=5.0)
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    assert s["beam"]["torsion_dominant"]
    it = next(i for i in s["trust"]["items"] if i["name"] == "矩形截面扭转")
    assert it["verdict"] == "unknown" and "19 %" in it["text"]


def test_orientation_parallel_to_axis_is_refused(tmp_path):
    _need_fea()
    p = _line(tmp_path, [(0, 0, 0), (200, 0, 0)])
    bad = dict(RECT, orientation=[1.0, 0.02, 0.0])
    r = _run(p, bad, [{"type": "fixed", "body": "b", "vertices": [1]}],
             [{"type": "force", "body": "b", "vertices": [2], "vector_n": [0, 0, -10]}])
    assert r["status"] != "ok"
    assert any("几乎平行" in m for m in r["messages"])


def test_coarse_beam_review_says_unknown(tmp_path):
    """网格放得很粗时 CalculiX 的 B32R 与独立程序差 > 1 %：截面内力判“未知”（线索 #8、#9）"""
    _need_fea()
    L, F = 400.0, 200.0
    p = _line(tmp_path, [(0, 0, 0), (L, 0, 0)])
    r = _run(p, RECT, [{"type": "fixed", "body": "b", "vertices": [1]}],
             [{"type": "force", "body": "b", "vertices": [2], "vector_n": [0, 0, -F]}], size=200.0)
    assert r["status"] == "ok", r["messages"]
    b = r["data"]["steps"][0]["beam"]
    it = next(i for i in r["data"]["steps"][0]["trust"]["items"] if i["name"] == "梁复核")
    assert (b["review_diff_ratio"] > 0.01) == (it["verdict"] == "unknown")
    assert math.isfinite(b["review_u_max_mm"])
