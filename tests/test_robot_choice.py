"""由人选构型（ADR-0115 44.5.7.1）：原话、录制不变，采用 AI 同一轮提的另一个初筛通过的构型；选得不对就不采用。不联网、不调用 LLM。"""

from __future__ import annotations

import json
from pathlib import Path

from assist import gantry_case
from assist import robot_design as RD
from ingest.llm_extract import RecordedClient

ROOT = Path(__file__).resolve().parents[1]
B2 = ROOT / "examples" / "robots" / "sewing-loader-xyz"
BR = ROOT / "examples" / "robots" / "sewing-loader-xyz-bridge"


def _run(choice=None, by=None):
    text = (B2 / "requirement.txt").read_text(encoding="utf-8")
    return RD.design(text, RecordedClient(RD.RECORDINGS_DIR), choice=choice, chosen_by=by)


def test_same_text_and_recording_person_picks_the_other_candidate():
    a, b = _run(), _run((2, 1), "项目负责人")
    assert a["status"] == b["status"] == "pass" and a["chosen_candidate"] == 0 and b["chosen_candidate"] == 1
    assert "chosen_by" not in a and b["chosen_by"] == "项目负责人" and "不是 AI 推荐的构型 0" in b["chosen_note"]
    assert a["conditions"] == b["conditions"] and a["rounds"] == b["rounds"]                   # 条件、两轮构型与初筛一样
    assert "双侧支撑" in b["chosen"]["name"]


def test_bad_choice_is_not_taken():
    for ch in ((1, 1), (2, 5), (3, 0)):
        r = _run(ch)
        assert r["status"] == "bad_choice" and "chosen" not in r, ch


def test_saved_case_matches_and_case_runner_passes_the_choice(tmp_path):
    assert (BR / "requirement.txt").read_bytes() == (B2 / "requirement.txt").read_bytes()
    g = gantry_case.case_settings(BR)
    assert g["candidate"] == [2, 1] and g["x_support"] == "both_sides"
    saved = json.loads((BR / "out" / "concept-result.json").read_text(encoding="utf-8"))
    r = _run(tuple(g["candidate"]), g["chosen_by"])
    assert saved == json.loads(json.dumps(r))
    assert gantry_case.case_settings(tmp_path) == {}
    a = gantry_case.design_argv(BR, Path("rec"), None)
    assert a[a.index("--candidate") + 1] == "2.1" and a[a.index("--chosen-by") + 1] == g["chosen_by"] and a[-2:] == ["--replay", "rec"]
    assert "--candidate" not in gantry_case.design_argv(B2, Path("rec"), None)                 # 案例 B2 照旧按 AI 推荐
