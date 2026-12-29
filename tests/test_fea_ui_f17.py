"""细则-F17 PR ④：设计方案面板的写法、对比表、曲线、报告一节。不需要 FreeCAD。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from freecad_addon.fc import fem_curves
from freecad_addon.fc import fem_design as G
from tests.test_fea_design_f17 import Fake, research


def table_run():
    from analysis.fea import design as D

    d = research(method="table", points=[{"name": "矮", "values": {"h": 15}}, {"values": {"h": 20}}, {"values": {"h": 30}}])
    d.pop("objective")
    return d, D.run(d, Fake(fail=lambda b, h: h == 20))


def test_points_text():
    p = G.parse_points("加厚：a=10，b=8\n\na=12; 材料=7075-T6\nthin: a=6, material=6061-T6", ["a", "b"], ["6061-T6", "7075-T6"])
    assert p == [{"name": "加厚", "values": {"a": 10, "b": 8}}, {"values": {"a": 12}, "material": "7075-T6"},
                 {"name": "thin", "values": {"a": 6}, "material": "6061-T6"}]
    assert G.parse_points(G.even_points("h", 15, 25, 5), ["h"], []) == [{"values": {"h": x}} for x in (15, 17.5, 20, 22.5, 25)]


@pytest.mark.parametrize("text,why", [("", "还没有写"), ("a", "看不懂"), ("c=1", "没有选中"), ("a=厚", "不是数"), ("a=1，材料=木头", "不在要比较")])
def test_bad_points_text(text, why):
    with pytest.raises(G.DesignError, match=why):
        G.parse_points(text, ["a"], ["6061-T6"])


def test_variable_names_are_short_and_unique():
    items = [{"cad": "Sk.Constraints.a"}, {"cad": "Sk2.Constraints.a"}, {"cad": "Sheet.壁厚"}, {"path": "/loads/0/vector_n/2"}]
    assert G.var_names(items) == ["a", "x2", "x3", "x4"]


def test_table_rows():
    d, r = table_run()
    h, rows = G.header(d), [G.line(d, p) for p in r["points"]]
    assert all(len(x) == len(h) for x in rows)
    assert rows[0][1] == "矮" and "超限" in rows[0][2] and "做不出来" in rows[1][2] and rows[1][5:] == ["—"] * (len(h) - 5) and rows[2][2] == "满足限制"


def test_curves_say_solved_or_predicted(tmp_path):
    from analysis.fea import design as D

    d, r = table_run()
    c = G.charts(d, r)
    assert len(c) == 3 and all("真算" in x["title"] and len(x["x"]) == 2 for x in c)       # 做不出来的不画
    d = research()
    r = D.run(d, Fake())
    c = G.charts(d, r)
    assert len(c) == 6 and all("推测" in x["title"] and x["dots"][0] for x in c)
    assert fem_curves.draw(c, tmp_path / "x.png").is_file()
    assert "入选方案" in G.summary(d, r) and "通过" in G.summary(d, r)
    assert any(t.startswith("最大位移") for t in G.effect_lines(r, d)) or G.effect_lines(r, d)


def test_english_table_has_no_chinese(monkeypatch):
    """12-26 本机英文截图里“合格”没翻、括号是全角：表头、每一行、结论、曲线标题都不许出现中文"""
    from analysis.fea import design as D
    from assist import i18n

    monkeypatch.setattr(i18n, "lang", lambda: "en")
    shown = []
    for d in (table_run()[0], research()):
        r = D.run(d, Fake(fail=lambda b, h: h == 20))
        for v in d["variables"]:
            v["label"] = v["name"]
        for p in r["points"]:
            p.pop("name", None)
        shown += G.header(d) + [x for p in r["points"] for x in G.line(d, p)] + [G.summary(d, r)] + G.effect_lines(r, d)
        shown += [c[k] for c in G.charts(d, r) for k in ("title", "x_label", "y_label")]
    assert {"Meets the limits", "Solved results"} & set(shown) or any("Meets the limits" in x for x in shown)
    assert not [x for x in shown if any(i18n.has_cjk(c) or c in "（）：，。" for c in x)]


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report_section(tmp_path, lang):
    """报告多一节“设计方案比较”：每个数进出处账；推测值不进报告；换了算例就不收"""
    from docx import Document

    from assist import fea_report as R

    name = R.fixture_names()[0]
    study, result = R.load_fixture(name)
    d, r = table_run()
    d["study"] = study
    got = R.build(study, result, tmp_path / f"{lang}.docx", lang=lang, design={"research": d, "result": r})
    doc = Document(got["docx"])
    text = "\n".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for row in t.rows for c in row.cells])
    assert ("设计方案比较" if lang == "zh" else "Design comparison") in text and ("做不出来" if lang == "zh" else "Cannot be built") in text
    led = json.loads(Path(got["ledger"]).read_text(encoding="utf-8"))
    entries = led["entries"] if isinstance(led, dict) else led
    assert any(e["source"] == "design" and e["pointer"].endswith("/metrics/u") for e in entries)
    assert not any("predicted" in e["pointer"] or "effects" in e["pointer"] for e in entries)
    with pytest.raises(ValueError, match="不是在这份算例上"):
        R.build(study, result, tmp_path / "x.docx", design={"research": {**d, "study": {**study, "name": "别的"}}, "result": r})


def test_draft_messages_in_english(monkeypatch):
    """起草后给人看的话，英文界面里不出现中文（原话、引用除外）"""
    from assist import fea_design_draft as X
    from assist import i18n

    monkeypatch.setattr(i18n, "lang", lambda: "en")
    part = X.load_samples()[0]["bracket"]

    def v(x, q, u="mm"):
        return {"value": x, "unit": u, "quote": q}

    base = {"low": None, "high": None, "step": None, "percent": None}
    lines = []
    for text, out in (
        ("Make it lighter, at least 2 mm of deflection, 7 bolts, stress 100", {
            "variables": [{"name": "a", "quote": None, **base}, {"name": "zz", "quote": None, **base}, {"name": "x7", "quote": None, **base},
                          {"name": "b", "quote": None, **base, "low": v(100, "stress 100", None)}], "method": "search", "goal": None,
            "limits": [{"kind": "disp", **v(2, "at least 2 mm of deflection")}, {"kind": "stress", **v(100, "stress 100", None)},
                       {"kind": "freq", **v(100, "stress 100", "Hz")}, {"kind": "safety", **v(2, "2 mm", None)}],
            "materials": [{"id": "gold", "quote": "x"}, {"id": "6061-T6", "quote": "steel"}]}),
        ("compare", {"variables": [], "method": "table", "points": [{"values": [{"name": "a", **v(1, "compare")}]}], "even": v(3, "compare", None)}),
    ):
        r = X.verify(out, text, part["items"], part["kinds"])
        assert r["rejected"] and r["questions"]
        lines += G.draft_lines(r)
    assert not [x for x in lines if i18n.has_cjk(x)], [x for x in lines if i18n.has_cjk(x)]


def test_points_text_round_trip():
    pts = [{"a": 8.0, "b": 10.5}, {"a": 6.0}]
    assert [p["values"] for p in G.parse_points(G.points_text(pts), ["a", "b"], [])] == pts
