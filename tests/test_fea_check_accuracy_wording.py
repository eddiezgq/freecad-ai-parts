"""ADR-0208 细则 F2-5（瞬态峰值）、F2-6（塑性极限的说法）、F2-8（约束面附近的评定）的回归题。"""
from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.fea import dynamics as D
from tests.verification import record, record_verdict


def _sdof(f_hz=50.0, k=1000.0):
    """单自由度：质量归一化振型 φ = 1/√m，阶跃力 F：静位移 F/k，无阻尼峰值 2F/k，出现在 T/2"""
    w = 2 * math.pi * f_hz
    mass = k / w ** 2
    phi = np.zeros((1, 3, 1))
    phi[0, 2, 0] = 1 / math.sqrt(mass)
    sig = np.zeros((1, 6, 1))
    sig[0, 0, 0] = phi[0, 2, 0] * k / 10.0                # 应力 ∝ 位移：σ = k·u / A，A = 10 mm²
    load = np.zeros((1, 3))
    load[0, 2] = 1.0
    return {"phi": phi, "sig": sig, "freqs_hz": np.array([f_hz]), "xyz": np.zeros((1, 3)), "load": load}, k


def test_transient_peak_between_output_points():
    """线索 #53(4)：输出间隔取 0.4 个周期（采样点都躲开 (k + ½)T），报告的峰值仍是 2 倍静位移"""
    m, k = _sdof()
    T = 1 / 50.0
    r = D.transient(m, [(0.0, 1.0), (1.0, 1.0)], 3 * T, 0.4 * T, 0.0)
    static = 1.0 / k
    assert r["sampled_peaks"]["u_max_mm"] < 1.95 * static               # 只看输出时刻会低估
    assert r["u_max_mm"] == pytest.approx(2 * static, rel=2e-3)
    assert r["vm_max_mpa"] == pytest.approx(2 * static * k / 10.0, rel=2e-3)
    assert r["shortest_period_s"] == pytest.approx(T)
    record(("单自由度阶跃：峰值在输出点之间也能找到", "SDOF step: peak found between output points"), r["u_max_mm"], 2 * static,
           tol=2e-3, unit="mm", formula="无阻尼阶跃响应峰值 2F/k")


def _bar(tmp_path, force, plastic=True):
    import gmsh

    import analysis
    from tests.test_fea_bench import _faces
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("m")
    gmsh.model.occ.addBox(0, 0, 0, 100, 10, 10)
    gmsh.model.occ.synchronize()
    step = str(tmp_path / "bar.step")
    gmsh.write(step)
    gmsh.finalize()
    fl = _faces(step)
    f0 = [f["id"] for f in fl if f["kind"] == "plane" and abs(f["center"][0]) < 1e-6]
    f1 = [f["id"] for f in fl if f["kind"] == "plane" and abs(f["center"][0] - 100) < 1e-6]
    body = {"id": "b1", "step_path": step, "material": "Q235", **({"plasticity": {"model": "perfectly_plastic"}} if plastic else {})}
    return analysis.run("fea", {"format": "fea-study/1", "name": "bar", "bodies": [body],
                                "supports": [{"type": "fixed", "body": "b1", "faces": f0}],
                                "loads": [{"type": "force", "body": "b1", "faces": f1, "vector_n": [force, 0, 0]}],
                                "steps": [{"id": "s1", "type": "static"}], "checks": {"convergence": False}})


def test_elastoplastic_below_yield_gives_linear_result(tmp_path):
    """线索 #62(2)：弹塑性前先线弹性，最大应力低于屈服就直接给线弹性结果并说“不屈服”"""
    from tests.test_fea_bench import _need_fea
    _need_fea()
    r = _bar(tmp_path, 2000.0)                           # σ ≈ 20 MPa，远低于 Q235 屈服
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    linear, said = "nonlinear" not in s, any("不屈服" in n for n in s["trust"]["notes"])
    assert linear
    assert said
    record_verdict(("弹塑性拉杆、应力远低于屈服：直接给线弹性结果并说“不屈服”",
                    "elastoplastic bar far below yield: linear result given, note says it does not yield"),
                   "pass" if linear and said else "fail", "pass")


def test_plastic_limit_wording(tmp_path):
    """线索 #62(1)：理想弹塑性拉杆，目标载荷 1.5 倍极限载荷（A·σ_y）：说“塑性极限载荷约为目标的 x 倍”，x ≈ 1/1.5"""
    from analysis.common import materials
    from tests.test_fea_bench import _need_fea
    _need_fea()
    fy = materials.get("Q235")["yield_strength_mpa"]
    p_lim = fy * 100.0
    r = _bar(tmp_path, 1.5 * p_lim)
    assert r["status"] == "ok", r["messages"]
    it = next(i for i in r["data"]["steps"][0]["trust"]["items"] if i["name"] == "载荷加完")
    assert it["verdict"] == "fail" and "塑性极限" in it["text"]
    assert it["plastic_limit_ratio"] == pytest.approx(1 / 1.5, rel=0.05)
    record(("理想弹塑性拉杆：塑性极限载荷比", "perfectly plastic bar: plastic limit ratio"), it["plastic_limit_ratio"], 1 / 1.5,
           tol=0.05, formula="P_L = A·σ_y")


def test_root_section_membrane_bending_matches_beam_theory(tmp_path):
    """线索 #34：悬臂根部（固定面）用节点反力求截面薄膜 + 弯曲，与梁理论 M·c/I 一致到 1 %"""
    import gmsh

    import analysis
    from tests.test_fea_bench import _faces, _need_fea
    _need_fea()
    L, b, F = 200.0, 20.0, 500.0
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("m")
    gmsh.model.occ.addBox(0, 0, 0, L, b, b)
    gmsh.model.occ.synchronize()
    step = str(tmp_path / "cant.step")
    gmsh.write(step)
    gmsh.finalize()
    fl = _faces(step)
    f0 = [f["id"] for f in fl if f["kind"] == "plane" and abs(f["center"][0]) < 1e-6]
    f1 = [f["id"] for f in fl if f["kind"] == "plane" and abs(f["center"][0] - L) < 1e-6]
    r = analysis.run("fea", {"format": "fea-study/1", "name": "cant", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
                             "supports": [{"type": "fixed", "body": "b1", "faces": f0}],
                             "loads": [{"type": "force", "body": "b1", "faces": f1, "vector_n": [0, 0, -F]}],
                             "steps": [{"id": "s1", "type": "static"}], "checks": {"convergence": False}})
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    sec = s["support_sections"][0]
    ref = F * L * (b / 2) / (b ** 4 / 12)
    assert sec["bending_mpa"] == pytest.approx(ref, rel=0.01)
    assert sec["membrane_mpa"] < 1e-3 * ref
    assert s["exclusion_mm"] > 0 and s["eval_to_constraint_mm"] > s["exclusion_mm"]
    record(("悬臂根部薄膜 + 弯曲（节点力法）", "cantilever root membrane + bending (nodal-force method)"), sec["bending_mpa"], ref,
           tol=0.01, unit="MPa", formula="σ = F·L·c / I")


@pytest.mark.parametrize("size", [None, 2.0])
def test_evaluation_zone_is_physical(tmp_path, size):
    """线索 #37(4)：排除区不随用户加密缩小——缺省网格与 2 mm 网格的评估最大应力都在根部外 1.5 × 对角线 / 30 处，对梁理论 5 % 内"""
    import gmsh

    import analysis
    from tests.test_fea_bench import _faces, _need_fea
    _need_fea()
    L, b, F = 200.0, 20.0, 500.0
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("m")
    gmsh.model.occ.addBox(0, 0, 0, L, b, b)
    gmsh.model.occ.synchronize()
    step = str(tmp_path / "cant.step")
    gmsh.write(step)
    gmsh.finalize()
    fl = _faces(step)
    f0 = [f["id"] for f in fl if f["kind"] == "plane" and abs(f["center"][0]) < 1e-6]
    f1 = [f["id"] for f in fl if f["kind"] == "plane" and abs(f["center"][0] - L) < 1e-6]
    st = {"format": "fea-study/1", "name": "cant", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
          "supports": [{"type": "fixed", "body": "b1", "faces": f0}],
          "loads": [{"type": "force", "body": "b1", "faces": f1, "vector_n": [0, 0, -F]}],
          "steps": [{"id": "s1", "type": "static"}], "checks": {"convergence": False}}
    if size:
        st["mesh"] = {"size_mm": size}
    s = analysis.run("fea", st)["data"]["steps"][0]
    diag = math.sqrt(L ** 2 + 2 * b ** 2)
    assert s["exclusion_mm"] == pytest.approx(1.5 * max(diag / 30, size or 0), rel=0.05)
    x = s["vm_max_at"][0]
    ref = F * (L - x) * (b / 2) / (b ** 4 / 12)
    assert s["vm_max_mpa"] == pytest.approx(ref, rel=0.05)
    record(("悬臂梁评估最大应力（排除区按零件尺寸定）", "cantilever evaluated max stress (exclusion zone set by part size)"),
           s["vm_max_mpa"], ref, tol=0.05, unit="MPa", formula="σ = F(L − x)c / I，x 为评估点 / x is the evaluation point")
