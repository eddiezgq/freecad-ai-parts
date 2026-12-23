"""AI 几何准备建议（细则-F12 决定 7，fea-geom/1）：程序逐条核对、退回写错的、漏表态的不替 AI 补；评测打分。不联网、不调用真实 LLM"""

from __future__ import annotations

import json

import pytest

from assist import fea_geom as A

SAMPLES = json.loads(A.SAMPLES.read_text(encoding="utf-8"))["samples"]


def _sample(sid):
    return next(s for s in SAMPLES if s["id"] == sid)


def _perfect(s):
    """按标注答对的建议：标注里没写的条目写 false"""
    by = {x["id"]: x for x in s["survey"]["items"]}
    rows = []
    sym = s["answer"].get("symmetry")
    pick = None
    if sym and sym > 1:
        pick = next(x["id"] for x in s["survey"]["items"] if x["kind"] == "symmetry" and bool(x["detail"].get("quarter")) == (sym == 4))
    for k, it in by.items():
        want = s["answer"]["items"].get(k, False)
        if it["kind"] == "symmetry":
            want = k == pick
        r = {"item": k, "apply": bool(want), "reason": "按原话", "effect": "—"}
        if isinstance(want, str):
            r["choice"] = want
        rows.append(r)
    return {"suggestions": rows}


class Seq:
    """依次返回几份工具输入（第二份给“改一次”用）"""

    def __init__(self, *inputs):
        self.inputs = list(inputs)
        self.requests = []

    def complete(self, request):
        self.requests.append(request)
        return {"id": f"fake{len(self.requests)}", "tool_input": self.inputs.pop(0), "simulated": True}


def test_samples_are_enough_and_well_formed():
    """不少于 20 个样例；标注引用的编号都在体检单里；有两套以上几何"""
    assert len(SAMPLES) >= 20 and len({s["geometry"] for s in SAMPLES}) >= 10
    for s in SAMPLES:
        ids = {x["id"] for x in s["survey"]["items"]}
        assert set(s["answer"]["items"]) <= ids, s["id"]


@pytest.mark.parametrize("sid", [s["id"] for s in SAMPLES])
def test_perfect_suggestions_score_zero_errors(sid):
    s = _sample(sid)
    r = A.suggest(s["statement"], s["survey"], A.FakeClient(_perfect(s)))
    assert not r["rejected"] and not r["missed"] and r["repair"] is None, r["rejected"]
    sc = A.score(r, s["survey"], s["answer"])
    assert sc["errors"] == 0 and sc["right"] == sc["expected"], sc


def test_wrong_and_missing_items_are_sent_back_once():
    """编号不存在、采纳挡住的条目、连接没写 choice、漏表态 → 退回，带理由让 AI 改一次；第二次对了就采用"""
    s = _sample("asm-shaft-rotates")
    good = _perfect(s)
    bad = {"suggestions": [{"item": "G99", "apply": True, "reason": "x"},
                           {"item": "G1", "apply": True, "reason": "三个零件"},
                           {"item": "G2", "apply": True, "reason": "粘死"}]}
    c = Seq(bad, good)
    r = A.suggest(s["statement"], s["survey"], c)
    assert len(c.requests) == 2 and "G99" in c.requests[1]["user"] and "没有表态" in c.requests[1]["user"]
    assert {x["item"] for x in r["first"]["rejected"]} >= {"G99", "G2"} and r["first"]["missed"]
    assert not r["rejected"] and A.score(r, s["survey"], s["answer"])["errors"] == 0


def test_blocked_and_conflicting_choices_are_refused():
    """重叠（挡住的）不能采纳；对称切割只能一条，且不能与抽梁同时采纳；依赖的拆装配没采纳时连接不写"""
    s = _sample("overlap")
    r = A.verify({"suggestions": [{"item": "G1", "apply": True, "reason": "x"}]}, s["survey"])
    assert r["rejected"][0]["item"] == "G1" and "回 CAD" in r["rejected"][0]["reason"] and not r["chosen"]
    t = _sample("tube-deflection")
    sym = [x["id"] for x in t["survey"]["items"] if x["kind"] == "symmetry"]
    mem = next(x["id"] for x in t["survey"]["items"] if x["kind"] == "member")
    r = A.verify({"suggestions": [{"item": sym[0], "apply": True, "reason": "x"}, {"item": mem, "apply": True, "reason": "x"}]}, t["survey"])
    assert [x["item"] for x in r["rejected"]] == [sym[0]] and r["chosen"] == {mem: True}
    a = _sample("asm-default")
    r = A.verify({"suggestions": [{"item": "G1", "apply": False, "reason": "x"},
                                  {"item": "G2", "apply": True, "choice": "bonded", "reason": "x"}]}, a["survey"])
    assert r["rejected"][0]["item"] == "G2" and "要先采纳 G1" in r["rejected"][0]["reason"]


def test_score_counts_wrong_choice_missing_and_symmetry_factor():
    s = _sample("asm-shaft-rotates")
    res = {"chosen": {"G1": True, "G2": "bonded", "G3": "bonded", "G4": "bonded"},
           "suggestions": [{"item": k} for k in ("G1", "G2", "G3", "G4")]}
    sc = A.score(res, s["survey"], s["answer"])
    assert sc["wrong"] == ["G4"] and sc["errors"] == 1
    p = _sample("plate-sym-quarter")
    half = next(x["id"] for x in p["survey"]["items"] if x["kind"] == "symmetry" and not x["detail"].get("quarter"))
    sc = A.score({"chosen": {half: True}, "suggestions": [{"item": half}]}, p["survey"], p["answer"])
    assert sc["wrong"] == ["symmetry"]
    sc = A.score({"chosen": {}, "suggestions": []}, s["survey"], s["answer"])
    assert sorted(sc["missing"]) == sorted(s["answer"]["items"]) and sc["errors"] == len(s["answer"]["items"])


def test_default_choice_without_ai():
    """没有 AI 时的缺省勾选：拆装配、贴合面绑定、窄条面合并、小特征去掉；抽中面、抽梁、对称切割不勾"""
    s = _sample("asm-default")
    assert A.default_choice(s["survey"]) == {"G1": True, "G2": "bonded", "G3": "bonded", "G4": "bonded"}
    t = _sample("tube-deflection")
    assert A.default_choice(t["survey"]) == {}
    p = _sample("plate-far-fillets")
    assert A.default_choice(p["survey"]) == {x["id"]: True for x in p["survey"]["items"] if x["kind"] == "small_feature"}


def test_request_is_stable_and_has_only_survey_numbers():
    """请求只含原话与体检单（录制按请求哈希）；英文界面另加一句让 reason / effect 写英文"""
    s = _sample("frame-beam")
    r1 = A.build_request(s["statement"], s["survey"])
    assert r1 == A.build_request(s["statement"], s["survey"]) and r1["prompt_version"] == "fea-geom/1"
    assert "G5 member" in r1["user"] and s["statement"] in r1["user"]
    en = A.build_request(s["statement"], s["survey"], lang="en")
    assert en["system"] != r1["system"] and "英文" in en["system"]


@pytest.mark.parametrize("provider", ["claude", "deepseek"])
def test_recorded_eval_passes(provider):
    """回放 Claude、DeepSeek 的录制（fea-draft-eval.yml part=geom）：错误率单侧 95 % 上界 ≤ 10 %、不漏项；留出批次单列"""
    from assist.fea_draft import provider_model
    from ingest.llm_extract import RecordedClient

    c = RecordedClient(A.RECORDINGS_DIR)
    c.model = provider_model(provider)
    r = A.evaluate(c, model=c.model)
    assert r["passed"], [x for x in r["samples"] if x["errors"]]
    assert r["error_upper_95"] <= 0.10 and r["holdout"]["samples"] >= 10
