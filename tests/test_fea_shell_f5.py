"""有限元壳补齐（细则-F5 PR ④，ADR-0267）：S8R、上中下表面应力、线性屈曲、对称面写在边上。不联网、不调用 LLM。

参考值：
- Scordelis–Lo 屋顶（MacNeal & Harder 1985 标准题）：R = 25、L = 50、半角 40°、t = 0.25、E = 4.32e8、ν = 0，自重 90（每单位面积），
  两端隔板（ux = uz = 0）。自由边中点竖向位移 0.3024（原题英制单位 ft、lb）。四分之一模型，两个对称面写在边上。
- 四边简支方板受均布压力（Timoshenko《板壳理论》表 8）：w_max = α q a⁴ / D，α = 0.00406（ν = 0.3），D = E t³ / (12 (1 − ν²))。
- 四边简支方板单向受压屈曲：σcr = k π² E / (12 (1 − ν²)) · (t / b)²，k = 4。
- 悬臂窄板端部力：根部上、下表面弯曲应力 ±6 F L / (b t²)，中面（薄膜）≈ 0。
"""

from __future__ import annotations

import math

import pytest

from tests.test_fea_bench import _need_fea, _write

E45, NU45 = 210000.0, 0.30


def _edges(step):
    import analysis
    return analysis.run("fea", {"analysis": "faces", "step_path": step})["data"]["edges"]


def _ccx():
    from analysis.common.solvers import find_ccx
    return find_ccx()


def _roof(o, full=False):
    """四分之一屋顶（x ≥ 0、0 ≤ y ≤ 25）；full：整段圆弧（−40°…40°），长度仍是一半——只用 y = 25 一个对称面"""
    R, L, th = 25.0, 50.0, math.radians(40)
    a = -R * math.sin(th) if full else 0.0
    za = R * math.cos(th) if full else R
    c = o.addCircleArc(o.addPoint(a, 0, za), o.addPoint(0, 0, 0), o.addPoint(R * math.sin(th), 0, R * math.cos(th)))
    o.extrude([(1, c)], 0, L / 2, 0)


def _roof_run(tmp_path, size, full=False):
    """→ (结果, 自由边中点竖向位移)"""
    import numpy as np

    from analysis.fea import structural
    from analysis.fea.solve import read_frd_rf
    p = _write(tmp_path / ("roof_full.step" if full else "roof.step"), lambda o: _roof(o, full))
    E = _edges(p)
    arcs = [e["id"] for e in E if e["kind"] == "circle"]
    body = {"id": "r", "kind": "shell", "step_path": p, "thickness_mm": 0.25, "shell_element": "S8R"}
    mat = {"elastic_modulus_mpa": 4.32e8, "poisson_ratio": 0.0, "density_kg_m3": 1e12}   # ρ t g = 90：g = 0.36（单位按原题）
    end = next(e["id"] for e in E if e["kind"] == "circle" and abs(e["center"][1]) < 1e-6)
    mid = next(e["id"] for e in E if e["kind"] == "circle" and abs(e["center"][1] - 25) < 1e-6)
    sups = [{"type": "displacement", "body": "r", "edges": [end], "ux_mm": 0, "uz_mm": 0},
            {"type": "symmetry", "body": "r", "edges": [mid]}]
    if not full:
        crown = next(e["id"] for e in E if e["kind"] == "line" and abs(e["center"][0]) < 1e-6)
        sups.append({"type": "symmetry", "body": "r", "edges": [crown]})
    assert arcs
    loads = [{"type": "gravity", "body": "r", "acceleration_m_s2": [0, 0, -0.36]}]
    kd = str(tmp_path / ("kf" if full else "kq"))
    r = structural.solve_once(body, mat, sups, loads, _ccx(), size, keep_dir=kd)
    disp, _s, _ = read_frd_rf(kd + "/job.frd")
    PX = structural._frd_nodes(kd + "/job.frd")
    th = math.radians(40)
    tgt = np.array([25 * math.sin(th), 25.0, 25 * math.cos(th)])
    n = min((n for n in disp if n in PX), key=lambda n: float(np.linalg.norm(PX[n] - tgt)))
    return r, float(disp[n][2])


def test_scordelis_lo_roof_s8r_quarter_with_symmetry_edges(tmp_path):
    _need_fea()
    r, uz = _roof_run(tmp_path, 1.0)
    assert uz == pytest.approx(-0.3024, rel=0.01)
    assert r["balance"]["force_error_ratio"] < 1e-3          # 对称面上约束方程的反力也算进去了
    assert r["mesh_quality"]["element_kind"] == "quad" and r["mesh_quality"]["inverted"] == 0


def test_symmetry_edges_match_full_model(tmp_path):
    """对称面写法（只锁垂直位移和沿边转角，绕壳法线放开）：屋脊处切一半的模型与整段圆弧的模型一致"""
    _need_fea()
    _r, uq = _roof_run(tmp_path, 2.0)
    _r, uf = _roof_run(tmp_path, 2.0, full=True)
    assert uq == pytest.approx(uf, rel=0.002)


def _plate(tmp_path, a=100.0):
    return _write(tmp_path / "plate.step", lambda o: o.addRectangle(0, 0, 0, a, a))


def _study(p, supports, loads, steps, shell_element=None, t=2.0, size=5.0):
    import analysis
    body = {"id": "p", "step_path": p, "material": "45-QT", "kind": "shell", "thickness_mm": t}
    if shell_element:
        body["shell_element"] = shell_element
    st = {"format": "fea-study/1", "name": "plate", "bodies": [body], "supports": supports, "loads": loads, "steps": steps,
          "mesh": {"size_mm": size}}
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["steps"]


@pytest.mark.parametrize("el", [None, "S8R"])
def test_simply_supported_plate_under_pressure(tmp_path, el):
    _need_fea()
    p = _plate(tmp_path)
    E = _edges(p)
    x0 = next(e["id"] for e in E if abs(e["center"][0]) < 1e-6)
    y0 = next(e["id"] for e in E if abs(e["center"][1]) < 1e-6)
    sups = [{"type": "displacement", "body": "p", "edges": [e["id"] for e in E], "uz_mm": 0},
            {"type": "displacement", "body": "p", "edges": [x0], "ux_mm": 0},
            {"type": "displacement", "body": "p", "edges": [y0], "uy_mm": 0}]
    s = _study(p, sups, [{"type": "pressure", "body": "p", "faces": [1], "value_mpa": 1e-4}],
               [{"id": "s", "type": "static"}], el, t=0.5)[0]
    D = E45 * 0.5 ** 3 / (12 * (1 - NU45 ** 2))
    # 薄板（a/t = 200）对 Kirchhoff 解；t = 2（a/t = 50）时 CalculiX 壳含横向剪切、简支边界层，挠度大约 1.7 %（物理，不是误差）
    assert s["u_max_mm"] == pytest.approx(0.00406 * 1e-4 * 100.0 ** 4 / D, rel=0.01)
    lay = s["shell_layers"]
    assert lay["vm_top_max_mpa"] == pytest.approx(lay["vm_bottom_max_mpa"], rel=0.05)   # 纯弯为主：上下对称
    assert lay["vm_mid_max_mpa"] < 0.3 * lay["vm_top_max_mpa"]


def test_simply_supported_plate_buckling(tmp_path):
    """单向受压：x = 0 边 ux = 0，x = a 边加压力（合力 1000 N → σ = 1000 / (b t)），四边 uz = 0，y 向只挡刚体"""
    _need_fea()
    from analysis.fea import structural
    a, t = 100.0, 1.0
    p = _plate(tmp_path, a)
    E = _edges(p)
    import analysis
    V = analysis.run("fea", {"analysis": "faces", "step_path": p})["data"].get("vertices") or []
    x0 = next(e["id"] for e in E if abs(e["center"][0]) < 1e-6)
    xa = next(e["id"] for e in E if abs(e["center"][0] - a) < 1e-6)
    y0 = next(e["id"] for e in E if abs(e["center"][1]) < 1e-6)
    sups = [{"type": "displacement", "body": "p", "edges": [e["id"] for e in E], "uz_mm": 0},
            {"type": "displacement", "body": "p", "edges": [x0], "ux_mm": 0}]
    if V:
        v0 = next(v["id"] for v in V if abs(v["point"][0]) < 1e-6 and abs(v["point"][1]) < 1e-6)
        sups.append({"type": "displacement", "body": "p", "vertices": [v0], "uy_mm": 0})
    else:
        sups.append({"type": "displacement", "body": "p", "edges": [y0], "uy_mm": 0})
    body = {"id": "p", "kind": "shell", "step_path": p, "thickness_mm": t, "shell_element": "S8R"}
    mat = {"elastic_modulus_mpa": E45, "poisson_ratio": NU45, "density_kg_m3": 7850}
    r = structural.solve_once(body, mat, sups, [{"type": "force", "body": "p", "edges": [xa], "vector_n": [-1000.0, 0, 0]}],
                              _ccx(), 5.0, buckle=3)
    scr = 4 * math.pi ** 2 * E45 / (12 * (1 - NU45 ** 2)) * (t / a) ** 2
    assert r["load_factors"][0] * 1000.0 / (a * t) == pytest.approx(scr, rel=0.02)


def test_simply_supported_strip_top_bottom_stress(tmp_path):
    """窄条两端简支（uz = 0）受均布压力，跨中弯矩 q b L² / 8 → 上、下表面 ±6M/(b t²) = 0.75 q L² / t²，中面 ≈ 0"""
    _need_fea()
    L, b, t, q = 200.0, 20.0, 2.0, 0.01
    p = _write(tmp_path / "strip.step", lambda o: o.addRectangle(0, 0, 0, L, b))
    E = _edges(p)
    x0 = next(e["id"] for e in E if abs(e["center"][0]) < 1e-6)
    xl = next(e["id"] for e in E if abs(e["center"][0] - L) < 1e-6)
    s = _study(p, [{"type": "displacement", "body": "p", "edges": [x0, xl], "uz_mm": 0},
                   {"type": "displacement", "body": "p", "edges": [x0], "ux_mm": 0, "uy_mm": 0}],
               [{"type": "pressure", "body": "p", "faces": [1], "value_mpa": q}],
               [{"id": "s", "type": "static"}], "S8R", t=t, size=4.0)[0]
    sig = 0.75 * q * L ** 2 / t ** 2
    lay = s["shell_layers"]
    assert lay["vm_top_max_mpa"] == pytest.approx(sig, rel=0.02)
    assert lay["vm_bottom_max_mpa"] == pytest.approx(sig, rel=0.02)
    assert lay["vm_mid_max_mpa"] < 0.1 * sig                  # 简支端整条边锁了 y 向位移，那里有一点薄膜应力


def test_shell_buckling_step_through_study(tmp_path):
    """算例里壳可以写屈曲分析步（细则-F5 决定 6）；梁仍只做静力与模态"""
    _need_fea()
    p = _plate(tmp_path)
    E = _edges(p)
    x0 = next(e["id"] for e in E if abs(e["center"][0]) < 1e-6)
    xa = next(e["id"] for e in E if abs(e["center"][0] - 100) < 1e-6)
    y0 = next(e["id"] for e in E if abs(e["center"][1]) < 1e-6)
    steps = _study(p, [{"type": "displacement", "body": "p", "edges": [e["id"] for e in E], "uz_mm": 0},
                       {"type": "displacement", "body": "p", "edges": [x0], "ux_mm": 0},
                       {"type": "displacement", "body": "p", "edges": [y0], "uy_mm": 0}],
                   [{"type": "force", "body": "p", "edges": [xa], "vector_n": [-1000.0, 0, 0]}],
                   [{"id": "b", "type": "buckling", "n_modes": 2}], "S8R", t=1.0)
    b = steps[0]
    assert b["type"] == "buckling" and b["load_factors"][0] > 1
    assert b["trust"]["items"][0]["name"] == "网格质量"
