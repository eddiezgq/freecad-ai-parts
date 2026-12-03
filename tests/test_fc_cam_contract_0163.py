"""ADR-0163 实现①在加工树里：AI 起草默认写 AI 记录（<作业名>.cam-ai.jsonl）、起草者与确认人分栏、每个数的出处（人改过记“人改”）。

假客户端，不联网、不调用真实模型。
"""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.freecad


def _shaft(doc):
    import FreeCAD as App
    import Part

    pts = [[0, 30], [30, 30], [30, 44], [50, 44], [50, 36], [80, 36]]
    L = pts[-1][0]
    poly = [App.Vector(0, 0, -L)] + [App.Vector(d / 2.0, 0, z - L) for z, d in pts] + [App.Vector(0, 0, 0), App.Vector(0, 0, -L)]
    m = doc.addObject("Part::Feature", "Shaft")
    m.Shape = Part.Face(Part.makePolygon(poly)).revolve(App.Vector(0, 0, 0), App.Vector(0, 0, 1), 360).removeSplitter()
    doc.recompute()
    return m


def test_ai_draft_writes_record_and_card_columns(tmp_path, monkeypatch):
    import FreeCAD as App

    from assist import cam_process as CP
    from freecad_addon.fc import cam_objects as CO

    monkeypatch.setenv("FAP_CAM_AI_DIR", str(tmp_path / "ai"))
    monkeypatch.setenv("FAP_RECORDS", str(tmp_path / "records"))
    monkeypatch.setenv("FAP_USER", "测试工程师")
    doc = App.newDocument("contract0163")
    try:
        job = CO.new_job(doc, _shaft(doc), "turn", machine="EX-LATHE")
        fake = CP.FakeClient({"source_kind": "llm", "ops": [{"id": "rough", "tool": "TR-CNMG", "vc": 200, "reason": "偏效率。已实机验证。"}],
                              "explanation": "先粗后精"})
        d = CO.draft(job, fake)
        logs = list((tmp_path / "ai").glob("*.cam-ai.jsonl"))
        assert len(logs) == 1 and d["ai"]["log"] == str(logs[0])                  # 界面路径默认就写，不要“录制目录”
        entry = json.loads(logs[0].read_text(encoding="utf-8").splitlines()[0])
        assert entry["response"]["tool_input"]["explanation"] == "先粗后精" and entry["response_id"] == "fake"
        info = json.loads(job.DraftInfo)
        assert info["by"].startswith("AI") and "响应 fake" in info["by"] and info["ai"]["log_sha256"]

        cd = CO.card_doc(job)
        assert cd["by"] == info["by"] and "未确认" in cd["confirmed"]
        rough = next(r for r in cd["card"] if r["id"] == "rough")
        assert rough["src"]["vc"] == "ai" and rough["reason_by"] == "ai" and "已实机验证" not in rough["reason"]
        assert all(r["src"] for r in cd["card"])

        for s in CO.setups(job):
            for o in CO.ops(s):
                CO.confirm(o)
        cd = CO.card_doc(job)
        assert cd["confirmed"].startswith("测试工程师 ") and "未确认" not in cd["confirmed"]
        assert all(o.ConfirmedBy == "测试工程师" and o.ConfirmedAt for s in CO.setups(job) for o in CO.ops(s))

        op = next(o for s in CO.setups(job) for o in CO.ops(s) if o.OpKind == "rough")
        op.Vc = 180.0                                                              # 人在界面改了数
        rough = next(r for r in CO.card_doc(job)["card"] if r["id"] == "rough")
        assert rough["src"]["vc"] == "human" and rough["src"]["f"] != "human"

        job.DraftInfo = ""                                                         # 旧文档：没记起草者
        assert CO.card_doc(job)["by"] == "起草者没记录（旧文档）"
    finally:
        App.closeDocument(doc.Name)


def test_rule_draft_records_rule_source(tmp_path, monkeypatch):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    monkeypatch.setenv("FAP_CAM_AI_DIR", str(tmp_path / "ai"))
    doc = App.newDocument("contract0163r")
    try:
        job = CO.new_job(doc, _shaft(doc), "turn", machine="EX-LATHE")
        CO.draft(job)
        assert not (tmp_path / "ai").exists()                                     # 规则起草不写 AI 记录
        cd = CO.card_doc(job)
        assert cd["by"] == "规则（没有用 AI）" and cd["ai"] is None
        assert {v for r in cd["card"] for v in r["src"].values()} <= {"rule", "teach"}
    finally:
        App.closeDocument(doc.Name)
