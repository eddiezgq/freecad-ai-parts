"""AI 起草 F11 部分（细则-F11 决定 7，fea-draft/6）：螺栓连接、按面温度、疲劳设置的代码核对。

假客户端给“一个正确的 AI 会给的提议”和几种典型错误（缺扭矩系数、缺表面系数、温度单位写成 K、颗数与孔数对不上……），
测的是程序能不能把对的拼成算例、把缺的变成追问。不联网、不调用真实 LLM。
JT-CAP / JT-HSG 特征：端盖 F1–F4 = 四个光孔，F8 = +z 面（面 3），F10 = -z 面（面 5）；
壳体 F17 = 四个螺纹孔的孔组（面 7、9、10、11），F20 = +z 面（面 3），F22 = -z 面（面 5）。SH-30：F1 = Ø25 轴段，F4 / F5 = +z / -z 端面。
"""

from __future__ import annotations

import copy
import json

import pytest

from assist import fea_draft as D
from assist import fea_draft_f11 as F11
from tests.test_assist_fea_draft import ROOT, SAMPLES
from tests.test_fea_bench import _need_fea

PROPOSALS = json.loads((D.SAMPLES.parent / "good-proposals.json").read_text(encoding="utf-8"))["proposals"]
F11_IDS = ("S78-JT-bolts-torque", "S79-JT-bolts-no-K", "S80-SH30-face-temperature", "S81-SH30-fatigue",
           "S82-SH30-fatigue-no-factors", "S83-JT-bolts-preload-en", "S84-SH30-fatigue-pulsating", "S85-SH30-temperature-en")
GOOD = {k: PROPOSALS[k] for k in F11_IDS if not SAMPLES[k]["answer"]["questions"]}


@pytest.fixture(scope="module")
def parts():
    """几个零件一起识别（特征编号跨零件连续），与 draft() 一致"""
    _need_fea()
    from examples.apps import common as C

    lib = list(C.library().all())
    return {sid: D.part_features([str(ROOT / p) for p in SAMPLES[sid]["parts"]], lib) for sid in F11_IDS}


def _run(sid, proposal, parts):
    return D.verify(proposal, SAMPLES[sid]["statement"], parts[sid], response_id="fake", model="fake")


def _edit(sid, fn):
    p = copy.deepcopy(GOOD[sid])
    fn(p)
    return p


@pytest.mark.parametrize("sid", list(GOOD))
def test_correct_f11_proposal_scores_full(sid, parts):
    r = _run(sid, GOOD[sid], parts)
    sc = D.score(r, SAMPLES[sid]["answer"])
    assert sc["wrong_face"] == 0 and sc["missing"] == 0 and sc["wrong_value"] == 0 and not sc["extra"], (sc, r["rejected"])
    assert sc["questions_hit"] == sc["questions_expected"] and sc["steps_ok"], (sc, r["questions"])
    assert r["errors"] == [] and r["questions"] == [], (r["errors"], r["questions"])


def test_bolts_one_per_tapped_hole_with_area_and_material(parts):
    r = _run("S78-JT-bolts-torque", GOOD["S78-JT-bolts-torque"], parts)
    bolts = [c for c in r["study"]["connections"] if c["type"] == "bolt"]
    assert [c["id"] for c in bolts] == ["bolt1", "bolt2", "bolt3", "bolt4"]
    assert sorted(f for c in bolts for f in c["thread"]["faces"]) == [7, 9, 10, 11]
    c = bolts[0]
    assert c["stress_area_mm2"] == 36.6 and c["material"] == "42CrMo-QT" and c["property_class"] == "10.9"
    assert c["tightening_torque_nm"] == 25 and c["torque_coefficient"] == 0.2 and "preload_n" not in c
    assert c["head"] == {"body": "b1", "faces": [3]}


def test_bolt_torque_without_k_is_asked_not_assumed(parts):
    sid = "S79-JT-bolts-no-K"
    p = PROPOSALS[sid]
    r = _run(sid, p, parts)
    assert not [c for c in r["study"].get("connections") or [] if c["type"] == "bolt"]
    assert any("扭矩系数" in q for q in r["questions"])
    sc = D.score(r, SAMPLES[sid]["answer"])
    assert sc["missing"] == 0 and sc["questions_hit"] == sc["questions_expected"], (sc, r["questions"])


@pytest.mark.parametrize("edit, word", [
    (lambda p: p["items"][1].update(count={"value": 3, "quote": "4 颗 M8"}), "颗数"),
    (lambda p: p["items"][1].update(property_class="8.8"), "性能等级"),
    (lambda p: p["items"][1].update(size={"value": 8, "quote": "M8 螺栓"}), "规格"),
    (lambda p: p["items"][1].update(features_b=["F20"]), "螺纹孔"),
    (lambda p: p["items"][1].update(torque_coefficient={"value": 0.15, "quote": "扭矩系数 0.2"}), "扭矩系数"),
])
def test_bad_bolt_fields_are_asked(parts, edit, word):
    r = _run("S78-JT-bolts-torque", _edit("S78-JT-bolts-torque", edit), parts)
    assert not [c for c in r["study"].get("connections") or [] if c["type"] == "bolt"]
    assert any(word in q for q in r["questions"]), r["questions"]


def test_bolt_without_joint_interface_asks_bonded_or_contact(parts):
    r = _run("S78-JT-bolts-torque", _edit("S78-JT-bolts-torque", lambda p: p["items"].pop(2)), parts)
    assert any("接合面" in q for q in r["questions"])


def test_face_temperature_in_kelvin_is_rejected(parts):
    sid = "S80-SH30-face-temperature"
    p = _edit(sid, lambda p: p["items"][2].update(temperature={"value": 90, "quote": "接电机，温度 90"}))
    r = _run(sid, p, parts)
    temps = [x for x in r["study"]["loads"] if x["type"] == "face_temperature"]
    assert len(temps) == 1 and temps[0]["temperature_c"] == 20


def test_fatigue_cycles_from_per_day_and_years(parts):
    r = _run("S81-SH30-fatigue", GOOD["S81-SH30-fatigue"], parts)
    assert r["study"]["fatigue"] == {"loading": "fully_reversed", "cycles_required": 2000 * F11.DAYS_PER_YEAR * 10,
                                     "surface_factor": 0.9, "size_factor": 0.85}
    assert any(b["target"] == "/fatigue" for b in r["study"]["provenance"]["basis"])


def test_fatigue_missing_factors_are_asked(parts):
    sid = "S82-SH30-fatigue-no-factors"
    p = PROPOSALS[sid]
    r = _run(sid, p, parts)
    assert "fatigue" not in r["study"]
    sc = D.score(r, SAMPLES[sid]["answer"])
    assert sc["questions_hit"] == sc["questions_expected"], (sc, r["questions"])


def test_fatigue_loading_word_must_match(parts):
    sid = "S81-SH30-fatigue"
    p = _edit(sid, lambda p: p["fatigue"].update(loading="pulsating"))
    r = _run(sid, p, parts)
    assert "fatigue" not in r["study"] and r["questions"]


def test_count_multipliers():
    st = "要求 100 万次，或者 2 million cycles"
    ins = lambda q, s: q in s
    assert F11._count({"value": 100, "quote": "100 万次"}, st, ins) == (1e6, None)
    assert F11._count({"value": 2, "quote": "2 million cycles"}, st, ins) == (2e6, None)
    assert F11._count({"value": 3, "quote": "100 万次"}, st, ins)[0] is None


@pytest.mark.parametrize("head, thread", [(["F5"], ["F17"]), (["F1", "F2", "F3", "F4"], ["F12", "F14", "F15", "F16"])])
def test_bolt_head_given_as_clearance_holes_maps_to_end_face(parts, head, thread):
    """螺栓头一侧选了光孔（或光孔的孔组）：取光孔开口、离螺纹一侧远的端面（端盖 +z 面，面 3）——DeepSeek 12-20 录制这样写"""
    sid = "S78-JT-bolts-torque"
    p = _edit(sid, lambda p: p["items"][1].update(features=head, features_b=thread))
    r = _run(sid, p, parts)
    bolts = [c for c in r["study"]["connections"] if c["type"] == "bolt"]
    assert len(bolts) == 4 and all(c["head"]["faces"] == [3] for c in bolts), r["questions"]
    assert sorted(f for c in bolts for f in c["thread"]["faces"]) == [7, 9, 10, 11]
    sc = D.score(r, SAMPLES[sid]["answer"])
    assert sc["errors"] == 0, sc


def test_fatigue_written_as_an_item_is_lifted(parts):
    sid = "S81-SH30-fatigue"

    def edit(p):
        p["items"].append({"type": "fatigue", "quote": "正反转交替，每天 2000 次", **p.pop("fatigue")})
    r = _run(sid, _edit(sid, edit), parts)
    assert r["study"]["fatigue"]["cycles_required"] == 2000 * F11.DAYS_PER_YEAR * 10
    assert D.score(r, SAMPLES[sid]["answer"])["errors"] == 0
