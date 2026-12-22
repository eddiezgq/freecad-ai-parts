"""ADR-0260 S6c 第 3 件：补件建议的核对（不联网）"""
from assist import fixture_supply as S


class Fake:
    def __init__(self, answers):
        self.answers = list(answers)

    def complete(self, request):
        return {"tool_input": self.answers.pop(0), "provider": "fake", "model": request["model"]}


OPTS = [{"id": "catalog:02040", "kind": "rest_pad", "text": "x"}, {"id": "family:riser_block_grid", "kind": "support_block", "text": "x"},
        {"id": "find:side_clamp", "kind": "side_clamp", "text": "x"}]
GAP = {"gap": "支承高度叠不出来", "count": 10, "family": "支承块", "suggestion": "补", "examples": ["L1.1：叠不到 10 mm"]}


def test_verify_rules():
    assert S.verify({"choices": ["family:riser_block_grid"], "reasons": ["r"], "what_to_add": "补 10 mm 高的"}, GAP, OPTS) == []
    assert "不在表里" in S.verify({"choices": ["catalog:99999"], "reasons": ["r"], "what_to_add": ""}, GAP, OPTS)[0]
    assert "对不上" in S.verify({"choices": ["find:side_clamp"], "reasons": ["r"], "what_to_add": ""}, GAP, OPTS)[0]
    assert "没有的数" in S.verify({"choices": ["catalog:02040"], "reasons": ["r"], "what_to_add": "补 02041 型 25 mm"}, GAP, OPTS)[0]


def test_revise_once():
    r = S.propose(GAP, Fake([{"choices": ["find:side_clamp"], "reasons": ["r"], "what_to_add": ""},
                             {"choices": ["catalog:02040", "family:riser_block_grid"], "reasons": ["r"], "what_to_add": "叠到 10 mm"}]), OPTS)
    assert r["accepted"] and len(r["rounds"]) == 2 and r["advice"]["choices"] == ["catalog:02040", "family:riser_block_grid"]


def test_options_from_library():
    ids = [o["id"] for o in S.options()]
    assert "catalog:02040" in ids and "family:clamp_strap_heel" in ids and "find:side_clamp" in ids
