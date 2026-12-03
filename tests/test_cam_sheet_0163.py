"""ADR-0163 实现②（二）：程序单要素（毛坯、工件零点、H / D、检验计划）与工时导出（书 33-③④）。"""

from __future__ import annotations

import pytest

from analysis import cam
from analysis.cam import progsheet as PS
from assist import cam_process as CP
from freecad_addon.core import cam_study as S

TURN = {"mode": "turn", "machine": "EX-LATHE", "item": "支架轴 K1", "segments": [[30, 40], [40, 60], [35, 25], [24, 30]],
        "chamfer_mm": 1, "kienzle": "C45E"}
MILL = {"mode": "mill", "machine": "EX-VMC", "kienzle": "C45E", "item": "盖板", "stock": {"box": [0, 0, 100, 60], "height": 40},
        "features": [{"type": "pocket", "rect": [20, 15, 80, 45], "corner_r": 6, "depth": 8},
                     {"type": "holes", "d": 8.5, "points": [[10, 10], [90, 50]], "depth": 20}]}


def _released(setup):
    r = cam.run(setup)
    ids = [u["id"] for u in S.unconfirmed(r)]
    return cam.run({**setup, "ack_unknowns": ids}) if ids else r


def _turn(**kw):
    d = CP.draft(TURN, "P")
    d["setup"]["machine_sim"]["fixtures"] = S.lathe_jaws(TURN, jaw_len=15, jaw_d=80)
    d["setup"].update({"program_numbers": [2001, 2002], **kw})
    return d, _released({**d["setup"], "post": "fanuc"})


def _mill(post="fanuc", **kw):
    d = CP.draft(MILL, "P")
    d["setup"].update(kw)
    return d, _released({**d["setup"], "post": post})


# ---------------- 从程序正文里读 ----------------

def test_offsets_and_work_coords_from_program_text():
    mill = "%\nO5001 (T9 H9 IN A COMMENT)\nG54\nT1 M06\nG43 Z50. H1\nG41 D21 X0 Y0\nG40\nT2 M06 ; H7 注释\nG43 Z50. H2\nM30\n%"
    assert PS.offsets(mill, lathe=False) == {1: {"H": [1], "D": [21]}, 2: {"H": [2], "D": []}}
    assert PS.work_coords(mill) == ["G54"]
    lathe = "O1001\nG50 S3000\nT0101\nG96 S200\nT0212\nM30"
    assert PS.offsets(lathe, lathe=True) == {1: {"H": [], "D": [1]}, 2: {"H": [], "D": [12]}}
    assert PS.work_coords(lathe) == []                                           # G50 是限速，不是坐标系
    sie = "T1 D1\nG55\nG505\nG500\nT2 D2"
    assert PS.offsets(sie, lathe=True) == {1: {"H": [], "D": [1]}, 2: {"H": [], "D": [2]}}
    assert PS.work_coords(sie) == ["G55", "G505"]                                # G500 是取消，不算
    assert PS.work_coords("G54.1 P3\nG54.1P3") == ["G54.1 P3"]


def test_stock_and_zero_text():
    assert PS.stock_text({"d": 44, "z_right": 1, "z_left": -156}, "turn") == "Ø44 × 157"
    assert PS.stock_text({"d": 44}, "turn") == "Ø44 × 长度未填"
    assert PS.stock_text({"box": [0, 0, 100, 60], "height": 40}, "mill") == "100 × 60 × 40"
    assert PS.stock_text({"box": [0, 0, 100, 60]}, "mill") == "100 × 60 × 高未填"
    assert PS.stock_text({}, "mill") is None and PS.zero_text({}, "mill") is None


# ---------------- 工艺卡 ----------------

def _card(tmp_path, d, r, lang="zh"):
    pytest.importorskip("docx")
    from docx import Document

    from assist import cam_card as CC

    o = CC.build_docx(d, r, tmp_path / f"c_{lang}.docx", lang=lang)
    doc = Document(str(o["docx"]))
    paras = [p.text for p in doc.paragraphs]
    tables = [[[c.text for c in row.cells] for row in t.rows] for t in doc.tables]
    return paras, tables


def _table(tables, first_col, second=None):
    return next(t for t in tables if t[0][0] == first_col and (second is None or t[0][1] == second))


def test_card_turn_stock_zero_offsets_no_inspection(tmp_path):
    d, r = _turn()
    paras, tables = _card(tmp_path, d, r)
    head = {row[0]: row[1] for row in tables[0]}
    assert head["毛坯"] == "Ø44 × 157"
    tools = _table(tables, "刀号")
    assert tools[0][-2:] == ["H", "D"] and [row[-2:] for row in tools[1:]] == [["—", "01"], ["—", "02"]]
    zero = _table(tables, "程序", "坐标系")
    assert zero[0][1] == "坐标系" and len(zero) == 3
    assert all(row[1].startswith("程序里没有 G54") and row[2].startswith("X0 在轴线，Z0 在零件右端面") for row in zero[1:])
    assert any("列在 D" in p for p in paras)
    assert "未知：没有检验计划" in paras


def test_card_mill_g54_h_and_inspection_plan(tmp_path):
    insp = [{"feature": "型腔深 8", "tolerance": "+0.1 / 0"}, {"feature": "孔 Ø8.5 位置", "tolerance": "±0.05", "gauge": "三坐标",
                                                                "frequency": "首件 + 每 20 件"}]
    d, r = _mill(inspection=insp)
    paras, tables = _card(tmp_path, d, r)
    assert {row[0]: row[1] for row in tables[0]}["毛坯"] == "100 × 60 × 40"
    tools = _table(tables, "刀号")
    assert [row[-2:] for row in tools[1:]] == [["01", "—"], ["02", "—"]]
    zero = _table(tables, "程序", "坐标系")
    assert zero[1][1] == "G54" and "Z0 在上表面" in zero[1][2]
    ins = next(t for t in tables if t[0] == ["序", "特性", "公差", "量具", "频次"])
    assert ins[1] == ["1", "型腔深 8", "+0.1 / 0", "", ""]                      # 量具、频次没填就空着，不代填
    assert ins[2][3:] == ["三坐标", "首件 + 每 20 件"]
    assert "未知：没有检验计划" not in paras


def test_card_english_has_new_sections(tmp_path):
    d, r = _mill()
    paras, tables = _card(tmp_path, d, r, lang="en")
    assert {row[0]: row[1] for row in tables[0]}["Stock"] == "100 × 60 × 40"
    zero = _table(tables, "Program", "Work coordinate system")
    assert "Z0 at the top face" in zero[1][2] and zero[1][3] == "not given"
    assert "Unknown: no inspection plan" in paras


# ---------------- 工时导出 ----------------

def test_routing_records_per_setup():
    _, r = _turn()
    rows = S.routing(r, ["粗车 Rough turning", "精车 Finish turning"], setup_min=[20, None], setup_source="human")
    progs = r["data"]["programs"]
    assert len(rows) == len(progs) == 2
    for row, p in zip(rows, progs, strict=True):
        assert row["machine"] == "EX-LATHE" and row["sha256"] == p["release"]["sha256"]
        assert row["file"] == cam.program_filename("支架轴 K1", p) and row["fingerprint"] == p["release"]["fingerprint"]
        assert row["minutes"] == pytest.approx(p["time"]["total_s"] / 60, abs=1e-3) and row["time_model"] == "lower_bound"
        assert row["cam_version"] == p["release"]["cam_version"]
        assert [t["tool"] for t in row["tools"]] == ["TR-CNMG", "TR-VNMG"]
    assert rows[0]["setup_min"] == 20 and rows[0]["setup_source"] == "human"
    assert "setup_min" not in rows[1] and rows[1]["setup_source"] == "unknown"          # 没给就不写，不估计


@pytest.mark.parametrize("kw, frag", [({"setup_min": 20}, "要写来源"), ({"setup_min": -1, "setup_source": "human"}, "不小于 0"),
                                      ({"setup_min": [1, 2, 3], "setup_source": "history"}, "每次装夹一个")])
def test_routing_rejects_bad_setup_time(kw, frag):
    _, r = _turn()
    with pytest.raises(S.StudyError, match=frag):
        S.routing(r, "粗车 Rough turning", **kw)


def test_routing_needs_released_programs():
    d = CP.draft(TURN, "P")
    r = cam.run({**d["setup"], "post": "fanuc"})
    with pytest.raises(S.StudyError):
        S.routing(r, "粗车 Rough turning")
    with pytest.raises(S.StudyError, match="工序名不能空"):
        S.routing(_turn()[1], "")
