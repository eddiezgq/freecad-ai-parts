"""AI 讲旧方案怎么改的：逐句核对（ADR-0260 S15d）"""

import pytest

from assist import fixture_explain as FX
from assist import fixture_reuse_explain as RX


@pytest.fixture(scope="module")
def data():
    return {v["id"]: v for v in RX.rows()}, {r["id"]: r for r in map(FX._read, RX.SCHEMES.glob("*.json"))}


def put(*texts):
    return {"sections": [{"title": t, "text": x} for t, x in zip(RX.SECTIONS, texts, strict=True)]}


GOOD = ("用的是 {{old}} 的方案。", "先试了{{t1_stage}}，{{t1_label}}，最后{{stage}}，压板共 {{clamps}} 块。", "改完{{label}}，能放大到 {{s_star}} 倍。")


def test_facts_exist_for_every_adapted_variant(data):
    rows, old = data
    assert len(rows) == 14
    for v in rows.values():
        fs = RX.facts(v, old[v["from"]])
        assert fs["label"]["value"] == "示意通过" and fs["s_star"]["value"] >= fs["required"]["value"]
        assert ("t1_stage" in fs) == (len(v["reuse"]["tries"]) > 1)


def test_good_text_passes_and_is_filled(data):
    rows, old = data
    v = rows["nist_ftc_09-up"]
    a = RX.audit(put(*GOOD), v, old["nist_ftc_09"])
    assert a["bad"] == [] and "NIST FTC-09" in a["sections"][0]["sentences"][0]["text"] and "8.36 倍" in a["sections"][2]["sentences"][0]["text"]


@pytest.mark.parametrize("bad, why", [
    ("用的是 {{old}} 的方案，加了 1 块压板。", "数字"), ("用的是 {{old}} 的方案，{{nothing}}。", "不在事实表"),
    ("用的是 {{old}} 的方案，一次就成。", "一次就成"), ("用的是 {{old}} 的方案，方案夹得住。", "示意")])
def test_bad_sentences_are_sent_back(data, bad, why):
    rows, old = data
    a = RX.audit(put(bad, *GOOD[1:]), rows["nist_ftc_09-up"], old["nist_ftc_09"])
    assert any(why in x for x in a["bad"])


def test_saving_time_needs_a_comparison(data):
    rows, old = data
    v = rows["nist_ftc_09-long"]
    text = ("用的是 {{old}} 的方案，这样更快，从头搜的用时是它的 {{faster}} 倍。", GOOD[1].replace("先试了{{t1_stage}}，{{t1_label}}，", ""), GOOD[2])
    assert RX.audit(put(*text), v, old["nist_ftc_09"])["bad"] == []
    assert any("省时间" in x for x in RX.audit(put(*text), {k: x for k, x in v.items() if k != "scratch"}, old["nist_ftc_09"])["bad"])


def test_failed_steps_must_be_told(data):
    rows, old = data
    a = RX.audit(put(GOOD[0], "加了压板。", GOOD[2]), rows["nist_ftc_09-up"], old["nist_ftc_09"])
    assert any("先试过哪一档" in x for x in a["bad"])


def test_one_redraft_then_given_up(data):
    rows, _ = data

    calls = []

    class Client:
        def complete(self, req):
            calls.append(req["user"])
            return {"tool_input": put("保准 3 倍。", *GOOD[1:])}
    r = RX.explain(rows["nist_ftc_09-up"], Client())
    assert not r["accepted"] and r["sections"] is None and len(calls) == 2 and "被退回" in calls[1]


def test_recorded_explanations_all_pass_the_check(data):
    from ingest.llm_extract import RecordedClient

    got = [RX.explain(v, RecordedClient(RX.RECORDINGS_DIR)) for v in data[0].values()]
    assert [r["id"] for r in got if not r["accepted"]] == []
