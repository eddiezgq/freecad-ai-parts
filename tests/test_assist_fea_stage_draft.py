"""一句话排加载顺序（细则-F24 PR ③）：程序核对——编的数、力换成系数、反向、没用上的数。回放真模型的录制，不联网。"""

from __future__ import annotations

import pytest

from assist import fea_stage_draft as X
from assist.fea_draft import provider_model
from ingest.llm_extract import RecordedClient

MODELS, SAMPLES = X.load_samples()


def load(case, how="full", value=None, unit=None, reverse=False, quote=None):
    return {"case": case, "how": how, "value": value, "unit": unit, "reverse": reverse, "quote": quote}


def stage(quote, *loads, d=None):
    return {"name": quote[:10], "quote": quote, "loads": [{**x, "quote": x["quote"] or quote} for x in loads], "displacement": d}


def check(text, *stages, model="slab", questions=()):
    return X.verify({"stages": list(stages), "questions": list(questions)}, text, MODELS[model])


def test_forces_become_factors_and_stay_on():
    r = check("先压紧，再加 3 千牛横推", stage("先压紧", load("press")), stage("再加 3 千牛横推", load("press", quote="先压紧"), load("push", "force", 3, "千牛")))
    assert r["stages"] == [{"id": "p1", "name": "先压紧", "factors": {"press": 1.0}}, {"id": "p2", "name": "再加 3 千牛横推", "factors": {"press": 1.0, "push": 1.25}}]
    assert not r["questions"] and not r["rejected"] and not r["notes"]


@pytest.mark.parametrize("text,want", [("推到 1.5 倍", [1.5]), ("推 30%", [0.3]), ("减到一半", [0.5]), ("加到八成", [0.8]), ("150 percent", [1.5]), ("on behalf of", []), ("三分之二", [2 / 3])])
def test_factor_words_are_read_by_the_program(text, want):
    assert [b for _a, b in X.factors_in(text)] == pytest.approx(want)


@pytest.mark.parametrize("bad,why", [
    (load("heat"), "没有工况"), (load("push", "times", 2), "不在引用"), (load("push", "force", 3, "千牛"), "不在引用"), (load("push", reverse=True), "没有说反方向"),
    (load("push", quote="横向推"), "不在原话"), (load("push", "times", None), "没有数值")])
def test_wrong_items_reject_the_whole_order(bad, why):
    """顺序里错一步就不是原来的意思：整份不填，不留半份"""
    r = check("先压紧，再推", stage("先压紧", load("press")), stage("再推", bad))
    assert r["stages"] == [] and why in r["rejected"][0]["reason"]


def test_displacement_only_when_the_model_has_one():
    a = stage("先夹紧", load("clamp"), d={"how": "none", "value": None, "reverse": False, "quote": "先夹紧"})
    b = stage("推一半", load("clamp", quote="先夹紧"), d={"how": "times", "value": 0.5, "reverse": False, "quote": "推一半"})
    r = check("先夹紧，推一半", a, b, model="moved")
    assert [s["displacement_factor"] for s in r["stages"]] == [0, 0.5]
    assert "displacement_factor" not in check("先压紧，再推", stage("先压紧", load("press")), stage("再推", load("push")))["stages"][0]


def test_one_stage_and_unused_numbers_are_asked():
    assert "只有一步" in check("压紧", stage("压紧", load("press")))["questions"][0]
    r = check("第 1 步压紧，第 2 步推，80 度", stage("第 1 步压紧", load("press")), stage("第 2 步推", load("press", quote="压紧"), load("push")))
    assert r["questions"] == ["原话里的 80 没有用上，是指什么？"] and r["stages"] == []       # 缺着东西的顺序不填


def test_rejected_items_get_one_repair():
    good = {"stages": [stage("先压紧", load("press")), stage("再推", load("press", quote="先压紧"), load("push"))], "questions": []}

    class Client:
        n = 0

        def complete(self, req):
            self.n += 1
            assert self.n == 1 or "没有工况" in req["user"]
            return {"tool_input": good if self.n > 1 else {"stages": [good["stages"][0], stage("再推", load("shove"))], "questions": []}}
    r = X.draft("先压紧，再推", MODELS["slab"], Client())
    assert r["repaired"] and len(r["stages"]) == 2 and r["first"]["rejected"]


def test_extra_closing_bracket_is_not_an_error():
    """DeepSeek 在完整的 JSON 后面多写一个右括号，整份答案被丢掉（12-31 第一次录制 4 条全错）；缺括号、后面还有别的内容照旧算不合法"""
    from llm_gateway import from_openai

    def read(raw):
        return from_openai({"choices": [{"message": {"tool_calls": [{"id": "t", "function": {"name": "f", "arguments": raw}}]}}]})["content"][0]
    assert read('{"a": [1]}}')["input"] == {"a": [1]} and "invalid_json" not in read('{"a": [1]}}')
    for raw in ('{"a": [1]', '{"a": 1} {"b": 2}', '{"a": 1} }x'):
        assert read(raw)["input"] == {} and read(raw)["invalid_json"]


def test_repeated_stage_is_dropped_or_blocks_when_something_is_missing():
    a, b, hold = stage("先压紧", load("press")), stage("再推", load("press", quote="先压紧"), load("push")), stage("保持", load("press", quote="先压紧"))
    r = check("先压紧，保持，再推", a, hold, b)
    assert len(r["stages"]) == 2 and "没有单列" in r["notes"][0] and not r["questions"]
    r = check("先压紧，保持，再推", a, hold, b, questions=["加热对应哪个工况？"])
    assert r["stages"] == [] and r["questions"] == ["加热对应哪个工况？"]


@pytest.mark.parametrize("text,value,want", [("推到三分之二", 2, 2 / 3), ("push it halfway", 0.5, 0.5), ("推到八成", 80, 0.8), ("推到 80%", 0.8, 0.8), ("推到 1.5 倍", 2, None)])
def test_word_fractions_are_read_from_the_sentence(text, value, want):
    r = check("先压紧，" + text, stage("先压紧", load("press")), stage(text, load("press", quote="先压紧"), load("push", "times", value)))
    assert (r["stages"][1]["factors"]["push"] == pytest.approx(want, abs=1e-6)) if want else (not r["stages"] and r["rejected"])


def test_samples_cover_both_languages_and_have_holdouts():
    assert len(SAMPLES) >= 28 and sum(bool(s.get("holdout")) for s in SAMPLES) >= 8 and sum(s["statement"].isascii() for s in SAMPLES) >= 7


@pytest.mark.parametrize("provider", ["claude", "deepseek"])
def test_recorded_models_pass(provider):
    """真模型的录制（.github/workflows/fea-draft-eval.yml，part=stages）：逐项错误率单侧 95 % 上界 ≤ 10 %"""
    r = X.evaluate(RecordedClient(X.RECORDINGS_DIR), model=provider_model(provider))
    assert r["passed"], [x for x in r["rows"] if x["errors"]]
