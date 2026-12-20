"""AI 起草算例的补充核对、逐项打分、追问归并（ADR-0212 F9-1、F9-2、F9-3）。

补充核对 C1–C4 移植自《有限元方法与 AI》第 48 章原型；七种“合规但选错”的错误同书 48.7 节（本书构造，不是模型真犯过的），
注入在录制的真实起草上。不联网、不调用真实 LLM。
"""

from __future__ import annotations

import copy
import json

import pytest

from assist import fea_draft as D
from assist import fea_draft_checks as X
from tests.test_assist_fea_draft import GOOD
from tests.test_fea_bench import _need_fea

SAMPLES = {s["id"]: s for s in json.loads(D.SAMPLES.read_text(encoding="utf-8"))["samples"]}
GOOD_NEW = json.loads((D.SAMPLES.parent / "good-proposals.json").read_text(encoding="utf-8"))["proposals"]
ALL_GOOD = {**GOOD, **GOOD_NEW}

FEATS = {"F1": {"type": "shaft_segment", "diameter_mm": 42.75, "bbox": [-21, -21, 66, 21, 21, 86], "n": 1},
         "F2": {"type": "shaft_segment", "diameter_mm": 42.0, "bbox": [-21, -21, 86, 21, 21, 96], "n": 1},
         "F3": {"type": "end_face", "axis": "z", "side": "-", "bbox": [-35, -35, 0, 35, 35, 0], "n": 1},
         "F4": {"type": "shoulder", "bbox": [-35, -35, 10, 35, 35, 10], "n": 1}}


# ---------------------------------------------------------------- 纯函数


def test_c1_diameter_coordinate_side_and_kind():
    assert not X.c1_feature({"quote": "Ø42.75 花键段上加扭矩", "features": ["F1"]}, FEATS)
    assert X.c1_feature({"quote": "Ø42.75 花键段上加扭矩", "features": ["F2"]}, FEATS)
    assert not X.c1_feature({"quote": "z = 0 的端面固定", "features": ["F3"]}, FEATS)
    assert len(X.c1_feature({"quote": "z = 0 的端面固定", "features": ["F4"]}, FEATS)) == 2     # 坐标和种类都不对
    assert X.c1_feature({"quote": "底面（+z 面）固定", "features": ["F3"]}, FEATS)
    assert not X.c1_feature({"quote": "这里固定", "features": ["F4"]}, FEATS)                    # 没有可对照的东西


def test_c2_nearby_quotes():
    ok = {"quote": "受 5 kN 的力，方向 -z", "magnitude": {"quote": "5 kN"}, "direction_quote": "方向 -z"}
    assert not X.c2_nearby(ok)
    assert X.c2_nearby({**ok, "direction_quote": "方向 +x"})
    assert X.c2_nearby({**ok, "magnitude": {"quote": "2 kN"}})


def test_c3_clauses_keep_decimals_and_coverage():
    s = "Fix the end face. Apply 92.5 N·m on the Ø42.75 segment; the magnitude is known."
    assert X.clauses(s) == ["Fix the end face", "Apply 92.5 N·m on the Ø42.75 segment", "the magnitude is known"]
    st = "x = 0 端固定，两处 Ø12 轴承位只限制径向，大小还在算"
    assert X.c3_coverage(st, ["x = 0 端固定"]) == ["两处 Ø12 轴承位只限制径向"]
    assert X.c3_coverage(st, ["x = 0 端固定", "两处 Ø12 轴承位只限制径向"]) == []


def test_c3_part_names_are_not_supports():
    """书 48.8.3 节：“L 形支架”的“支”不是支承；“简支梁 BM-SS”是构件的名称"""
    assert X.c3_coverage("钣金 L 形支架 BRKT-L，底边固定", ["底边固定"]) == []
    assert X.c3_coverage("简支梁 BM-SS，两端简支", ["两端简支"]) == []
    assert X.c3_coverage("简支梁 BM-SS，两端简支", []) == ["两端简支"]


def test_c4_counts():
    assert X.counts("两处 Ø12 轴承位") == [2] and X.counts("四条边都简支") == [4] and X.counts("两根柱脚") == [2]
    assert X.counts("分两个工况") == [] and X.counts("前 4 阶固有频率") == [] and X.counts("Fix both end faces") == [2]
    items = [{"type": "fixed", "quote": "两根柱脚固定", "features": ["F3"]}]
    assert X.c4_count(items, FEATS)
    items.append({"type": "fixed", "quote": "两根柱脚固定", "features": ["F4"]})                   # 分两项写也算两处
    assert not X.c4_count(items, FEATS)


def test_c1_coordinates_pool_items_split_from_one_quote():
    """AI 把一句“左下（x = 0）和右下（x = 1000）铰支”拆成两项：坐标对照看两项合起来选的（真实录制里出现过的误报）"""
    feats = {"F4": {"type": "beam_end", "bbox": [0, 0, 0, 0, 0, 0], "n": 1},
             "F5": {"type": "beam_end", "bbox": [1000, 0, 0, 1000, 0, 0], "n": 1}}
    q = "左下节点（x = 0，z = 0）和右下节点（x = 1000，z = 0）铰支"
    ti = {"items": [{"type": "pinned", "quote": q, "features": ["F4"]}, {"type": "pinned", "quote": q, "features": ["F5"]}]}
    assert [f for f in X.check(ti, q, feats) if f["check"] == "C1"] == []
    ti["items"][1]["features"] = ["F4"]                                         # 两项都选了左下：x = 1000 没人选
    assert [f["message"] for f in X.check(ti, q, feats) if f["check"] == "C1"]


def test_c5_radial_force_on_cylinder_asks_for_bearing_load():
    feats = {"F1": {"type": "shaft_segment", "diameter_mm": 45.0, "n": 1}, "F6": {"type": "end_face", "n": 1}}
    it = {"type": "force", "quote": "Ø45 齿轮段受径向力 4 kN", "features": ["F1"]}
    assert X.c5_radial(it, feats)
    assert not X.c5_radial({**it, "type": "bearing_load"}, feats)
    assert not X.c5_radial({**it, "features": ["F6"]}, feats)
    assert not X.c5_radial({**it, "quote": "Ø45 齿轮段受力 4 kN"}, feats)


def test_upper_bound():
    assert D.upper_bound(0, 19) == pytest.approx(0.1460, abs=1e-3)
    assert D.upper_bound(0, 29) <= 0.10 < D.upper_bound(0, 28)
    assert D.upper_bound(2, 61) <= 0.10 < D.upper_bound(2, 60)
    assert D.upper_bound(3, 3) == 1.0 and D.upper_bound(0, 0) == 1.0


# ---------------------------------------------------------------- 真实零件


@pytest.fixture(scope="module")
def parts():
    _need_fea()
    lib = D.library_snapshot()
    groups = {tuple(s["parts"]) for s in SAMPLES.values()}        # 几个零件的样例一起识别：特征编号跨零件连续（与 draft() 一致）
    return {g: D.part_features([str(D.ROOT / p) for p in g], lib) for g in groups}


def _run(sid, proposal, parts, statement=None):
    s = SAMPLES[sid]
    return D.verify(copy.deepcopy(proposal), statement or s["statement"], parts[tuple(s["parts"])])


def test_samples_cover_thirty_parts_and_sixty_items():
    """F9-1：评测集 ≥ 30 个零件、≥ 60 项（0 错时 29 项才能说明错误率 ≤ 10 %）"""
    files = {p for s in SAMPLES.values() for p in s["parts"]}
    n_items = sum(len(s["answer"]["items"]) + sum(len([k for k in b if k not in ("body", "kind")])
                                                  for b in s["answer"].get("bodies", [])) for s in SAMPLES.values())
    assert len(files) >= 30 and n_items >= 60, (len(files), n_items)
    assert set(ALL_GOOD) == set(SAMPLES)
    for p in files:
        assert (D.ROOT / p).is_file(), p


@pytest.mark.parametrize("sid", sorted(GOOD_NEW))
def test_new_samples_good_proposal_scores_full_without_flags(sid, parts):
    """扩充样例的标注与特征清单一致：正确的提议逐项全对、该问的问到；补充核对不误报"""
    r = _run(sid, GOOD_NEW[sid], parts)
    sc = D.score(r, SAMPLES[sid]["answer"])
    assert sc["errors"] == 0 and sc["steps_ok"], (sc, r["rejected"])
    assert sc["questions_hit"] == sc["questions_expected"], r["questions"]
    assert r["flags"] == [], r["flags"]
    if not SAMPLES[sid]["answer"]["questions"]:
        assert r["errors"] == [] and r["questions"] == [], (r["errors"], r["questions"])


class _ByStatement:
    """按原话返回正确提议的假客户端（模拟一个全对的 AI；不是录制）"""

    def complete(self, request):
        for sid, s in SAMPLES.items():
            if s["statement"].strip() in request["user"]:
                return {"id": "fake", "tool_input": copy.deepcopy(ALL_GOOD[sid]), "simulated": True}
        raise KeyError("没有这句原话")


def test_evaluate_reports_upper_bound_and_passes_for_a_correct_drafter():
    _need_fea()
    r = D.evaluate(_ByStatement())
    assert r["n_parts"] >= 30 and r["items"] >= 60 and r["errors"] == 0, {k: v for k, v in r.items() if k != "samples"}
    assert r["error_upper_95"] <= 0.10 and r["flags"] == 0 and r["passed"]


def test_evaluate_counts_errors_against_the_bound_and_rejects_missing_items():
    """一个面选错：计入错误率，上界仍 ≤ 10 % 时达标（门槛是统计上界，不是零错）；漏掉一项（原话给全了却没起草）不达标"""
    _need_fea()

    class Mutated(_ByStatement):
        def __init__(self, fn):
            self.fn = fn

        def complete(self, request):
            out = super().complete(request)
            self.fn(out["tool_input"])
            return out

    def wrong_face(t):
        for x in t["items"]:
            if x.get("quote") == "Ø25 轴段上加扭矩 30 N·m":
                x["features"] = ["F3"]                                            # 扭矩加到了 Ø20 轴段上

    r = D.evaluate(Mutated(wrong_face))
    row = next(x for x in r["samples"] if x["id"] == "S11-SH30-torque")
    assert r["errors"] == 1 and row["wrong_face"] == 1 and r["flags"] >= 1           # C1 也追问了：Ø20 ≠ Ø25
    assert r["error_upper_95"] == pytest.approx(D.upper_bound(1, r["items"])) and r["passed"]

    def drop(t):
        t["items"] = [x for x in t["items"] if x.get("quote") != "Ø25 轴段上加扭矩 30 N·m"]

    r = D.evaluate(Mutated(drop))
    assert r["errors"] == 1 and not r["passed"]


# ---------------------------------------------------------------- 逐项打分


FRAME2 = ("门式框架 FRAME-2000，Q235 圆管，外径 60 mm、壁厚 4 mm。两根柱脚（z = 0 的两个端点）固定，"
          "横梁中点（x = 1000 的节点）受 5 kN 的力，方向 -z；左柱顶（x = 0，z = 1000 的节点）受 2 kN 的力，方向 +x；"
          "另算前 4 阶固有频率。")
FRAME2_ANS = {"items": [{"type": "fixed", "body": "b1", "vertices": [1, 5]},
                        {"type": "force", "body": "b1", "vertices": [3], "value": 5000, "direction": "-z"},
                        {"type": "force", "body": "b1", "vertices": [2], "value": 2000, "direction": "+x"}],
              "bodies": SAMPLES["S9-FRAME-pipe-modal"]["answer"]["bodies"], "steps": ["static", "modal"], "questions": []}
Q2 = "左柱顶（x = 0，z = 1000 的节点）受 2 kN 的力，方向 +x"


def _frame2(swap_dir=False, swap_mag=False):
    p = copy.deepcopy(GOOD["S9-FRAME-pipe-modal"])
    f1 = next(x for x in p["items"] if x["type"] == "force")
    f2 = {"type": "force", "part": 1, "features": ["F6"], "quote": Q2, "direction": "+x", "direction_quote": "方向 +x",
          "magnitude": {"value": 2, "unit": "kN", "quote": "2 kN"}}
    if swap_dir:
        f1["direction"], f2["direction"] = "+x", "-z"
    if swap_mag:
        f1["magnitude"], f2["magnitude"] = f2["magnitude"], f1["magnitude"]
    p["items"].append(f2)
    return p


def test_frame2_control_scores_full(parts):
    p = _frame2()
    r = _run("S9-FRAME-pipe-modal", p, parts, FRAME2)
    sc = D.score(r, FRAME2_ANS)
    assert sc["errors"] == 0 and r["flags"] == [], (sc, r["flags"], r["rejected"])


@pytest.mark.parametrize("swap", ["magnitude", "direction"])
def test_swapped_magnitudes_or_directions_score_both_items_wrong(swap):
    """F9-1：两个力的大小或方向对调，按（类型，实体）合并打分时看不出来；逐项配对必须两项都判错"""
    def load(v, d):
        return {"type": "force", "body": "b1", "vertices": v[0], "vector_n": D._vec(d, v[1])}
    a = (([3], 5000), "-z"), (([2], 2000), "+x")
    if swap == "magnitude":
        got = [load(([3], 2000), "-z"), load(([2], 5000), "+x")]
    else:
        got = [load(([3], 5000), "+x"), load(([2], 2000), "-z")]
    study = {"supports": [{"type": "fixed", "body": "b1", "vertices": [1, 5]}], "loads": got, "steps": [],
             "bodies": [{"id": "b1"}]}
    ans = {"items": [{"type": "fixed", "body": "b1", "vertices": [1, 5]}] +
           [{"type": "force", "body": "b1", "vertices": v, "value": m, "direction": d} for (v, m), d in a]}
    sc = D.score({"study": study, "questions": []}, ans)
    key = "wrong_value" if swap == "magnitude" else "wrong_direction"
    assert sc[key] == 2 and sc["errors"] == 2 and sc["right"] == 1, sc


def test_supports_split_into_items_still_score_right():
    study = {"supports": [{"type": "fixed", "body": "b1", "vertices": [1]}, {"type": "fixed", "body": "b1", "vertices": [5]}],
             "loads": [], "steps": [], "bodies": [{"id": "b1"}]}
    sc = D.score({"study": study, "questions": []}, {"items": [{"type": "fixed", "body": "b1", "vertices": [1, 5]}]})
    assert sc["errors"] == 0 and sc["right"] == 1


# ---------------------------------------------------------------- 七种选错（书 48.7 节 M14–M20）


def _mut(sid, fn):
    p = copy.deepcopy(GOOD[sid])
    fn(p)
    return p


def _item(p, typ):
    return next(x for x in p["items"] if x["type"] == typ)


S1, S2, S3, S9 = "S1-RJ201-torque", "S2-LS101-shaft", "S3-ARMUPPER-elbow-torque", "S9-FRAME-pipe-modal"
PICK = [
    ("M14", S1, lambda: _mut(S1, lambda p: _item(p, "fixed").update(features=["F8"])), None),      # 端面 → 台阶面
    ("M15", S1, lambda: _mut(S1, lambda p: _item(p, "torque").update(features=["F5"])), None),     # Ø42.75 → Ø42
    ("M16", S2, lambda: _mut(S2, lambda p: [p["items"].remove(x) for x in [x for x in p["items"]
                                                                          if x["type"] == "cyl_support"]]), None),
    ("M17", S9, lambda: _mut(S9, lambda p: _item(p, "fixed").update(features=["F5"])), None),      # 两根柱脚只选一根
    ("M18", S9, lambda: _frame2(swap_dir=True), FRAME2),
    ("M19", S9, lambda: _frame2(swap_mag=True), FRAME2),
    ("M20", S3, lambda: _mut(S3, lambda p: _item(p, "fixed").update(features=["F13"])), None),     # 孔壁 → 台阶面
]


def test_pick_errors_are_asked_at_least_five_of_seven(parts):
    """F9-2 验收：七种合规但选错的提议，补充核对至少追问出 5 种（C4 补上 M17 后应为 6 种；M20 没有可判的词）"""
    caught = {}
    for cid, sid, make, st in PICK:
        r = _run(sid, make(), parts, st)
        caught[cid] = [f["check"] for f in r["flags"]]
        if caught[cid]:
            assert all(f["question"] in r["questions"] for f in r["flags"])
    n = sum(bool(v) for v in caught.values())
    assert n >= 5, caught
    assert caught["M17"] and "C4" in caught["M17"] and not caught["M20"], caught


def test_flags_are_questions_not_rejections(parts):
    """补充核对只追问：草稿照样起草，工程师确认前要清掉追问"""
    p = _mut(S1, lambda p: _item(p, "torque").update(features=["F5"]))
    r = _run(S1, p, parts)
    assert [x for x in r["study"]["loads"] if x["type"] == "torque"] and not r["rejected"]
    assert any("Ø42" in q for q in r["questions"])


# ---------------------------------------------------------------- 追问归并（F9-3）


@pytest.mark.parametrize("sid,ai_q,topic", [
    ("S4-ARMUPPER-combination", "重力“竖直向下”对应零件坐标系的哪个方向（±x/±y/±z）？", "方向"),
    ("S5-J2HSG-missing-load", "径向力的大小是多少（原话说还在算）？请给出数值和单位。", "大小"),
    ("S6-RJ201-english-missing", "轴承载荷大小原话未给出（\"still being calculated\"），请补充数值和单位。", "大小"),
    ("S8-BRKT-missing-thickness", "钣金壳的厚度原话没给，请问 BRKT-L 的板厚是多少（mm）？", "厚"),
])
def test_program_does_not_repeat_what_ai_already_asked(sid, ai_q, topic, parts):
    """书第 48 章录制里的四个重复：AI 问过的事，程序不再另起一条"""
    p = copy.deepcopy(GOOD[sid])
    p["questions"] = [ai_q]
    if sid == "S4-ARMUPPER-combination":
        _item(p, "gravity").update(direction_quote=None)
    r = _run(sid, p, parts)
    same = [q for q in r["questions"] if topic in q]
    assert same == [ai_q], r["questions"]
    assert r["merged_questions"] and r["merged_questions"][0]["kept"] == ai_q


def test_one_vague_ai_question_does_not_swallow_two_program_questions(parts):
    """AI 一句笼统的“力多大？”对上程序的两条（两个力都缺大小）时，两条都保留"""
    p = _frame2()
    for x in p["items"]:
        if x["type"] == "force":
            x["magnitude"] = None
    p["questions"] = ["力的大小是多少？"]
    r = _run(S9, p, parts, FRAME2)
    assert len([q for q in r["questions"] if "大小" in q]) == 3 and not r["merged_questions"], r["questions"]


# ---------------------------------------------------------------- 录制


def test_recorded_drafts_raise_no_false_flags():
    """书第 48 章十个录制样例（真实模型的起草）：补充核对 0 误报"""
    _need_fea()
    from ingest.llm_extract import RecordedClient, RecordingMissing

    client, lib, n = RecordedClient(D.RECORDINGS_DIR), D.library_snapshot(), 0
    for sid in GOOD:
        s = SAMPLES[sid]
        try:
            r = D.draft(s["statement"], [str(D.ROOT / p) for p in s["parts"]], client, library=lib)
        except RecordingMissing:
            continue
        n += 1
        assert r["flags"] == [], (sid, r["flags"])
    if not n:
        pytest.skip("没有录制")


def test_missing_part_number_is_taken_from_the_features(parts):
    """真实录制（fea-draft/3）里 AI 漏写了一项的零件序号：特征编号全局唯一，按特征定；特征也对不上时拒绝并追问"""
    p = copy.deepcopy(GOOD["S2-LS101-shaft"])
    for x in p["items"]:
        if x["type"] == "cyl_support":
            x.pop("part")
    r = _run("S2-LS101-shaft", p, parts)
    assert D.score(r, SAMPLES["S2-LS101-shaft"]["answer"])["errors"] == 0 and not r["rejected"]
    p["items"][0]["features"] = ["F99"]
    r = _run("S2-LS101-shaft", p, parts)
    assert r["rejected"] and any(p["items"][0]["quote"] in q for q in r["questions"])


def test_radial_force_on_cylinder_is_a_fixable_rejection(parts):
    """规则 6：径向力压在圆柱面上写成均布力（DeepSeek 12-20 录制 S39 一次）——不采用，带理由让模型改一次，并追问一次（不重复）"""
    sid = "S39-FLG80-radial-pressure"
    p = copy.deepcopy(ALL_GOOD[sid])
    it = next(x for x in p["items"] if x["type"] == "bearing_load")
    it["type"] = "force"
    r = _run(sid, p, parts)
    assert any(x["type"] == "force" and x["fixable"] for x in r["rejected"])
    assert not [x for x in r["study"]["loads"] if x["type"] == "force"]
    assert sum("轴承载荷" in q for q in r["questions"]) == 1, r["questions"]
