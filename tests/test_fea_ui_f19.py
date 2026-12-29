"""细则-F19：远端点表的写法、报告一节、动画取图。不需要 FreeCAD、不需要求解器。"""

from __future__ import annotations

import numpy as np
import pytest

from freecad_addon.fc import fem_anim as AN
from freecad_addon.fc import fem_remote as RM
from freecad_addon.fc import fem_setup as S

TEXT = {"remote_displacement": "远端点 mm=1, 2, 3；连接方式=刚性；x 位移 mm=0；绕 y 转角 °=0.1",
        "remote_load": "远端点 mm=1, 2, 3；连接方式=柔性；力 N=0, 0, 5",
        "mass": "质量 kg=2；质心 mm=9, 0, 0；绕 x 惯量 kg·m²=0.005；绕 y 惯量 kg·m²=0.003；绕 z 惯量 kg·m²=0.003；连接方式=刚性；名称=电机",
        "elastic_support": "单位面积刚度 N/mm³=10"}


@pytest.mark.parametrize("kind", list(TEXT))
def test_text_round_trip(kind):
    p = RM.params_of(kind, TEXT[kind])
    assert RM.params_of(kind, RM.params_text(kind, p)) == p
    assert RM.from_item({**RM.to_item(kind, p), "body": "s", "faces": [1]}) == p


@pytest.mark.parametrize(("kind", "text", "why"), [
    ("remote_displacement", "远端点 mm=1,2,3；连接方式=刚性", "至少要写一个方向"), ("remote_displacement", "远端点 mm=1,2,3；x 位移 mm=0", "连接方式"),
    ("remote_load", "远端点 mm=1,2,3", "力或力矩"), ("mass", "质量 kg=2；质心 mm=0,0,0；绕 x 惯量 kg·m²=1", "三个方向"),
    ("mass", "质量 kg=2；连接方式=刚性", "质心位置"), ("elastic_support", "", "单位面积刚度")])
def test_incomplete_rows_say_what_is_missing(kind, text, why):
    with pytest.raises(S.SetupError, match=why):
        RM.params_of(kind, text)


def test_row_without_faces():
    with pytest.raises(S.SetupError, match="还没选面"):
        RM.check([{"kind": "mass", "side": None}])


def _result():
    X = [[0, 0, 0], [1, 0, 0], [0, 1, 0]]
    sf = {"positions": X, "triangles": [[0, 1, 2]], "u": [[0, 0, 0], [0, 0, 1], [0, 0, 0.5]]}
    return {"data": {"steps": [{"id": "a", "type": "static", "surface": sf}, {"id": "m", "type": "modal", "surface": sf, "freqs": [{"hz": 12.5}]},
                               {"id": "z", "type": "static", "surface": {**sf, "u": [[0, 0, 0]] * 3}}, {"id": "h", "type": "harmonic", "surface": sf}]}}


def test_shapes_to_choose_from(tmp_path):
    """静力、模态能动；没有位移的、别的分析步不列。结果文件不在时模态只有第一阶"""
    s = AN.shapes(_result(), tmp_path)
    assert [(x["step"], x["kind"]) for x in s] == [("a", "static"), ("m", "modal")] and "12.5" in s[1]["name"]


def test_auto_scale_is_a_round_number():
    X = np.array([[0, 0, 0], [100.0, 0, 0]])
    assert AN.auto_scale(X, np.array([[0, 0, 0], [0, 0, 0.01]])) == 500          # 8 mm / 0.01 = 800 → 500
    assert AN.auto_scale(X, np.array([[0, 0, 0], [0, 0, 80.0]])) == pytest.approx(0.1)


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report_section(tmp_path, lang):
    from docx import Document

    from assist import fea_report as RP
    from assist import i18n

    study, res = RP.load_fixture(RP.fixture_names()[0])
    st = next(s for s in res["data"]["steps"] if s["type"] == "static")
    st["remote_points"] = [{"behavior": "rigid", "use": ["mass", "remote_displacement"], "faces": [2], "point_mm": [400.0, 0, 0], "displacement_mm": [0.0, 0, 0],
                            "rotation_rad": [0.0, 0.0017453, 0], "held": ["ry_deg"], "force_n": [0.0, 0, 173.0], "moment_nmm": [0.0, 48006.0, 0], "free_residual": 1e-7},
                           {"behavior": "rigid", "use": ["remote_load"], "faces": [3], "point_mm": [400.0, 0, 0], "displacement_mm": [0.0, 0, 1.065],
                            "rotation_rad": [0.0, 0, 0], "held": [], "force_n": [0.0, 0, 0], "moment_nmm": [0.0, 0, 0], "free_residual": 1e-7}]
    got = RP.build(study, res, tmp_path / f"{lang}.docx", lang=lang)
    doc = Document(got["docx"])
    table = next(t for t in doc.tables if t.rows[0].cells[0].text == ("远端点" if lang == "zh" else "Remote points"))
    cells = [[c.text for c in r.cells] for r in table.rows]
    assert "4.801e+4" in cells[1][7] and cells[2][6] == "—"
    if lang == "en":
        assert not [x for r in cells for x in r if i18n.has_cjk(x)]
        assert any("move as one block" in p.text for p in doc.paragraphs)


def test_no_method_is_defined_twice():
    """同一个类里两个方法重名，后一个会悄悄盖掉前一个：分析设置面板的 _set_side 出过（界面验收才发现；修之前红、修之后绿）"""
    import ast
    from collections import Counter
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    twice = []
    for p in (q for d in ("freecad_addon", "analysis", "assist", "engine") for q in (root / d).rglob("*.py")):
        for c in (n for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))) if isinstance(n, ast.ClassDef)):
            names = Counter(f.name for f in c.body if isinstance(f, ast.FunctionDef) and not f.decorator_list)
            twice += [f"{p.relative_to(root)}: {c.name}.{k}" for k, v in names.items() if v > 1]
    assert not twice, twice


def test_mutant_changes_every_temperature_row():
    """注错版本要把弹性模量温度表的每一行都改掉：只改第一行时，高温处的题抓不到错（修之前红、修之后绿）"""
    from tools.mutation.ccx_mutant import mutate

    text = mutate("*MATERIAL, NAME=M\n*ELASTIC\n200000,0.3,20\n100000,0.3,300\n*DENSITY\n7.85e-9\n*SPRING, ELSET=S\n\n1000\n", "E105")
    assert "210000,0.3,20" in text and "105000,0.3,300" in text and "7.85e-9" in text
    text = mutate("*SPRING, ELSET=S\n\n1000\n*SPRING, ELSET=T\n3,1\n2000\n*NODE\n1,2\n", "LINKK105").splitlines()
    assert text[2] == "1050" and text[4:6] == ["3,1", "2100"] and text[-1] == "1,2"
