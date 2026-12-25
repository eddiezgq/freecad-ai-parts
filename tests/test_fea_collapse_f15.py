"""带初始缺陷的压溃、各向异性实体（细则-F15 PR ②③，ADR-0313）。不联网、不调用 LLM。

参考值：
- 悬臂柱（形心受压）：Pcr = π²EI/(4L²)；有初弯 δ0 时自由端附加挠度 δ0·λ/(1 − λ)，λ = P/Pcr（Timoshenko & Gere《Theory of Elastic Stability》第 1 章）；
- 轴压圆筒经典屈曲应力 σ = E·t/(R·√(3(1 − ν²)))；经验折减 NASA/SP-8007-2020/REV 2 式 9、10；
- 各向异性方块偏轴拉伸：Jones《Mechanics of Composite Materials》式 2.97。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import analysis
from analysis.fea import collapse as CO
from analysis.fea import composite as CP
from analysis.fea.study import StudyInvalid, validate
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.test_fea_composite_f15 import E1, E2, G12, UD, V12, _dsp, _plate_edges
from tests.verification import record

E_AL, NU_AL = 68900.0, 0.33          # 6061-T6（材料库）


def _run(st):
    r = analysis.run("fea", {"format": "fea-study/1", "name": "f15c", **st})
    assert r["status"] == "ok", r["messages"]
    return r["data"]


def _items(s):
    return {i["name"]: i["verdict"] for i in s["trust"]["items"]}


# ---------- 纯计算 ----------

def test_decide_tells_collapse_from_non_convergence():
    lin = [(0.1 * i, 1.0) for i in range(1, 6)]
    assert CO.decide([*lin, (0.6, 5.0), (0.65, 40.0)], False) == {"factor": 0.65, "kind": "limit", "collapsed": True, "tangent_ratio": 0.025}
    assert CO.decide(lin, False)["collapsed"] is None                                          # 刚度没掉就停：没收敛，不当成失稳
    assert CO.decide(lin, True)["kind"] == "none"
    assert CO.decide([*lin, (0.6, 90.0), (0.7, 0.8), (0.8, 0.8)], True) == {"factor": 0.5, "kind": "snap", "collapsed": True, "tangent_ratio": 0.01111}
    assert CO.decide([*lin, (0.6, 8.0), (0.7, 22.0), (0.8, 30.0)], True)["kind"] == "soft"
    assert CO.decide([], False)["collapsed"] is None


def test_nasa_knockdown():
    g = CO.knockdown(100, 1, 100)
    ref = 1 - 0.901 * (1 - math.exp(-10 / 16))
    assert g["gamma"] == pytest.approx(ref, abs=1e-5) and "note" not in g
    assert "没有试验验证" in CO.knockdown(100, 1, 600)["note"] and not CO.knockdown(1500, 1, 100)["applicable"]


def _fake(factors, shapes=1, kinds=None):
    """假求解器：第 k 次加载在 factors[k] 倍压溃"""
    it = iter(factors)

    def nonlinear(_shape, _amp, top, _refine):
        f = next(it)
        done = f is None
        end = top if done else abs(f)
        rows = [(end * i / 10, 1.0) for i in range(1, 10)] + [(end, 1.0 if done or f < 0 else 100.0)]
        return {"rows": rows, "u": [0.1] * 10, "completed": done, "seconds": 1, "nodes": 10}

    return (lambda _r: {"load_factors": [10.0, 10.5, 20.0][:shapes] + [30.0], "shapes": [{}] * (shapes + 1), "mesh_quality": None}), nonlinear


STEP = {"id": "c", "type": "collapse", "imperfection": {"amplitude_mm": 0.2, "basis": "图纸公差"}}


@pytest.mark.parametrize(("factors", "need", "want"), [
    ([5, 6, 5.5, 4], 3.0, ("pass", "pass")),            # 两个方向取低；2 倍缺陷仍够
    ([5, 6, 5.5, 2.5], 3.0, ("pass", "unknown")),       # 2 倍缺陷就不够
    ([2, 6, 5.5, 1.5], 3.0, ("fail", "unknown")),
    ([-4, 6], 3.0, ("unknown", None))])                 # 停了、刚度没掉
def test_verdicts(factors, need, want):
    b, n = _fake(factors)
    out, tr = CO.run({**STEP, "required_factor": need}, b, n, convergence=False)
    it = {i["name"]: i["verdict"] for i in tr["items"]}
    assert it["压溃"] == want[0] and it.get("缺陷敏感度") == want[1]
    if want[0] != "unknown":
        assert out["collapse_factor"] == min(factors[:2]) and [x["amplitude_mm"] for x in out["sensitivity"]] == [0.1, 0.2, 0.4]


def test_empirical_factor_governs_when_lower():
    b, n = _fake([9, 9, 9, 9])
    out, tr = CO.run({**STEP, "required_factor": 7}, b, n, convergence=False, cylinder={"radius_mm": 100, "length_mm": 100}, thickness_mm=1)
    assert out["governing_factor"] == pytest.approx(5.81271, rel=1e-4) and out["governing_source"].startswith("NASA")
    assert next(i for i in tr["items"] if i["name"] == "压溃")["verdict"] == "fail"
    out, _ = CO.run(STEP, *_fake([9, 9, 9, 9]), convergence=False, cylinder={"radius_mm": 100, "length_mm": 100}, thickness_mm=1, composite=True)
    assert out["governing_factor"] == 9 and not out["nasa_sp8007"]["applicable"]


def test_no_collapse_reports_lower_bound():
    out, tr = CO.run({**STEP, "max_load_factor": 4}, *_fake([None] * 4), convergence=False)
    assert out["collapse_above"] == 4 and out["collapse_factor"] is None and tr["items"][0]["verdict"] == "pass"
    _o, tr = CO.run({**STEP, "max_load_factor": 2}, *_fake([None] * 4), convergence=False)
    assert tr["items"][0]["verdict"] == "unknown"


def test_validation():
    body = {"id": "b", "step_path": "b.step", "material": "6061-T6"}
    st = {"format": "fea-study/1", "name": "x", "bodies": [body], "supports": [{"type": "fixed", "body": "b", "faces": [1]}],
          "loads": [{"type": "force", "body": "b", "faces": [2], "vector_n": [0, 0, -1]}], "steps": [STEP]}
    validate(st)
    with pytest.raises(StudyInvalid, match="参考载荷"):
        validate({**st, "loads": []})
    with pytest.raises(StudyInvalid, match="强制位移"):
        validate({**st, "supports": [*st["supports"], {"type": "displacement", "body": "b", "faces": [3], "ux_mm": 1}]})
    ort = {**{k: v for k, v in body.items() if k != "material"}, "orthotropic": {"material": UD, "direction_1": [1, 0, 0], "direction_2": [0, 1, 0]}}
    with pytest.raises(StudyInvalid, match="只做静力"):
        validate({**st, "bodies": [ort]})
    with pytest.raises(StudyInvalid, match="小变形"):
        validate({**st, "bodies": [ort], "steps": [{"id": "s", "type": "static", "large_deformation": True}]})


def test_soft_buckling_sensitivity_is_about_deflection():
    """没有载荷顶点时，5 % 刚度判据总在线性屈曲的 1 − 1/√20 处触发，与缺陷大小无关：不许说“几乎不变”，要给变形。假求解器按初弯柱理论"""
    pcr, inc = 10.0, 0.01

    def nonlinear(_shape, amp, _top, _refine):
        f = [inc * k for k in range(1, 961)]
        u = [abs(amp) * x / (pcr - x) for x in f]
        return {"rows": [(x, (b - a) / inc) for x, a, b in zip(f, [0.0, *u], u)], "u": u, "completed": True, "seconds": 1, "nodes": 10}

    out, tr = CO.run({**STEP, "required_factor": 3}, lambda _r: {"load_factors": [pcr], "shapes": [{}], "mesh_quality": None}, nonlinear, convergence=False)
    assert out["kind"] == "soft" and out["collapse_factor"] == pytest.approx(pcr * (1 - 1 / math.sqrt(20)), rel=2e-3)
    s = out["sensitivity"]
    assert len({r["factor"] for r in s}) == 1 and [r["u_max_mm"] / s[1]["u_max_mm"] for r in s] == pytest.approx([0.5, 1, 2])
    it = next(i for i in tr["items"] if i["name"] == "缺陷敏感度")
    assert it["verdict"] == "unknown" and "78%" in it["text"] and "几乎不变" not in it["text"]
    from freecad_addon.fc import fem_curves

    c = [x for x in fem_curves.charts({"data": {"steps": [{"id": "c", "type": "collapse", **out}]}}) if "初始缺陷" in x["title"]]
    assert c[0]["y"] == [r["u_max_mm"] for r in s]


# ---------- 有限元 ----------

def test_imperfect_column(tmp_path):
    """实体悬臂柱：线性屈曲、初弯放大。细长杆失稳后稳定，没有载荷顶点 → 报“位移急剧增大”"""
    _need_fea()
    L, b, h = 200.0, 10.0, 5.0
    p = _write(tmp_path / "c.step", lambda o: o.addBox(0, 0, 0, b, h, L))
    f = _faces(p)
    amp, pcr = 0.5, math.pi ** 2 * E_AL * b * h ** 3 / 12 / (4 * L ** 2)
    d = _run({"bodies": [{"id": "b", "step_path": p, "material": "6061-T6"}], "supports": [{"type": "fixed", "body": "b", "faces": [_plane(f, 2, 0)]}],
              "loads": [{"type": "force", "body": "b", "faces": [_plane(f, 2, L)], "vector_n": [0, 0, -pcr]}],
              "steps": [{**STEP, "imperfection": {"amplitude_mm": amp, "basis": "x"}, "required_factor": 0.5, "sensitivity": False}],
              "mesh": {"size_mm": 5}, "checks": {"convergence": False}})
    s = d["steps"][0]
    record(("悬臂柱线性屈曲（压溃分析第一步）", "cantilever column buckling (collapse step)"), s["linear_load_factors"][0], 1.0, tol=0.01, formula="π²EI/(4L²)")
    assert s["linear_load_factors"][0] == pytest.approx(1, rel=0.01)
    l1 = s["linear_load_factors"][0]
    pts = [x for x in s["runs"][0]["curve"] if 0.3 < x["load_factor"] / l1 < 0.75]
    assert len(pts) >= 4
    r = [x["u_max_mm"] / (amp * (x["load_factor"] / l1) / (1 - x["load_factor"] / l1)) for x in pts]
    record(("初弯柱的挠度放大（与理论之比，平均）", "imperfect column amplification (ratio to theory)"), float(np.mean(r)), 1.0, tol=0.02, formula="δ0·λ/(1 − λ)")
    assert r == pytest.approx([1.0] * len(r), rel=0.02)
    assert s["kind"] == "soft" and 0.7 < s["collapse_factor"] < 1.0


@pytest.mark.parametrize("amp", [0.1, 0.5])
def test_compressed_cylinder(tmp_path, monkeypatch, amp):
    """轴压圆筒 R/t = 100：线性屈曲对经典解；缺陷越大承载越低"""
    _need_fea()
    monkeypatch.setattr(CO, "MAX_SHAPES", 1)                                   # 只取第一阶形状：几阶载荷很近，全算要好几分钟
    R, L, t = 100.0, 100.0, 1.0
    p = _write(tmp_path / "cy.step", lambda o: o.extrude([(1, o.addCircle(0, 0, 0, R))], 0, 0, L))
    from analysis.fea.geometry import _LOCK, _gmsh, load_step

    with _LOCK:
        g = _gmsh()
        load_step(g, str(p), str(tmp_path), require_solid=False)
        ends = {round(g.model.occ.getCenterOfMass(1, e)[2], 3): e for _d, e in g.model.getEntities(1) if g.model.getType(1, e) == "Circle"}
    s1 = E_AL * t / (R * math.sqrt(3 * (1 - NU_AL ** 2)))
    F = s1 * 2 * math.pi * R * t
    d = _run({"bodies": [{"id": "p", "step_path": p, "kind": "shell", "shell_element": "S8R", "material": "6061-T6", "thickness_mm": t}],
              "supports": [_dsp(ends[0.0], ux_mm=0, uy_mm=0, uz_mm=0), _dsp(ends[L], ux_mm=0, uy_mm=0)],
              "loads": [{"type": "force", "body": "p", "edges": [ends[L]], "vector_n": [0, 0, -F]}],
              "steps": [{**STEP, "imperfection": {"amplitude_mm": amp, "basis": "x"}, "required_factor": 0.3, "sensitivity": False}],
              "mesh": {"size_mm": 8}, "checks": {"convergence": False}})
    s = d["steps"][0]
    record((f"轴压圆筒线性屈曲（缺陷 {amp:g} mm 的算例）", f"axially compressed cylinder buckling (case {amp:g} mm)"), s["linear_load_factors"][0], 1.0, tol=0.025,
           formula="E·t/(R√(3(1 − ν²)))")
    assert s["linear_load_factors"][0] == pytest.approx(1, rel=0.025)          # 实际约低 2 %：经典解不计端部约束引起的弯曲；再松就抓不住弹性模量错 5 %
    assert s["kind"] == "limit" and s["nasa_sp8007"]["applicable"]
    lo, hi = (0.60, 0.80) if amp == 0.1 else (0.38, 0.52)
    assert lo < s["collapse_factor"] / s["linear_load_factors"][0] < hi
    assert _items(s)["缺陷敏感度"] == "unknown"


@pytest.mark.parametrize("theta", [0, 30, 45, 90])
def test_orthotropic_block_off_axis(tmp_path, theta):
    """方块沿 x 受拉，纤维在 xy 面内偏 θ：均匀应力，角点位移由 ε = S̄·σ 直接写出（x = 0 面不动 ux，切应变全算进 uy）"""
    _need_fea()
    L, q = 10.0, 10.0
    p = _write(tmp_path / "o.step", lambda o: o.addBox(0, 0, 0, L, L, L))
    f = _faces(p)
    from analysis.fea.geometry import _LOCK, _gmsh, load_step

    with _LOCK:
        g = _gmsh()
        load_step(g, str(p), str(tmp_path))
        edge = next(t for _d, t in g.model.getEntities(1) if math.hypot(*g.model.occ.getCenterOfMass(1, t)[:2]) < 1e-6)
    c, s_ = math.cos(math.radians(theta)), math.sin(math.radians(theta))
    d = _run({"bodies": [{"id": "b", "step_path": p, "orthotropic": {"material": UD, "direction_1": [c, s_, 0], "direction_2": [-s_, c, 0]}}],
              "supports": [{"type": "displacement", "body": "b", "faces": [_plane(f, 0, 0)], "ux_mm": 0},
                           {"type": "displacement", "body": "b", "faces": [_plane(f, 2, 0)], "uz_mm": 0},
                           {"type": "displacement", "body": "b", "edges": [edge], "uy_mm": 0}],
              "loads": [{"type": "pressure", "body": "b", "faces": [_plane(f, 0, L)], "value_mpa": -q}],
              "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": 5}, "checks": {"convergence": False}})
    s = d["steps"][0]
    s1, s2, t12 = q * c * c, q * s_ * s_, -q * s_ * c
    e1, e2, g12 = s1 / E1 - V12 * s2 / E1, s2 / E2 - V12 * s1 / E1, t12 / G12
    e3 = -V12 * s1 / E1 - UD["nu23"] * s2 / E2
    ex, ey = e1 * c * c + e2 * s_ * s_ - g12 * s_ * c, e1 * s_ * s_ + e2 * c * c + g12 * s_ * c
    gxy = 2 * (e1 - e2) * s_ * c + g12 * (c * c - s_ * s_)
    ref = L * max(math.sqrt((ex * x) ** 2 + (ey * y + gxy * x) ** 2 + (e3 * z) ** 2) for x in (0, 1) for y in (0, 1) for z in (0, 1))
    record((f"各向异性方块偏轴 {theta}° 拉伸的最大位移", f"orthotropic block, {theta} deg off-axis tension"), s["u_max_mm"], ref, tol=1e-3, formula="ε = S̄·σ")
    assert s["u_max_mm"] == pytest.approx(ref, rel=1e-3)
    o = s["ortho"][0]
    for k, v in (("s1_max_mpa", s1), ("s2_max_mpa", s2)):
        assert o[k] == pytest.approx(v, abs=0.005 * q)
    assert _items(s)["各向异性强度"] == "unknown" and not s.get("safety_factor")


def test_material_axes():
    m = CP.solid_material({"material": UD, "direction_1": [2, 0, 0], "direction_2": [1, 1, 0]})
    assert m["ortho"]["axes"][1] == pytest.approx([0, 1, 0])
    with pytest.raises(ValueError, match="几乎平行"):
        CP.solid_material({"material": UD, "direction_1": [1, 0, 0], "direction_2": [1, 0.001, 0]})


def test_layup_shell_collapse_runs(tmp_path):
    """铺层板单向受压：板失稳后稳定（没有顶点），按“位移急剧增大”或“没有失稳”报，不会当成没收敛"""
    _need_fea()
    a = 100.0
    p = _write(tmp_path / "b.step", lambda o: o.addRectangle(0, 0, 0, a, a))
    x0, x1, y0, y1 = _plate_edges(p)
    lay = {"materials": {"ud": UD}, "plies": [{"material": "ud", "thickness_mm": 0.25, "angle_deg": x} for x in (0, 90)], "symmetric": True,
           "zero_direction": {"type": "vector", "direction": [1, 0, 0]}}
    d = _run({"bodies": [{"id": "p", "step_path": str(p), "kind": "shell", "shell_element": "S8R", "layup": lay}],
              "supports": [_dsp(x0, ux_mm=0, uz_mm=0), _dsp(x1, uz_mm=0), _dsp(y0, uy_mm=0, uz_mm=0), _dsp(y1, uz_mm=0)],
              "loads": [{"type": "force", "body": "p", "edges": [x1], "vector_n": [-a, 0, 0]}],
              "steps": [{**STEP, "imperfection": {"amplitude_mm": 0.1, "basis": "x"}, "sensitivity": False}], "mesh": {"size_mm": 10}, "checks": {"convergence": False}})
    s = d["steps"][0]
    assert s["kind"] in ("soft", "none") and s["linear_load_factors"][0] == pytest.approx(14.07, rel=0.02)
