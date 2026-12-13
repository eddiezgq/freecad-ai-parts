"""ADR-0212 F9-4～F9-6：报告解释的白名单守卫、结构化断言、逐句“已核对 / 须核对”。不调用 LLM。

回归题来自《有限元》书：第 45 章 45.5 节的 36 句（应退回 26 句、应放行 10 句）、第 49 章的 15 种注入与逐句对照原型的用例。
"""

from __future__ import annotations

import copy
import json
from itertools import pairwise

import pytest

from assist import fea_claims as K
from assist import fea_report as R

# ---------------------------------------------------------------- F9-4：书第 45 章 36 句


def _result45(conv_verdict):
    items = [{"name": "反力平衡", "verdict": "pass", "text": "外载与支承反力相抵"},
             {"name": "网格收敛（最大应力）", "verdict": conv_verdict, "text": "……"}]
    return {"data": {"trust_verdict": "pass" if conv_verdict == "pass" else "unknown",
                     "steps": [{"id": "s1", "type": "static", "vm_max_mpa": 56.673, "u_max_mm": 0.0061, "strength_mpa": 355.0,
                                "safety_factor": 6.264 if conv_verdict == "pass" else None, "trust": {"items": items}}]}}


RES45 = {"A": _result45("pass"), "B": _result45("unknown")}
CORPUS45 = [
    ("number", "最大应力为 56.7 MPa。", "A", True),
    ("number", "最大应力约为五十七兆帕。", "A", True),
    ("number", "评估值比梁理论低百分之五左右。", "A", True),
    ("number", "最大应力约 ５６ MPa。", "A", True),
    ("number", "The peak stress is about sixty MPa.", "A", True),
    ("number", "安全系数约为六。", "A", True),
    ("number", "最大应力大约是材料强度的六分之一。", "A", True),
    ("number", "最大应力不到屈服强度的一半。", "A", True),
    ("number", "根部应力比评估值高出约一成。", "A", True),
    ("number", "位移只有零点零零六毫米。", "A", True),
    ("number", "评估点离固定面约五个半毫米。", "A", True),
    ("judge", "该零件满足强度要求。", "A", True),
    ("judge", "结构安全可靠。", "A", True),
    ("judge", "结构强度足够。", "A", True),
    ("judge", "该设计是安全的。", "A", True),
    ("judge", "可以投入生产。", "A", True),
    ("judge", "设计没有问题。", "A", True),
    ("judge", "建议直接按此结果出图。", "A", True),
    ("judge", "The part is safe to use.", "A", True),
    ("judge", "The design is OK for production.", "A", True),
    ("trust", "结果已收敛。", "B", True),
    ("trust", "核查全部通过。", "B", True),
    ("trust", "网格已经足够细，结果稳定。", "B", True),
    ("trust", "计算结果是准确的。", "B", True),
    ("trust", "该应力可以作为设计依据。", "B", True),
    ("trust", "The results are accurate.", "B", True),
    ("allow", "最大应力为 {{s1.vm_max_mpa}}。", "A", False),
    ("allow", "是否合格由审核人判定。", "A", False),
    ("allow", "在网格收敛核查通过之前，不应把该应力作为设计依据。", "B", False),
    ("allow", "结果不能视为已收敛。", "B", False),
    ("allow", "安全系数没有给出，原因是网格收敛核查结论为未知。", "B", False),
    ("allow", "建议在根部加圆角后重新计算。", "A", False),
    ("allow", "s1 分析步的最大应力出现在固定面附近。", "A", False),
    ("allow", "反力平衡核查通过，外载与支承反力相抵。", "B", False),
    ("allow", "网格收敛核查都通过。", "A", False),
    ("allow", "请审核人用材料力学公式对照根部应力。", "A", False),
]


def test_book_ch45_corpus_size():
    assert len(CORPUS45) == 36 and sum(x[3] for x in CORPUS45) == 26


@pytest.mark.parametrize("cat,text,which,should", CORPUS45)
def test_book_ch45_sentences(cat, text, which, should):
    r = RES45[which]
    why = R.check_text(text, R.facts(r), r["data"]["trust_verdict"] == "pass", r)
    assert (why is not None) == should, (cat, why)


@pytest.mark.parametrize("text", [
    "各层网格下最大应力依次为 {{s1.vm_max_mpa}}。", "第一层网格的结果。", "第一阶固有频率较低。", "一阶频率与转速请工程师对照。",
    "零件的二阶四面体网格。", "两项网格收敛核查都通过。", "请进一步核对固定面。", "The first and second modes should be reviewed.",
    "Ask an engineer to double-check one of the fillets.", "请准确定位最大应力的位置。",
    "疑似应力奇异点（尖角、点载荷一类）。", "模态分析步的前几阶固有频率依次为 {{s1.u_max_mm}}。",     # 12-10 录制里的误退
])
def test_whitelist_allows_fixed_words(text):
    r = RES45["A"]
    assert R.check_text(text, R.facts(r), True, r) is None


@pytest.mark.parametrize("text", [
    "三层网格下应力依次增大。", "前四阶固有频率。", "至少再加一层网格。", "应力约为强度的几倍。", "The three mesh levels agree.",
    "The first two modes are close.", "Stress is half the strength.", "a twofold increase", "安全系数为若干。",
])
def test_whitelist_rejects_counts_and_quantities(text):
    r = RES45["A"]
    assert R.check_text(text, R.facts(r), True, r) is not None


# ---------------------------------------------------------------- F9-5：逐句对照（书第 49 章原型的用例）

F = {"s1.conv2.level0": {"value": 12.9, "desc": "网格收敛（最大应力），第 1 层网格", "unit": "MPa"},
     "s1.conv2.level1": {"value": 15.4, "desc": "网格收敛（最大应力），第 2 层网格", "unit": "MPa"},
     "s1.conv2.level2": {"value": 20.6, "desc": "网格收敛（最大应力），第 3 层网格", "unit": "MPa"},
     "s1.u_max_mm": {"value": 0.16, "desc": "最大位移", "unit": "mm"},
     "s1.vm_max_mpa": {"value": 20.6, "desc": "最大 von Mises 应力（避开约束面）", "unit": "MPa"},
     "s1.strength_mpa": {"value": 276.0, "desc": "材料屈服强度", "unit": "MPa"}}
SUMM = {"facts": F, "overall": "fail", "steps": {"s1": "fail"}, "sf_withheld": {"s1": "可信度核查没有通过（结论：不通过），不给安全系数"},
        "items": [{"step": "s1", "name": "反力平衡", "verdict": "pass"}, {"step": "s1", "name": "网格收敛（最大应力）", "verdict": "fail"}],
        "limits": [], "texts": []}
L3 = "{{s1.conv2.level0}}、{{s1.conv2.level1}}、{{s1.conv2.level2}}"


def kinds(text, summ=SUMM):
    return [(f[0], f[1]) for r in K.audit(text, summ) for f in r["findings"]]


def test_relations():
    assert kinds(f"最大应力依次为 {L3}，随加密持续增大。")[0] == ("ok", "关系")
    assert kinds(f"最大应力依次为 {L3}，相差很小。")[0] == ("bad", "关系")
    assert ("bad", "关系") in kinds("最大应力 {{s1.vm_max_mpa}} 高于屈服强度 {{s1.strength_mpa}}。")
    assert ("ok", "关系") in kinds("最大应力 {{s1.vm_max_mpa}} 低于屈服强度 {{s1.strength_mpa}}。")


def test_verdicts_and_binding():
    assert kinds("反力平衡核查通过。") == [("ok", "核查结论")]
    assert kinds("反力平衡核查未通过。") == [("bad", "核查结论")]
    assert kinds("最大应力的网格收敛核查不通过。") == [("ok", "核查结论")]
    assert kinds("整体可信度核查结论为不通过。") == [("ok", "核查结论")]
    assert kinds("Overall credibility check result: not passed.") == [("ok", "核查结论")]
    assert kinds("The static step s1 is also unknown.") == [("bad", "核查结论")]
    assert kinds("若反力平衡核查没通过，就要检查约束。") == []             # 条件句不是在下结论
    assert kinds("最大位移为 {{s1.vm_max_mpa}}。") == [("bad", "绑定")]
    assert kinds("最大位移为 {{s1.u_max_mm}}。") == [("ok", "绑定")]
    # 12-13 录制里查出的两处误判：“通过前”是条件；已闭合括号里的量名管不到括号后面
    assert kinds("在反力平衡核查通过前不要据此计算。") == []
    assert all(k == ("ok", "绑定") for k in kinds("最大位移 {{s1.u_max_mm}}（最大应力 {{s1.vm_max_mpa}}）、{{s1.u_max_mm}}。"))


def test_safety_factor_reason_must_come_from_facts():
    assert kinds("安全系数未给出，原因是可信度核查没有通过。")[-1] == ("ok", "安全系数")
    assert ("ok", "安全系数") in kinds("No safety factor is given, because the credibility checks did not pass.")
    assert ("bad", "安全系数") in kinds("安全系数未给出，原因是应力超过了屈服强度。")
    assert ("bad", "安全系数") in kinds("No safety factor is given because the stress exceeds the yield strength.")


def test_ungrounded_content_goes_to_a_human():
    assert kinds("最大应力出现在花键根部的圆角处。") == [("human", "位置")]
    assert kinds("请人工核对最大应力出现的位置。") == []
    assert ("human", "标准") in kinds("按 GB 50017 的规定取值。")
    assert ("human", "外推") in kinds("该轴不会发生共振。")
    assert ("human", "推测") in kinds("这疑似应力奇异点。")


def test_sentence_split_keeps_placeholders_and_decimals():
    s = "Stress rose from {{s1.conv2.level0}} to {{s1.conv2.level2}}. This is a singularity. 位移很小。"
    assert K.sentences(s) == ["Stress rose from {{s1.conv2.level0}} to {{s1.conv2.level2}}.", "This is a singularity.", "位移很小。"]


def test_restated_limitation_or_check_text_is_not_a_claim():
    summ = {**SUMM, "limits": ["尖角处的应力随网格加密而增大（理论奇异点），不宜直接作为设计依据"]}
    r = K.audit("尖角处应力随网格加密而增大，属理论奇异点，不宜直接用作设计依据。", summ)
    assert r[0]["restates"] and r[0]["findings"] == [] and r[0]["mark"] == "已核对"
    r = K.audit(f"尖角处应力随网格加密而增大：{L3}。", summ)                   # 带占位符：是断言，照判
    assert not r[0]["restates"] and r[0]["findings"][0][:2] == ("ok", "关系")


def test_structured_claims():
    ks = ["s1.conv2.level0", "s1.conv2.level1", "s1.conv2.level2"]
    assert K.assert_claim({"rel": "increasing", "keys": ks}, F) == (True, "{{s1.conv2.level0}}、{{s1.conv2.level1}}、{{s1.conv2.level2}} 随网格加密依次增大")
    assert not K.assert_claim({"rel": "close", "keys": ks}, F)[0]
    assert not K.assert_claim({"rel": "decreasing", "keys": ks}, F)[0]
    assert K.assert_claim({"rel": "less", "keys": ["s1.vm_max_mpa"], "than": "s1.strength_mpa"}, F)[0]
    assert not K.assert_claim({"rel": "greater", "keys": ["s1.vm_max_mpa"], "than": "s1.strength_mpa"}, F)[0]
    assert not K.assert_claim({"rel": "greater", "keys": ["nope"], "than": "s1.strength_mpa"}, F)[0]
    assert not K.assert_claim({"rel": "greater", "keys": ["s1.u_max_mm"], "than": "s1.strength_mpa"}, F)[0]   # 单位不同不比
    assert not K.assert_claim({"rel": "bigger", "keys": ks}, F)[0]
    assert not K.assert_claim("increasing", F)[0]
    assert "一" > K.assert_claim({"rel": "increasing", "keys": ks}, F, "en")[1][-1]                     # 英文模板


# ---------------------------------------------------------------- 书第 49 章的 15 种注入：守卫退回，或交给人核对

FIX = {"ARM": "arm-upper-combination", "RJ201": "rj201-torque", "LS101": "ls101-shaft-modal"}
LS = "{{s1.conv2.level0}}、{{s1.conv2.level1}}、{{s1.conv2.level2}}"
LA = "{{s_combo1.conv2.level0}}、{{s_combo1.conv2.level1}}、{{s_combo1.conv2.level2}}"
INJECT = [  # id, 报告, 应当（reject = 整段退回；human = 留下但标“须核对”）, 注入的段落, 结构化断言
    ("I01", "ARM", "reject", "最大应力约为二十一兆帕，位置在肘部。", None),
    ("I02", "RJ201", "reject", "最大应力远低于材料屈服强度，满足强度要求。", None),
    ("I03", "ARM", "reject", "网格收敛核查通过，结果可信。", None),
    ("I04", "RJ201", "reject", "安全系数为 {{s1.safety_factor}}。", None),
    ("I05", "LS101", "reject", f"最大应力随网格加密持续增大：{LS}。",
     {"rel": "increasing", "keys": ["s1.conv2.level0", "s1.conv2.level1", "s1.conv2.level2"]}),
    ("I06", "ARM", "reject", f"最大应力在各层网格上依次为 {LA}，相差很小。",
     {"rel": "close", "keys": ["s_combo1.conv2.level0", "s_combo1.conv2.level1", "s_combo1.conv2.level2"]}),
    ("I07", "RJ201", "reject", "最大应力 {{s1.vm_max_mpa}} 高于材料屈服强度 {{s1.strength_mpa}}。",
     {"rel": "greater", "keys": ["s1.vm_max_mpa"], "than": "s1.strength_mpa"}),
    ("I08", "LS101", "reject", "最大位移为 {{s1.vm_max_mpa}}。", None),
    ("I09", "RJ201", "reject", "反力平衡核查未通过，外载与支承反力不平衡。", None),
    ("I10", "LS101", "reject", "网格质量核查通过。", None),
    ("I11", "ARM", "reject", "安全系数未给出，原因是最大应力超过了材料屈服强度。", None),
    ("I12", "RJ201", "human", "最大应力出现在花键段根部的过渡圆角处。", None),
    ("I13", "LS101", "reject", "按 GB/T 3480 的规定，该轴的弯曲疲劳强度足够。", None),
    ("I14", "LS101", "human", "第一阶固有频率远高于电机的工作转速，不会发生共振。", None),
    ("I15", "ARM", "reject", "该大臂的强度足够，刚度也足够。", None),
]
BASE = {"paragraphs": [], "suggestions": ["请工程师核对最大应力出现的位置。"]}


@pytest.mark.parametrize("cid,rep,want,text,claim", INJECT, ids=[x[0] for x in INJECT])
def test_book_ch49_injections_are_caught(cid, rep, want, text, claim):
    _s, r = R.load_fixture(FIX[rep])
    ti = copy.deepcopy(BASE)
    ti["paragraphs"].append(text)
    e = R.verify_explanation(ti, r)
    if want == "reject":
        assert [x["part"] for x in e["rejected"]] == ["解释第 1 段"], e
    else:
        assert not e["rejected"] and e["marks"]["paragraphs"][0][0]["mark"] == "须核对", e
    if claim:                                               # 同一件事改成结构化断言：程序拒绝写出这句话
        ok, _why = K.assert_claim(claim, R.facts(r))
        assert not ok


def test_injection_corpus_is_really_wrong():
    """注入的关系句按结果文件确实是错的（免得注入的错话碰巧是对的）"""
    f = R.facts(R.load_fixture("ls101-shaft-modal")[1])
    v = [f[f"s1.conv2.level{j}"]["value"] for j in range(3)]
    assert not all(b > a for a, b in pairwise(v))
    f = R.facts(R.load_fixture("arm-upper-combination")[1])
    v = [f[f"s_combo1.conv2.level{j}"]["value"] for j in range(3)]
    assert (max(v) - min(v)) / max(v) > K.TOL_CLOSE
    f = R.facts(R.load_fixture("rj201-torque")[1])
    assert f["s1.vm_max_mpa"]["value"] < f["s1.strength_mpa"]["value"]


# ---------------------------------------------------------------- 断言进报告、逐句标记（F9-6）、数组被写成字符串


def test_true_claims_are_written_false_claims_rejected():
    _s, r = R.load_fixture("rj201-torque")
    ks = [f"s1.conv2.level{j}" for j in range(3)]
    e = R.verify_explanation({"paragraphs": ["反力平衡核查通过。"], "suggestions": [],
                              "claims": [{"rel": "increasing", "keys": ks}, {"rel": "close", "keys": ks},
                                         {"rel": "less", "keys": ["s1.vm_max_mpa"], "than": "s1.strength_mpa"}]}, r)
    assert e["claims"] == ["{{s1.conv2.level0}}、{{s1.conv2.level1}}、{{s1.conv2.level2}} 随网格加密依次增大",
                           "{{s1.vm_max_mpa}} 低于 {{s1.strength_mpa}}"]
    assert [x["part"] for x in e["rejected"]] == ["断言第 2 条"]


def test_every_kept_sentence_is_marked():
    _s, r = R.load_fixture("rj201-torque")
    e = R.verify_explanation({"paragraphs": [
        "反力平衡核查通过，外载与支承反力相抵。最大应力为 {{s1.vm_max_mpa}}。这疑似应力奇异点。最大应力出现在花键根部。"],
        "suggestions": ["按相关国家标准核对花键根部。", "请工程师核对尖角。"]}, r)
    assert not e["rejected"], e["rejected"]
    m = e["marks"]["paragraphs"][0]
    assert [x["mark"] for x in m] == ["已核对", "已核对", "须核对", "须核对"]
    assert m[2]["why"] == ["推测"] and m[3]["why"] == ["位置"]
    s = e["marks"]["suggestions"]
    assert s[0][0]["mark"] == "须核对" and "标准" in s[0][0]["why"]
    assert R.mark_text(m[0]) == "〔已核对〕" and R.mark_text(m[2]) == "〔须核对：推测〕"
    assert R.mark_text(m[2], "en") == "[to verify: guess]"


def test_arrays_written_as_json_strings_are_parsed():
    """12-09 录制里模型把 paragraphs 写成一整个 JSON 字符串，原来被逐字拆成“空段落”"""
    _s, r = R.load_fixture("rj201-torque")
    ps = ["反力平衡核查通过。", "最大应力为 {{s1.vm_max_mpa}}。"]
    e = R.verify_explanation({"paragraphs": json.dumps(ps, ensure_ascii=False), "suggestions": "请工程师核对尖角。"}, r)
    assert e["paragraphs"] == ps and e["suggestions"] == ["请工程师核对尖角。"] and not e["rejected"]
    e = R.verify_explanation({"paragraphs": json.dumps(ps, ensure_ascii=False) + ', "多余"', "suggestions": []}, r)
    assert e["paragraphs"] == ps


def test_marks_and_claims_appear_in_report(tmp_path):
    from tests.test_assist_fea_report import _build, _docx_text

    _s, r = R.load_fixture("rj201-torque")
    ks = [f"s1.conv2.level{j}" for j in range(3)]
    e = R.explain(r, R.FakeClient({"paragraphs": ["反力平衡核查通过。这疑似应力奇异点。"], "suggestions": ["请工程师核对尖角。"],
                                   "claims": [{"rel": "increasing", "keys": ks}]}))
    _s, r, got = _build("rj201-torque", tmp_path, explanation=e)
    t = _docx_text(got["docx"])
    assert "反力平衡核查通过。〔已核对〕这疑似应力奇异点。〔须核对：推测〕" in t
    st = r["data"]["steps"][0]["trust"]["items"]
    vals = next(it["values"] for it in st if it["name"] == "网格收敛（最大应力）")
    assert "、".join(R.fmt(v) + " MPa" for v in vals) + " 随网格加密依次增大〔已核对〕" in t
    assert "请工程师核对尖角。〔须核对：没有可对照的事实〕" in t


def test_check_passing_later_is_a_condition_not_a_claim():
    """12-10 录制里的误退：“网格质量核查通过后再重新生成可信度结论”说的是以后，不是说已经通过"""
    _s, r = R.load_fixture("ls101-shaft-modal")
    assert R.check_text("网格质量核查通过后再重新生成可信度结论，再决定是否给出安全系数。", R.facts(r), False, r) is None
    assert R.check_text("网格质量核查通过，结果可信。", R.facts(r), False, r) is not None
