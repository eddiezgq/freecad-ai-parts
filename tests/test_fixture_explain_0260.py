"""ADR-0260 S6c 第 2 件：方案说明逐句核对（不联网，假客户端）"""
from assist import fixture_explain as FX


class Fake:
    def __init__(self, answers):
        self.answers, self.requests = list(answers), []

    def complete(self, request):
        self.requests.append(request)
        return {"tool_input": self.answers.pop(0), "provider": "fake", "model": request["model"]}


def _secs(*texts):
    return {"sections": [{"title": t, "text": x} for t, x in zip(FX.SECTIONS, texts, strict=True)]}


GOOD = _secs("用{{scheme}}定位，{{n_support}}个支承托住底面。", "{{n_clamp}}块压板往下压，正对支承。",
             "夹得住的结论是{{label}}：示意切削载荷还能放大到{{s_star}}倍，要求至少{{required}}倍。", "示意值要按真实工艺改。")


def test_sentence_rules():
    import json
    from pathlib import Path
    case = json.loads((Path(FX.ROOT) / "tests/fixtures/before_s24/cases/nist_ftc_06.json").read_text(encoding="utf-8"))
    case["checks"] |= {"夹得住_结论": "示意不通过", "夹得住_s": 1.08}                          # S11 后七例都示意通过，要一个不通过的例子就在副本里设
    fs, lab = FX.facts(case), case["checks"]["夹得住_结论"]
    assert lab == "示意不通过"
    assert FX.check_sentence("能扛 1.1 倍。", fs, lab)[0] == "bad"                         # 自己写数
    assert FX.check_sentence("用{{nope}}个压板。", fs, lab)[0] == "bad"                      # 占位符不在表里
    assert FX.check_sentence("这个方案通过了。", fs, lab)[0] == "bad"                        # 没带“示意”
    assert FX.check_sentence("现在示意夹得住了。", fs, lab)[0] == "bad"                      # 与结论相反
    assert FX.check_sentence("加点后别的项出现了不通过。", fs, lab)[0] == "human"            # 提到但不是下结论
    assert FX.check_sentence("改成两块压板，余量是 1.76 倍。", fs, lab, "两块压板 s* 1.76")[0] == "human"   # 照抄数据原文
    assert FX.check_sentence("结论是{{label}}，还差得远。", fs, lab)[0] == "ok"
    assert FX.check_sentence("按 GB/T 2148 选压板。", fs, lab)[0] == "bad"                  # 编的数字
    assert FX.check_sentence("这样保证不会松。", fs, lab)[0] == "human"
    assert FX.check_sentence("3-2-1 定位，压在 F3 上。", fs, lab)[0] == "ok"                 # 方式名、面号里的数字不算


def test_revise_once_then_accept():
    bad = _secs("用一面两销定位，17个支承。", "压板往下压。", "结论{{label}}。", "要人改示意值。")
    fake = Fake([bad, GOOD])
    r = FX.explain("wqls_l", fake)
    assert r["accepted"] and len(r["rounds"]) == 2 and "第 1 稿被退回" in fake.requests[1]["user"]
    txt = "".join(x["text"] for s in r["sections"] for x in s["sentences"])
    assert "{{" not in txt and "示意通过" in txt


def test_small_part_must_state_the_heavy_load_verdict():
    """ADR-0260 S9：小零件换普通档载荷的结论不说就退回；两种载荷写在一句里要人看"""
    import json
    from pathlib import Path
    case = json.loads((Path(FX.ROOT) / "tests/fixtures/before_s24/cases/wq_takeuplever.json").read_text(encoding="utf-8"))
    fs = FX.facts(case)
    assert fs["heavy_label"]["value"] == "示意不通过" and case["checks"]["夹得住_结论"] == "示意通过" and fs["n_std"]["value"] == 12          # 装过渡板 4 螺钉 2 销，装定位板 4 螺钉 2 销
    assert any("普通档" in b for b in FX.audit(GOOD, case)["bad"])
    ok = json.loads(json.dumps(GOOD))
    ok["sections"][2]["text"] += "换成普通档载荷，结论是{{heavy_label}}，只有{{heavy_s}}倍。"
    assert not FX.audit(ok, case)["bad"]
    assert FX.check_sentence("小件档{{label}}，普通档{{heavy_label}}。", fs, "示意通过")[0] == "human"
