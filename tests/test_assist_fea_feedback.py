"""ADR-0212 F9-9 ①：用户的疑问 / 报错 → 回归题草稿（待审）；人确认后才进测试（同 golden 规矩）。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from assist import fea_feedback as FB
from assist import fea_report as R

ROOT = Path(__file__).resolve().parents[1]
NAME = "ls101-shaft-modal"


def _draft(tmp_path, **kw):
    s, r = R.load_fixture(NAME)
    p = FB.draft(s, r, kw.pop("question", "这根轴第一阶频率这么高对吗？"), base_dir=ROOT, out_dir=tmp_path / "pending",
                 today="2026-12-10", **kw)
    return s, r, p


def test_draft_records_question_study_and_result_fingerprint(tmp_path):
    s, r, p = _draft(tmp_path, asked_by="张工")
    case = json.loads(p.read_text(encoding="utf-8"))
    assert p.parent == tmp_path / "pending" and case["status"] == "pending" and case["confirmed_by"] is None
    assert case["question"] == "这根轴第一阶频率这么高对吗？" and case["asked_by"] == "张工" and case["kind"] == "question"
    assert case["study"] == s
    obs = case["observed"]
    assert obs["result_fingerprint"] == R.fingerprint(r["data"]) and obs["key_values"] == R.key_values(r)
    assert obs["verdicts"] == {st["id"]: st["trust"]["verdict"] for st in r["data"]["steps"] if st.get("trust")} and obs["verdicts"]
    assert all(f["sha256"] and len(f["sha256"]) == 64 for f in case["step_files"])
    assert not list(tmp_path.glob("pending/*.step"))                   # 草稿不复制零件（企业数据不自动进仓库）


def test_draft_refuses_wrong_inputs(tmp_path):
    s, r = R.load_fixture(NAME)
    with pytest.raises(FB.FeedbackError, match="原话"):
        FB.draft(s, r, "  ", base_dir=ROOT, out_dir=tmp_path)
    other = copy.deepcopy(s)
    other["name"] = "别的算例"
    with pytest.raises(FB.FeedbackError, match="不是用这份算例算的"):
        FB.draft(other, r, "对吗", base_dir=ROOT, out_dir=tmp_path)
    with pytest.raises(FB.FeedbackError, match="status"):
        FB.draft(s, {**r, "status": "failed"}, "对吗", base_dir=ROOT, out_dir=tmp_path)


def test_pending_drafts_are_never_collected_as_tests(tmp_path):
    _s, _r, p = _draft(tmp_path)
    assert FB.confirmed_cases(tmp_path) == []                         # 待审目录里的草稿不算回归题
    with pytest.raises(FB.FeedbackError, match="没有确认"):
        FB.replay(p)
    # 仓库里只有确认过的回归题，且每道都有确认人、可公开
    for c in FB.confirmed_cases():
        case = json.loads(c.read_text(encoding="utf-8"))
        assert case["confirmed_by"] and case["public_ok"] and case["status"] in ("open", "closed")


def test_confirm_needs_a_person_and_public_ok(tmp_path):
    _s, _r, p = _draft(tmp_path)
    with pytest.raises(FB.FeedbackError, match="确认人"):
        FB.confirm(p, by=" ", public_ok=True, into=tmp_path / "reg")
    with pytest.raises(FB.FeedbackError, match="公开"):
        FB.confirm(p, by="李工", into=tmp_path / "reg")
    assert not (tmp_path / "reg").exists()


def test_confirm_observed_copies_steps_and_locks_the_result(tmp_path):
    _s, r, p = _draft(tmp_path)
    c = FB.confirm(p, by="李工", public_ok=True, into=tmp_path / "reg")
    case = json.loads(c.read_text(encoding="utf-8"))
    assert case["status"] == "closed" and case["confirmed_by"] == "李工"
    assert case["expected"]["key_values"] == R.key_values(r) and case["expected"]["tolerance_rel"] == R.RECHECK_REL_TOL
    for b in case["study"]["bodies"]:
        assert (c.parent / b["step_path"]).is_file()
    assert FB.confirmed_cases(tmp_path / "reg") == [c]
    assert FB.compare(case, r)["verdict"] == "pass"
    with pytest.raises(FB.FeedbackError, match="已经有"):
        FB.confirm(p, by="李工", public_ok=True, into=tmp_path / "reg")


def test_confirm_corrected_marks_open_and_compare_fails_until_fixed(tmp_path):
    _s, r, p = _draft(tmp_path, kind="error", question="手算第一阶只有一半，结果错了")
    k = "m1.f1_hz"
    right = R.key_values(r)[k] / 2
    with pytest.raises(FB.FeedbackError, match="没有"):
        FB.confirm(p, by="李工", expect="corrected", values={"m1.nope": 1.0}, public_ok=True, into=tmp_path / "reg")
    with pytest.raises(FB.FeedbackError, match="关键量或可信度结论"):
        FB.confirm(p, by="李工", expect="corrected", public_ok=True, into=tmp_path / "reg")
    c = FB.confirm(p, by="李工", expect="corrected", values={k: right}, public_ok=True, into=tmp_path / "reg")
    case = json.loads(c.read_text(encoding="utf-8"))
    assert case["status"] == "open" and case["expected"]["key_values"][k] == right
    got = FB.compare(case, r)
    assert got["verdict"] == "fail" and [x["key"] for x in got["key_values"]["items"] if x["verdict"] == "fail"] == [k]
    gone = copy.deepcopy(r)
    gone["data"]["steps"] = gone["data"]["steps"][:1]
    assert FB.compare(case, gone)["verdict"] in ("unknown", "fail")       # 缺数据不判一致


def test_confirm_refuses_changed_step(tmp_path):
    s, r = R.load_fixture(NAME)
    stp = tmp_path / "part.step"
    stp.write_bytes((ROOT / s["bodies"][0]["step_path"]).read_bytes())
    s2 = copy.deepcopy(s)
    s2["bodies"][0]["step_path"] = str(stp)
    r2 = copy.deepcopy(r)
    r2["setup"] = s2
    p = FB.draft(s2, r2, "对吗", out_dir=tmp_path / "pending")
    stp.write_bytes(b"changed")
    with pytest.raises(FB.FeedbackError, match="已改动"):
        FB.confirm(p, by="李工", public_ok=True, into=tmp_path / "reg")
    assert not list((tmp_path / "reg").glob("*"))


def test_cli_question_and_confirm(tmp_path, capsys, monkeypatch):
    from assist import fea

    s, r = R.load_fixture(NAME)
    sp = tmp_path / "s.json"
    s2 = copy.deepcopy(s)
    for b in s2["bodies"]:
        b["step_path"] = str(ROOT / b["step_path"])
    r2 = copy.deepcopy(r)
    r2["setup"] = s2
    sp.write_text(json.dumps(s2, ensure_ascii=False), encoding="utf-8")
    rp = tmp_path / "r.json"
    rp.write_text(json.dumps(r2, ensure_ascii=False), encoding="utf-8")
    monkeypatch.delenv("FAP_FEA_REGRESSION_DIR", raising=False)
    assert fea.main(["question", str(sp), "--result", str(rp), "--text", "应力对吗"]) == 0
    d = Path(json.loads(capsys.readouterr().out)["draft"])
    assert d.parent == tmp_path / "fea-regression" / "pending"
    assert fea.main(["regress-confirm", str(d), "--by", "李工", "--into", str(tmp_path / "reg")]) == 2   # 没说可公开
    capsys.readouterr()
    assert fea.main(["regress-confirm", str(d), "--by", "李工", "--public", "--into", str(tmp_path / "reg")]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "closed"


def test_mcp_tool_writes_pending_draft(tmp_path):
    from mcp_server import tools

    s, r = R.load_fixture(NAME)
    s2 = copy.deepcopy(s)
    for b in s2["bodies"]:
        b["step_path"] = str(ROOT / b["step_path"])
    r2 = copy.deepcopy(r)
    r2["setup"] = s2
    out = tools.fea_question(s2, r2, "最大应力在键槽根部对吗", "question", str(tmp_path))
    assert out["status"] == "pending" and Path(out["draft"]).is_file() and "regress-confirm" in out["next"]
