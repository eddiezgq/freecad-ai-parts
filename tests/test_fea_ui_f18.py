"""细则-F18：转子表的写法、坎贝尔图与响应曲线、报告一节。不需要 FreeCAD、不需要求解器。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from freecad_addon.fc import fem_curves
from freecad_addon.fc import fem_rotor as RO
from freecad_addon.fc import fem_setup as S

STEP = "轴线上一点 mm=0,0,0；轴线方向=0,0,1；最高转速 转/分=12000；工作转速 转/分=3000, 2000；要求的距离（比值）=0.2"


def result():
    """小模型真算出来的结果（不经有限元）"""
    from analysis.fea import rotor as R
    from tests.test_fea_rotor_f18 import _model

    md = _model(1000.0, 800.0, ip=0.4, c=0.05)
    st = {"max_speed_rpm": 12000, "operating_speed_rpm": [2000, 2500], "unbalance": [{"body": "s", "faces": [1], "unbalance_g_mm": 100.0}]}
    A = np.eye(6, 4)
    b = {"id": "b1", "k": np.eye(2) * 1000.0, "c": np.eye(2) * 0.05}
    a = {"model": md, "lat": np.eye(4), "others": [{"kind": "torsion", "hz": 65.0}], "seats": [{"id": "b1", "A": A, "b": b}], "motion": lambda *_a: (A, None)}
    out = R.evaluate(a, st, [{**b, "k0": 1000.0}])
    out["margin"] = R.margin(out["criticals"], st["operating_speed_rpm"], 0.2)
    return {"id": "s1", "type": "rotor", "analysis": "rotor", "nodes": 1, "elements": 1, "modes": 4, **st, **out,
            "trust": {"verdict": "pass", "items": [], "notes": []}}


def test_step_text_round_trip():
    st = {"id": "s1", **S.step_of("rotor", S.parse_params("rotor", STEP))}
    assert st["axis"] == {"origin_mm": [0, 0, 0], "dir": [0, 0, 1]} and st["operating_speed_rpm"] == [2000, 3000]
    assert S.step_of("rotor", S.parse_params("rotor", S.format_params(st))) == {k: v for k, v in st.items() if k != "id"}
    with pytest.raises(S.SetupError, match="最高转速"):
        S.step_of("rotor", S.parse_params("rotor", "轴线上一点 mm=0,0,0；轴线方向=0,0,1"))
    with pytest.raises(S.SetupError, match="写得不对"):
        S.parse_params("rotor", "工作转速 转/分=1,2,3")


def test_rotor_rows_are_checked():
    p = RO.params_of("bearing", "kxx N/mm=2000；kyy N/mm=1000；cxx N·s/mm=0.05；出处=样本")
    assert p == {"k_xx_n_per_mm": 2000, "k_yy_n_per_mm": 1000, "c_xx_n_s_per_mm": 0.05, "basis": "样本"}
    assert RO.params_of("bearing", RO.params_text("bearing", p)) == p
    for kind, text, why in (("bearing", "kxx N/mm=1；kyy N/mm=1", "出处"), ("bearing", "kxx N/mm=1；出处=x", "一起写"),
                            ("attachment", "名称=盘", "质量"), ("unbalance", "相位 °=3", "不平衡量")):
        with pytest.raises(S.SetupError, match=why):
            RO.params_of(kind, text)
    row = {"kind": "unbalance", "side": {"part": "A", "faces": ["Face1"]}, "params": {}}
    with pytest.raises(S.SetupError, match="没有“转子动力学”分析步"):
        RO.check([row], [{"type": "static"}])
    with pytest.raises(S.SetupError, match="还没选面"):
        RO.check([{**row, "side": None}], [{"type": "rotor"}])
    with pytest.raises(S.SetupError, match="只写一个"):
        RO.check([], [{"type": "rotor"}] * 2)


def test_rows_go_into_the_step_and_find_their_bearing(monkeypatch):
    monkeypatch.setattr(S, "_face_maps", lambda _a: {"Shaft": ("b1", {7: 1, 8: 2, 9: 3})})
    links = RO.name_bearings([{"kind": "bearing", "a": {"part": "Shaft", "faces": ["Face1"]}}, {"kind": "bearing", "id": "brg1", "a": {"part": "Shaft", "faces": ["Face2"]}}])
    assert [x["id"] for x in links] == ["brg2", "brg1"]
    side = lambda f: {"part": "Shaft", "faces": [f]}
    rows = [{"kind": "bearing", "side": side("Face1"), "params": {"basis": "x"}}, {"kind": "unbalance", "side": side("Face3"), "params": {"unbalance_g_mm": 5}}]
    st = RO.to_steps(None, rows, [{"id": "s1", "type": "rotor"}], links)[0]
    assert st["bearings"] == [{"connection": "brg2", "basis": "x"}] and st["unbalance"] == [{"body": "b1", "faces": [9], "unbalance_g_mm": 5}]
    with pytest.raises(S.SetupError, match="轴颈面相同"):
        RO.to_steps(None, [{**rows[0], "side": side("Face3")}], [{"id": "s1", "type": "rotor"}], links)


def test_curves_and_gap(tmp_path):
    st = result()
    c = fem_curves.charts({"data": {"steps": [st]}})
    assert len(c) == 3 and "坎贝尔" in c[0]["title"] and c[0]["points_at"]
    assert {ln["label"] for ln in c[0]["lines"] if ln["label"]} >= {"频率 = 转速", "扭转"}
    st["response"]["places"][0].pop("peak")
    st["response"]["places"][0]["amplitude_um"][3] = None                                # 没有阻尼：断开处不画，也不当成零
    c = fem_curves.charts({"data": {"steps": [st]}})
    assert math.isnan(c[1]["y"][3])
    assert fem_curves.draw(c, tmp_path / "x.png").is_file()


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report_section(tmp_path, lang):
    """报告的转子一节：临界转速、与工作转速的距离、振幅；英文报告里不出现中文"""
    from docx import Document

    from assist import fea_report as RP
    from assist import i18n

    study, res = RP.load_fixture(RP.fixture_names()[0])
    study["steps"] = [{"id": "s1", "type": "rotor", "axis": {"origin_mm": [0, 0, 0], "dir": [0, 0, 1]}, "max_speed_rpm": 12000}]
    res["setup"] = study
    res["data"].update(steps=[result()], trust_verdict="pass")
    for k in ("envelope", "fatigue"):
        res["data"].pop(k, None)
    got = RP.build(study, res, tmp_path / f"{lang}.docx", lang=lang)
    doc = Document(got["docx"])
    lines = [p.text for p in doc.paragraphs] + [c.text for t in doc.tables for row in t.rows for c in row.cells]
    for zh, en in (("进动方向", "Whirl direction"), ("离临界转速够不够远", "Far enough from critical speeds"), ("最大振幅（µm）", "Largest amplitude (µm)")):
        assert (zh if lang == "zh" else en) in lines
    if lang == "en":
        assert not [x for x in lines if i18n.has_cjk(x) and any(w in x for w in ("转子", "转速", "振幅", "轴承", "进动", "临界", "以内"))]


def test_done_message(monkeypatch):
    """算完的提示：说出临界转速、距离和没过的核查；英文界面后面跟着网格、材料说明时也不许漏中文（修之前红、修之后绿）"""
    from analysis.common import materials
    from assist import i18n
    from freecad_addon.fc import fem_results as FR

    st = result()
    st["trust"] = {"verdict": "unknown", "items": [{"name": "轴承刚度", "verdict": "unknown", "text": "轴承 b1 没给径向刚度，按完全刚性算：真实的临界转速会更低",
                                                    "fix": "填写轴承的径向刚度（样本或试验值）"}]}
    st["stability"] = {"stable_to_max": False, "threshold_rpm": 5000.0}
    res = {"data": {"trust_verdict": "unknown", "steps": [st]}}
    more = (["分析步 s1（rotor）：结果没有逐点场数据可读，点“结果曲线”看曲线，数值看报告"], [n.split("；出处：")[0] for n in materials.notes([materials.get("Q235")])])
    zh = FR.done_text(res, "", *more)
    assert "2701, 3020, 8071 转/分" in zh and "7%" in zh and "5000" in zh and "填写轴承的径向刚度" in zh
    monkeypatch.setattr(i18n, "lang", lambda: "en")
    en = FR.done_text(res, "", *more)
    assert "2701, 3020, 8071" in en and not i18n.has_cjk(en), en
    from tools import fea_ui_accept as A

    assert A.finished(zh) and A.finished(en) and not A.finished("Not solved: ...")       # 验收脚本两种界面都认得出算完了


def test_english_curves_have_no_chinese(monkeypatch):
    from assist import i18n

    monkeypatch.setattr(i18n, "lang", lambda: "en")
    shown = []
    for c in fem_curves.charts({"data": {"steps": [result()]}}):
        shown += [c["title"], c["x_label"], c["y_label"], *(ln["label"] for ln in c.get("lines") or [] if ln["label"])]
    assert not [x for x in shown if i18n.has_cjk(x)]
