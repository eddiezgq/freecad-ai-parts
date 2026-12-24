"""细则-F14 PR ⑥：橡胶、蠕变、长期模量在“分析设置”里的写法，粘贴数据与拟合，结果文字、曲线、报告。不需要 FreeCAD。"""

from __future__ import annotations

import pytest

from freecad_addon.fc import fem_curves as C
from freecad_addon.fc import fem_matl as M
from freecad_addon.fc import fem_results as R
from freecad_addon.fc import fem_setup as S


def test_material_text_round_trip():
    rows = {
        "hyperelastic": ("名称=NR；模型=Mooney-Rivlin；C10 MPa=0.16；C01 MPa=0.04；体积模量 MPa=40；适用伸长比=0.5, 3；许用伸长比=1.5",
                         {"name": "NR", "model": "mooney_rivlin", "c10_mpa": 0.16, "c01_mpa": 0.04, "bulk_modulus_mpa": 40, "stretch_range": [0.5, 3], "allowable_stretch": 1.5}),
        "creep": ("蠕变律=时间硬化；A（MPa、h）=1e-12；n=4；m=-0.5；试验最大应力 MPa=150；试验最长时间 h=1000；温度 ℃=150",
                  {"law": "time_hardening", "a": 1e-12, "n": 4, "m": -0.5, "max_stress_mpa": 150, "max_time_h": 1000, "temperature_c": 150}),
        "isochronous": ("曲线对应时间 h=10000；设计寿命 h=8000；温度 ℃=23；曲线 应变:应力 MPa=0.01:8",
                        {"life_h": 10000, "design_life_h": 8000, "temperature_c": 23, "points": [{"strain": 0.01, "stress_mpa": 8}]})}
    for kind, (text, want) in rows.items():
        assert M.spec_of(kind, text, "试验报告") == {**want, "source": "试验报告"}
        assert M.spec_of(kind, M.text_of(kind, want), "x") == {**want, "source": "x"}
    og = {"name": "a", "model": "ogden", "ogden": [{"mu_mpa": 0.3, "alpha": 1.3}, {"mu_mpa": -0.01, "alpha": -2}]}
    assert M.spec_of("hyperelastic", M.text_of("hyperelastic", og), "x") == {**og, "source": "x"}


def test_step_and_missing_values():
    st = S.step_of("creep", S.parse_params("creep", "保持时间 h=1000；步长上限 h=10；步长核查=否"))
    assert st == {"type": "creep", "duration_h": 1000, "max_increment_h": 10, "increment_check": False}
    with pytest.raises(S.SetupError, match="还要填：名称"):
        M.spec_of("hyperelastic", "模型=Yeoh", "x")
    with pytest.raises(S.SetupError, match="出处"):
        M.spec_of("isochronous", "曲线对应时间 h=1；设计寿命 h=1；温度 ℃=23；曲线 应变:应力 MPa=0.01:8", " ")
    with pytest.raises(S.SetupError, match="写得不对"):
        M.spec_of("hyperelastic", "名称=a；模型=别的", "x")


def test_paste_and_fit_rubber():
    text = "伸长比\t应力\n" + "\n".join(f"{x}\t{x - x ** -2:.8f}" for x in (0.7, 1.2, 1.5, 2.0))
    d = M.rubber_data({"uniaxial": text})
    assert len(d) == 1 and len(d[0]["points"]) == 4
    assert M.rubber_data({"planar": "0.2, 0.3\n0.4 0.5"}, as_strain=True)[0]["points"][0]["stretch"] == pytest.approx(1.2)
    r = M.fit_rubber(d)
    row = r["models"][r["recommended"]]
    assert row["model"] == "neo_hookean" and row["c10_mpa"] == pytest.approx(0.5, rel=1e-5)
    line, data = M.rubber_spec("NR", row, d)
    spec = M.spec_of("hyperelastic", line, "试验", data)
    assert spec["c10_mpa"] == pytest.approx(0.5, rel=1e-5) and spec["test_data"] == d
    assert "稳定" in M.stable_text(row)
    for bad, msg in (("1.1", "要有 2 个数"), ("1.1\t0.1\n1.2\tx", "不是数")):
        with pytest.raises(S.SetupError, match=msg):
            M.rubber_data({"uniaxial": bad})
    with pytest.raises(S.SetupError, match="至少填一种"):
        M.rubber_data({})


def test_paste_and_fit_creep():
    text = "\n".join(f"{s} {t} {1e-12 * s ** 4 * t ** 0.5 / 0.5:.10g}" for s in (50, 100) for t in (1, 10, 100))
    cur = M.creep_curves(text)
    assert [len(c["points"]) for c in cur] == [3, 3]
    row = M.fit_creep(cur, "time_hardening")
    spec = M.spec_of("creep", M.creep_spec(row, 120), "试验", cur)
    assert spec["n"] == pytest.approx(4, rel=1e-6) and spec["m"] == pytest.approx(-0.5, rel=1e-6) and spec["temperature_c"] == 120 and spec["max_time_h"] == 100
    with pytest.raises(S.SetupError, match="两个不同应力"):
        M.fit_creep(cur[:1], "norton")


def _adaptive_step():
    rd = [{"round": k, "nodes": n, "elements": n // 2, "error_ratio": e, "error_ratio_elsewhere": e, "vm_max_mpa": v, "u_max_mm": 0.1}
          for k, (n, e, v) in enumerate(((1000, 0.08, 30.0), (3000, 0.03, 31.0)))]
    return {"id": "s1", "type": "static", "adaptive": {"target_error_ratio": 0.05, "rounds": rd, "reached": True, "stopped_by": None,
                                                    "hard_spots": [{"at_mm": [1, 2, 3], "elements": 4}]}}


def test_result_lines_and_curves():
    st = _adaptive_step()
    lines = R.adaptive_lines(st)
    assert "3000 个节点" in lines[1] and lines[2].endswith("达到") and "(1, 2, 3)" in lines[3]
    c = C.charts({"data": {"steps": [st]}})
    assert c[0]["x"] == [1000, 3000] and c[0]["y"] == [8.0, 3.0]
    cr = {"id": "c", "type": "creep", "creep_history": {"time_h": [0, 1], "u_max_mm": [1, 2], "vm_max_mpa": [5, 4], "creep_strain_max": [0, 0.01]}}
    assert [x["y"] for x in C.charts({"data": {"steps": [cr]}})] == [[1, 2], [5, 4], [0, 0.01]]
    rb = R.rubber_lines({"rubber": [{"id": "r", "stretch_max": 1.5, "stretch_min": 0.7, "bulk_modulus_mpa": 100.0, "bulk_origin": "capped"}]})
    assert "1.5" in rb[0] and "上限" in rb[0]
    vtu = R.surface_vtu({"points_mm": [[0, 0, 0], [1, 0, 0], [0, 1, 0]], "triangles": [[0, 1, 2]], "error": [0.1, 0.2, 0.3]}, (("error", R.ERROR_FIELD),))
    assert 'NumberOfPoints="3"' in vtu and "0.1 0.2 0.3" in vtu


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report_with_rubber_and_adaptive(tmp_path, lang):
    """真算一个小橡胶块、一个自动加密的小块和一次蠕变，出中英文报告"""
    import docx

    import analysis
    from assist import fea_report as FR
    from tests.test_fea_bench import _need_fea, _write

    _need_fea()
    p = _write(tmp_path / "b.step", lambda o: o.addBox(0, 0, 0, 10, 10, 10))
    f = analysis.run("fea", {"analysis": "faces", "step_path": p})["data"]["faces"]
    at = lambda i, v: next(x["id"] for x in f if abs(x["center"][i] - v) < 1e-6)
    base = {"format": "fea-study/1", "name": "r", "supports": [{"type": "fixed", "body": "b", "faces": [at(2, 0)]}],
            "loads": [{"type": "force", "body": "b", "faces": [at(2, 10)], "vector_n": [0, 0, 5]}], "steps": [{"id": "s", "type": "static"}],
            "mesh": {"size_mm": 25}, "checks": {"convergence": False}}
    body = {"id": "b", "step_path": p}
    cases = {
        "rubber": {**base, "bodies": [{**body, "hyperelastic": {"name": "NR", "model": "neo_hookean", "c10_mpa": 0.5, "bulk_modulus_mpa": 50,
                                                               "stretch_range": [0.5, 2], "source": "示例"}}]},
        "adaptive": {**base, "bodies": [{**body, "material": "45-QT"}], "mesh": {"size_mm": 5, "adaptive": {"target_error_ratio": 0.2, "max_rounds": 1}}},
        "creep": {**base, "bodies": [{**body, "material": "45-QT", "creep": {"law": "norton", "a": 1e-15, "n": 5, "max_stress_mpa": 100, "max_time_h": 100,
                                                                             "temperature_c": 500, "source": "示例"}}],
                  "steps": [{"id": "s", "type": "creep", "duration_h": 10, "max_increment_h": 5, "increment_check": False}]}}
    want = {"rubber": ("伸长比", "stretch"), "adaptive": ("Zienkiewicz", "Zienkiewicz"), "creep": ("保持时间", "hold time")}
    for name, study in cases.items():
        res = analysis.run("fea", study)
        assert res["status"] == "ok", res["messages"]
        out = FR.build(study, res, tmp_path / f"{name}-{lang}.docx", lang=lang)
        d = docx.Document(out["docx"])
        text = "\n".join([x.text for x in d.paragraphs] + [c.text for t in d.tables for r in t.rows for c in r.cells])
        assert want[name][lang == "en"] in text, name
        assert "没有出处" not in text
