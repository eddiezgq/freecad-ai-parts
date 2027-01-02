"""变幅疲劳在界面里的那一半（细则-F25 PR ④）：载荷块表 ⇄ 算例、CSV 导入、设置校验、算完后的说法、报告一节。不需要 FreeCAD。"""

from __future__ import annotations

import json

import pytest

from freecad_addon.fc import fem_fatigue as G
from freecad_addon.fc import fem_results as R
from freecad_addon.fc import fem_setup as S

TABLE = [{"name": "启停", "max": "1", "min": "0", "cycles": "20"}, {"name": "", "max": "1.5", "min": "-0.2", "cycles": "40"}, {"name": "", "max": "", "min": "", "cycles": ""}]


def test_table_round_trip():
    h = G.to_history(TABLE, "", None, ["work"])
    assert h == {"case": "work", "blocks": [{"max": 1, "min": 0, "cycles": 20, "name": "启停"}, {"max": 1.5, "min": -0.2, "cycles": 40}]}
    assert G.to_history(G.rows({"history": h}), "work", None, ["work", "b"]) == h
    assert G.rows({"history": {"blocks": [{"max": 1, "min": 0, "cycles": 1234567.0}]}})[0]["cycles"] == "1234567"


@pytest.mark.parametrize("row,case,why", [({"max": "a"}, "w", "不是数"), ({"max": "0"}, "w", "要大于"), ({"cycles": "0.5"}, "w", "不能小于 1"), ({"min": "nan"}, "w", "不是数"), ({}, "x", "已有的工况")])
def test_bad_rows_say_which(row, case, why):
    with pytest.raises(G.HistoryError, match=why):
        G.to_history([{"name": "", "max": "1", "min": "0", "cycles": "2", **row}], case, None, ["w", "v"])


def test_blocks_and_import_do_not_mix():
    h = {"channels": [{"case": "w", "points": [0, 1, 0]}]}
    assert G.to_history([], "", h, ["w"]) is h
    with pytest.raises(G.HistoryError, match="只能留一样"):
        G.to_history(TABLE, "w", h, ["w"])
    with pytest.raises(G.HistoryError, match="要填载荷块"):
        G.to_history([], "w", None, ["w"])
    with pytest.raises(G.HistoryError, match="没有的工况"):
        G.to_history([], "", h, ["v"])


def test_csv_import(tmp_path):
    f = tmp_path / "h.csv"
    f.write_text("time,a,b\n0,0,1\n0.1,1,0\n0.2,-0.5,0.5\n", encoding="utf-8-sig")
    h = G.read_csv(f, ["a", "b"])
    assert h == {"channels": [{"case": "a", "points": [0, 1, -0.5]}, {"case": "b", "points": [1, 0, 0.5]}], "source": "h.csv"}
    assert "3 点" in G.channel_lines(h) and G.channel_lines(None) == ""
    f.write_bytes("时间;a\n0;0\n1;1\n2;0\n".encode("gb18030"))
    assert G.read_csv(f, ["a"])["channels"][0]["points"] == [0, 1, 0]
    f.write_text("0\n1\n0.5\n", encoding="utf-8")
    assert G.read_csv(f, ["a"])["channels"] == [{"case": "a", "points": [0, 1, 0.5]}]


@pytest.mark.parametrize("text,why", [("a,c\n0,0\n1,1\n0,0\n", "不是已有的工况"), ("a\n0\n\n1\nx\n", "第 4 行"), ("a\n0\n1\n", "3～"), ("0,1\n1,0\n0,0\n", "第一行要写"), ("", "空的"), ("a,a\n0,0\n1,1\n0,0\n", "两列"),
                                      ("a,b\n0,0\n1\n0,0\n", "第 3 行")])
def test_bad_csv_says_where(tmp_path, text, why):
    f = tmp_path / "h.csv"
    f.write_text(text, encoding="utf-8")
    with pytest.raises(G.HistoryError, match=why):
        G.read_csv(f, ["a", "b"])


def test_loading_is_in_the_panel_list():
    assert "history" in S.FATIGUE_LOADINGS


FA = {"loading": "history", "method": "strain_life", "cycles_required": 3650.0, "verdict": "pass", "text": "最危险点寿命 1.2e+04 遍历程，要求 3.65e+03 遍（损伤 0.304）", "miner": "haibach",
      "factors": {"surface_factor": 0.9, "size_factor": 1.0, "source": "用户填写"}, "notch_support": "不用", "nodes": 10, "nonproportional_nodes": 0, "findley_nodes": 0, "unknown": [], "notes": ["单独算"], "source": "工况 work 乘载荷历程",
      "worst": {"node": 1, "at": [1.0, 2.0, 3.0], "life_cycles": 12000.0, "damage": 0.304, "sigma_a_eq_mpa": 300.0, "sigma_a_mpa": 300.0, "sigma_m_mpa": 0.0, "nonproportional": False, "body": "A"},
      "range": {"mean_stress": "morrow", "life": {"neuber_morrow": 12000.0, "neuber_swt": 15000.0, "glinka_morrow": 30000.0, "glinka_swt": None}},
      "history": {"cases": ["work"], "points": None, "levels": 2, "turning_points": 4, "cycles_per_repeat": 60.0, "life_total_cycles": 720000.0},
      "distribution": [{"sigma_a_mpa": 200.0, "cycles": 20.0, "damage_share": 0.1}, {"sigma_a_mpa": 300.0, "cycles": 40.0, "damage_share": 0.9}]}


def test_result_lines():
    a = R.fatigue_lines(FA)
    assert a[0] == "疲劳：最危险点寿命 1.2e+04 遍历程，要求 3.65e+03 遍；通过"
    assert any("1.2e+04～3e+04 遍" in x for x in a) and any("每遍 60 个循环" in x for x in a)


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report_section(tmp_path, lang):
    """报告里有载荷块、寿命范围、循环分布图、保守筛查的提醒；英文报告不漏中文"""
    docx = pytest.importorskip("docx")
    from analysis.fea.study import STRAIN_NOTE
    from assist import fea_report as P

    study, result = P.load_fixture("rj201-torque")
    study["fatigue"] = {"loading": "history", "method": "strain_life", "surface_factor": 0.9, "size_factor": 1.0, "repeats_required": 3650,
                        "history": {"case": "work", "blocks": [{"name": "start", "max": 1, "min": 0, "cycles": 20}, {"max": 1.5, "min": 0, "cycles": 40}]}}
    result["data"]["fatigue"] = {**json.loads(json.dumps(FA)), "notes": [STRAIN_NOTE]}
    result["setup"] = json.loads(json.dumps(study))
    out = tmp_path / "r.docx"
    P.build(study, result, out, lang=lang)
    d = docx.Document(str(out))
    text = "\n".join(p.text for p in d.paragraphs) + "\n".join(c.text for t in d.tables for r in t.rows for c in r.cells)
    for w in (("载荷块", "Glinka 能量法", "循环分布", "保守的筛查") if lang == "zh" else ("Load blocks", "Glinka energy method", "cycle distribution", "conservative screening")):
        assert w in text, w
    assert len(d.inline_shapes) >= 1
