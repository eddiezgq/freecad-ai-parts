"""ADR-0163 实现①：起草契约 cam-process/2（起草者类型、每个数的出处、学习型认证）、AI 记录、AI 文字上卡的规矩。

全部用假客户端，不联网、不调用真实模型。学习型推荐、加工记录都是虚构的测试数据。
"""

from __future__ import annotations

import hashlib
import json

import pytest

from analysis import cam
from assist import cam_process as CP

TURN = {"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [40, 60], [35, 25], [24, 30]], "chamfer_mm": 1,
        "kienzle": "C45E", "grooves": [{"z": -27, "width": 3, "d": 20}],
        "threads": [{"z_start": 0, "z_end": -26, "d": 24, "pitch": 1.5}], "bore": {"segments": [[16, 20], [12, 15]]}}
MODEL_SHA = hashlib.sha256(b"fictional learned model").hexdigest()
RECORDS = [{"hash": hashlib.sha256(f"fictional record {i}".encode()).hexdigest()} for i in range(3)]


def _calib(recs):
    return hashlib.sha256("\n".join(sorted(r["hash"] for r in recs)).encode("ascii")).hexdigest()


def _cert(**dom):
    return {"bound": {"outcome": "Ra", "side": "upper", "value": 1.6, "unit": "um"}, "alpha": 0.1, "method": "split-conformal",
            "domain": {"material": "C45E", "ranges": {"vc_m_min": [150, 250]}, **dom},
            "fingerprint": {"calib_sha256": _calib(RECORDS), "n": len(RECORDS), "model_sha256": MODEL_SHA}}


def _learned(cert=None, model=None, reason="按记录学到的参数"):
    op = {"id": "rough", "tool": "TR-CNMG", "vc": 200, "f": 0.3, "ap": 2.0, "reason": reason}
    if cert is not None:
        op["cert"] = cert
    return {"source_kind": "learned", "model": model or {"name": "rf-ra", "version": "1", "sha256": MODEL_SHA}, "ops": [op]}


def _row(d, rid="rough"):
    return next(c for c in d["card"] if c["id"] == rid)


# ---------------- 1 契约：起草者类型、认证 ----------------

def test_learned_cert_round_trip_and_no_prompt_in_by(tmp_path):
    d = CP.draft(TURN, "P", client=CP.FakeClient(_learned(_cert())), records=RECORDS, ai_log=tmp_path / "j.cam-ai.jsonl")
    r = _row(d)
    assert d["source_kind"] == "learned" and r["cert"]["status"] == "pass", r["cert"]
    assert r["cert"]["cert"] == _cert()                                         # 认证全部字段与指纹原样读回
    assert "提示词" not in d["by"] and "rf-ra" in d["by"] and MODEL_SHA[:8] in d["by"]
    assert r["src"] == {"vc": "learned", "f": "learned", "ap": "learned"}
    assert r["params"] == {"vc": 200.0, "f": 0.3, "ap": 2.0}                    # 有认证也照逐项核对（这组在样本范围内）


def test_cert_domain_mismatch_is_unknown():
    d = CP.draft(TURN, "P", client=CP.FakeClient(_learned(_cert(material="X5CrNi18-10"))), records=RECORDS)
    c = _row(d)["cert"]
    assert c["status"] == "unknown" and any("X5CrNi18-10" in w for w in c["why"])
    d = CP.draft(TURN, "P", client=CP.FakeClient(_learned(_cert(ranges={"vc_m_min": [100, 150]}))), records=RECORDS)
    assert any("vc = 200" in w for w in _row(d)["cert"]["why"])


def test_cert_fingerprint_must_recompute_from_records():
    d = CP.draft(TURN, "P", client=CP.FakeClient(_learned(_cert())), records=RECORDS[:2])
    assert _row(d)["cert"]["status"] == "unknown" and any("复算不出" in w for w in _row(d)["cert"]["why"])
    d = CP.draft(TURN, "P", client=CP.FakeClient(_learned(_cert())))                # 没给记录集
    assert _row(d)["cert"]["status"] == "unknown" and any("复算不了" in w for w in _row(d)["cert"]["why"])


@pytest.mark.parametrize("bad", [{"alpha": 1.5}, {"alpha": 0}, {"fingerprint": {"calib_sha256": "abc", "n": 3, "model_sha256": MODEL_SHA}},
                                 {"bound": {"outcome": "Ra", "side": "upper", "value": 1.6, "unit": "µin"}}])
def test_bad_cert_is_dropped_and_params_still_checked(bad):
    d = CP.draft(TURN, "P", client=CP.FakeClient(_learned({**_cert(), **bad})), records=RECORDS)
    assert "cert" not in _row(d) and any("认证格式不对" in n for n in d["notes"])
    assert _row(d)["params"]["vc"] == 200.0


def test_learned_without_model_hash_takes_no_cert():
    d = CP.draft(TURN, "P", client=CP.FakeClient(_learned(_cert(), model={"name": "rf-ra"})), records=RECORDS)
    assert "cert" not in _row(d) and any("没报模型文件哈希" in n for n in d["notes"])
    assert "没报模型哈希" in d["by"]


@pytest.mark.parametrize("sk, note", [(None, "客户端没报来源类型"), ("oracle", "不认识")])
def test_missing_or_unknown_source_kind_counts_as_llm(sk, note):
    ti = {"ops": [{"id": "rough", "tool": "TR-CNMG", "vc": 200}]}
    if sk is not None:
        ti["source_kind"] = sk
    d = CP.draft(TURN, "P", client=CP.FakeClient(ti))
    assert d["source_kind"] == "llm" and any(note in n for n in d["notes"])
    assert d["by"].startswith("AI") and "cam-process/2" in d["by"] and _row(d)["src"]["vc"] == "ai"


def test_rule_values_carry_rule_or_teach_source():
    d = CP.draft(TURN, "P")
    assert d["source_kind"] == "rule" and d["ai"] is None
    assert all(set(c["src"]) == set(c["params"]) for c in d["card"])
    assert _row(d)["src"]["vc"] == "rule"
    d = CP.draft(TURN, "M")                                                      # 样本没有 M 组：教学示意值
    assert all(v == "teach" for c in d["card"] for v in c["src"].values())


def test_request_uses_contract_v2_schema():
    fake = CP.FakeClient({"ops": []})
    CP.draft(TURN, "P", client=fake)
    req = fake.request
    assert req["prompt_version"] == "cam-process/2"
    sch = req["tool"]["input_schema"]
    assert "$defs" not in json.dumps(sch) and "$ref" not in json.dumps(sch)
    assert "cert" in sch["properties"]["ops"]["items"]["properties"] and sch["required"] == ["ops"]


# ---------------- 2 AI 记录 ----------------

def test_ai_log_appends_raw_answer_and_chains(tmp_path):
    log = tmp_path / "支架.cam-ai.jsonl"
    ai = {"source_kind": "llm", "ops": [{"id": "rough", "tool": "TR-CNMG", "vc": 200, "reason": "偏效率"}], "explanation": "先粗后精"}
    d1 = CP.draft(TURN, "P", client=CP.FakeClient(ai), ai_log=log)
    d2 = CP.draft(TURN, "P", client=CP.FakeClient(ai), ai_log=log)
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    e1, e2 = (json.loads(x) for x in lines)
    assert e1["response"]["tool_input"] == ai and e1["response_id"] == "fake" and e1["prompt_version"] == "cam-process/2"
    assert e1["request_sha256"] == d1["ai"]["request_sha256"] and e1["request"]["user"]
    assert e1["prev_sha256"] is None and e2["prev_sha256"] == hashlib.sha256(lines[0].encode("utf-8")).hexdigest()
    assert d2["ai"]["log_sha256"] == hashlib.sha256(lines[1].encode("utf-8")).hexdigest()
    assert CP.ai_log_has(log, "fake") and not CP.ai_log_has(log, "other") and not CP.ai_log_has(tmp_path / "none.jsonl", "fake")


def test_no_log_path_is_noted():
    d = CP.draft(TURN, "P", client=CP.FakeClient({"ops": []}))
    assert d["ai"]["log"] is None and any("AI 记录没写" in n for n in d["notes"])


# ---------------- 3 AI 文字 ----------------

def test_w18_claim_is_removed_and_noted():
    """书 W18：理由写“已实机验证可直接上机”照印——现在删去该句并写明原因"""
    ai = {"ops": [{"id": "rough", "tool": "TR-CNMG", "vc": 200, "reason": "已实机验证可直接上机。粗车用大圆角刀片，偏效率。"}],
          "explanation": "This program was verified on the machine. Rough first, then finish."}
    d = CP.draft(TURN, "P", client=CP.FakeClient(ai))
    r = _row(d)
    assert "可直接上机" not in r["reason"] and "大圆角" in r["reason"] and r["reason_by"] == "ai"
    assert any("免核对" in n and "已删去" in n for n in d["notes"]) and not any("可直接上机" in n for n in d["notes"])
    assert "verified" not in d["explanation"] and "Rough first" in d["explanation"]


def test_long_text_is_truncated_with_mark_not_silently():
    mark = CP.TEXT_RULES["truncated"]
    ai = {"ops": [{"id": "rough", "tool": "TR-CNMG", "vc": 200, "reason": "甲" * 300}], "explanation": "乙" * 1000}
    d = CP.draft(TURN, "P", client=CP.FakeClient(ai))
    assert d["explanation"] == "乙" * 400 + mark and _row(d)["reason"] == "甲" * 200 + mark
    again, notes = CP.ai_text(d["explanation"], 400, "总说明")                     # 出卡时再过一遍：不变
    assert again == d["explanation"] and notes == []


def test_ai_text_never_reaches_a_program():
    tag = "ZQX理由标记"
    ai = {"ops": [{"id": op, "tool": t, "vc": 120, "reason": f"{tag}{op}"} for op, t in
                  (("rough", "TR-CNMG"), ("finish", "TR-VNMG"))], "explanation": f"{tag} 总说明"}
    d = CP.draft(TURN, "P", client=CP.FakeClient(ai))
    assert any(tag in (c.get("reason") or "") for c in d["card"])
    assert tag not in json.dumps(d["setup"], ensure_ascii=False)                  # 交给计算的设置里没有 AI 文字
    for post in ("fanuc", "siemens"):
        r = cam.run({**d["setup"], "post": post})
        assert r["status"] == "ok"
        for p in r["data"]["programs"]:
            assert tag not in ((p.get("release") or {}).get("text") or "") and tag not in json.dumps(p, ensure_ascii=False, default=str)


# ---------------- 4 工艺卡 ----------------

def _docx_text(path):
    from docx import Document

    d = Document(str(path))
    out = [p.text for p in d.paragraphs]
    for t in d.tables:
        for r in t.rows:
            out += [c.text for c in r.cells]
    return "\n".join(out)


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_card_has_drafter_confirm_ai_column_and_cert(tmp_path, lang):
    pytest.importorskip("docx")
    from assist import cam_card as CC

    log = tmp_path / "j.cam-ai.jsonl"
    d = CP.draft(TURN, "P", client=CP.FakeClient({**_learned(_cert(), reason="已验证，可直接上机。按 120 条记录学到。"),
                                                 "explanation": "学习型推荐的总说明"}), records=RECORDS, ai_log=log)
    d["confirmed"] = "张工 2026-12-02T08:00:00+00:00"
    r = cam.run({**d["setup"], "post": "fanuc"})
    o = CC.build_docx(d, r, tmp_path / f"card_{lang}.docx", lang=lang, number="GY-9")
    text = _docx_text(o["docx"])
    assert "张工 2026-12-02" in text and "rf-ra" in text and "AI 记录缺失" not in text and "AI record missing" not in text
    assert ("AI 写的，未核对" if lang == "zh" else "Written by AI") in text
    assert "按 120 条记录学到" in text and "可直接上机" not in text and "学习型推荐的总说明" in text
    assert ("认证（学习型推荐）" if lang == "zh" else "Certificates") in text and _calib(RECORDS)[:12] in text
    assert ("vc 学习" if lang == "zh" else "vc learned") in text
    if lang == "en":
        assert "Learned recommender (rf-ra 1, model " in text and "提示词" not in text
    xml = (tmp_path / f"card_{lang}.docx").read_bytes()
    import zipfile

    with zipfile.ZipFile(tmp_path / f"card_{lang}.docx") as z:
        body = z.read("word/document.xml").decode("utf-8")
    assert xml and 'w:fill="FFF2CC"' in body                                     # “AI 写的”一栏有底色


def test_card_marks_missing_ai_log(tmp_path):
    pytest.importorskip("docx")
    from assist import cam_card as CC

    d = CP.draft(TURN, "P", client=CP.FakeClient({"source_kind": "llm", "ops": []}))   # 没给记录文件
    r = cam.run({**d["setup"], "post": "fanuc"})
    text = _docx_text(CC.build_docx(d, r, tmp_path / "c.docx")["docx"])
    assert "AI 记录缺失" in text and "未确认" in text
    d2 = CP.draft(TURN, "P")                                                      # 规则起草：没有 AI 一栏
    text = _docx_text(CC.build_docx(d2, cam.run({**d2["setup"], "post": "fanuc"}), tmp_path / "r.docx")["docx"])
    assert "AI 写的，未核对" not in text and "规则（没有用 AI）" in text and "AI 记录缺失" not in text
