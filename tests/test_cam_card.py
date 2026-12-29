"""问渠CAM C1 第 6 步：工艺卡与程序单（Word，中英；每个数记进出处账）。"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("docx")

from analysis import cam
from assist import cam_card as CC
from assist import cam_process as CP
from assist.fea_report import _ptr_get

TURN = {"mode": "turn", "machine": "EX-LATHE", "item": "带螺纹的阶梯轴（示例）", "segments": [[30, 40], [40, 60], [35, 25], [24, 30]],
        "chamfer_mm": 1, "kienzle": "C45E", "grooves": [{"z": -27, "width": 3, "d": 20}],
        "threads": [{"z_start": 0, "z_end": -26, "d": 24, "pitch": 1.5}], "bore": {"segments": [[16, 20], [12, 15]]}}


def _text(path):
    from docx import Document

    d = Document(str(path))
    out = [p.text for p in d.paragraphs]
    for t in d.tables:
        for r in t.rows:
            out += [c.text for c in r.cells]
    return "\n".join(out)


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_card_numbers_all_come_from_sources(tmp_path, lang):
    d = CP.draft(TURN, "P")
    r = cam.run({**d["setup"], "post": "fanuc"})
    o = CC.build_docx(d, r, tmp_path / f"card_{lang}.docx", lang=lang, number="GY-001")
    text = _text(o["docx"])
    fp = r["data"]["programs"][0]["machine_sim"]["fingerprint"]
    assert fp in text and "GY-001" in text and o["ops"] == 6 and o["programs"] == 2
    if lang == "zh":
        assert "首件须空运行、单段试切确认" in text and "未经实机验证" in text and "粗车外圆" in text
    else:
        assert "First part: dry run and single block" in text and "NOT verified" in text and "Rough turning" in text
        assert "Threading M24x1.5" in text
    led = json.loads(o["ledger"].read_text(encoding="utf-8"))
    src = {"draft": d, "result": r["data"]}
    n = 0
    for e in led["numbers"]:
        if e["source"] in src:
            v = _ptr_get(src[e["source"]], e["pointer"])
            from assist.fea_report import fmt
            assert fmt(v) == e["text"], e
            n += 1
        if e.get("in") != "figure":                    # 图上的数印在图片里（Q6a），也逐个对了来源
            assert e["text"] in text
    assert n >= 6 * 2 + 2 * 4                         # 每道工序 vc 和进给，每个程序 4 个时间
    # 转速 S = 1000·vc/(π·d)：粗车按最大直径 40
    rough = d["card"][0]["params"]["vc"]
    assert str(round(1000 * rough / (3.141592653589793 * 40))) in text


def test_card_refuses_failed_result(tmp_path):
    d = CP.draft(TURN, "P")
    with pytest.raises(ValueError, match="没有成功"):
        CC.build_docx(d, {"status": "failed"}, tmp_path / "x.docx")


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_card_with_parting_and_face_groove_tool_numbers(tmp_path, lang):
    """棒料车完切断的作业也要写得出工艺卡：原来刀号表里没有切断（T8）、端面槽（T9），保存时面板只报一个 'part'（关节模组全流程第 8 步）"""
    from freecad_addon.fc import cam_objects as CO

    assert CC.TURN_T == CO.TURN_TOOL_N                      # 两张刀号表以后加工序要一起改
    s = {"mode": "turn", "machine": "EX-LATHE", "item": "flange", "segments": [[80, 9], [57, 3]], "kienzle": "C45E", "parting": {"tool_w": 3.0}}
    d = CP.draft(s, "P")
    r = cam.run({**d["setup"], "post": "fanuc"})
    text = _text(CC.build_docx(d, r, tmp_path / f"p_{lang}.docx", lang=lang)["docx"])
    assert "T08" in text and ("切断" if lang == "zh" else "Parting") in text


def test_two_jobs_in_one_folder_keep_both_cards(tmp_path):
    """同一零件的两个作业存进同一个文件夹：后存的工艺卡不许盖掉先存的；同一个作业改了再存还是覆盖自己那份"""
    from freecad_addon.core import cam_study as S

    def save(**kw):
        d = CP.draft({**TURN, **kw}, "P")
        s = {**d["setup"], "post": "fanuc"}
        r = cam.run(s)
        r = cam.run({**s, "ack_unknowns": [u["id"] for u in S.unconfirmed(r)]})
        return {f.name for f in S.save(r, tmp_path, draft_doc=d, pdf=False) if f.suffix == ".docx"}

    assert save(program_numbers=[1001, 1002]) == {"工艺卡与程序单.docx"}
    first = (tmp_path / "工艺卡与程序单.docx").read_bytes()
    assert save(item="轴 B", program_numbers=[1001, 1002]) == {"工艺卡与程序单_轴_B_O1001_O1002.docx"}     # 别的零件、同样的程序号
    assert save(item="轴 C", program_numbers=[1001, 1002]) == {"工艺卡与程序单_轴_C_O1001_O1002.docx"}
    assert save(program_numbers=[2001, 2002]) == {"工艺卡与程序单_带螺纹的阶梯轴（示例）_O2001_O2002.docx"}
    assert (tmp_path / "工艺卡与程序单.docx").read_bytes() == first
    assert save(program_numbers=[1001, 1002]) == {"工艺卡与程序单.docx"}
    assert save(program_numbers=[2001, 2002]) == {"工艺卡与程序单_带螺纹的阶梯轴（示例）_O2001_O2002.docx"}


def test_turned_part_figure_is_not_mirrored():
    """工艺卡的车削零件图：Z0 在右端面，左右不许画反——两段轴 Ø80 长 9（左）、Ø57 长 3（右），螺纹、槽按 Z0 在右端面给"""
    from assist import cam_figures as CF

    r = cam.run({"mode": "turn", "machine": "EX-LATHE", "segments": [[80, 9], [57, 3]], "kienzle": "C45E"})
    pts = CF.turn_points(r["data"]["profile"])
    assert pts[0] == (-12.0, 40.0) and pts[-1] == (0.0, 28.5)                      # 右端是 Ø57
    r = cam.run({k: v for k, v in TURN.items() if k != "bore"})
    pts = CF.turn_points(r["data"]["profile"])
    assert CF._radius_at(pts, -10.0) == pytest.approx(12.0)                         # 螺纹 M24 那一段正是 Ø24
