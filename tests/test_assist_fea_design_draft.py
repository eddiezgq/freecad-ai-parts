"""一句话起草设计方案（细则-F17 PR ⑤）：程序核对——编的数、反的方向、没用上的数、没给的范围。回放真模型的录制，不联网。"""

from __future__ import annotations

import copy

import pytest

from assist import fea_design_draft as X
from assist.fea_draft import FakeClient, provider_model

PARTS, SAMPLES = X.load_samples()
P = PARTS["bracket"]


def v(value, quote, unit="mm"):
    return {"value": value, "unit": unit, "quote": quote}


def out(**kw):
    d = {"variables": [{"name": "a", "quote": "底板厚", "low": None, "high": None, "step": None, "percent": None}], "method": "search", "points": [],
         "even": None, "goal": {"kind": "mass", "quote": "最轻"}, "limits": [], "materials": [], "questions": []}
    d.update(kw)
    return d


def var(name="a", quote="底板厚", **kw):
    return {"name": name, "quote": quote, "low": None, "high": None, "step": None, "percent": None, **kw}


def check(o, text, part="bracket"):
    return X.verify(o, text, PARTS[part]["items"], PARTS[part]["kinds"])


def test_good_draft_fills_the_panel():
    t = "底板厚 4 到 12 mm，变形不超过 0.1 cm，最轻"
    r = check(out(variables=[var(low=v(4, "4 到 12 mm"), high=v(12, "4 到 12 mm"))], limits=[{"kind": "disp", **v(0.1, "变形不超过 0.1 cm", "cm")}]), t)
    c = r["config"]
    assert (c["variables"][0]["low"], c["variables"][0]["high"], c["limits"], c["goal"]) == (4, 12, {"disp": pytest.approx(1.0)}, "mass")
    assert not r["questions"] and not r["rejected"]


def test_missing_range_is_filled_by_the_program_and_said():
    r = check(out(limits=[{"kind": "disp", **v(1, "变形不超过 1 mm")}]), "改底板厚，变形不超过 1 mm，最轻")
    assert r["config"]["variables"][0]["low"] == pytest.approx(5.6) and any("±30 %" in n for n in r["notes"])


@pytest.mark.parametrize("change,why", [
    ({"variables": [var(low=v(3, "4 到 12 mm"), high=v(12, "4 到 12 mm"))]}, "不在引用"),
    ({"variables": [var(low=v(4, "底板厚 4 毫米"), high=v(12, "4 到 12 mm"))]}, "不在原话"),
    ({"variables": [var(name="t")]}, "没有这个量"),
    ({"variables": [var(name="x7", quote=None)]}, "点名"),
    ({"limits": [{"kind": "safety", **v(1, "变形不超过 1 mm", None)}]}, "没有说到这个结果"),
    ({"limits": [{"kind": "disp", **v(1, "变形不超过 1", None)}]}, "没有写单位"),
    ({"limits": [{"kind": "disp", **v(1, "变形不超过 1 mm", "MPa")}]}, "单位"),
    ({"limits": [{"kind": "freq", **v(1, "变形不超过 1 mm", "Hz")}]}, "."),
])
def test_wrong_items_are_returned(change, why):
    r = check(out(**change), "底板厚 4 到 12 mm，变形不超过 1 mm，最轻")
    assert any(__import__("re").search(why, x["reason"]) for x in r["rejected"]), r


def test_opposite_direction_is_refused():
    r = check(out(limits=[{"kind": "disp", **v(1, "变形至少 1 mm")}]), "底板厚随便改，变形至少 1 mm，最轻")
    assert "方向反了" in r["rejected"][0]["reason"] and not r["config"]["limits"]


def test_english_numbers_and_short_quotes():
    """12-26 第一次录制：AI 答对了，程序却退回——英文去掉空格后数字认不出来；只引“150 MPa”时没看前面说的是应力"""
    t = "Only the plate a may change. Lightest version with a safety factor of at least 1.8 that keeps the maximum stress under 150 MPa"
    r = check(out(variables=[var(quote="plate a")], goal={"kind": "mass", "quote": "Lightest"},
                  limits=[{"kind": "safety", **v(1.8, "at least 1.8", None)}, {"kind": "stress", **v(150, "150 MPa", "MPa")}]), t)
    assert not r["rejected"] and not r["questions"] and r["config"]["limits"] == {"safety": 1.8, "stress": 150}
    r = check(out(limits=[{"kind": "disp", **v(1, "1 mm")}]), "底板厚随便改，安全系数不超过 3，变形至少 1 mm，最轻")
    assert any("方向反了" in x["reason"] for x in r["rejected"])            # 只引“1 mm”也看得出方向反了
    assert not check(out(limits=[{"kind": "disp", **v(1, "1 mm")}]), "底板厚随便改，变形控制在 1 mm 以内，最轻")["rejected"]


def test_several_values_in_one_design_are_not_lost():
    """12-26 DeepSeek 录制：把 6、8、10 写进同一个方案，程序悄悄只留了最后一个"""
    t = "底板厚取 6、8、10 mm，比一比"
    cells = [{"name": "a", **v(x, "6、8、10 mm")} for x in (6, 8, 10)]
    r = check(out(method="table", goal=None, points=[{"values": cells}]), t)
    assert r["config"]["points"] == [{"a": 6.0}, {"a": 8.0}, {"a": 10.0}] and not r["questions"]
    r = check(out(method="table", goal=None, variables=[var(), var("b", "底板厚")], points=[{"values": [*cells, {"name": "b", **v(6, "6、8、10 mm")}]}]), t)
    assert any("写了几个值" in x["reason"] for x in r["rejected"])                # 几个量混在一起就不猜


def test_table_without_values_is_returned():
    r = check(out(method="table", goal=None, variables=[var(low=v(4, "4 到 12 mm"), high=v(12, "4 到 12 mm"))]), "底板厚 4 到 12 mm，尽量轻")
    assert r["rejected"][0]["what"] == "方法"


def test_label_used_as_a_name():
    t = "Try shell thicknesses of 2 and 3 mm"
    o = out(method="table", goal=None, variables=[var("壳厚 b1", "shell thicknesses")],
            points=[{"values": [{"name": "x2 壳厚 b1", **v(x, "2 and 3 mm")}]} for x in (2, 3)])
    assert check(o, t, "plate")["config"]["points"] == [{"x2": 2.0}, {"x2": 3.0}]


def test_unchanged_quantity_may_repeat_its_current_value():
    t = "底板厚加到 12 mm，或者竖板厚加到 12 mm，哪个好"
    pts = [{"values": [{"name": "a", **v(12, "底板厚加到 12 mm")}, {"name": "b", **v(8, "竖板厚加到 12 mm")}]}]
    r = check(out(method="table", goal=None, variables=[var(), var("b", "竖板厚")], points=pts), t)
    assert r["config"]["points"] == [{"a": 12.0, "b": 8}] and not r["rejected"]
    pts[0]["values"][1]["value"] = 9                                              # 不是现值，也不在引用里：编的
    assert check(out(method="table", goal=None, variables=[var(), var("b", "竖板厚")], points=pts), t)["rejected"]


def test_unused_numbers_and_missing_limits_are_asked():
    r = check(out(), "底板厚随便改，变形不超过 1 mm，最轻")
    assert any("1 没有用上" in q for q in r["questions"]) and any("至少要一条限制" in q for q in r["questions"])


def test_grade_numbers_are_not_unused_but_sizes_are():
    lim = [{"kind": "disp", **v(1, "变形不超过 1 mm")}]
    assert not check(out(limits=lim), "底板厚随便改，45 钢，变形不超过 1 mm，最轻")["questions"]
    assert any("45" in q for q in check(out(limits=lim), "底板厚随便改，宽 45 mm，变形不超过 1 mm，最轻")["questions"])


def test_load_component_keeps_its_sign():
    t = "载荷取 400 N 和 800 N 各算一遍"
    r = check(out(method="table", goal=None, variables=[var("x7", "载荷")], points=[{"values": [{"name": "x7", **v(x, f"{x} N", "N")}]} for x in (400, 800)]), t)
    assert r["config"]["points"] == [{"x7": -400.0}, {"x7": -800.0}]
    assert (r["config"]["variables"][0]["low"], r["config"]["variables"][0]["high"]) == (-800, -400)


def test_second_try_with_reasons():
    """第一次写错，带理由改一次；请求里要有退回的理由"""
    t = "底板厚 4 到 12 mm，变形不超过 1 mm，最轻"
    good = out(variables=[var(low=v(4, "4 到 12 mm"), high=v(12, "4 到 12 mm"))], limits=[{"kind": "disp", **v(1, "变形不超过 1 mm")}])
    worse = copy.deepcopy(good)
    worse["variables"][0]["low"]["value"] = 5

    class Two:
        seen: list = []  # noqa: RUF012

        def complete(self, req):
            self.seen.append(req["user"])
            return {"id": "x", "tool_input": worse if len(self.seen) == 1 else good}

    r = X.draft(t, P["items"], P["kinds"], Two())
    assert r["repaired"] and not r["rejected"] and "不在引用" in Two.seen[1] and r["first"]["rejected"]


def test_samples_are_consistent():
    """样例的标准答案自己要能通过格式：量都在清单里，数都在原话里"""
    assert len(SAMPLES) >= 20 and sum(bool(s.get("holdout")) for s in SAMPLES) >= 8
    for s in SAMPLES:
        names = {q["name"] for q in PARTS[s["part"]]["items"]}
        a = s["answer"]
        assert set(a.get("variables", {})) <= names and set(a.get("any_of", [])) <= names and a["method"] in ("table", "search")


def test_empty_answer_scores_badly():
    r = X.draft("变形不超过 1 mm，越轻越好", P["items"], P["kinds"], FakeClient({}))
    assert X.score({**r}, SAMPLES[0]["answer"])["errors"] >= 2


@pytest.mark.parametrize("provider", ["claude", "deepseek"])
def test_recorded_models_pass(provider):
    """真模型的录制回放：逐项错误率单侧 95 % 上界 ≤ 10 %"""
    from ingest.llm_extract import RecordedClient

    r = X.evaluate(RecordedClient(X.RECORDINGS_DIR), model=provider_model(provider))
    assert r["passed"], [(x["id"], x["wrong"]) for x in r["rows"] if x["wrong"]]
