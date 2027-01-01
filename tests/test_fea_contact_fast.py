"""接触快解法与分步加载的标准题（细则-F24 第五节）"""

import copy

import numpy as np
import pytest

import analysis
from analysis.fea import contact_diag as CD
from analysis.fea import solve
from analysis.fea import study as S
from tests.test_fea_bench import _faces, _need_fea, _plane, _write

STEEL = "45-QT"
MU, AREA = 0.3, 800.0


def _slab(tmp_path, base_len=60, **more):
    """压块 40×20×10 压在底座上，顶面 10 MPa（8000 N）；顶面横向给位移或给力"""
    base = _write(tmp_path / "base.step", lambda o: o.addBox(0, 0, 0, base_len, 40, 10))
    blk = _write(tmp_path / "blk.step", lambda o: o.addBox(10, 10, 10, 40, 20, 10))
    fb, fk = _faces(base), _faces(blk)
    top, side = _plane(fk, 2, 20), _plane(fk, 0, 10)
    return {"format": "fea-study/1", "name": "slab",
            "bodies": [{"id": "base", "step_path": base, "material": STEEL}, {"id": "blk", "step_path": blk, "material": STEEL}],
            "supports": [{"type": "fixed", "body": "base", "faces": [_plane(fb, 2, 0)]}],
            "load_cases": [{"id": "p", "kind": "operating"}, {"id": "h", "kind": "operating"}],
            "loads": [{"type": "pressure", "body": "blk", "faces": [top], "value_mpa": 10.0, "case": "p"}],
            "connections": [{"type": "contact", "id": "c1", "a": {"body": "blk", "faces": [_plane(fk, 2, 10)]},
                             "b": {"body": "base", "faces": [_plane(fb, 2, 10)]}, "friction_coefficient": MU}],
            "mesh": {"size_mm": 4.0}, "checks": {"convergence": False}, **more}, top, side


def _go(st):
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]


def _items(s):
    return {x["name"]: x for x in s["trust"]["items"]}


def _pull(s):
    return next(r for r in s["support_reactions"] if r["type"] == "displacement")["force_n"][0]


def test_push_then_back_remembers_friction(tmp_path):
    """推到滑 → 往回拉到反向滑 → 压力卸一半 → 再压回：同样的最终载荷，摩擦力停在一半（一步加完算不出）。手算 μN"""
    _need_fea()
    st, top, _side = _slab(tmp_path)
    st["supports"].append({"type": "displacement", "body": "blk", "faces": [top], "ux_mm": 0.2, "uy_mm": 0})
    st["steps"] = [{"id": "s", "type": "static", "stages": [
        {"id": "press", "factors": {"p": 1}, "displacement_factor": 0}, {"id": "push", "factors": {"p": 1}},
        {"id": "back", "factors": {"p": 1}, "displacement_factor": 0.5}, {"id": "half", "factors": {"p": 0.5}, "displacement_factor": 0.5},
        {"id": "again", "factors": {"p": 1}, "displacement_factor": 0.5}]}]
    d = _go(st)
    s = {x["stage"]["id"]: x for x in d["steps"]}
    N = MU * 10 * AREA
    assert [x["id"] for x in d["steps"]] == ["s-press", "s-push", "s-back", "s-half", "s-again"]
    assert abs(_pull(s["press"])) < 0.02 * N
    assert _pull(s["push"]) == pytest.approx(N, rel=0.02) and _pull(s["back"]) == pytest.approx(-N, rel=0.02)
    assert _pull(s["half"]) == pytest.approx(-N / 2, rel=0.02)
    assert _pull(s["again"]) == pytest.approx(-N / 2, rel=0.03)            # 再压回去摩擦力不变：粘着
    assert s["back"]["contact"]["pairs"][0]["slide_fraction"] >= 0.98 and s["again"]["contact"]["pairs"][0]["stick_fraction"] >= 0.95
    row = d["stage_slip"][0]
    assert row["first_full"] == "push" and row["pair"] == "c1"
    for x in d["steps"]:
        v = _items(x)
        assert x["solver"] == solve.FAST and v["反力平衡"]["verdict"] == v["接触力作用—反作用"]["verdict"] == v["接触穿透"]["verdict"] == "pass"


def test_force_below_then_above_friction_limit(tmp_path):
    """横推力 0.5 μN 全粘，1.5 μN 全滑（挡块在后面顶住）"""
    _need_fea()
    st, _top, side = _slab(tmp_path)
    fk = _faces(st["bodies"][1]["step_path"])
    st["loads"].append({"type": "force", "body": "blk", "faces": [side], "vector_n": [MU * 10 * AREA, 0, 0], "case": "h"})
    st["connections"].append({"type": "spring", "id": "stop", "a": {"body": "blk", "faces": [_plane(fk, 0, 50)]}, "b": {"body": "base", "faces": [_plane(_faces(st["bodies"][0]["step_path"]), 0, 60)]},
                              "direction": [1, 0, 0], "stiffness_n_per_mm": 1e4})
    st["steps"] = [{"id": "s", "type": "static", "stages": [{"id": "a", "factors": {"p": 1}}, {"id": "b", "factors": {"p": 1, "h": 0.5}}, {"id": "c", "factors": {"p": 1, "h": 1.5}}]}]
    d = _go(st)
    b, c = d["steps"][1], d["steps"][2]
    assert b["contact"]["pairs"][0]["stick_fraction"] >= 0.95 and c["contact"]["pairs"][0]["slide_fraction"] >= 0.95
    held = abs(c["links"][0]["force_n"][2])
    assert held == pytest.approx(0.5 * MU * 10 * AREA, rel=0.05)           # 多出来的 0.5 μN 由挡块接住
    assert d["stage_slip"][0]["first_full"] == "c"


def test_same_answer_as_calculix(tmp_path):
    """同一个模型两种解法：最大应力 2 %、接触力 1 %；结果写明用了哪种"""
    _need_fea()
    st, top, _side = _slab(tmp_path)
    st["supports"].append({"type": "displacement", "body": "blk", "faces": [top], "ux_mm": 0.005, "uy_mm": 0})
    st["mesh"] = {"size_mm": 6.0}
    st["steps"] = [{"id": "s", "type": "static", "contact_solver": "fast"}]
    a = _go(st)["steps"][0]
    st["steps"][0]["contact_solver"] = "general"
    b = _go(st)["steps"][0]
    assert a["solver"] == solve.FAST and b["solver"] != solve.FAST and "CalculiX" in b["solver_note"]
    assert a["vm_max_mpa"] == pytest.approx(b["vm_max_mpa"], rel=0.02) and a["u_max_mm"] == pytest.approx(b["u_max_mm"], rel=0.01)
    fa, fb = (np.array(x["contact"]["pairs"][0]["action_reaction"]["force_b_n"]) for x in (a, b))
    assert np.linalg.norm(fa - fb) <= 0.01 * np.linalg.norm(fb)
    assert "求解器接触自检" in _items(b) and "求解器接触自检" not in _items(a)


def test_bonded_and_contact_together(tmp_path):
    """上面再绑一块：绑定处不松、不滑，合力照样传下去"""
    _need_fea()
    st, _top, _side = _slab(tmp_path)
    cap = _write(tmp_path / "cap.step", lambda o: o.addBox(10, 10, 20, 40, 20, 5))
    fc, fk = _faces(cap), _faces(st["bodies"][1]["step_path"])
    st["bodies"].append({"id": "cap", "step_path": cap, "material": STEEL})
    st["loads"] = [{"type": "pressure", "body": "cap", "faces": [_plane(fc, 2, 25)], "value_mpa": 10.0, "case": "p"}]
    st["connections"].insert(0, {"type": "bonded", "id": "b", "a": {"body": "cap", "faces": [_plane(fc, 2, 20)]}, "b": {"body": "blk", "faces": [_plane(fk, 2, 20)]}})
    st["connections"][1]["friction_coefficient"] = 0.0
    st["supports"].append({"type": "displacement", "body": "blk", "faces": [_plane(fk, 0, 10)], "ux_mm": 0, "uy_mm": 0})
    st["steps"] = [{"id": "s", "type": "static", "contact_solver": "fast"}]
    a = _go(st)["steps"][0]
    st["steps"][0]["contact_solver"] = "general"
    b = _go(st)["steps"][0]
    assert a["contact"]["pairs"][0]["normal_force_n"] == pytest.approx(8000, rel=0.002)
    assert a["u_max_mm"] == pytest.approx(b["u_max_mm"], rel=0.02) and _items(a)["反力平衡"]["verdict"] == "pass"


def test_long_slide_goes_to_calculix_and_pressure_follows(tmp_path):
    """滑 15 mm：快解法自己发现不适用，改走 CalculiX 并写明；压力跟着压块走（底座反力的作用点移 15 mm）"""
    _need_fea()
    st, top, _side = _slab(tmp_path, base_len=80)
    st["supports"].append({"type": "displacement", "body": "blk", "faces": [top], "ux_mm": 15, "uy_mm": 0})
    st["connections"][0]["friction_coefficient"] = 0.0
    st["mesh"] = {"size_mm": 5.0}
    st["steps"] = [{"id": "s", "type": "static"}]
    a = _go(st)["steps"][0]
    assert a["solver"] != solve.FAST and "相对滑动" in a["solver_note"]
    assert _items(a)["小变形假设"]["verdict"] == "unknown"                  # 小变形下压力位置会落后一个增量：软件建议开大变形，照做
    st["steps"][0]["large_deformation"] = True
    b = _go(st)["steps"][0]
    assert "大变形" in b["solver_note"]
    r = next(x for x in b["support_reactions"] if x["type"] == "fixed")
    x = -r["moment_nmm"][1] / r["force_n"][2]
    assert x == pytest.approx(30 + 15, abs=1.0)


def test_not_suitable_is_said(tmp_path):
    _need_fea()
    st, _top, _side = _slab(tmp_path)
    st["steps"] = [{"id": "s", "type": "static", "stages": [{"id": "a", "factors": {}}, {"id": "b", "factors": {"p": 1}}]}]
    st["bodies"][0]["plasticity"] = {"model": "perfectly_plastic"}
    r = analysis.run("fea", st)
    assert r["status"] != "ok" and "弹塑性" in "".join(r["messages"])


@pytest.mark.parametrize("gap,moves", [(1e-14, False), (1e-3, True)])
def test_unloaded_stage_ignores_rounding(tmp_path, monkeypatch, gap, moves):
    """一步都没加载时，两面的距离只差坐标舍入（1e-14 mm）：原来拿舍入出来的力迭代 11～30 次（上限 30），
    有的机器上就报“没收敛”（12-31 CI）；现在第一次就认出来。
    真有过盈（0.001 mm）照常求解，压块被顶开"""
    _need_fea()
    from analysis.fea import contact_fast as CF

    start, advance, tries = CF.Model.start, CF.Model.advance, []

    def count(self, *a, **k):
        n = self.iterations
        out = advance(self, *a, **k)
        tries.append(self.iterations - n)
        return out

    def rough(self):
        m = len(self.c["g0"])
        self.c["g0"] = -gap * (np.random.default_rng(0).random(m) if not moves else np.ones(m))
        return start(self)
    monkeypatch.setattr(CF.Model, "start", rough)
    monkeypatch.setattr(CF.Model, "advance", count)
    CF._kept.clear()
    st, _top, _side = _slab(tmp_path)
    st["steps"] = [{"id": "s", "type": "static", "stages": [{"id": "a", "factors": {}}, {"id": "b", "factors": {"p": 1}}]}]
    try:
        a, b = _go(st)["steps"]
    finally:
        CF._kept.clear()
    assert (a["u_max_mm"] > 1e-4) if moves else (a["u_max_mm"] == 0 and tries[0] == 1), tries
    assert b["contact"]["pairs"][0]["normal_force_n"] == pytest.approx(8000, rel=0.01)


@pytest.mark.parametrize("change,text", [
    (lambda s: s["steps"][0]["stages"][0].update(id="b"), "重复"), (lambda s: s["steps"][0]["stages"][1]["factors"].update(zz=1), "不存在"),
    (lambda s: s.update(connections=[]), "接触"), (lambda s: s["loads"].append({"type": "bearing_load", "case": "h", "vector_n": [1, 0, 0]}) or s["steps"][0]["stages"][1]["factors"].update(h=-1), "不能为负")])
def test_bad_stages_are_refused(change, text):
    st = {"steps": [{"id": "s", "type": "static", "stages": [{"id": "a", "factors": {}}, {"id": "b", "factors": {"p": 1}}]}],
          "load_cases": [{"id": "p", "kind": "operating"}, {"id": "h", "kind": "operating"}], "loads": [], "connections": [{"type": "contact"}]}
    S._validate_cases(copy.deepcopy(st))
    change(st)
    with pytest.raises(S.StudyInvalid, match=text):
        S._validate_cases(st)


def test_inflated_edge_pressure_is_not_trusted():
    """CalculiX 往棱边外推的接触压力：275 MPa 对零件内部 8 MPa → 未知；对得上的 → 通过"""
    p = {"id": "c", "max_pressure_mpa": 274.8, "body_pressure_mpa": 33.7}
    assert CD.pressure_item([p])["verdict"] == "unknown" and CD.pressure_item([{**p, "max_pressure_mpa": 40.0}])["verdict"] == "pass"
    X = {1: (0, 0, 0), 2: (1, 0, 0), 3: (0, 1, 0)}
    assert CD.body_pressure([[1, 2, 3]], [[1, 3, 2]], X, {i: [0, 0, -8.0, 0, 0, 0] for i in X}, {}) == 8.0


def test_nafems_cylinder_roller(tmp_path):
    """NAFEMS 接触基准（R0094）第 1 题的几何：半径 50 的钢滚子压铝块，平面应变薄片、左右对称取一半。对 Hertz 线接触公式"""
    _need_fea()
    R, t, d = 50.0, 2.0, 0.22
    rol = _write(tmp_path / "rol.step", lambda o: o.intersect([(3, o.addCylinder(0, R, 0, 0, 0, t, R))], [(3, o.addBox(0, 0, 0, R, R, t))]))
    blk = _write(tmp_path / "blk.step", lambda o: o.addBox(0, -100, 0, 50, 100, t))
    fr, fb = _faces(rol), _faces(blk)
    cyl = next(f["id"] for f in fr if f["kind"] == "cylinder")
    st = {"format": "fea-study/1", "name": "roller",
          "bodies": [{"id": "rol", "step_path": rol, "material": STEEL}, {"id": "blk", "step_path": blk, "material": "6061-T6"}],
          "supports": [{"type": "symmetry", "body": b, "faces": [_plane(f, ax, v)]} for b, f in (("rol", fr), ("blk", fb)) for ax, v in ((0, 0), (2, 0), (2, t))]
          + [{"type": "fixed", "body": "blk", "faces": [_plane(fb, 1, -100)]},
             {"type": "displacement", "body": "rol", "faces": [_plane(fr, 1, R)], "uy_mm": -d}],
          "loads": [], "connections": [{"type": "contact", "id": "c", "a": {"body": "rol", "faces": [cyl]}, "b": {"body": "blk", "faces": [_plane(fb, 1, 0)]}}],
          "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": 3.0}, "checks": {"convergence": False}}
    s = _go(st)["steps"][0]
    assert s["solver"] == solve.FAST
    F = 2 * abs(_pull_y(s)) / t                                            # 半模型 → 整件，每毫米长
    from analysis.common import materials
    a, b = materials.get(STEEL), materials.get("6061-T6")
    es = 1 / ((1 - a["poisson_ratio"] ** 2) / a["elastic_modulus_mpa"] + (1 - b["poisson_ratio"] ** 2) / b["elastic_modulus_mpa"])
    p0, half = np.sqrt(F * es / (np.pi * R)), np.sqrt(4 * F * R / (np.pi * es))
    pr = s["contact"]["pairs"][0]
    assert pr["max_pressure_mpa"] == pytest.approx(p0, rel=0.05)
    width = (1 - pr["open_fraction"]) * np.pi * R / 2                      # 压着的弧长（四分之一圆柱面）
    assert width == pytest.approx(half, rel=0.05), (F, p0, half)
    assert _items(s)["接触压力核对"]["verdict"] == "pass"


def _pull_y(s):
    return next(r for r in s["support_reactions"] if r["type"] == "displacement")["force_n"][1]


@pytest.mark.parametrize("mu,sink,press", [(0.0, 0.182316, (88.53, 89.67, 91.28, 93.49, 96.48, 100.57, 106.32, 114.81)), (0.1, 0.181296, (89.21, 90.30, 91.86, 94.02, 96.95, 100.91, 106.18, 114.46))])
def test_nafems_punch_rounded_edges(tmp_path, mu, sink, press):
    """NAFEMS 接触基准（R0094）第 2 题的几何：底边倒圆 R10 的钢压头（φ100×100）压铝底座（φ200×200），顶面 100 MPa，四分之一模型。
    参考值：同一几何的轴对称细网格解（CalculiX CAX6，接触处单元 0.5 mm，网格加密一倍变化 < 0.3 %），压头顶面中心的下沉量，以及 r = 8～29 每隔 3 mm 处的接触压力"""
    _need_fea()

    def punch(o):
        a = o.addCylinder(0, 0, 10, 0, 0, 90, 50)
        b = o.addCylinder(0, 0, 0, 0, 0, 10, 40)
        c = o.addTorus(0, 0, 10, 40, 10)
        u = o.fuse([(3, a)], [(3, b), (3, c)])[0]
        o.intersect(u, [(3, o.addBox(0, 0, 0, 60, 60, 100))])
    pu = _write(tmp_path / "pu.step", punch)
    ba = _write(tmp_path / "ba.step", lambda o: o.intersect([(3, o.addCylinder(0, 0, -200, 0, 0, 200, 100))], [(3, o.addBox(0, 0, -200, 100, 100, 200))]))
    fp, fb = _faces(pu), _faces(ba)
    low = [f["id"] for f in fp if f["kind"] == "torus"] + [_plane(fp, 2, 0)]
    st = {"format": "fea-study/1", "name": "punch",
          "bodies": [{"id": "pu", "step_path": pu, "material": STEEL}, {"id": "ba", "step_path": ba, "material": "6061-T6"}],
          "supports": [{"type": "symmetry", "body": b, "faces": [f["id"] for f in fs if f["kind"] == "plane" and abs(f["normal"][ax]) > 0.99 and abs(f["center"][ax]) < 1e-6]}
                       for b, fs in (("pu", fp), ("ba", fb)) for ax in (0, 1)] + [{"type": "fixed", "body": "ba", "faces": [_plane(fb, 2, -200)]}],
          "loads": [{"type": "pressure", "body": "pu", "faces": [_plane(fp, 2, 100)], "value_mpa": 100.0}],
          "connections": [{"type": "contact", "id": "c", "a": {"body": "pu", "faces": low}, "b": {"body": "ba", "faces": [_plane(fb, 2, 0)]}, "friction_coefficient": mu}],
          "steps": [{"id": "s", "type": "static", "contact_solver": "fast"}], "mesh": {"size_mm": 5.0}, "checks": {"convergence": False},
          "probes": [{"id": "top", "point_mm": [0, 0, 100]}] + [{"id": f"r{r}", "point_mm": [r * 0.6, r * 0.8, 0]} for r in (12, 18, 24)]}
    s = _go(st)["steps"][0]
    assert -s["probes"][0]["u_mm"][2] == pytest.approx(sink, rel=0.01)
    assert s["contact"]["pairs"][0]["normal_force_n"] == pytest.approx(100 * np.pi * 50 ** 2 / 4, rel=0.002)
    for p in s["probes"][1:]:                                              # 接触面上零件自己的法向压应力 = 接触压力
        r = float(np.hypot(*p["node_at_mm"][:2]))
        assert abs(p["node_at_mm"][2]) < 1e-3 and -p["stress_mpa"]["zz"] == pytest.approx(np.interp(r, range(8, 30, 3), press), rel=0.05), r
