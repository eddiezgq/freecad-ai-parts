"""一句话起草拓扑优化（细则-F21 PR 4）：程序核对——编的数、减与留写反、没说方向、没用上的数。回放真模型的录制，不联网。"""

from __future__ import annotations

import pytest

from assist import fea_topo_draft as X
from assist.fea_draft import provider_model
from ingest.llm_extract import RecordedClient

PARTS, SAMPLES = X.load_samples()


def out(**kw):
    return {"amounts": [], "min_wall": None, "keep_depth": None, "making": None, "symmetry": [], "weights": [], "beyond": [], "keep_faces": [], "questions": [], **kw}


def amount(kind, percent, quote):
    return {"kind": kind, "percent": percent, "quote": quote}


def check(o, text, part="block"):
    return X.verify(o, text, PARTS[part])


def test_good_draft_fills_the_panel():
    t = "减重三成，只能从上面铣，最薄 0.8 cm，左右对称"
    r = check(out(amounts=[amount("removed", 30, "减重三成")], min_wall={"value": 0.8, "unit": "cm", "quote": "最薄 0.8 cm"},
                  making={"way": "one_side", "direction": "+z", "quote": "只能从上面铣"}, symmetry=[{"axis": "x", "quote": "左右对称"}]), t)
    assert r["config"] == {"ratios": [70], "symmetry": ["x"], "weights": {}, "min_size": pytest.approx(8), "making": "one+z"}
    assert not r["questions"] and not r["rejected"] and any("+z" in n for n in r["notes"])


@pytest.mark.parametrize("text,want", [("减重一半", [50]), ("留三成五", [35]), ("去掉三分之二", [200 / 3]), ("a third of it", [100 / 3]), ("on behalf of", []),
                                       ("two thirds", [200 / 3]), ("50%、35%", [50, 35])])
def test_amount_words_are_read_by_the_program(text, want):
    assert X.amounts_in(text) == pytest.approx(want)


@pytest.mark.parametrize("change,text,why", [
    ({"amounts": [amount("kept", 30, "减重 30%")]}, "减重 30%", "不是留下"),
    ({"amounts": [amount("removed", 70, "减重 30%")]}, "减重 30%", "不在引用"),
    ({"amounts": [amount("removed", 30, "减重 30 个点")]}, "减重 30%", "不在原话"),
    ({"amounts": [amount("kept", 30, "30%")]}, "体积 30%", "没有说是"),
    ({"amounts": [amount("removed", 98, "减重 98%")]}, "减重 98%", "5 到 95"),
    ({"min_wall": {"value": 80, "unit": "mm", "quote": "最薄 80 mm"}}, "减重 30%，最薄 80 mm", "最薄方向"),
    ({"making": {"way": "one_side", "direction": "+z", "quote": "从前面铣"}}, "从前面铣", "没有说到上面"),
    ({"making": {"way": "uniform", "direction": "y", "quote": "从前面铣"}}, "从前面铣", "这种做法"),
    ({"symmetry": [{"axis": "x", "quote": "上下对称"}]}, "上下对称", "方向对称"),
    ({"weights": [{"case": "cruise", "value": 2, "quote": "权重 2"}]}, "权重 2", "没有这个工况"),
])
def test_wrong_items_are_returned(change, text, why):
    r = check(out(**change), text)
    assert any(why in x["reason"] for x in r["rejected"]), r


def test_missing_direction_and_amount_are_asked_not_guessed():
    r = check(out(making={"way": "one_side", "direction": None, "quote": "单面加工"}), "单面加工，越轻越好")
    assert "making" not in r["config"] and any("哪一侧" in q for q in r["questions"]) and any("多少" in q for q in r["questions"])
    r = check(out(questions=["要减重百分之多少？"]), "3D 打印")
    assert len(r["questions"]) == 1                                  # 留多少只问一次；“3D”的 3 不算没用上的数


def test_what_the_optimizer_cannot_enforce_is_said_and_unused_numbers_are_asked():
    a = [amount("removed", 50, "减重 50%")]
    r = check(out(amounts=a, beyond=["应力不超过 120 MPa"], keep_faces=["φ16 的孔"]), "减重 50%，应力不超过 120 MPa，φ16 的孔别动")
    assert not r["questions"] and len(r["notes"]) == 2 and "管不了" in r["notes"][0] and "选中" in r["notes"][1]
    r = check(out(amounts=a), "减重 50%，应力不超过 120 MPa")
    assert any("120 没有用上" in q for q in r["questions"])


def test_case_names_with_digits_are_not_unused_numbers():
    r = X.verify(out(amounts=[amount("removed", 50, "减重 50%")], weights=[{"case": "lc2", "value": 3, "quote": "lc2 权重 3"}]),
                 "减重 50%，lc2 权重 3", {"size": [10, 10, 10], "cases": ["lc1", "lc2"]})
    assert r["config"]["weights"] == {"lc2": 3} and not r["questions"]


def test_rejected_items_get_one_repair():
    good = out(amounts=[amount("removed", 30, "减重 30%")])

    class Client:
        n = 0

        def complete(self, req):
            self.n += 1
            assert self.n == 1 or "不是留下" in req["user"]
            return {"tool_input": out(amounts=[amount("kept", 30, "减重 30%")]) if self.n == 1 else good}
    r = X.draft("减重 30%", PARTS["block"], Client())
    assert r["repaired"] and r["config"]["ratios"] == [70] and r["first"]["rejected"]


def test_samples_cover_both_languages_and_have_holdouts():
    assert len(SAMPLES) >= 24 and sum(bool(s.get("holdout")) for s in SAMPLES) >= 8
    assert sum(s["statement"].isascii() for s in SAMPLES) >= 6 and len({s["id"] for s in SAMPLES}) == len(SAMPLES)


@pytest.mark.parametrize("provider", ["claude", "deepseek"])
def test_recorded_models_pass(provider):
    """真模型的录制（.github/workflows/fea-draft-eval.yml，part=topo）：逐项错误率单侧 95 % 上界 ≤ 10 %"""
    r = X.evaluate(RecordedClient(X.RECORDINGS_DIR), model=provider_model(provider))
    assert r["passed"], [x for x in r["rows"] if x["errors"]]


def test_goal_is_taken_only_when_no_amount_is_given():
    """只说安全系数 → 找最轻；两样都说 → 按用料算，安全系数写进说明，也不追问（12-30 录制时 Claude 七个样例多问了一句）"""
    part = {"size": [100, 40, 60], "cases": []}
    sf = {"value": 2, "quote": "安全系数 2"}
    r = X.verify({"amounts": [], "safety": sf, "move": {"value": 0.5, "unit": "mm", "quote": "变形不超过 0.5 mm"}, "questions": ["留下多少材料？"]}, "安全系数 2，变形不超过 0.5 mm，越轻越好", part)
    assert r["config"]["safety"] == 2 and r["config"]["move"] == 0.5 and r["questions"] == [] and r["config"]["ratios"] == []
    r = X.verify({"amounts": [{"kind": "removed", "percent": 50, "quote": "减重 50%"}], "safety": sf, "questions": []}, "减重 50%，安全系数 2", part)
    assert r["config"]["ratios"] == [50] and "safety" not in r["config"] and any("安全系数 2" in n for n in r["notes"])
    r = X.verify({"amounts": [{"kind": "removed", "percent": 50, "quote": "减重 50%"}], "questions": ["安全系数有什么要求？"]}, "减重 50%", part)
    assert r["questions"] == []
    r = X.verify({"amounts": [], "safety": {"value": 6, "quote": "最薄 6"}, "questions": []}, "最薄 6 mm", part)
    assert "safety" not in r["config"] and r["rejected"][0]["what"] == "安全系数"
