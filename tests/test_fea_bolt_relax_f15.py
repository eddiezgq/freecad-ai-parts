"""螺栓预紧力随蠕变松弛（细则-F15 PR ⑤，ADR-0313）。不联网、不调用 LLM。时间单位小时。

参考值：螺栓（刚度 kb = EA/L，不蠕变）压两块等截面、按 Norton 蠕变的方块（长 H、截面 A）。总变形协调：
dF/dt·(1/kb + H/(E·A)) = −H·a·(F/A)ⁿ → F(t) = [F0^(1−n) + (n − 1)·a·H·t / (Aⁿ·C)]^(1/(1−n))，C = 1/kb + H/(E·A)。
"""

from __future__ import annotations

import math

import pytest

import analysis
from analysis.fea import nlmat
from analysis.fea.study import StudyInvalid, validate
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.verification import record

E, W, H1, H2, F0 = 210000.0, 10.0, 30.0, 30.0, 4000.0          # 细长些：螺栓头整面耦合时，端面节点越少算得越快
LAW = {"law": "norton", "a": 2e-10, "n": 3.0, "max_stress_mpa": 200, "max_time_h": 2e6, "temperature_c": 20, "source": "标准题用的参数，非真实材料"}


def _study(tmp_path, contact=True, step=None, size=20.0):
    A = _write(tmp_path / "A.step", lambda o: o.addBox(0, 0, H2, W, W, H1))
    B = _write(tmp_path / "B.step", lambda o: o.addBox(0, 0, 0, W, W, H2))
    fa, fb = _faces(A), _faces(B)
    sym = [{"type": "displacement", "body": k, "faces": [_plane(f, i, 0)], nm: 0} for k, f in (("A", fa), ("B", fb)) for i, nm in ((0, "ux_mm"), (1, "uy_mm"))]
    mate = {"type": "contact" if contact else "bonded", "id": "c1", "a": {"body": "A", "faces": [_plane(fa, 2, H2)]}, "b": {"body": "B", "faces": [_plane(fb, 2, H2)]}}
    bolt = {"type": "bolt", "id": "m8", "head": {"body": "A", "faces": [_plane(fa, 2, H1 + H2)]}, "thread": {"body": "B", "faces": [_plane(fb, 2, 0)]},
            "nominal_diameter_mm": 8, "pitch_mm": 1.25, "material": "45-QT", "property_class": "10.9", "preload_n": F0}
    return {"format": "fea-study/1", "name": "relax", "bodies": [{"id": k, "step_path": p, "material": "45-QT", "creep": LAW} for k, p in (("A", A), ("B", B))],
            "supports": [{"type": "displacement", "body": "B", "faces": [_plane(fb, 2, 0)], "uz_mm": 0}, *sym], "loads": [], "connections": [mate, bolt],
            "steps": [{"id": "s", "type": "creep", "duration_h": 1000, **(step or {})}], "mesh": {"size_mm": size}, "checks": {"convergence": False}}


def _ref(kb, t):
    n, A, H = LAW["n"], W * W, H1 + H2
    C = 1 / kb + H / (E * A)
    return (F0 ** (1 - n) + (n - 1) * LAW["a"] * H * t / (A ** n * C)) ** (1 / (1 - n))


@pytest.mark.parametrize("contact", [False, True])
def test_preload_relaxation(tmp_path, contact):
    _need_fea()
    r = analysis.run("fea", _study(tmp_path, contact, {"increment_check": False}))
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    b, h = s["bolts"][0], s["bolt_history"][0]
    ref = _ref(b["axial_stiffness_n_per_mm"], 1000)
    nm = "接触" if contact else "绑定"
    record((f"1000 h 后的螺栓拉力（两块{nm}）", f"bolt tension after 1000 h ({'contact' if contact else 'bonded'})"), h["force_n"][-1], ref, tol=0.03,
           formula="[F0^(1−n) + (n−1)·a·H·t/(Aⁿ·C)]^(1/(1−n))")
    assert h["force_n"][-1] == pytest.approx(ref, rel=0.03)
    assert h["force_n"][0] == pytest.approx(F0, rel=1e-3) and h["time_h"][0] == 0 and h["time_h"][-1] == pytest.approx(1000)
    assert b["force_n"] == pytest.approx(h["force_n"][-1], rel=1e-3) and h["remaining_ratio"] == pytest.approx(ref / F0, rel=0.03)
    k = min(range(len(h["time_h"])), key=lambda i: abs(math.log(max(h["time_h"][i], 1e-9) / 100)))
    assert h["force_n"][k] == pytest.approx(_ref(b["axial_stiffness_n_per_mm"], h["time_h"][k]), rel=0.04)          # 过程也对（中途步长误差比末值大些）
    it = {i["name"]: i["verdict"] for i in s["trust"]["items"]}
    if contact:
        assert b["residual_clamp_n"] == pytest.approx(b["force_n"], rel=0.02) and it["螺栓松脱"] == "pass"
    assert it["时间步长"] == "unknown"                                    # 没做减半核查


def test_step_check_covers_bolt_tension(tmp_path, monkeypatch):
    """步长减半核查把螺栓拉力算在内：变化超过容差就判未知；减半后更接近解析解"""
    _need_fea()
    real = nlmat.creep_plan
    monkeypatch.setattr(nlmat, "creep_plan", lambda st, halve=False, bolts=False: {**real(st, halve, bolts), "cetol": 1.0})
    monkeypatch.setattr(nlmat, "TOL_STEP", 0.002)
    r = analysis.run("fea", _study(tmp_path, False, {"max_increment_h": 200}))
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    it = {i["name"]: i for i in s["trust"]["items"]}["时间步长"]
    h, ref = s["bolt_history"][0], _ref(s["bolts"][0]["axial_stiffness_n_per_mm"], 1000)
    d = abs(h["force_n"][-1] / h["force_end_fine_n"] - 1)
    assert it["verdict"] == "unknown" and it["change_ratio"] >= d - 1e-6 and d > 0.002
    assert abs(h["force_end_fine_n"] / ref - 1) < abs(h["force_n"][-1] / ref - 1)


def test_springs_still_refused():
    b = [{"id": k, "step_path": f"{k}.step", "material": "45-QT", "creep": LAW} for k in "AB"]
    st = {"format": "fea-study/1", "name": "x", "bodies": b, "supports": [{"type": "fixed", "body": "A", "faces": [1]}], "loads": [],
          "connections": [{"type": "spring", "id": "k", "a": {"body": "A", "faces": [2]}, "b": {"body": "B", "faces": [1]}, "direction": [0, 0, 1], "stiffness_n_per_mm": 100}],
          "steps": [{"id": "s", "type": "creep", "duration_h": 10}]}
    with pytest.raises(StudyInvalid, match="只能是绑定、接触、螺栓"):
        validate(st)
