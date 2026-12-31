"""分步加载在界面里的那一半（细则-F24 PR ③）：表 ⇄ 算例、给 AI 的模型说明、“在哪一步滑”的说法、报告。不需要 FreeCAD。"""

from __future__ import annotations

import pytest

from freecad_addon.fc import fem_setup as S
from freecad_addon.fc import fem_stages as G

STEPS = [{"id": "s1", "type": "static", "contact_solver": "fast"}, {"id": "m1", "type": "modal"}]


def r(step="s1", id="", name="", factors="", move=""):
    return {"step": step, "id": id, "name": name, "factors": factors, "move": move}


def test_table_round_trip():
    table = [r(id="p1", name="压紧", factors="press=1"), r(id="p2", name="横推", factors="press=1，push=1.5", move="0.5"), r()]
    out = G.to_steps(STEPS, table, ["press", "push"])
    assert out[0]["stages"] == [{"id": "p1", "name": "压紧", "factors": {"press": 1}},
                                {"id": "p2", "name": "横推", "factors": {"press": 1, "push": 1.5}, "displacement_factor": 0.5}]
    assert "stages" not in out[1] and out[0]["contact_solver"] == "fast"
    assert G.to_steps(STEPS, G.rows(out), ["press", "push"]) == out
    assert "stages" not in G.to_steps(out, [], [])[0]                # 清空表 = 不分步


@pytest.mark.parametrize("row,why", [
    (r(step="m1", factors="a=1"), "不是已有的静力步"), (r(factors="b=1"), "没有的工况"), (r(factors="a:1"), "要写成"), (r(factors="a=1, a=2"), "写了两次"),
    (r(id="第一", factors="a=1"), "只能用字母"), (r(factors="a=1", move="x"), "不是数"), (r(factors="a=nan"), "要写成")])
def test_bad_rows_say_which(row, why):
    with pytest.raises(G.StageError, match=why):
        G.to_steps(STEPS, [row], ["a"])


def test_combination_and_stages_do_not_mix():
    with pytest.raises(G.StageError, match="只留一样"):
        G.to_steps([{"id": "s1", "type": "static", "combination": "c1"}], [r(factors="a=1")], ["a"])


def test_solver_choice_in_step_params(monkeypatch):
    monkeypatch.setenv("FAP_LANG", "zh")
    assert S.parse_params("static", "接触解法=快速") == {"contact_solver": "fast"}
    assert S.format_params({"id": "s1", "type": "static", "contact_solver": "general", "stages": []}) == "接触解法=通用"
    monkeypatch.setenv("FAP_LANG", "en")
    p = S.format_params({"id": "s1", "type": "static", "contact_solver": "auto"})
    assert S.parse_params("static", p) == {"contact_solver": "auto"}


def test_model_description_gives_the_force_of_each_case():
    items = [{"case": "press", "type": "pressure", "vector": G._vector({"type": "pressure", "value_mpa": 10}, lambda: [[0, 0, 800]])},
             {"case": "squeeze", "type": "force", "vector": [5, 0, 0]}, {"case": "squeeze", "type": "force", "vector": [-5, 0, 0]},
             {"case": "g", "type": "gravity", "vector": None}]
    m = G.describe([{"id": k} for k in ("press", "squeeze", "g")], items, [{"type": "displacement", "ux_mm": 0.2, "uy_mm": 0.0}], False)
    assert m["cases"][0]["force_n"] == 8000 and "合力 8000 N，方向 (0, 0, -1)" in m["cases"][0]["what"]
    assert m["cases"][1]["force_n"] is None and m["cases"][2]["force_n"] is None      # 两头对压、重力：不能拿力换系数
    assert m["displacement"] == "沿 x 0.2 mm"


def _slip(a, b):
    return {"stage_slip": [{"step": "s1", "pair": "c1", "first_partial": a, "first_full": b, "stages": [
        {"stage": "p1", "name": "压紧", "slide_share": 0.0, "open_fraction": 0.0, "max_slip_mm": 0.0, "normal_force_n": 8000.0},
        {"stage": "p2", "name": "横推", "slide_share": 1.0, "open_fraction": 0.0, "max_slip_mm": 0.2, "normal_force_n": 8000.0}]}]}


@pytest.mark.parametrize("a,b,want", [("p1", "p2", "“压紧”这一步开始有地方滑，到“横推”这一步整面滑动"), ("p2", "p2", "到“横推”这一步整面滑动"),
                                      ("p2", None, "“横推”这一步开始有地方滑，没有整面滑动"), (None, None, "每一步都没有滑")])
def test_slip_lines(a, b, want, monkeypatch):
    monkeypatch.setenv("FAP_LANG", "zh")
    assert G.slip_lines(_slip(a, b)) == ["接触 c1：" + want]
    monkeypatch.setenv("FAP_LANG", "en")
    from assist import i18n

    en = G.slip_lines(_slip(a, b))[0].replace("压紧", "").replace("横推", "")       # 步名是用户写的，不翻
    assert not i18n.has_cjk(en), en


def test_unnamed_contact_pairs_stay_apart():
    """界面里建的接触没有编号：两对原来混成一对，说的“在哪一步滑”是错的（12-31 本机验收发现）"""
    from analysis.fea.study import stage_slip

    def pair(slide):
        return {"id": None, "stick_fraction": 1 - slide, "slide_fraction": slide, "open_fraction": 0.0, "max_slip_mm": 0.0, "normal_force_n": 1.0}
    steps = [{"stage": {"step": "s1", "id": f"p{k}", "name": f"n{k}"}, "contact": {"pairs": [pair(a), pair(b)]}} for k, (a, b) in enumerate(((0, 0), (0, 1)), 1)]
    out = stage_slip(steps)
    assert [(x["pair"], x["first_full"], len(x["stages"])) for x in out] == [("1", None, 2), ("2", "p2", 2)]
