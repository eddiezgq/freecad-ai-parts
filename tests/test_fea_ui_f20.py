"""细则-F20 的界面层：跌落参数、起步速度的零件名、算完的话、曲线、撞击动画、报告一节。不需要 FreeCAD、不需要求解器。"""

from __future__ import annotations

import numpy as np
import pytest

from freecad_addon.fc import fem_anim as AN
from freecad_addon.fc import fem_curves as CV
from freecad_addon.fc import fem_drop as D
from freecad_addon.fc import fem_setup as S

X = [[0, 0, 0], [10, 0, 0], [0, 10, 0], [0, 0, 10]]
TRI = [[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]]


def _step(verdict="unknown"):
    return {"id": "d", "type": "drop", "impact_speed_m_s": 4.4287, "drop_height_mm": 1000.0, "down": [0.0, 0.0, -1.0], "friction": 0.2, "force_max_n": 12345.0, "force_max_time_s": 4e-4,
            "deceleration_max_g": 250.0, "contact_time_s": 8e-4, "rebound_ratio": 0.6, "vm_max_mpa": 210.0, "vm_max_at_mm": [1.0, 2.0, 3.0], "peeq_max": 0.012, "u_max_mm": 0.5, "end_time_s": 1e-3,
            "max_increment_s": 2e-5, "times_s": [0.0, 5e-4, 1e-3], "vm_max_curve_mpa": [0.0, 210.0, 50.0], "force_curve": {"times_s": [0.0, 4e-4, 1e-3], "force_n": [0.0, 12345.0, 0.0]},
            "energy": {"impact_j": 10.0, "internal_j": 6.0, "kinetic_j": 3.8, "gravity_work_j": 0.001, "difference_ratio": -0.02}, "notes": ["没有给阻尼：自由振动不会衰减"],
            "surface": {"positions": X, "triangles": TRI, "u": [[0, 0, -0.5]] * 4},
            "trust": {"verdict": verdict, "items": [{"name": "离开地面", "verdict": verdict, "text": "算到 1 ms 还没有离开地面：后面有没有更大的力和应力不知道", "fix": "把计算时长改成 0.002 s 以上"}]}}


def test_drop_parameters_round_trip():
    text = "跌落高度 mm=1000；朝下方向=0, 0, -1；摩擦系数=0"
    st = S.step_of("drop", S.parse_params("drop", text))
    assert st == {"type": "drop", "drop_height_mm": 1000.0, "down": [0.0, 0.0, -1.0], "friction": 0.0}
    assert S.parse_params("drop", S.format_params(st)) == {k: v for k, v in st.items() if k != "type"}


@pytest.mark.parametrize(("text", "why"), [("跌落高度 mm=1000；朝下方向=0, 0, -1", "摩擦系数"), ("朝下方向=0, 0, -1；摩擦系数=0", "只写一样"),
                                           ("跌落高度 mm=1；撞击速度 m/s=1；朝下方向=0, 0, -1；摩擦系数=0", "只写一样")])
def test_missing_parameters_are_named(text, why):
    with pytest.raises(S.SetupError, match=why):
        S.step_of("drop", S.parse_params("drop", text))


def test_starting_velocity_uses_part_names():
    """面板上写零件名，算例里写编号；写错名字要说有哪些"""
    key = "起步速度 m/s 零件:x,y,z"
    p = S.parse_params("transient_direct", f"{key}=锤头: 0, 0, -0.5 / Beam: 1，0，0")
    parts = [("b1", "Beam", "Beam"), ("b2", "Body001", "锤头")]
    ids = D.ids_for_study([S.step_of("transient_direct", p)], parts)
    assert [r["body"] for r in ids[0]["initial_velocity"]] == ["b2", "b1"]
    back = D.names_for_panel(ids, parts)[0]
    assert "锤头: 0, 0, -0.5 / Beam: 1, 0, 0" in S.format_params(back)
    with pytest.raises(S.SetupError, match="锤头"):
        D.ids_for_study([{"initial_velocity": [{"body": "锤子", "velocity_m_s": [0, 0, 1]}]}], parts)
    for bad in ("0, 0, 1", "a: 1, 2", ""):
        with pytest.raises(ValueError):
            D.parse_velocity(bad)


def test_summary_and_curves():
    ln = D.lines(_step())
    assert "1.234e+04 N" in ln[0] and "250 " in ln[0] and "0.012" in ln[2] and len(ln) == 4 and "0.002 s" in ln[3]
    ch = CV.charts({"data": {"steps": [_step()]}})
    assert len(ch) == 2 and max(ch[0]["y"]) == 12345.0 and ch[1]["y"] == [0.0, 210.0, 50.0]


def test_impact_animation_is_true_scale(tmp_path):
    """撞击动画：按时间一帧一个时刻、不放大；没有逐时刻数据就不列"""
    from PIL import Image

    res = {"data": {"steps": [_step()]}}
    assert AN.shapes(res, tmp_path) == []
    d = tmp_path / "solver" / "d"
    d.mkdir(parents=True)
    t = np.linspace(1e-4, 1e-3, 10)
    U = np.array([[[0, 0, -4 * np.sin(np.pi * k / 12)]] * 4 for k in range(10)], np.float32)
    np.savez(d / "motion.npz", t=t, u=U)
    sh = AN.shapes(res, tmp_path)
    assert [x["kind"] for x in sh] == ["motion"] and "1 ms" in sh[0]["name"]
    a = AN.render(sh[0], tmp_path / "a.gif")
    assert a["scale"] == 1 and a["peak_mm"] == pytest.approx(np.abs(U).max()) and Image.open(a["path"]).n_frames == a["frames"] == 10


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report_section(tmp_path, lang):
    from docx import Document

    from assist import fea_report as RP
    from assist import i18n

    study, res = RP.load_fixture(RP.fixture_names()[0])
    res["data"]["steps"].append(_step())
    doc = Document(RP.build(study, res, tmp_path / f"{lang}.docx", lang=lang)["docx"])
    cells = [c.text for t in doc.tables for r in t.rows for c in r.cells]
    assert ("最大撞击力" if lang == "zh" else "Peak impact force") in cells
    text = "\n".join([p.text for p in doc.paragraphs])
    assert ("跌落（分析步" if lang == "zh" else "Drop (step") in text
    if lang == "en":
        i = next(k for k, c in enumerate(cells) if c == "Impact speed")
        assert not [c for c in cells[i:i + 34] if i18n.has_cjk(c)]
