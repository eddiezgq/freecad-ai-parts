"""一句话排载荷谱（细则-F25 PR ④）：读数、折算、嵌套相乘、该问的。回放真模型的录制，不联网。"""

from __future__ import annotations

import math

import pytest

from assist import fea_fatigue_draft as X
from assist.fea_draft import provider_model
from ingest.llm_extract import RecordedClient

MODELS, SAMPLES = X.load_samples()


def lv(how, value=None, quote="满载", unit=None):
    return {"how": how, "value": value, "unit": unit, "quote": quote}


def block(quote, top, low, value, per, cq=None, every=1, of=None, case="work", name=None):
    return {"name": name or quote[:8], "quote": quote, "case": case, "max": top, "min": low,
            "count": {"value": value, "per": per, "every": every, "of": of, "quote": cq or quote}}


def check(text, *blocks, life=None, work=None, model="bracket", questions=()):
    w = {"hours_per_day": None, "days_per_week": None, "days_per_year": None, **(work or {})}
    return X.verify({"blocks": list(blocks), "life": life, "work": w, "questions": [q if isinstance(q, dict) else {"about": "other", "text": q} for q in questions]}, text, MODELS[model])


TEXT = "每天启停 20 次，每次过载两下到 1.5 倍，要用 10 年"
A = block("每天启停 20 次", lv("full", quote="启停"), lv("none", quote="启停"), 20, "day", name="启停")
B = block("每次过载两下到 1.5 倍", lv("times", 1.5, "过载两下到 1.5 倍"), lv("unstated", quote=""), 2, "each", of=1, name="过载")
LIFE = {"value": 10, "unit": "year", "quote": "要用 10 年"}


@pytest.mark.parametrize("text,want", [("100 万次", 1e6), ("二十次", 20), ("两百五十", 250), ("1,000,000 times", 1e6), ("2×10^6", 2e6), ("twice a day", 2), ("一万二千次", 12000),
                                       ("三千万", 3e7), ("2.5 million", 2.5e6), ("十年", 10), ("一百零五", 105)])
def test_numbers_are_read_by_the_program(text, want):
    assert [b for _a, b in X.numbers_in(text)] == pytest.approx([want])


def test_nested_counts_are_multiplied_by_the_program():
    r = check(TEXT, A, B, life=LIFE)
    assert r["blocks"] == [{"case": "work", "name": "启停", "max": 1.0, "min": 0.0, "cycles": 20.0}, {"case": "work", "name": "过载", "max": 1.5, "min": 0.0, "cycles": 40.0}]
    assert (r["unit"], r["repeats"]) == ("day", 3650) and not r["questions"]
    assert any("没说最小" in n for n in r["notes"]) and any("365 天" in n for n in r["notes"]) and any("跟着它乘" in n for n in r["notes"])


def test_rare_events_lengthen_the_repeat():
    """一遍取到每一级都不少于 1 次：每天 10 次 + 每月 1 次 → 一遍是一个月；每两天一次 → 一周"""
    a = block("每天启停 10 次", lv("full", quote="启停"), lv("none", quote="启停"), 10, "day")
    b = block("每月一次 2 倍冲击", lv("times", 2, "2 倍冲击"), lv("unstated"), 1, "month")
    r = check("每天启停 10 次，每月一次 2 倍冲击，要用 15 年", a, b, life={"value": 15, "unit": "year", "quote": "用 15 年"})
    assert (r["unit"], r["repeats"]) == ("month", 180) and r["blocks"][0]["cycles"] == pytest.approx(10 * 365 / 12) and r["blocks"][1]["cycles"] == 1
    c = block("每两天满载一次", lv("full"), lv("unstated"), 1, "day", every=2)
    r = check("每两天满载一次，用 20 年", c, life={"value": 20, "unit": "year", "quote": "用 20 年"})
    assert r["unit"] == "week" and r["blocks"][0]["cycles"] * r["repeats"] == pytest.approx(3650)


def test_working_calendar():
    a = block("每分钟 12 次", lv("full", quote="每分钟 12 次"), lv("unstated"), 12, "minute")
    t = "每分钟 12 次，两班，每班 8 小时，每周 5 天，用 3 年"
    w = {"hours_per_shift": {"value": 8, "quote": "每班 8 小时"}, "shifts_per_day": {"value": 2, "quote": "两班"}, "days_per_week": {"value": 5, "quote": "每周 5 天"}}
    y = {"value": 3, "unit": "year", "quote": "用 3 年"}
    r = check(t, a, life=y, work=w)
    assert r["blocks"][0]["cycles"] == 12 * 60 * 16 and r["repeats"] == 780
    assert check(t, a, life=y)["questions"][0] == "每天工作几个小时？"


def test_counts_per_shift():
    """“每班 6 次”（第一次录制里Claude 说没地方写）：乘每天几班；没说几班就问"""
    a = block("每班换模 6 次", lv("full", quote="换模"), lv("unstated"), 6, "shift")
    y = {"value": 10, "unit": "year", "quote": "用 10 年"}
    r = check("每班换模 6 次，一天两班，用 10 年", a, life=y, work={"shifts_per_day": {"value": 2, "quote": "一天两班"}})
    assert r["blocks"][0]["cycles"] == 12 and r["repeats"] == 3650
    assert check("每班换模 6 次，用 10 年", a, life=y)["questions"] == ["每天几班？"]


def test_once_for_each_needs_no_number():
    """“每次启动都超载 20%”：一次对一次，原话不会写“1 次”（DeepSeek 第一次录制踩过）"""
    t = "每天启停 20 次，每次启动超载 20%，要用 10 年"
    b = block("每次启动超载 20%", lv("plus", 20, "超载 20%"), lv("unstated"), 1, "each", of=1, name="启动")
    r = check(t, A, b, life=LIFE)
    assert (r["blocks"][1]["max"], r["blocks"][1]["cycles"]) == (1.2, 20)


def test_hundred_percent_is_full_load():
    """“20% 到 100%”按满载读，100 不算没用上的数（2027-01-01 第一次录制踩过）"""
    t = "2 million cycles between 20% and 100% load in total"
    a = block(t, lv("full", quote="100% load"), lv("times", 20, "20%"), 2e6, "total", "2 million cycles")
    r = check(t, a, model="bracket_en")
    assert r["blocks"][0]["min"] == 0.2 and not r["questions"]


def test_total_counts_need_no_life():
    a = block("100 万次满载", lv("full"), lv("unstated"), 1e6, "total")
    r = check("一共 100 万次满载", a)
    assert (r["unit"], r["repeats"], r["blocks"][0]["cycles"]) == ("life", 1.0, 1e6)
    b = block("每天 2 次 1.2 倍", lv("times", 1.2, "1.2 倍"), lv("unstated"), 2, "day")
    assert not check("一共 100 万次满载，每天 2 次 1.2 倍", a, b)["blocks"]


def test_swing_and_reversal():
    life = {"value": 2, "unit": "year", "quote": "用 2 年"}
    a = block("满载上下波动 10%，每天 30 次", lv("plus", 10, "上下波动 10%"), lv("minus", 10, "上下波动 10%"), 30, "day", "每天 30 次")
    r = check("满载上下波动 10%，每天 30 次，用 2 年", a, life=life)
    assert (r["blocks"][0]["max"], r["blocks"][0]["min"]) == pytest.approx((1.1, 0.9))
    c = block("正反转每天 30 次", lv("full", quote="正反转"), lv("opposite", quote="正反转"), 30, "day", "每天 30 次")
    assert check("正反转每天 30 次，用 2 年", c, life=life)["blocks"][0]["min"] == -1
    d = block("满载每天 30 次", lv("full"), lv("opposite"), 30, "day", "每天 30 次")
    assert "没有说反方向" in check("满载每天 30 次，用 2 年", d, life=life)["rejected"][0]["reason"]


@pytest.mark.parametrize("change,why", [({"case": "heat"}, "没有工况"), ({"count": {"value": 30, "per": "day", "every": 1, "of": None, "quote": "每天启停 20 次"}}, "不在引用"),
                                        ({"count": {"value": 20, "per": "week", "every": 1, "of": None, "quote": "每天启停 20 次"}}, "按什么计"),
                                        ({"count": {"value": 2, "per": "each", "every": 1, "of": 1, "quote": "每次过载两下到 1.5 倍"}}, "哪一级"),
                                        ({"max": lv("times", 2, "1.5 倍")}, "不在引用"), ({"quote": "每天开机"}, "不在原话")])
def test_wrong_items_reject_the_whole_table(change, why):
    r = check(TEXT, {**A, **change}, B, life=LIFE)
    assert r["blocks"] == [] and r["repeats"] is None and why in r["rejected"][0]["reason"]


def test_missing_things_are_asked():
    assert "用多久" in check("每天启停 20 次", A)["questions"][0]
    r = check(TEXT + "，工作温度 150 度", A, B, life=LIFE)
    assert "150" in r["questions"][0] and r["blocks"] == []
    assert check(TEXT, A, B, life=LIFE, questions=["过载是多大？"])["blocks"] == []
    assert check("", life=None)["questions"]


def test_only_real_gaps_block_the_table():
    """只是请人确认、问最小值、问日历的，变成提醒，不挡住填表（DeepSeek 第二次录制 11 句这样被挡）；真缺的程序自己查出来"""
    ask = [{"about": a, "text": f"{a}?"} for a in ("min", "calendar", "confirm", "life", "hours", "shifts")]
    r = check(TEXT, A, B, life=LIFE, questions=ask)
    assert len(r["blocks"]) == 2 and not r["questions"] and sum(n.startswith("AI 提醒") for n in r["notes"]) == 3
    assert "用多久" in check("每天启停 20 次", A, questions=ask)["questions"][0]
    for a in ("count", "load", "other"):
        assert check(TEXT, A, B, life=LIFE, questions=[{"about": a, "text": "缺"}])["blocks"] == []


def test_samples():
    assert len(SAMPLES) >= 30 and sum(bool(s.get("holdout")) for s in SAMPLES) >= 10 and sum(s["statement"].isascii() for s in SAMPLES) >= 10
    for s in SAMPLES:
        assert s["answer"].get("blocks") or s["answer"].get("ask"), s["id"]
        assert all(math.isfinite(b["total"]) and b["max"] > b["min"] for b in s["answer"].get("blocks") or [])


@pytest.mark.parametrize("provider", ["claude", "deepseek"])
def test_recorded_models_pass(provider):
    """真模型的录制（.github/workflows/fea-draft-eval.yml，part=fatigue）：逐项错误率单侧 95 % 上界 ≤ 10 %"""
    r = X.evaluate(RecordedClient(X.RECORDINGS_DIR), model=provider_model(provider))
    assert r["passed"], [x for x in r["rows"] if x["errors"]]
