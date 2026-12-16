"""AI 起草算例（ADR-0093 补充十一第 4 步）：在真实零件样例上核对“代码核对”这一层。

假客户端给的是“一个正确的 AI 会给的提议”和几种典型的错误提议（编造的数、换算过的数、引用不在原话里、面选错、方向反了……），
测的是程序能不能把对的拼成算例、把错的拦下来变成追问。真实 LLM 的面选对率要用录制回放来量（`python -m assist.fea_draft eval`，
录制须在有密钥的机器上用 --record 生成），没有录制时那一项跳过——不算通过。不联网、不调用真实 LLM。
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from assist import fea_draft as D
from tests.test_fea_bench import _need_fea

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = {s["id"]: s for s in json.loads(D.SAMPLES.read_text(encoding="utf-8"))["samples"]}


GOOD = {
    "S1-RJ201-torque": {
        "name": "rj201-torque",
        "bodies": [{"part": 1, "material": "45-QT", "material_quote": "45 钢调质"}],
        "items": [{"type": "fixed", "part": 1, "features": ["F6"], "quote": "Ø70 法兰那一端的端面固定"},
                  {"type": "torque", "part": 1, "features": ["F4"], "quote": "在 Ø42.75 花键段上加峰值扭矩 92.5 N·m",
                   "magnitude": {"value": 92.5, "unit": "N·m", "quote": "峰值扭矩 92.5 N·m"}},
                  {"type": "static", "quote": "加峰值扭矩"}],
        "questions": []},
    "S2-LS101-shaft": {
        "bodies": [{"part": 1, "material": "45-QT", "material_quote": "45 钢调质"}],
        "items": [{"type": "cyl_support", "part": 1, "features": ["F1"], "dofs": ["radial"], "quote": "两处 Ø12 轴承位只限制径向"},
                  {"type": "cyl_support", "part": 1, "features": ["F4"], "dofs": ["radial"], "quote": "两处 Ø12 轴承位只限制径向"},
                  {"type": "fixed", "part": 1, "features": ["F7"], "quote": "电机端（z = 297 的端面）固定"},
                  {"type": "torque", "part": 1, "features": ["F3"], "quote": "针杆端 Ø10、长 22 的轴段上加峰值扭矩 2.82 N·m",
                   "magnitude": {"value": 2.82, "unit": "N·m", "quote": "峰值扭矩 2.82 N·m"}},
                  {"type": "modal", "quote": "另算前 4 阶固有频率", "n_modes": {"value": 4, "quote": "前 4 阶固有频率"}}],
        "questions": []},
    "S3-ARMUPPER-elbow-torque": {
        "bodies": [{"part": 1, "material": "6061-T6", "material_quote": "6061-T6"}],
        "items": [{"type": "fixed", "part": 1, "features": ["F6"], "quote": "肩部 Ø138 减速器座固定"},
                  {"type": "torque", "part": 1, "features": ["F4"], "quote": "肘部 Ø107 减速器座上加 j3 峰值扭矩 46.4 N·m",
                   "magnitude": {"value": 46.4, "unit": "N·m", "quote": "峰值扭矩 46.4 N·m"}}],
        "questions": []},
    "S4-ARMUPPER-combination": {
        "bodies": [{"part": 1, "material": "6061-T6", "material_quote": "6061-T6"}],
        "load_cases": [{"id": "G", "name": "自重", "kind": "dead", "quote": "自重（重力竖直向下）"},
                       {"id": "W", "name": "工作", "kind": "operating", "quote": "工作载荷是肘部 Ø107 减速器座上的扭矩 46.4 N·m"}],
        "combinations": [{"id": "C1", "name": "1.35G+1.5W", "quote": "按 1.35 × 自重 + 1.5 × 工作 组合校核",
                          "factors": [{"case": "G", "value": 1.35}, {"case": "W", "value": 1.5}]}],
        "items": [{"type": "fixed", "part": 1, "features": ["F6"], "quote": "肩部 Ø138 减速器座固定"},
                  {"type": "gravity", "part": 1, "case": "G", "quote": "自重（重力竖直向下）", "direction": "-z",
                   "direction_quote": "重力竖直向下"},
                  {"type": "torque", "part": 1, "features": ["F4"], "case": "W", "quote": "肘部 Ø107 减速器座上的扭矩 46.4 N·m",
                   "magnitude": {"value": 46.4, "unit": "N·m", "quote": "扭矩 46.4 N·m"}}],
        "questions": []},
    "S5-J2HSG-missing-load": {
        "bodies": [{"part": 1, "material": "6061-T6", "material_quote": "6061-T6"}],
        "items": [{"type": "fixed", "part": 1, "features": ["F6"], "quote": "底面（-z 面）固定在机座上"},
                  {"type": "bearing_load", "part": 1, "features": ["F1"], "magnitude": None,
                   "quote": "Ø110 减速器座受减速器传来的径向力"}],
        "questions": ["Ø110 减速器座上的径向力多大、朝哪个方向？"]},
    "S6-RJ201-english-missing": {
        "bodies": [{"part": 1, "material": "40Cr-QT", "material_quote": "40Cr quenched and tempered"}],
        "items": [{"type": "fixed", "part": 1, "features": ["F6"], "quote": "Fix the end face on the Ø70 flange end"},
                  {"type": "bearing_load", "part": 1, "features": ["F2"], "magnitude": None,
                   "quote": "Apply a radial bearing load on the Ø50 bearing seat"}],
        "questions": ["How large is the radial bearing load on the Ø50 seat, and in which direction?"]},
    # 壳、梁（ADR-0096 第 1 步）。特征编号：PLATE F1 = 面 1、F2–F5 = 边 1–4；BRKT F1、F2 = 面 1、2，F3–F9 = 边 1–7；
    # FRAME F1–F4 = 杆件（边 1–4），F5–F9 = 顶点 1–5；CANT F1 = 杆件，F2、F3 = 顶点 1、2
    "S7-PLATE-pinned-pressure": {
        "bodies": [{"part": 1, "material": "6061-T6", "material_quote": "6061-T6 铝",
                    "thickness": {"value": 5, "unit": "mm", "quote": "板厚 5 mm"}}],
        "items": [{"type": "pinned", "part": 1, "features": ["F2", "F3", "F4", "F5"], "quote": "四条边都简支"},
                  {"type": "pressure", "part": 1, "features": ["F1"], "quote": "板面受均布压力 0.01 MPa",
                   "magnitude": {"value": 0.01, "unit": "MPa", "quote": "压力 0.01 MPa"}}],
        "questions": []},
    "S8-BRKT-missing-thickness": {
        "bodies": [{"part": 1, "material": "Q235", "material_quote": "Q235", "thickness": None}],
        "items": [{"type": "fixed", "part": 1, "features": ["F6"], "quote": "底板 x = 0 那条边固定"},
                  {"type": "force", "part": 1, "features": ["F8"], "quote": "立板顶边（z = 60）受 200 N 的力，方向 -z",
                   "magnitude": {"value": 200, "unit": "N", "quote": "受 200 N 的力"}, "direction": "-z",
                   "direction_quote": "方向 -z"}],
        "questions": ["钣金的板厚是多少？"]},
    "S9-FRAME-pipe-modal": {
        "bodies": [{"part": 1, "material": "Q235", "material_quote": "Q235",
                    "section": {"shape": "pipe", "section_quote": "Q235 圆管，外径 60 mm、壁厚 4 mm",
                                "outer_diameter": {"value": 60, "unit": "mm", "quote": "外径 60 mm"},
                                "wall": {"value": 4, "unit": "mm", "quote": "壁厚 4 mm"}}}],
        "items": [{"type": "fixed", "part": 1, "features": ["F5", "F9"], "quote": "两根柱脚（z = 0 的两个端点）固定"},
                  {"type": "force", "part": 1, "features": ["F7"], "quote": "横梁中点（x = 1000 的节点）受 5 kN 的力，方向 -z",
                   "magnitude": {"value": 5, "unit": "kN", "quote": "受 5 kN 的力"}, "direction": "-z",
                   "direction_quote": "方向 -z"},
                  {"type": "modal", "quote": "另算前 4 阶固有频率", "n_modes": {"value": 4, "quote": "前 4 阶固有频率"}}],
        "questions": []},
    "S10-CANT-rect": {
        "bodies": [{"part": 1, "material": "45-QT", "material_quote": "45 钢调质",
                    "section": {"shape": "rect", "section_quote": "矩形截面宽 20 mm、高 40 mm",
                                "width": {"value": 20, "unit": "mm", "quote": "宽 20 mm"},
                                "height": {"value": 40, "unit": "mm", "quote": "高 40 mm"},
                                "orientation": "+y", "orientation_quote": "宽度方向沿 +y"}}],
        "items": [{"type": "fixed", "part": 1, "features": ["F2"], "quote": "x = 0 的端点固定"},
                  {"type": "force", "part": 1, "features": ["F3"], "quote": "自由端受 1 kN 的力，方向 -z",
                   "magnitude": {"value": 1, "unit": "kN", "quote": "受 1 kN 的力"}, "direction": "-z",
                   "direction_quote": "方向 -z"}],
        "questions": []},
}


@pytest.fixture(scope="module")
def parts():
    _need_fea()
    from examples.apps import common as C

    lib = list(C.library().all())
    paths = {p for s in SAMPLES.values() for p in s["parts"]}
    return {p: D.part_features([str(ROOT / p)], lib) for p in paths}


def _run(sid, proposal, parts):
    s = SAMPLES[sid]
    ps = [x for p in s["parts"] for x in parts[p]]
    return D.verify(proposal, s["statement"], ps, response_id="fake", model="fake")


def _edit(sid, fn):
    p = copy.deepcopy(GOOD[sid])
    fn(p)
    return p


@pytest.mark.parametrize("sid", list(GOOD))
def test_correct_proposal_on_real_parts_scores_full(sid, parts):
    """正确的提议：面全对、数全对、该问的问到、分析步对；原话给全了的样例草稿过全部算例规则（确认后可算）"""
    r = _run(sid, GOOD[sid], parts)
    sc = D.score(r, SAMPLES[sid]["answer"])
    assert sc["wrong_face"] == 0 and sc["missing"] == 0 and sc["wrong_value"] == 0, (sc, r["rejected"])
    assert sc["questions_hit"] == sc["questions_expected"] and sc["steps_ok"], (sc, r["questions"])
    pv = r["study"]["provenance"]
    assert pv["drafted_by"] == "ai" and pv["confirmed_by_human"] is False
    assert all(b["source"] in ("statement", "feature", "default") for b in pv["basis"])
    if not SAMPLES[sid]["answer"]["questions"]:
        assert r["errors"] == [] and r["questions"] == [], (r["errors"], r["questions"])


def test_combination_factors_and_one_static_step_per_combination(parts):
    r = _run("S4-ARMUPPER-combination", GOOD["S4-ARMUPPER-combination"], parts)
    st = r["study"]
    assert st["combinations"][0]["factors"] == {"G": 1.35, "W": 1.5}
    assert [s.get("combination") for s in st["steps"]] == ["C1"]
    # “重力竖直向下”没说零件坐标的哪个轴：不起草重力，追问
    assert not [x for x in st["loads"] if x["type"] == "gravity"] and any("重力" in q for q in r["questions"])


def test_gravity_with_axis_stated_uses_standard_g(parts):
    sid = "S4-ARMUPPER-combination"
    stmt = SAMPLES[sid]["statement"].replace("重力竖直向下", "重力沿 -z")
    p = copy.deepcopy(GOOD[sid])
    for x in p["load_cases"] + p["items"]:
        x["quote"] = x["quote"].replace("重力竖直向下", "重力沿 -z")
    p["items"][1]["direction_quote"] = "重力沿 -z"
    ps = [x for q in SAMPLES[sid]["parts"] for x in parts[q]]
    r = D.verify(p, stmt, ps)
    g = next(x for x in r["study"]["loads"] if x["type"] == "gravity")
    assert g["acceleration_m_s2"] == [0, 0, -D.STANDARD_GRAVITY] and g["case"] == "G"
    note = next(b["note"] for b in r["study"]["provenance"]["basis"] if b["target"] == "/loads/0")
    assert "9.80665" in note and r["errors"] == [] and r["questions"] == []
    p["items"][1]["direction"] = "+z"                          # 与原话相反
    r = D.verify(p, stmt, ps)
    assert any("不符" in x["reason"] for x in r["rejected"])


def test_torque_axis_comes_from_the_feature(parts):
    r = _run("S3-ARMUPPER-elbow-torque", GOOD["S3-ARMUPPER-elbow-torque"], parts)
    t = next(x for x in r["study"]["loads"] if x["type"] == "torque")
    assert t["axis"]["dir"] == [0.0, -1.0, 0.0] and t["axis"]["origin_mm"][0] == pytest.approx(425.0, abs=0.01)


def test_missing_magnitude_becomes_question_not_a_guess(parts):
    r = _run("S5-J2HSG-missing-load", GOOD["S5-J2HSG-missing-load"], parts)
    assert not [x for x in r["study"]["loads"] if x["type"] == "bearing_load"]
    # AI 自己问了“多大”，程序不再另起一条问大小（F9-3 追问归并）；问大小的追问一定在
    assert any("大小" in q or "多大" in q for q in r["questions"])
    assert r["errors"]                                   # 没有载荷、没有分析步：草稿还不能算


@pytest.mark.parametrize("bad,why", [
    (lambda p: p["items"][1]["magnitude"].update(value=100), "不在引用"),                       # 编造的数
    (lambda p: p["items"][1]["magnitude"].update(value=92500, unit="N·mm"), "不在引用"),        # AI 自己换算的数
    (lambda p: p["items"][1]["magnitude"].update(unit="kN·m"), "单位"),                          # 单位不是原话的
    (lambda p: p["items"][1]["magnitude"].update(quote="峰值扭矩 95 N·m"), "不在原话"),          # 引用改了字
    (lambda p: p["items"][1].update(quote="在花键段上加扭矩 92.5 N·m"), "不在原话"),
    (lambda p: p["items"][1].update(features=["F6"]), "类型不合乎"),                             # 扭矩加在端面上
    (lambda p: p["items"][1].update(features=["F99"]), "不在零件"),
    (lambda p: p["items"][1].update(features=["F4", "F3"]), "不同轴"),                           # 花键段 + 内孔：同轴但……
])
def test_bad_torque_proposals_are_rejected(parts, bad, why):
    p = _edit("S1-RJ201-torque", bad)
    r = _run("S1-RJ201-torque", p, parts)
    if why == "不同轴":               # 花键段 F4 与内孔 F3 同轴：可以合并，扭矩照样加——这一条测的是合并后面集变了，打分判面错
        sc = D.score(r, SAMPLES["S1-RJ201-torque"]["answer"])
        assert sc["wrong_face"] == 1
        return
    assert not [x for x in r["study"]["loads"] if x["type"] == "torque"]
    assert any(why in x["reason"] for x in r["rejected"]), r["rejected"]
    assert r["questions"], "拦下来的要变成追问"


def test_direction_must_come_from_statement(parts):
    p = _edit("S4-ARMUPPER-combination", lambda p: p["items"][1].update(direction="+z"))
    r = _run("S4-ARMUPPER-combination", p, parts)
    assert any("方向" in x["reason"] for x in r["rejected"]) and not [x for x in r["study"]["loads"] if x["type"] == "gravity"]
    p = _edit("S4-ARMUPPER-combination", lambda p: p["items"][1].update(direction_quote=None))
    r = _run("S4-ARMUPPER-combination", p, parts)
    assert any("原话没说方向" in x["reason"] for x in r["rejected"])


def test_bearing_load_must_be_radial(parts):
    """LS-101 的轴线是 z：原话说沿 -z，与轴线平行，不是径向力，要拦下"""
    s = "平缝机上轴 LS-101，45 钢调质。Ø12 轴承位受沿 -z 方向 50 N 的轴承力。"
    prop = {"bodies": [{"part": 1, "material": "45-QT", "material_quote": "45 钢调质"}],
            "items": [{"type": "bearing_load", "part": 1, "features": ["F1"], "quote": "Ø12 轴承位受沿 -z 方向 50 N 的轴承力",
                       "magnitude": {"value": 50, "unit": "N", "quote": "50 N"}, "direction": "-z", "direction_quote": "沿 -z 方向"}],
            "questions": []}
    r = D.verify(prop, s, parts["examples/apps/out/lockstitch/LS-101.step"])
    assert any("不垂直于轴线" in x["reason"] for x in r["rejected"])


def test_material_must_be_in_statement_and_library(parts):
    p = _edit("S1-RJ201-torque", lambda p: p["bodies"][0].update(material="40Cr-QT", material_quote="45 钢调质"))
    r = _run("S1-RJ201-torque", p, parts)
    assert "material" not in r["study"]["bodies"][0] and any("材料" in q for q in r["questions"])
    p = _edit("S1-RJ201-torque", lambda p: p["bodies"][0].update(material="S355J2", material_quote="45 钢调质"))
    assert "material" not in _run("S1-RJ201-torque", p, parts)["study"]["bodies"][0]
    assert not D._material_ok("45-QT", "45 钢（调质）", "Q345 调质") and D._material_ok("Q345", "Q345（Q355）", "Q345 钢板")
    assert D._material_ok("40Cr-QT", "40Cr（调质）", "40Cr quenched and tempered")       # 真实 LLM 验收时查出的漏洞
    assert D._material_ok("45-QT", "45 钢（调质）", "45钢调质")
    p = _edit("S1-RJ201-torque", lambda p: p["bodies"][0].update(material=None, material_quote=None))
    r = _run("S1-RJ201-torque", p, parts)
    assert any("材料" in q for q in r["questions"]) and r["errors"]


def test_combination_factor_must_be_stated(parts):
    p = _edit("S4-ARMUPPER-combination", lambda p: p["combinations"][0]["factors"][0].update(value=1.2))
    r = _run("S4-ARMUPPER-combination", p, parts)
    assert not r["study"]["combinations"] and any(x["type"] == "combination" for x in r["rejected"])
    p = _edit("S4-ARMUPPER-combination", lambda p: p["load_cases"][0].update(kind="accidental"))
    r = _run("S4-ARMUPPER-combination", p, parts)
    assert any("类别" in x["reason"] for x in r["rejected"])


def test_load_without_case_when_cases_exist_is_asked(parts):
    p = _edit("S4-ARMUPPER-combination", lambda p: p["items"][2].pop("case"))
    r = _run("S4-ARMUPPER-combination", p, parts)
    assert not [x for x in r["study"]["loads"] if x["type"] == "torque"] and any("工况" in q for q in r["questions"])


def test_bolt_preload_without_bolt_body_is_asked_not_faked(parts):
    p = _edit("S1-RJ201-torque", lambda p: p["items"].append(
        {"type": "bolt_preload", "part": 1, "features": ["F6"], "quote": "Ø70 法兰那一端的端面固定"}))
    r = _run("S1-RJ201-torque", p, parts)
    assert not r["study"].get("connections") and any("螺栓" in q for q in r["questions"])


def test_fillet_cannot_carry_load(tmp_path):
    _need_fea()
    from tests.test_fea_bench import _write

    def body(o):
        b = o.addBox(0, 0, 0, 100, 20, 10)
        o.fillet([b], [c for _d, c in o.getEntities(1)][:1], [2])
    step = _write(tmp_path / "f.step", body)
    ps = D.part_features([step], [])
    fid = next(k for k, x in ps[0]["ids"].items() if x["type"] == "fillet")
    s = "试块，Q235，圆角处固定。"
    r = D.verify({"bodies": [{"part": 1, "material": "Q235", "material_quote": "Q235"}],
                  "items": [{"type": "fixed", "part": 1, "features": [fid], "quote": "圆角处固定"}], "questions": []}, s, ps)
    assert not r["study"]["supports"] and any("类型不合乎" in x["reason"] for x in r["rejected"])


def test_parse_direction():
    assert D.parse_direction("沿 -y 方向")[0] == "-y"
    assert D.parse_direction("z 轴负向")[0] == "-z"
    assert D.parse_direction("in the negative x direction")[0] == "-x"
    assert D.parse_direction("竖直向下")[0] is None          # 零件坐标的哪个轴没说：不猜
    assert D.parse_direction("沿 -y 方向")[1] == ""
    assert D.parse_direction("径向力")[0] is None
    assert D.parse_direction("pushed upward")[0] is None
    assert D.parse_direction("a setup step")[0] is None


def test_confirm_requires_name_no_open_questions_and_valid_study(parts):
    from analysis.fea.study import StudyInvalid, validate

    r = _run("S1-RJ201-torque", GOOD["S1-RJ201-torque"], parts)
    with pytest.raises(StudyInvalid, match="AI 起草"):
        validate(r["study"])
    with pytest.raises(D.ConfirmRefused):
        D.confirm(r["study"], "  ")
    at = datetime(2026, 11, 16, 9, 0, tzinfo=UTC)
    s = D.confirm(r["study"], "张工", at)
    assert s["provenance"]["confirmed_by"] == "张工" and s["provenance"]["confirmed_at"] == "2026-11-16T09:00:00+00:00"
    validate(s)
    q = _run("S5-J2HSG-missing-load", GOOD["S5-J2HSG-missing-load"], parts)
    with pytest.raises(D.ConfirmRefused, match="追问"):
        D.confirm(q["study"], "张工")
    q["study"]["provenance"]["questions"] = []
    with pytest.raises(D.ConfirmRefused, match="不能算"):          # 追问删了，但载荷、分析步还没补
        D.confirm(q["study"], "张工")


def test_request_is_deterministic_and_lists_features(parts):
    ps = parts["examples/apps/out/cobot_arm/ARM-UPPER.step"]
    s = SAMPLES["S3-ARMUPPER-elbow-torque"]["statement"]
    a, b = D.build_request(s, ps), D.build_request(s, ps)
    assert a == b and a["prompt_version"] == D.PROMPT_VERSION
    assert "F6（零件 1）孔 / 座 Ø138" in a["user"] and "CSF-32-100-2UH" in a["user"] and "6061-T6" in a["user"]


def test_draft_end_to_end_with_fake_client_is_fast(parts):
    """起草一份（不含 LLM）在 1 分钟内（工业级要求 6）"""
    s = SAMPLES["S3-ARMUPPER-elbow-torque"]
    r = D.draft(s["statement"], [str(ROOT / p) for p in s["parts"]], D.FakeClient(GOOD[s["id"]]))
    assert r["simulated"] and r["elapsed_s"]["features"] + r["elapsed_s"]["check"] < 60
    assert D.score(r, s["answer"])["wrong_face"] == 0


def _recorded_models(directory) -> set:
    return {json.loads(f.read_text(encoding="utf-8")).get("model") for f in directory.glob("*.json")}


@pytest.mark.parametrize("provider", ["claude", "deepseek"])
def test_recorded_llm_meets_usability_threshold(provider):
    """真实 LLM（录制回放）：面选错 ≤ 10 %、该给的都给了、该问的都问了。Claude、DeepSeek 同一门槛（ADR-0096 第 2 步），
    各按自己的录制回放；录制在云端用 fea-draft-eval.yml 生成"""
    _need_fea()
    model = D.provider_model(provider)
    if not D.RECORDINGS_DIR.is_dir() or model not in _recorded_models(D.RECORDINGS_DIR):
        pytest.skip(f"还没有 {provider} 的录制：用 .github/workflows/fea-draft-eval.yml 在云端录制")
    from ingest.llm_extract import RecordedClient

    r = D.evaluate(RecordedClient(D.RECORDINGS_DIR), model=model)
    assert r["passed"], json.dumps(r, ensure_ascii=False, indent=1)


def test_cli_confirm_refuses_open_questions(parts, tmp_path, capsys):
    q = _run("S5-J2HSG-missing-load", GOOD["S5-J2HSG-missing-load"], parts)
    f = tmp_path / "s.json"
    f.write_text(json.dumps(q["study"], ensure_ascii=False), encoding="utf-8")
    assert D.main(["confirm", str(f), "--by", "张工"]) == 2
    assert "追问" in capsys.readouterr().err
    r = _run("S1-RJ201-torque", GOOD["S1-RJ201-torque"], parts)
    f.write_text(json.dumps(r["study"], ensure_ascii=False), encoding="utf-8")
    assert D.main(["confirm", str(f), "--by", "张工"]) == 0
    assert json.loads(f.read_text(encoding="utf-8"))["provenance"]["confirmed_by"] == "张工"


# ---------------------------------------------------------------- 壳、梁（ADR-0096 第 1 步）


def test_thin_parts_feature_list(parts):
    """壳列出面和边（边界边 / 折边），梁列出杆件和顶点（端点 / 节点）；相接处的点、边只有一份（框架连成一体）"""
    brkt = parts["tests/fixtures/fea-draft/BRKT-L.step"][0]
    assert brkt["kind"] == "shell" and "壳（STEP 是中面）" in brkt["text"]
    assert brkt["ids"]["F6"]["edges"] == [4] and brkt["ids"]["F6"]["boundary"] is True
    assert brkt["ids"]["F4"]["boundary"] is False                       # 底板与立板的折边
    frame = parts["tests/fixtures/fea-draft/FRAME-2000.step"][0]
    assert frame["kind"] == "beam"
    assert [x["type"] for x in frame["ids"].values()].count("beam_joint") == 3       # 两个角点 + 横梁中点
    assert frame["ids"]["F7"]["vertices"] == [3] and frame["ids"]["F7"]["point"] == [1000.0, 0.0, 1000.0]


@pytest.mark.parametrize("sid,edit,why", [
    ("S7-PLATE-pinned-pressure", lambda p: p["bodies"][0].update(thickness={"value": 6, "unit": "mm", "quote": "板厚 5 mm"}),
     "厚度"),                                                                       # 编造的厚度
    ("S9-FRAME-pipe-modal", lambda p: p["bodies"][0]["section"].update(shape="circle"), "形状"),
    ("S10-CANT-rect", lambda p: p["bodies"][0]["section"].update(orientation="+x", orientation_quote="宽度方向沿 +y"),
     "宽度方向"),
])
def test_thin_body_numbers_must_come_from_statement(parts, sid, edit, why):
    r = _run(sid, _edit(sid, edit), parts)
    assert any(why in x["reason"] for x in r["rejected"]), r["rejected"]
    assert any(("板厚" in q or "截面" in q) for q in r["questions"]), r["questions"]
    b = r["study"]["bodies"][0]
    assert "thickness_mm" not in b and "section" not in b


def test_rect_width_direction_must_be_perpendicular_to_member(parts):
    s = SAMPLES["S10-CANT-rect"]
    stmt = s["statement"].replace("宽度方向沿 +y", "宽度方向沿 +x")
    p = _edit("S10-CANT-rect", lambda p: p["bodies"][0]["section"].update(orientation="+x", orientation_quote="宽度方向沿 +x"))
    r = D.verify(p, stmt, parts[s["parts"][0]], response_id="fake", model="fake")
    assert any("不垂直" in x["reason"] for x in r["rejected"]), r["rejected"]


def test_box_section_is_not_supported(parts):
    s = SAMPLES["S9-FRAME-pipe-modal"]
    stmt = s["statement"].replace("Q235 圆管，外径 60 mm、壁厚 4 mm", "Q235 方管，外径 60 mm、壁厚 4 mm")
    p = _edit("S9-FRAME-pipe-modal", lambda p: p["bodies"][0]["section"].update(section_quote="Q235 方管，外径 60 mm、壁厚 4 mm"))
    r = D.verify(p, stmt, parts[s["parts"][0]], response_id="fake", model="fake")
    assert any("方管" in x["reason"] for x in r["rejected"]), r["rejected"]


@pytest.mark.parametrize("sid,edit,why", [
    ("S7-PLATE-pinned-pressure", lambda p: p["items"][0].update(quote="板面受均布压力 0.01 MPa"), "简支"),   # 原话那段没说简支
    ("S10-CANT-rect", lambda p: p["items"][1].update(type="pressure"), "梁本版只能用"),
    ("S7-PLATE-pinned-pressure", lambda p: p["items"].append({"type": "torque", "part": 1, "features": ["F1"],
                                                              "quote": "板面受均布压力 0.01 MPa"}), "壳本版只能用"),
    ("S9-FRAME-pipe-modal", lambda p: p["items"][0].update(features=["F5", "F1"]), "同一类特征"),     # 顶点与杆件混用
    ("S7-PLATE-pinned-pressure", lambda p: p["items"][1].update(features=["F2"]), "壳面"),            # 压力加在边上
])
def test_thin_items_rules(parts, sid, edit, why):
    r = _run(sid, _edit(sid, edit), parts)
    assert any(why in x["reason"] for x in r["rejected"]), r["rejected"]


def test_pinned_on_solid_is_rejected(parts):
    p = _edit("S1-RJ201-torque", lambda p: p["items"].__setitem__(0, {**p["items"][0], "type": "pinned"}))
    r = _run("S1-RJ201-torque", p, parts)
    assert any("实体零件不用简支" in x["reason"] for x in r["rejected"]), r["rejected"]


def test_drafted_cantilever_beam_computes_to_beam_theory(parts):
    """起草 → 确认 → 计算：悬臂梁端部挠度与 PL³/(3EI) 相差 < 2.5 %（差的是剪切变形，见 ADR-0095）"""
    from analysis.common import materials
    from analysis.fea import run_study

    r = _run("S10-CANT-rect", GOOD["S10-CANT-rect"], parts)
    assert r["errors"] == [] and r["questions"] == []
    study = D.confirm(r["study"], "测试工程师")
    study["checks"] = {"convergence": False}
    res = run_study(study)
    assert res["status"] == "ok", res["messages"]
    E = materials.get("45-QT")["elastic_modulus_mpa"]
    inertia = 20 * 40 ** 3 / 12                                     # 绕 y 轴（宽度沿 y、力沿 -z）
    assert res["data"]["steps"][0]["u_max_mm"] == pytest.approx(1000 * 500 ** 3 / (3 * E * inertia), rel=0.025)


# ---------------------------------------------------------------- F9b 第九节：程序兜底


class _SeqClient:
    """依次给出几份提议，记下收到的请求（测试第二次请求带了退回理由）"""

    def __init__(self, *inputs):
        self.inputs, self.requests = list(inputs), []

    def complete(self, request):
        self.requests.append(request)
        return {"id": f"seq{len(self.requests)}", "tool_input": copy.deepcopy(self.inputs[min(len(self.requests), len(self.inputs)) - 1]),
                "simulated": True}


def _s46_proposal():
    """DeepSeek 12-16 录制里的原样：方向说不清的力没给方向，自己又写了静力步"""
    return {"bodies": [{"part": 1, "material": "Q235", "material_quote": "Q235",
                        "section": {"shape": "circle", "section_quote": "实心圆截面，直径 40 mm",
                                    "diameter": {"value": 40, "unit": "mm", "quote": "直径 40 mm"}}}],
            "items": [{"type": "fixed", "part": 1, "features": ["F3"], "quote": "x = 0 的端点固定"},
                      {"type": "force", "part": 1, "features": ["F5"], "quote": "自由端（x = 800）受 600 N 的力，方向向下",
                       "magnitude": {"value": 600, "unit": "N", "quote": "受 600 N 的力"}, "direction": None, "direction_quote": "方向向下"},
                      {"type": "static", "part": 1, "quote": "受 600 N 的力，方向向下"}],
            "questions": ["“方向向下”在零件坐标系中对应哪个轴方向？"]}


def test_static_step_needs_a_complete_load(parts):
    """F9b 第九节 1：载荷都没给全时 AI 写了静力步也去掉，由程序定；原话缺方向不算写错，不让模型重改"""
    sid = "S46-CANT2-missing-direction"
    r = _run(sid, _s46_proposal(), parts)
    assert [s["type"] for s in r["study"]["steps"]] == [] and r["adjusted"] and r["adjusted"][0]["type"] == "static"
    assert D.score(r, SAMPLES[sid]["answer"])["steps_ok"]
    assert not [x for x in r["rejected"] if x["fixable"]], r["rejected"]
    # 载荷给全了，静力步照留
    ok = GOOD["S1-RJ201-torque"]
    r = _run("S1-RJ201-torque", ok, parts)
    assert [s["type"] for s in r["study"]["steps"]] == ["static"] and not r["adjusted"]


def test_wrong_items_get_one_repair_with_reasons(parts):
    """F9b 第九节 2：引用与原话不符、数与引用不符这类“写错”，带理由让模型改一次；第二次对了就用第二次，第一次的错照样记下"""
    sid = "S1-RJ201-torque"
    s = SAMPLES[sid]
    bad = _edit(sid, lambda p: p["items"][1]["magnitude"].update(value=95))
    c = _SeqClient(bad, GOOD[sid])
    r = D.draft(s["statement"], [str(ROOT / p) for p in s["parts"]], c, model="fake")
    assert len(c.requests) == 2
    assert "退回" in c.requests[1]["user"] and "95" in c.requests[1]["user"] and c.requests[1]["system"] == c.requests[0]["system"]
    assert r["repair"]["first_rejected"] and not r["repair"]["still_rejected"] and not r["rejected"]
    assert D.score(r, s["answer"])["errors"] == 0 and D.score(r["first"], s["answer"])["errors"] == 1
    assert "改过一次" in r["study"]["provenance"]["note"]
    # 第二次还错：照旧退回、变成追问，不再问第三次
    c = _SeqClient(bad, bad)
    r = D.draft(s["statement"], [str(ROOT / p) for p in s["parts"]], c, model="fake")
    assert len(c.requests) == 2 and r["repair"]["still_rejected"] and r["questions"]


def test_missing_facts_are_asked_not_repaired(parts):
    """原话没给的（大小、方向）只追问，不让模型再改一次（改也编不出来）"""
    sid = "S5-J2HSG-missing-load"
    s = SAMPLES[sid]
    c = _SeqClient(GOOD[sid])
    r = D.draft(s["statement"], [str(ROOT / p) for p in s["parts"]], c, model="fake")
    assert len(c.requests) == 1 and r["repair"] is None and r["questions"]


def test_repair_request_does_not_depend_on_key_order():
    """录制按请求存、回放时提议的键是排过序的：第二次请求里附的上一次提议要与键的顺序无关，否则回放对不上（12-16 录制踩过）"""
    req = {"model": "m", "prompt_version": D.PROMPT_VERSION, "system": "s", "user": "u"}
    a = {"items": [{"type": "force", "quote": "q"}], "bodies": []}
    b = {"bodies": [], "items": [{"quote": "q", "type": "force"}]}
    why = [{"item": 0, "type": "force", "reason": "r", "fixable": True}]
    assert D.repair_request(req, a, why) == D.repair_request(req, b, why)


def test_invalid_tool_json_is_repaired_not_crashed(parts):
    """DeepSeek 偶尔给出不合法的工具参数 JSON（12-16 录制整轮因此中断）：网关不崩，当“写错”带原文让模型重写一次"""
    from llm_gateway import from_openai

    body = {"id": "x", "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
        {"id": "t", "function": {"name": "f", "arguments": '{"items": [{"type": "fixed" "part": 1}]}'}}]}}]}
    blk = from_openai(body)["content"][0]
    assert blk["input"] == {} and "invalid_json" in blk
    sid = "S1-RJ201-torque"
    s = SAMPLES[sid]

    class C(_SeqClient):
        def complete(self, request):
            r = super().complete(request)
            if len(self.requests) == 1:
                r.update(tool_input={}, invalid_json="Expecting ',' delimiter：" + json.dumps(GOOD[sid])[:50])
            return r

    c = C(GOOD[sid], GOOD[sid])
    r = D.draft(s["statement"], [str(ROOT / p) for p in s["parts"]], c, model="fake")
    assert len(c.requests) == 2 and "JSON" in c.requests[1]["user"]
    assert r["repair"] and D.score(r, s["answer"])["errors"] == 0
