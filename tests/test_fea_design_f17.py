"""设计研究（细则-F17 PR ③，ADR-0338）：推测、搜索、存盘续算、核对；用有手算公式的悬臂梁，不需要 FreeCAD。

悬臂梁 L = 200、宽 b、高 h，端部力 F：σ = 6FL/(b h²)，u = 4FL³/(E b h³)，质量 ρ L b h。"""

from __future__ import annotations

import copy
import json
import math

import numpy as np
import pytest

from analysis.fea import design as D
from tests.verification import record, record_verdict

L, F, E, RHO = 200.0, 500.0, 68900.0, 2700e-9


def beam(b, h):
    return {"m": RHO * L * b * h, "vm": 6 * F * L / (b * h * h), "u": 4 * F * L ** 3 / (E * b * h ** 3)}


def study(step_path="beam.step"):
    return {"format": "fea-study/1", "name": "beam", "bodies": [{"id": "b1", "step_path": step_path, "material": "6061-T6"}],
            "supports": [{"type": "fixed", "body": "b1", "faces": [1]}],
            "loads": [{"type": "force", "body": "b1", "faces": [2], "vector_n": [0, 0, -F]}], "steps": [{"id": "s", "type": "static"}]}


def research(**kw):
    d = {"format": "fea-design/1", "name": "beam", "study": study(),
         "geometry": [{"body": "b1", "document": "beam.FCStd", "object": "Pad"}],
         "variables": [{"name": "b", "cad": "Sk.Constraints.b", "unit": "mm", "low": 10, "high": 30},
                       {"name": "h", "cad": "Sk.Constraints.h", "unit": "mm", "low": 10, "high": 40}],
         "method": "search", "objective": {"metric": "m", "sense": "minimize"},
         "constraints": [{"metric": "vm", "max": 100.0}, {"metric": "u", "max": 1.0}],
         "metrics": [{"id": "m", "kind": "mass"}, {"id": "vm", "kind": "stress_max", "step": "s"},
                     {"id": "u", "kind": "displacement_max", "step": "s"}]}
    d.update(kw)
    return d


class Fake:
    """按手算公式“真算”；记下算了几次"""

    base = {"b": 20.0, "h": 25.0}  # noqa: RUF012

    def __init__(self, fail=lambda b, h: False, f=beam, verdict="pass"):
        self.n, self.fail, self.f, self.v = 0, fail, f, verdict

    def __call__(self, values, material=None, final=False):
        self.n += 1
        b, h = values["b"], values["h"]
        if self.fail(b, h):
            return {"ok": False, "reason": "做不出来：Inner", "seconds": 0.1}
        return {"ok": True, "metrics": self.f(b, h), "seconds": 20.0, **({"verdict": self.v} if final else {})}


def best_mass():
    """解析最优：u ≤ 1、σ ≤ 100 时质量随 b 减小而减小（b h³ 固定时 b h ∝ b^(2/3)），所以 b 取下限"""
    b = 10.0
    h = max((4 * F * L ** 3 / (E * b)) ** (1 / 3), math.sqrt(6 * F * L / (b * 100)))
    return RHO * L * b * h, h


def test_search_finds_the_analytic_optimum():
    ev = Fake()
    r = D.run(research(), ev)
    m, _h = best_mass()
    assert r["best"]["metrics"]["m"] == pytest.approx(m, rel=0.02) and r["best"]["metrics"]["m"] >= m * (1 - 1e-9)
    assert r["best"]["values"]["b"] == 10 and r["best"]["verdict"] == "pass"
    assert any("b 停在下限附近" in t for t in r["messages"]) and any("不保证" in t for t in r["messages"])
    assert ev.n <= 21 and all(p["source"] == "solved" for p in r["points"])
    assert [p["role"] for p in r["points"]].count("final") >= 1
    e = r["searches"][0]["effects"]["u"]                                # 位移 ∝ h⁻³ b⁻¹：高度比宽度管用得多
    assert e["h"]["total"] > 3 * e["b"]["total"]
    assert e["h"]["curve"]["source"] == "predicted"


def test_step_grid_is_respected():
    d = research()
    d["variables"][0]["step"], d["variables"][1]["step"] = 2, 5
    r = D.run(d, Fake())
    assert all((p["values"]["b"] - 10) % 2 == 0 and p["values"]["h"] % 5 == 0 for p in r["points"][1:])
    ok = [RHO * L * b * h for b in range(10, 31, 2) for h in range(10, 41, 5) if beam(b, h)["vm"] <= 100 and beam(b, h)["u"] <= 1]
    assert r["best"]["metrics"]["m"] == pytest.approx(min(ok))


def test_prediction_never_becomes_a_result():
    """推荐的方案真算超限就不入选；表里推测值和真算值分开写"""
    def tricky(b, h):                                                  # 最轻的那一带应力突然变大，推测看不出来
        y = beam(b, h)
        if b < 14:
            y["vm"] *= 1.6
        return y

    r = D.run(research(), Fake(f=tricky))
    assert r["best"] and tricky(**r["best"]["values"])["vm"] <= 100
    picks = [p for p in r["points"] if p["role"] == "pick"]
    assert picks and all(set(p["predicted"]) == {"m", "vm", "u"} for p in picks)
    assert not any(p["feasible"] and p["metrics"]["vm"] > 100 for p in r["points"])


def test_no_recommendation_while_the_prediction_is_poor():
    """误差估计超过上限：只补点，不推荐"""
    rng = np.random.default_rng(0)

    def noisy(b, h):
        y = beam(b, h)
        y["vm"] *= math.exp(rng.normal(0, 0.6))
        return y

    r = D.run(research(search={"max_solves": 14}), Fake(f=noisy))
    assert max(r["searches"][0]["errors"].values()) > 0.15
    assert not any(p["role"] == "pick" for p in r["points"]) and any(p["role"] == "explore" for p in r["points"])
    assert "次数上限" in r["searches"][0]["stopped"]


def test_failed_points_are_kept_out_of_the_fit():
    r = D.run(research(), Fake(fail=lambda b, h: b > 24))
    bad = [p for p in r["points"] if not p["ok"]]
    assert bad and all("metrics" not in p and p["reason"] for p in bad)
    assert r["best"]["metrics"]["m"] == pytest.approx(best_mass()[0], rel=0.02)
    r = D.run(research(), Fake(fail=lambda b, h: True))
    assert r["best"] is None and "太少" in r["searches"][0]["stopped"]


def test_impossible_limits_give_no_answer():
    d = research(constraints=[{"metric": "u", "max": 1e-4}])
    r = D.run(d, Fake())
    assert r["best"] is None and any("没有找到满足全部限制" in t for t in r["messages"])


def test_final_check_can_reject():
    r = D.run(research(), Fake(verdict="fail"))
    assert r["best"] is None and any("没通过完整核查" in t for t in r["messages"])
    r = D.run(research(), Fake(verdict="unknown"))
    assert r["best"]["verdict"] == "unknown"                            # 不当成通过，如实写

    class Coarse(Fake):
        def __call__(self, values, material=None, final=False):
            x = super().__call__(values, material, final)
            if final:
                x.update(verdict="unknown", trust={"s": {"items": [{"name": "网格收敛（最大应力）", "verdict": "unknown", "text": "x", "fix": "再加密网格"}]}})
            return x

    assert "完整核查里有一项没过：网格收敛（最大应力）：再加密网格" in D.run(research(), Coarse())["messages"]


def test_fine_mesh_shift_is_learned():
    """完整核查用细网格，应力比搜索时高 8 %：第一次核查超限后按比值修正，接着找到真正合格的"""
    class Shifted(Fake):
        def __call__(self, values, material=None, final=False):
            r = super().__call__(values, material, final)
            if final:
                r["metrics"]["vm"] *= 1.08
                r["metrics"]["u"] *= 1.005
            return r

    d = research(constraints=[{"metric": "vm", "max": 60.0}])
    r = D.run(d, Shifted())
    h = math.sqrt(6 * F * L * 1.08 / (10 * 60))
    assert r["best"] and r["best"]["metrics"]["vm"] <= 60
    assert r["best"]["metrics"]["m"] == pytest.approx(RHO * L * 10 * h, rel=0.02)
    assert r["searches"][0]["scale"]["vm"] == pytest.approx(1.08, rel=1e-3)
    fin = [p for p in r["points"] if p["role"] == "final"]
    assert not fin[0]["feasible"] and fin[-1]["feasible"]


def test_resume_gives_the_same_answer(tmp_path):
    """中途停下再接着算：结果和一次算完相同，算过的点不重算"""
    whole = D.run(research(), Fake())

    class Half(Fake):
        def __call__(self, *a, **k):
            if self.n == 7:
                raise KeyboardInterrupt
            return super().__call__(*a, **k)

    j = tmp_path / "points.jsonl"
    with pytest.raises(KeyboardInterrupt):
        D.run(research(), Half(), journal=j)
    with open(j, "a", encoding="utf-8") as fh:
        fh.write('{"mark": "写到一半')
    ev = Fake()
    again = D.run(research(), ev, journal=j)
    assert again == whole and ev.n == len({json.dumps([p["values"], p["role"] == "final"]) for p in whole["points"]}) - 7
    d = research()
    d["study"]["loads"][0]["vector_n"][2] = -600                         # 载荷变了：旧的点不能用
    ev = Fake()
    D.run(d, ev, journal=j)
    assert ev.n == len({json.dumps([p["values"], p["role"] == "final"]) for p in D.run(d, Fake())["points"]})


def test_long_runs_ask_first():
    asked = []
    with pytest.raises(D.Stopped):
        D.run(research(), Fake(), on_estimate=lambda s: asked.append(s))
    assert asked == [pytest.approx(20.0 * 19)]


def test_table_method():
    d = research(method="table", points=[{"name": "矮", "values": {"h": 15}}, {"values": {"h": 30}}])
    for k in ("objective", "constraints"):
        d.pop(k)
    r = D.run(d, Fake())
    assert "best" not in r and [p["metrics"]["u"] for p in r["points"]] == [beam(20, 15)["u"], beam(20, 30)["u"]]
    assert r["points"][0]["name"] == "矮" and r["points"][0]["values"]["b"] == 20      # 没写的取现值


@pytest.mark.parametrize("change,why", [
    (lambda d: d["variables"][0].update(low=30, high=10), "下限"),
    (lambda d: d["variables"][1].update(name="b"), "重名"),
    (lambda d: d["objective"].update(metric="zzz"), "没有定义"),
    (lambda d: d["metrics"][1].update(step="nope"), "没有分析步"),
    (lambda d: d["metrics"][1].update(kind="buckling_factor"), "算不出"),
    (lambda d: d["study"]["steps"].append({"id": "t", "type": "transient"}), "."),
    (lambda d: d["study"]["bodies"][0].update(plasticity={"model": "perfectly_plastic"}), "线性"),
    (lambda d: d["study"].update(probes=[{"id": "p", "point_mm": [0, 0, 0]}]), "探针"),
    (lambda d: d["study"]["loads"].append({"type": "remote_load", "body": "b1", "faces": [2], "point_mm": [0, 0, 0], "force_n": [1, 0, 0]}), "作用点"),
])
def test_bad_research_is_refused(change, why):
    d = research()
    change(d)
    with pytest.raises(D.DesignInvalid, match=why):
        D.validate(d)


def test_only_quantities_can_vary():
    d = research(variables=[{"name": "F", "path": "/loads/0/vector_n/2", "unit": "N", "low": -900, "high": -100}])
    d.pop("geometry")
    D.validate(d)
    for path in ("/loads/0/faces/0", "/loads/3/vector_n/2", "/bodies/0/material"):
        e = copy.deepcopy(d)
        e["variables"][0]["path"] = path
        with pytest.raises(D.DesignInvalid):
            D.validate(e)


def test_points_must_be_inside_and_on_the_grid():
    d = research(method="table", points=[{"values": {"h": 50}}])
    for k in ("objective", "constraints"):
        d.pop(k)
    with pytest.raises(D.DesignInvalid, match="超出范围"):
        D.validate(d)
    d["variables"][1]["step"], d["points"] = 5, [{"values": {"h": 12}}]
    with pytest.raises(D.DesignInvalid, match="步长"):
        D.validate(d)


def test_surrogate_error_estimate_covers_the_real_error():
    """留一检验估的误差要盖得住没用过的点上的实际误差（中位数），且点越多越准"""
    rng = np.random.default_rng(3)
    T = rng.random((40, 2))

    def y(U):
        return np.array([beam(10 + 20 * b, 10 + 30 * h)["vm"] for b, h in U])

    err = []
    for n in (8, 16, 24):
        X = D._lhs(2, n, 5)
        g = D.Surrogate(X, y(X))
        e = np.abs(g.predict(T)[0] / y(T) - 1)
        assert np.median(e) <= g.loo90()
        err.append(np.median(e))
    assert err[2] < err[0] and err[2] < 0.01


# ---------------------------------------------------------------- 标准题：真的求解器，几何由 gmsh 直接造（验证手册 VM-105、106）

BM = 50e3                                                       # 端部力矩，N·mm


def _box(path, b, h):
    import gmsh

    from analysis.fea import geometry

    with geometry.session() if hasattr(geometry, "session") else _gmsh():
        gmsh.model.add("box")
        gmsh.model.occ.addBox(0, 0, 0, L, b, h)
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    return str(path)


class _gmsh:
    def __enter__(self):
        import gmsh

        gmsh.initialize(interruptible=False)
        gmsh.option.setNumber("General.Terminal", 0)

    def __exit__(self, *_a):
        import gmsh

        gmsh.finalize()


def _faces6(b, h):
    return [[0, b / 2, h / 2], [L, b / 2, h / 2], [L / 2, 0, h / 2], [L / 2, b, h / 2], [L / 2, b / 2, 0], [L / 2, b / 2, h]]


def _rebuild(method, p):
    """代替 FreeCAD 后台进程：长方体梁，两个尺寸"""
    if method == "rebuild_open":
        return {"dimensions": [{"cad": f"Sk.Constraints.{k}", "label": k, "value": 20.0, "unit": "mm"} for k in "bh"], "volume_mm3": L * 400}
    if method == "rebuild_point":
        b, h = p["values"]["Sk.Constraints.b"], p["values"]["Sk.Constraints.h"]
        _box(p["step_path"], b, h)
        return {"ok": True, "repaired": [], "volume_mm3": L * b * h,
                "named_faces": [{"base_mm": o, "now_mm": n} for o, n in zip(_faces6(20, 20), _faces6(b, h), strict=True)]}
    return {"reason": ""}


def _bending(tmp_path, **kw):
    from analysis.fea.geometry import faces

    (tmp_path / "w" / "cad").mkdir(parents=True)
    st = _box(tmp_path / "beam.step", 20, 20)
    at = {x: next(f["id"] for f in faces(st)[0] if abs(f["center"][0] - x) < 1e-6) for x in (0.0, L)}
    s = study(st)
    s["supports"][0]["faces"] = [at[0.0]]
    s["loads"] = [{"type": "moment", "body": "b1", "faces": [at[L]], "vector_nm": [0, BM / 1e3, 0]}]
    s["mesh"] = {"size_mm": 8.0}
    return research(study=s, **kw)


def pure(b, h):
    from analysis.common import materials

    m = materials.get("6061-T6")
    return {"m": m["density_kg_m3"] * 1e-9 * L * b * h, "vm": 6 * BM / (b * h * h), "u": 6 * BM * L ** 2 / (m["elastic_modulus_mpa"] * b * h ** 3)}


def test_design_table_against_bending_formula(tmp_path):
    """纯弯梁改宽、高 4 个方案，真算：σ = 6M/(b h²)、u = 6ML²/(E b h³)，≤ 2 %"""
    d = _bending(tmp_path, method="table", points=[{"values": {"b": b, "h": h}} for b, h in ((20, 14), (12, 20), (28, 20), (20, 32))])
    d.pop("objective")
    r = D.run(d, D.Evaluator(d, tmp_path / "w", _rebuild))
    for p in r["points"]:
        assert p["ok"], p
        b, h = p["values"]["b"], p["values"]["h"]
        ref = pure(b, h)
        record((f"宽 {b:g}、高 {h:g} 的最大应力", f"Maximum stress, width {b:g}, height {h:g}"), p["metrics"]["vm"], ref["vm"], tol=0.02, unit="MPa", formula="6M/(bh²)")
        record((f"宽 {b:g}、高 {h:g} 的最大位移", f"Maximum displacement, width {b:g}, height {h:g}"), p["metrics"]["u"], ref["u"], tol=0.02, unit="mm",
               formula="6ML²/(Ebh³)")
        assert p["metrics"] == pytest.approx(ref, rel=0.02)


def test_lightest_beam_against_the_analytic_optimum(tmp_path):
    """纯弯梁改宽、高求最轻，位移 ≤ 0.5 mm、应力 ≤ 60 MPa：b 取下限，h 由位移定，重量差 ≤ 2 %；入选方案真算合格、完整核查通过"""
    d = _bending(tmp_path, constraints=[{"metric": "u", "max": 0.5}, {"metric": "vm", "max": 60.0}])
    r = D.run(d, D.Evaluator(d, tmp_path / "w", _rebuild))
    k = pure(10, 1)
    h = max((k["u"] / 0.5) ** (1 / 3), (k["vm"] / 60) ** 0.5)
    b = r["best"]
    record_verdict(("入选方案的完整核查", "Full check of the selected design"), b["verdict"] if b else "fail", "pass")
    if b:
        record(("最轻方案的重量", "Mass of the lightest design"), b["metrics"]["m"], pure(10, h)["m"], tol=0.02, unit="kg", formula="ρL·b_min·h")
    assert b and b["verdict"] == "pass" and b["metrics"]["u"] <= 0.5 and b["metrics"]["vm"] <= 60
    assert b["metrics"]["m"] == pytest.approx(pure(10, h)["m"], rel=0.02)
