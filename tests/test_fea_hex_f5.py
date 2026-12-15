"""有限元扫掠六面体（细则-F5 PR ③，ADR-0260）。不联网、不调用 LLM。

参考值：
- 厚壁圆筒受内压、平面应变（Lamé）：u(a) = (1 + ν)/E · [(1 − 2ν)·A·a + B/a]，A = p a²/(b² − a²)，B = p a² b²/(b² − a²)；
  内壁 Mises：σr = −p，σθ = p (b² + a²)/(b² − a²)，σz = ν (σr + σθ)。
- 悬臂梁端部力：δ = F L³ / (3 E I) + F L / (κ G A)，κ = 5/6。
- 悬臂梁一阶弯曲频率（Euler–Bernoulli）：f1 = (1.8751²/2π)·√(E I / (ρ A L⁴))。
"""

from __future__ import annotations

import math

import pytest

from analysis.fea import study
from tests.test_fea_bench import _faces, _need_fea, _plane, _static, _write

A_IN, B_OUT, P_MPA = 50.0, 100.0, 10.0


def _mat():
    from analysis.common import materials
    m = materials.get("45-QT")
    return m["elastic_modulus_mpa"], m["poisson_ratio"], m["density_kg_m3"]


def _quarter_thick_cylinder(o):
    a = o.addCylinder(0, 0, 0, 0, 0, 20, B_OUT)
    b = o.addCylinder(0, 0, 0, 0, 0, 20, A_IN)
    t = o.cut([(3, a)], [(3, b)])[0]
    q = o.addBox(0, 0, 0, 200, 200, 20)
    o.intersect(t, [(3, q)])


def _lame(tmp_path, mesh):
    p = _write(tmp_path / "lame.step", _quarter_thick_cylinder)
    f = _faces(p)
    inner = next(x["id"] for x in f if x["kind"] == "cylinder" and abs(x["radius_mm"] - A_IN) < 1e-6)
    planes = [x["id"] for x in f if x["kind"] == "plane"]
    return _static(p, [{"type": "symmetry", "body": "b1", "faces": [x]} for x in planes],
                   [{"type": "pressure", "body": "b1", "faces": [inner], "value_mpa": P_MPA}], mesh["size_mm"],
                   mesh=mesh, probes=[{"id": "a", "point_mm": [A_IN * 0.7071068, A_IN * 0.7071068, 10.0]}])


@pytest.mark.parametrize("hex_type,size,tol_u,tol_vm", [("C3D20R", 10.0, 0.002, 0.01), ("C3D8I", 5.0, 0.01, 0.1)])
def test_lame_thick_cylinder_swept_hex(tmp_path, hex_type, size, tol_u, tol_vm):
    _need_fea()
    s = _lame(tmp_path, {"size_mm": size, "element": "hex", "hex_type": hex_type})
    assert s["sweep"]["b1"]["direction"] in ([0, 0, 1], [0, 0, -1]) and "not_sweepable" not in s["sweep"]["b1"]
    assert s["mesh_quality"]["element_kind"] == "hex" and s["mesh_quality"]["inverted"] == 0
    E, nu, _rho = _mat()
    A = P_MPA * A_IN ** 2 / (B_OUT ** 2 - A_IN ** 2)
    B = P_MPA * A_IN ** 2 * B_OUT ** 2 / (B_OUT ** 2 - A_IN ** 2)
    u_ref = (1 + nu) / E * ((1 - 2 * nu) * A * A_IN + B / A_IN)
    u = s["probes"][0]["u_mm"]
    assert (u[0] + u[1]) * 0.7071068 == pytest.approx(u_ref, rel=tol_u)
    sr, st = -P_MPA, P_MPA * (B_OUT ** 2 + A_IN ** 2) / (B_OUT ** 2 - A_IN ** 2)
    sz = nu * (sr + st)
    vm = math.sqrt(0.5 * ((sr - st) ** 2 + (st - sz) ** 2 + (sz - sr) ** 2))
    assert s["vm_max_mpa"] == pytest.approx(vm, rel=tol_vm)
    assert all(it["verdict"] == "pass" for it in s["trust"]["items"] if it["name"] in ("反力平衡", "网格质量"))


def test_hex_needs_fewer_nodes_than_tet_for_same_accuracy(tmp_path):
    """同一题：C3D20R 扫掠的单元数远少于四面体（细则-F5 第三节“同样精度下六面体节点数更少”）"""
    _need_fea()
    sh = _lame(tmp_path, {"size_mm": 10.0, "element": "hex"})
    st = _lame(tmp_path, {"size_mm": 10.0})
    assert sh["mesh_quality"]["elements"] * 3 < st["mesh_quality"]["elements"]


def _cantilever(tmp_path, steps=None, **mesh):
    p = _write(tmp_path / "beam.step", lambda o: o.addBox(0, 0, 0, 100, 10, 10))
    f = _faces(p)
    root, tip = _plane(f, 0, 0), _plane(f, 0, 100)
    kw = {"mesh": {"size_mm": 5.0, **mesh}}
    if steps:
        kw["steps"] = steps
    return _static(p, [{"type": "fixed", "body": "b1", "faces": [root]}],
                   [{"type": "force", "body": "b1", "faces": [tip], "vector_n": [0, 100, 0]}], 5.0, **kw)


def test_cantilever_tip_deflection_swept_hex(tmp_path):
    _need_fea()
    s = _cantilever(tmp_path, element="hex")
    E, nu, _rho = _mat()
    I, A = 10 * 10 ** 3 / 12, 100.0
    ref = 100 * 100 ** 3 / (3 * E * I) + 100 * 100 / (5 / 6 * A * E / (2 * (1 + nu)))
    assert s["sweep"]["b1"]["direction"] in ([1, 0, 0], [-1, 0, 0])
    assert s["u_max_mm"] == pytest.approx(ref, rel=0.01)


def test_cantilever_modal_swept_hex(tmp_path):
    _need_fea()
    s = _cantilever(tmp_path, steps=[{"id": "m", "type": "modal", "n_modes": 2}], element="hex")
    E, _nu, rho = _mat()
    I, A, L = 10 * 10 ** 3 / 12, 100.0, 100.0
    f1 = 1.8751 ** 2 / (2 * math.pi) * math.sqrt(E * I / (rho * 1e-12 * A * L ** 4))
    assert s["freqs"][0]["hz"] == pytest.approx(f1, rel=0.02)


def test_not_sweepable_falls_back_to_tets_with_reason(tmp_path):
    """圆台：两端面不一样大、侧面不和轴线平行，不能扫掠 → 照旧四面体，原因写进结果"""
    _need_fea()
    p = _write(tmp_path / "cone.step", lambda o: o.addCone(0, 0, 0, 60, 0, 0, 10, 6))
    f = _faces(p)
    s = _static(p, [{"type": "fixed", "body": "b1", "faces": [_plane(f, 0, 0)]}],
                [{"type": "force", "body": "b1", "faces": [_plane(f, 0, 60)], "vector_n": [0, 0, -100]}], 4.0,
                mesh={"size_mm": 4.0, "element": "hex"})
    assert "端面" in s["sweep"]["b1"]["not_sweepable"]
    assert s["mesh_quality"].get("element_kind") != "hex"


def _base(**kw):
    st = {"format": "fea-study/1", "name": "t", "bodies": [{"id": "b1", "step_path": "x.step", "material": "45-QT"}],
          "supports": [{"type": "fixed", "body": "b1", "faces": [1]}],
          "loads": [{"type": "force", "body": "b1", "faces": [2], "vector_n": [0, 0, -1]}],
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"element": "hex"}}
    st.update(kw)
    return st


def test_hex_scope_is_said_not_silently_changed():
    """细则-F5 决定 1：六面体先接线性静力、模态、屈曲；其余明说"""
    with pytest.raises(study.StudyInvalid, match="只接线性静力"):
        study.validate(_base(steps=[{"id": "h", "type": "harmonic", "f_min_hz": 10, "f_max_hz": 100, "damping_ratio": 0.02}]))
    st = _base()
    st["bodies"][0]["plasticity"] = {"model": "perfectly_plastic"}
    with pytest.raises(study.StudyInvalid, match="线弹性"):
        study.validate(st)
