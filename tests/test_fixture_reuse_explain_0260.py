"""AI 讲旧方案怎么改的：逐句核对（ADR-0260 S15d）"""

import pytest

from assist import fixture_explain as FX
from assist import fixture_reuse_explain as RX


@pytest.fixture(scope="module")
def data():
    return {v["id"]: v for v in RX.rows()}, {r["id"]: r for r in map(FX._read, RX.SCHEMES.glob("*.json"))}


def put(*texts):
    return {"sections": [{"title": t, "text": x} for t, x in zip(RX.SECTIONS, texts, strict=True)]}


GOOD = ("用的是 {{old}} 的方案。", "先试了{{t1_stage}}，{{t1_label}}，再试{{t2_stage}}，{{t2_label}}，最后{{stage}}，压板共 {{clamps}} 块，底板{{plate}}。",
        "改完{{label}}，能放大到 {{s_star}} 倍。")


def sample(**kw):
    """固定样例（S15 时 FTC-09 放大件的一行），不随 reuse.json 变"""
    return {"id": "nist_ftc_09-up", "from": "nist_ftc_09", "change": "整体放大 1.1 倍", "similarity": 1.0, "reuse": {"ok": True, "stage": "加到 5 块压板", "seconds": 53.0, "tries": [
        {"stage": "照旧位置", "assembled": True, "label": "示意不通过", "s": 3.92, "clamps": 4}, {"stage": "照旧搭法", "assembled": True, "label": "示意不通过", "s": 3.92, "clamps": 4},
        {"stage": "加到 5 块压板", "assembled": True, "label": "示意通过", "s": 8.36, "clamps": 5}],
        "parts": {"plate_same": True, "plate_redrill": False, "same": 0, "resized": 5, "new": 1, "dropped": 0}}, **kw}


def test_facts_exist_for_every_adapted_variant(data):
    rows, old = data
    assert len(rows) == 14
    for v in rows.values():
        fs = RX.facts(v, old[v["from"]])
        assert fs["label"]["value"] == "示意通过" and fs["s_star"]["value"] >= fs["required"]["value"]
        assert ("t1_stage" in fs) == (len(v["reuse"]["tries"]) > 1)


def test_good_text_passes_and_is_filled(data):
    old = data[1]
    v = sample()
    a = RX.audit(put(*GOOD), v, old["nist_ftc_09"])
    assert a["bad"] == [] and "NIST FTC-09" in a["sections"][0]["sentences"][0]["text"] and "8.36 倍" in a["sections"][2]["sentences"][0]["text"]


@pytest.mark.parametrize("bad, why", [
    ("用的是 {{old}} 的方案，加了 1 块压板。", "数字"), ("用的是 {{old}} 的方案，{{nothing}}。", "不在事实表"),
    ("用的是 {{old}} 的方案，一次就成。", "一次就成"), ("用的是 {{old}} 的方案，方案夹得住。", "示意"),
    ("用的是 {{old}} 的方案，压板从四块加到五块。", "中文数字"), ("用的是 {{old}} 的方案，底板换了。", "底板"),
    ("用的是 {{old}} 的方案，经过实际切削验证。", "没有依据"), ("用的是 {{old}} 的方案，第一档就成了。", "一次就成"),
    ("用的是 {{old}} 的方案，能放大到 {{required}} 倍。", "要求的倍数"), ("用的是 {{old}} 的方案，压板用 {{old_clamps}} 块。", "旧方案的块数"),
    ("用的是 {{old}} 的方案，载荷能放大 {{similarity}} 倍。", "不是倍数"), ("用的是 {{old}} 的方案，改完以后{{t1_label}}。", "最后的结果"),
    ("虽然先前{{t1_label}}，现在这套夹具夹得住。", "示意")])
def test_bad_sentences_are_sent_back(data, bad, why):
    old = data[1]
    a = RX.audit(put(bad, *GOOD[1:]), sample(), old["nist_ftc_09"])
    assert any(why in x for x in a["bad"])


def test_saving_time_needs_a_comparison(data):
    old = data[1]
    v = sample(scratch={"seconds": 374.0, "label": "示意通过", "s": 14.8})
    v["reuse"]["tries"] = v["reuse"]["tries"][-1:]
    text = ("用的是 {{old}} 的方案，这样更快，从头搜的用时是它的 {{faster}} 倍。", GOOD[1].replace("先试了{{t1_stage}}，{{t1_label}}，再试{{t2_stage}}，{{t2_label}}，", ""), GOOD[2])
    assert RX.audit(put(*text), v, old["nist_ftc_09"])["bad"] == []
    assert any("省时间" in x for x in RX.audit(put(*text), {k: x for k, x in v.items() if k != "scratch"}, old["nist_ftc_09"])["bad"])


def test_failed_steps_must_be_told(data):
    old = data[1]
    a = RX.audit(put(GOOD[0], "加了压板。", GOOD[2]), sample(), old["nist_ftc_09"])
    assert sum("没成的这一档" in x for x in a["bad"]) == 2


def test_guarantee_next_to_an_early_result_is_flagged(data):
    v = sample()
    assert RX.check("先前{{t1_label}}，保证绝对安全。", v, RX.facts(v, data[1]["nist_ftc_09"]))[0] == "human"


def test_plate_text_tells_a_redrilled_plate(data):
    rows, old = data
    say = lambda i: RX.facts(rows[i], old[rows[i]["from"]])["plate"]["value"]
    assert "重新打" in say("nist_ftc_06-up") and "换了" in say("wqls_l-long") and "接着用" in say("nist_ftc_09-up")


def test_template_families_are_not_told_as_edits_of_the_old_scheme(data):
    v = data[0]["nist_ftc_11-up"]
    fs = RX.facts(v, data[1]["nist_ftc_11"])
    assert "faster" not in fs and RX.check("直接拿 {{old}} 的旧方案来改。", v, fs)[0] == "bad"
    assert RX.check("看 {{old}} 就知道该用哪个模板。", v, fs)[0] == "ok"


def test_two_redrafts_then_given_up(data):
    assert len(data[0]) == 14

    calls = []

    class Client:
        def complete(self, req):
            calls.append(req["user"])
            return {"tool_input": put("保准 3 倍。", *GOOD[1:])}
    r = RX.explain(sample(), Client())
    assert not r["accepted"] and r["sections"] is None and len(calls) == 3 and "被退回" in calls[1]


def test_from_old_to_new_count_is_clear_enough(data):
    v = sample()
    assert RX.check("压板由 {{old_clamps}} 块变成 {{clamps}} 块。", v, RX.facts(v, data[1]["nist_ftc_09"]))[0] == "ok"
    assert RX.check("由于零件变大，要用 {{old_clamps}} 块压板。", v, RX.facts(v, data[1]["nist_ftc_09"]))[0] == "bad"


def test_many_failed_tries_are_grouped():
    """十几档没成的按哪一遍、哪种底板归并，报试了几次和最好的一次"""
    mk = lambda s, x: {"stage": s, "assembled": x is not None, "label": "示意不通过", **({"s": x} if x is not None else {})}
    got = RX.failed([mk("照旧位置", 2.1), mk("照旧搭法", 2.3), mk("换按零件开孔的底板，2 块压板", 0.3), mk("放开压板规格，照旧位置", None), mk("定做压板，照旧位置", 4.0)])
    assert [(g["stage"], g["n"], (g["best"] or {}).get("s")) for g in got] == [
        ("只用旧方案已有的压板规格", 2, 2.3), ("只用旧方案已有的压板规格，放在按零件开孔的专用底板上", 1, 0.3), ("在整个压板系列里挑", 1, None)]


def test_recorded_explanations_all_pass_the_check(data):
    from ingest.llm_extract import RecordedClient

    got = [RX.explain(v, RecordedClient(RX.RECORDINGS_DIR)) for v in data[0].values()]
    assert [r["id"] for r in got if not r["accepted"]] == []


def test_a_malformed_answer_is_asked_once_more():
    class Client:
        def __init__(self, *errs):
            self.errs, self.asked = list(errs), 0

        def complete(self, req):
            self.asked += 1
            if self.errs:
                raise RuntimeError(self.errs.pop(0))
            return {"ok": True}
    c = Client("模型没有按要求调用一次工具；可重试")
    assert RX._ask(c, {}) == {"ok": True} and c.asked == 2
    for errs, asked in ((("密钥不对",), 1), (("；可重试", "；可重试"), 2)):
        c = Client(*errs)
        with pytest.raises(RuntimeError):
            RX._ask(c, {})
        assert c.asked == asked
