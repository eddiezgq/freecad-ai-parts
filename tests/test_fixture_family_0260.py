"""ADR-0260 S6c：AI 归族选模板——卡片不给答案、程序核对、留一计分（不联网，用假客户端）"""
import json
from pathlib import Path

from assist import fixture_family as FF

ROOT = Path(__file__).resolve().parents[1]


class Fake:
    def __init__(self, answers):
        self.answers, self.requests = list(answers), []

    def complete(self, request):
        self.requests.append(request)
        return {"tool_input": self.answers.pop(0), "provider": "fake", "model": request["model"]}


def test_card_hides_the_answer():
    """卡片里没有零件名、没有装夹码大类结论，最相似零件不含它自己"""
    c = FF.card("wq_lowershaft")
    text = FF._card_text(c)
    assert "lowershaft" not in text and "→" not in text and "轴" not in "".join(c["shape"])
    assert len(c["nearest"]) == FF.NEAREST
    fam = json.loads((ROOT / "examples/fixtures/auto/part_families.json").read_text(encoding="utf-8"))
    i = fam["names"].index("wq_lowershaft")
    assert max(s for j, s in enumerate(fam["similarity"][i]) if j != i) == c["nearest"][0]["similarity"] or \
        abs(max(s for j, s in enumerate(fam["similarity"][i]) if j != i) - c["nearest"][0]["similarity"]) < 1e-3


def test_verify_and_one_revision():
    """模板不在表里、定位方式不可用的退回改一次；改对了记“改后对”，第一次不算对"""
    fake = Fake([{"template": "box-P", "reasons": ["像箱体"]}, {"template": "shaft-V", "reasons": ["两短边相等、长径比大、有外圆"]}])
    r = FF.propose("wq_lowershaft", fake)
    assert r["truth"] == "shaft-V" and not r["first_ok"] and r["final_ok"]
    assert "不在这个零件的可用定位方式里" in r["rounds"][0]["feedback"] and "第 1 轮你选了 box-P" in fake.requests[1]["user"]
    assert FF.verify({"template": "nope"}, FF.card("wq_lowershaft"))[0] is False
    assert FF.verify({"template": "none"}, FF.card("wq_lowershaft"))[0] is True


def test_score_counts():
    rs = [{"first_ok": True, "final_ok": True, "baseline_ok": False}, {"first_ok": False, "final_ok": True, "baseline_ok": True},
          {"part": "x", "error": "网关出错"}]
    assert FF.score(rs) == {"parts": 3, "ai_first": 1, "ai_after_revision": 2, "baseline": 1}
