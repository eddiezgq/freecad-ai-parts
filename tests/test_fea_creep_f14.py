"""逐步蠕变与长期模量法（细则-F14 决定 3，ADR-0308）。不联网、不调用 LLM。时间单位一律小时。

参考值：
- 单轴恒应力：εc = A·σⁿ·t^(m+1) / (m+1)；
- 单轴应力松弛（总应变不变，Norton）：σ(t) = [σ0^(1−n) + (n−1)·E·A·t]^(1/(1−n))；
- 内压厚壁筒稳态蠕变（平面应变，Norton）：σe(r) = √3·(p/n)·(b/r)^(2/n) / ((b/a)^(2/n) − 1)；
- 悬臂梁：δ = F·L³/(3·E(t)·I) + 剪切项 6F·L/(5·G·A)。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import analysis
from analysis.fea import nlmat, trust
from analysis.fea.study import StudyInvalid, validate
from tests.test_fea_bench import _need_fea, _write
from tests.verification import record

E45 = 210000.0
LAW = {"law": "norton", "a": 1e-15, "n": 5.0, "max_stress_mpa": 200, "max_time_h": 2e6, "temperature_c": 500, "source": "标准题用的参数，非真实材料"}


def _faces(p):
    return analysis.run("fea", {"analysis": "faces", "step_path": p})["data"]["faces"]


def _at(f, i, v):
    return next(x["id"] for x in f if x["kind"] == "plane" and abs(x["center"][i] - v) < 1e-6 and abs(abs(x["normal"][i]) - 1) < 1e-6)


def _sup(f, **kw):
    return {"type": "displacement", "body": "b", "faces": [f], **kw}


def _run(p, body, supports, loads, step, size, conv=False, **kw):
    st = {"format": "fea-study/1", "name": "creep", "bodies": [{"id": "b", "step_path": p, "material": "45-QT", **body}],
          "supports": supports, "loads": loads, "steps": [{"id": "s", **step}], "mesh": {"size_mm": size}, "checks": {"convergence": conv}, **kw}
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["steps"][0]


def _item(s, name):
    return next(i for i in s["trust"]["items"] if i["name"] == name)


def _bar(tmp_path):
    p = _write(tmp_path / "b.step", lambda o: o.addBox(0, 0, 0, 10, 10, 10))
    f = _faces(p)
    return p, f, [_sup(_at(f, 0, 0), ux_mm=0), _sup(_at(f, 1, 0), uy_mm=0), _sup(_at(f, 2, 0), uz_mm=0)]


@pytest.mark.parametrize(("law", "tol"), [("norton", 0.01), ("time_hardening", 0.02)])
def test_uniaxial_creep_strain(tmp_path, law, tol):
    _need_fea()
    p, f, sym = _bar(tmp_path)
    m = -0.3 if law == "time_hardening" else 0.0
    c = {**LAW, "law": law, **({"m": m} if m else {})}
    s = _run(p, {"creep": c}, sym, [{"type": "pressure", "body": "b", "faces": [_at(f, 2, 10)], "value_mpa": -100}],
             {"type": "creep", "duration_h": 1000}, 25)
    ref = 1e-15 * 100 ** 5 * 1000 ** (m + 1) / (m + 1)
    got = s["creep_history"]["creep_strain_max"][-1]
    record((f"单轴蠕变应变（{'Norton' if not m else '时间硬化'}）", f"uniaxial creep strain ({law})"), got, ref, tol=tol, formula="A·σⁿ·t^(m+1)/(m+1)")
    assert got == pytest.approx(ref, rel=tol)
    assert _item(s, "时间步长")["verdict"] == trust.PASS and _item(s, "蠕变数据范围")["verdict"] == trust.PASS
    assert "safety_factor" not in s and s["creep_history"]["time_h"][-1] == pytest.approx(1000)
    assert s["u_max_mm"] > s["u_initial_mm"]


def test_stress_relaxation(tmp_path):
    """拉到固定长度后保持：应力松弛到解析值"""
    _need_fea()
    p, f, sym = _bar(tmp_path)
    T = 1e5
    s = _run(p, {"creep": LAW}, [*sym, _sup(_at(f, 2, 10), uz_mm=10 * 100 / E45)], [], {"type": "creep", "duration_h": T, "max_increment_h": T / 200, "increment_check": False}, 25)
    ref = (100.0 ** -4 + 4 * E45 * 1e-15 * T) ** -0.25
    record(("单轴应力松弛", "uniaxial stress relaxation"), s["vm_max_mpa"], ref, tol=0.008, formula="[σ0^(1−n) + (n−1)EAt]^(1/(1−n))")
    assert s["vm_max_mpa"] == pytest.approx(ref, rel=0.008)          # A 错 5 % 时应力只变 1.2 %，容差要更小才抓得到
    assert s["creep_history"]["vm_max_mpa"][0] == pytest.approx(100, rel=0.01)


def test_thick_tube_steady_creep(tmp_path):
    """内压 60 MPa 的厚壁筒（a = 10、b = 20）长时间后：内壁等效应力对稳态解 ≤ 1.5 %"""
    _need_fea()

    def geo(o):
        t = o.cut([(3, o.addCylinder(0, 0, 0, 0, 0, 2, 20))], [(3, o.addCylinder(0, 0, 0, 0, 0, 2, 10))])[0]
        o.intersect(t, [(3, o.addBox(0, 0, 0, 30, 30, 2))])
    p = _write(tmp_path / "t.step", geo)
    f = _faces(p)
    inner = next(x["id"] for x in f if x["kind"] == "cylinder" and abs(x["radius_mm"] - 10) < 1e-6)
    s = _run(p, {"creep": LAW}, [_sup(_at(f, 0, 0), ux_mm=0), _sup(_at(f, 1, 0), uy_mm=0), _sup(_at(f, 2, 0), uz_mm=0), _sup(_at(f, 2, 2), uz_mm=0)],
             [{"type": "pressure", "body": "b", "faces": [inner], "value_mpa": 60}], {"type": "creep", "duration_h": 1e5, "increment_check": False}, 3.0,
             probes=[{"id": "in", "point_mm": [10 * math.cos(math.pi / 4), 10 * math.sin(math.pi / 4), 1]}])
    ref = math.sqrt(3) * 60 / 5 / (2 ** 0.4 - 1) * 2 ** 0.4
    got = s["probes"][0]["vm_mpa"]
    record(("厚壁筒稳态蠕变，内壁等效应力", "thick tube steady creep, inner-wall equivalent stress"), got, ref, tol=0.015, formula="√3·p/n·(b/a)^(2/n)/((b/a)^(2/n)−1)")
    assert got == pytest.approx(ref, rel=0.015)
    assert _item(s, "时间步长")["verdict"] == trust.UNKNOWN            # 关掉步长核查就不判通过


def test_out_of_range_is_unknown(tmp_path):
    _need_fea()
    p, f, sym = _bar(tmp_path)
    s = _run(p, {"creep": {**LAW, "max_stress_mpa": 80, "max_time_h": 500}}, sym,
             [{"type": "pressure", "body": "b", "faces": [_at(f, 2, 10)], "value_mpa": -100}], {"type": "creep", "duration_h": 1000, "increment_check": False, "max_increment_h": 100}, 25)
    it = _item(s, "蠕变数据范围")
    assert it["verdict"] == trust.UNKNOWN and "80" in it["text"] and "500" in it["text"]


def test_long_term_modulus_cantilever(tmp_path):
    """长期模量法：悬臂梁（10 × 10 × 200，够细长，固定端横向约束的影响小）按 E(t) = 800 MPa 的挠度；设计寿命超过曲线 → 未知"""
    _need_fea()
    p = _write(tmp_path / "b.step", lambda o: o.addBox(0, 0, 0, 200, 10, 10))
    f = _faces(p)
    iso = {"life_h": 10000, "design_life_h": 8000, "temperature_c": 23, "points": [{"strain": 0.01, "stress_mpa": 8.0}], "source": "标准题用的曲线，非真实材料"}
    args = ([{"type": "fixed", "body": "b", "faces": [_at(f, 0, 0)]}], [{"type": "force", "body": "b", "faces": [_at(f, 0, 200)], "vector_n": [0, 0, -5]}],
            {"type": "static"}, 5)
    s = _run(p, {"material": _polymer(), "isochronous": iso}, *args)
    from analysis.common import materials
    nu = materials.get(_polymer())["poisson_ratio"]
    ref = 5 * 200 ** 3 / (3 * 800 * 10 ** 4 / 12) + 6 * 5 * 200 / (5 * 800 / (2 * (1 + nu)) * 100)
    record(("长期模量法：悬臂梁挠度", "long-term modulus: cantilever deflection"), s["u_max_mm"], ref, tol=0.01, formula="FL³/3EI + 6FL/5GA")
    assert s["u_max_mm"] == pytest.approx(ref, rel=0.01)
    assert _item(s, "长期曲线范围")["verdict"] == trust.PASS and "safety_factor" not in s
    assert not any("长期载荷下的蠕变" in n for n in s["trust"]["notes"]) and any("10000 h" in n for n in s["trust"]["notes"])
    s2 = _run(p, {"material": _polymer(), "isochronous": {**iso, "design_life_h": 20000}}, *args)
    assert _item(s2, "长期曲线范围")["verdict"] == trust.UNKNOWN


def _polymer():
    from analysis.common import materials
    return next(m["id"] for m in materials.all_materials() if m.get("family") == "polymer")


def test_isochronous_curve_becomes_elastic_plus_hardening():
    m, t = nlmat.isochronous({"id": "x", "yield_strength_mpa": 50, "poisson_ratio": 0.4},
                             {"points": [{"strain": 0.01, "stress_mpa": 10}, {"strain": 0.03, "stress_mpa": 20}]})
    assert m["elastic_modulus_mpa"] == pytest.approx(1000) and "yield_strength_mpa" not in m
    assert t == [(10.0, 0.0), (20.0, pytest.approx(0.01))]
    with pytest.raises(ValueError, match="割线模量"):
        nlmat.isochronous({}, {"points": [{"strain": 0.01, "stress_mpa": 10}, {"strain": 0.02, "stress_mpa": 25}]})


def test_fit_creep_recovers_parameters():
    a, n, m = 2e-12, 4.0, -0.6
    cur = [{"stress_mpa": s, "points": [{"time_h": t, "creep_strain": a * s ** n * t ** (m + 1) / (m + 1)} for t in (1, 10, 100, 1000)]} for s in (50, 80, 120)]
    r = nlmat.fit_creep(cur, "time_hardening")
    assert (r["a"], r["n"], r["m"]) == pytest.approx((a, n, m), rel=1e-6) and r["error"] < 1e-6 and r["max_time_h"] == 1000
    assert nlmat.fit_creep(cur, "norton")["error"] > 0.3                    # 减速蠕变硬套 Norton：误差照实给出
    with pytest.raises(ValueError, match="两个不同应力"):
        nlmat.fit_creep(cur[:1], "norton")


def test_creep_step_needs_creep_law():
    base = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "b", "step_path": "b.step", "material": "45-QT", "creep": LAW}],
            "supports": [{"type": "fixed", "body": "b", "faces": [1]}], "loads": [{"type": "force", "body": "b", "faces": [2], "vector_n": [0, 0, 1]}],
            "steps": [{"id": "s", "type": "creep", "duration_h": 10}]}
    validate(base)
    with pytest.raises(StudyInvalid, match="蠕变参数"):
        validate({**base, "bodies": [{k: v for k, v in base["bodies"][0].items() if k != "creep"}]})
    with pytest.raises(StudyInvalid, match="蠕变分析步"):
        validate({**base, "steps": [{"id": "s", "type": "static"}]})
    assert np.isclose(nlmat.creep_plan(base["steps"][0])["times_h"][-1], 10)
