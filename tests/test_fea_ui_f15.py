"""细则-F15 PR ⑥：各向异性、铺层、压溃在“分析设置”里的写法，结果文字、曲线、报告。不需要 FreeCAD。"""

from __future__ import annotations

import pytest

from freecad_addon.fc import fem_curves as C
from freecad_addon.fc import fem_matl as M
from freecad_addon.fc import fem_results as R
from freecad_addon.fc import fem_setup as S
from tests.test_fea_composite_f15 import ST, UD

OWN = ("名称=示例单向带；E1 MPa=135000；E2 MPa=10000；ν12=0.3；G12 MPa=5000；Xt MPa=1500；Xc MPa=1200；Yt MPa=50；Yc MPa=200；S MPa=80；强度依据=B 基值")
MAT = {"name": "示例单向带", "e1_mpa": 135000, "e2_mpa": 10000, "nu12": 0.3, "g12_mpa": 5000, "strength": ST, "source": "试验报告"}


def test_layup_round_trip():
    text = "角度=0/90；层厚 mm=0.25；对称=是；0° 方向=1, 0, 0；判据=Tsai-Wu；" + OWN
    want = {"materials": {"m1": MAT}, "plies": [{"material": "m1", "thickness_mm": 0.25, "angle_deg": a} for a in (0, 90)], "symmetric": True,
            "criterion": "tsai_wu", "zero_direction": {"type": "vector", "direction": [1, 0, 0]}}
    assert M.spec_of("layup", text, "试验报告") == want
    assert M.spec_of("layup", M.text_of("layup", want), M.source_of("layup", want)) == want
    lib = M.spec_of("layup", "角度=[45/-45]；层厚 mm=0.2；重复=2；碳纤维库=8552-IM7；强度取=平均值；圆筒轴上一点 mm=0,0,0；圆筒轴向=0,0,1；圆筒 0° 沿=环向", "")
    assert lib["materials"] == {"m1": {"library": "8552-IM7", "strength_basis": "mean"}} and lib["repeat"] == 2
    assert lib["zero_direction"] == {"type": "cylindrical", "axis": {"origin_mm": [0, 0, 0], "dir": [0, 0, 1]}, "zero": "hoop"}
    assert M.spec_of("layup", M.text_of("layup", lib), "") == lib


def test_mixed_layup_is_kept_as_is():
    lay = {"materials": {"a": MAT, "b": MAT}, "plies": [{"material": k, "thickness_mm": 0.2, "angle_deg": 0} for k in "ab"],
           "zero_direction": {"type": "vector", "direction": [1, 0, 0]}}
    assert M.text_of("layup", lay) == M.KEEP and M.spec_of("layup", M.KEEP, "", lay) is lay


def test_orthotropic_round_trip():
    spec = {"material": {k: v for k, v in UD.items()}, "direction_1": [1, 0, 0], "direction_2": [0, 1, 0]}
    assert M.spec_of("orthotropic", M.text_of("orthotropic", spec), M.source_of("orthotropic", spec)) == {
        **spec, "material": {**UD, "g23_mpa": pytest.approx(UD["g23_mpa"], rel=1e-5)}}


@pytest.mark.parametrize(("text", "source", "msg"), [
    ("角度=0；层厚 mm=0.2；0° 方向=1,0,0", "x", "还缺：名称"), ("角度=0；层厚 mm=0.2；0° 方向=1,0,0；" + OWN, "", "要写出处"),
    ("角度=0；层厚 mm=0.2；碳纤维库=a", "x", "0° 方向写一种"), ("角度=0；层厚 mm=0.2；碳纤维库=a；圆筒轴向=0,0,1", "x", "0° 方向写一种"),
    ("角度=0；层厚 mm=0.2；0° 方向=1,0,0；碳纤维库=a；E1 MPa=1", "x", "不要再写"), ("层厚 mm=0.2；0° 方向=1,0,0；碳纤维库=a", "x", "还要填：角度"),
    ("角度=0；层厚 mm=0.2；0° 方向=1,0,0；名称=a；E1 MPa=1；E2 MPa=1；ν12=0.1；G12 MPa=1；Xt MPa=5", "x", "强度要一起给全")])
def test_missing_values(text, source, msg):
    with pytest.raises(S.SetupError, match=msg):
        M.spec_of("layup", text, source)


def test_collapse_step_round_trip():
    st = S.step_of("collapse", S.parse_params("collapse", "缺陷幅值 mm=0.2；幅值依据=图纸圆度 0.2；所需系数=2；敏感度核查=否"))
    assert st == {"type": "collapse", "imperfection": {"amplitude_mm": 0.2, "basis": "图纸圆度 0.2"}, "required_factor": 2, "sensitivity": False}
    assert S.step_of("collapse", S.parse_params("collapse", S.format_params(st))) == st
    with pytest.raises(S.SetupError, match="幅值依据"):
        S.step_of("collapse", {"amplitude_mm": 0.1})


def test_result_curves():
    run = {"mode": 1, "factor": 5.0, "amplitude_mm": 0.2, "curve": [{"load_factor": 4, "u_max_mm": 0.1}, {"load_factor": 5, "u_max_mm": 0.4}]}
    st = {"id": "c", "type": "collapse", "runs": [run], "collapse_factor": 5.0, "worst_mode": 1,
          "sensitivity": [{"amplitude_mm": a, "factor": f} for a, f in ((0.1, 6), (0.2, 5), (0.4, 4))]}
    a, b = C.charts({"data": {"steps": [st]}})
    assert a["x"] == [0, 0.1, 0.4] and a["y"] == [0, 4, 5] and b["y"] == [6, 5, 4]
    h = [{"load_fraction": k / 3, "u_max_mm": k, "u_rate_mm": 1, "supports": [{"force_n": [0, 0, f], "displacement_mm": {"uz_mm": k}}]} for k, f in ((1, 5), (2, 8), (3, 6))]
    c, = C.charts({"data": {"steps": [{"id": "s", "type": "static", "nonlinear": {"history": h, "peak": {"force_n": 8, "displacement_mm": 2}}}]}})
    assert c["y"] == [0, 5, 8, 6] and c["mark"] == (2, 8)
    c, = C.charts({"data": {"steps": [{"id": "s", "type": "creep", "bolt_history": [{"id": "m8", "time_h": [0, 9], "force_n": [100, 60]}]}]}})
    assert c["y"] == [100, 60]


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report(tmp_path, lang, monkeypatch):
    """真算一块铺层板（静力加压溃），出中英文报告"""
    import re

    import docx

    import analysis
    from analysis.fea import collapse as CO
    from assist import fea_report as FR
    from tests.test_fea_bench import _need_fea, _write
    from tests.test_fea_composite_f15 import _dsp, _plate_edges

    _need_fea()
    monkeypatch.setattr(CO, "MAX_SHAPES", 1)
    p = _write(tmp_path / "p.step", lambda o: o.addRectangle(0, 0, 0, 100, 50))
    x0, x1, y0, y1 = _plate_edges(p)
    lay = M.spec_of("layup", "角度=0/90；层厚 mm=0.25；对称=是；0° 方向=1,0,0；" + OWN, "试验报告")
    study = {"format": "fea-study/1", "name": "r", "bodies": [{"id": "p", "step_path": str(p), "kind": "shell", "shell_element": "S8R", "layup": lay}],
             "supports": [_dsp(x0, ux_mm=0, uz_mm=0), _dsp(x1, uz_mm=0), _dsp(y0, uy_mm=0, uz_mm=0), _dsp(y1, uz_mm=0)],
             "loads": [{"type": "force", "body": "p", "edges": [x1], "vector_n": [-100, 0, 0]}],
             "steps": [{"id": "s", "type": "static"}, {"id": "c", "type": "collapse", "imperfection": {"amplitude_mm": 0.1, "basis": "Ra"}, "sensitivity": False}],
             "mesh": {"size_mm": 12}, "checks": {"convergence": False}}
    res = analysis.run("fea", study)
    assert res["status"] == "ok", res["messages"]
    lines = R.ply_lines(res["data"]["steps"][0])
    assert len(lines) == 7 and "第 1 层 0°" in lines[0] and "Tsai–Wu" in lines[-2] + lines[-3] + lines[-1]
    out = FR.build(study, res, tmp_path / f"{lang}.docx", lang=lang)
    d = docx.Document(out["docx"])
    text = "\n".join([x.text for x in d.paragraphs] + [c.text for t in d.tables for r in t.rows for c in r.cells])
    for w in (("储备系数", "铺层 [0/90/90/0]", "带初始缺陷的压溃") if lang == "zh" else ("Reserve factor", "Layup [0/90/90/0]", "collapse with initial imperfection")):
        assert w in text, w
    if lang == "en":
        left = {x for x in re.findall(r"[^\n]*[\u4e00-\u9fff][^\n]*", text.replace("示例单向带", "").replace("试验报告", ""))}
        assert not left, sorted(left)[:5]
