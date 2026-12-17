"""ADR-0265 65a：放行程序报文 wqo-cam-program/1（对方格式：wenquest-ops docs/integration-api.md 第 4 章）。

只组包、不联网。用真算出来的车削程序：未确认的未知项、占位程序号、零件号空、正文被改过都不发，说清缺什么。"""

from __future__ import annotations

import copy

from analysis import cam
from analysis.cam import postproc as P
from analysis.cam import quality_link as Q
from tests.test_cam_identity_0163 import _released, _setup

# 对方文档 4 章 43a 的示例里出现的全部字段（必填：item_code、program_no、text）
OPS_FIELDS = {"format", "item_code", "program_no", "operation", "drawing_no", "drawing_rev", "cam_version", "post",
              "fingerprint", "program_sha256", "text", "note"}


def _ok():
    return _released({**_setup(program_numbers=[2001, 2002], drawing_no="WQ-K1", drawing_rev="B"), "post": "fanuc"})


def test_released_program_makes_the_ops_message():
    r = _ok()
    doc, miss = Q.program(r, 0, operation="30")
    assert miss == [] and doc is not None
    rel = r["data"]["programs"][0]["release"]
    assert set(doc) <= OPS_FIELDS and {"item_code", "program_no", "text"} <= set(doc)
    assert doc["format"] == "wqo-cam-program/1"
    assert doc["item_code"] == "支架轴 K1" and doc["program_no"] == "O2001" and doc["operation"] == "30"
    assert doc["drawing_no"] == "WQ-K1" and doc["drawing_rev"] == "B"
    assert doc["text"] == rel["text"] and doc["post"] == "fanuc"
    # 对方按同一规则（ADR-0163 第 5 节）复算哈希；带上的必须对得上，否则 422
    assert doc["program_sha256"] == rel["sha256"] == P.program_sha256(rel["text"])
    assert doc["cam_version"] == rel["cam_version"] and doc["fingerprint"] == rel["fingerprint"]
    assert "note" not in doc                                   # 没给的不写空串
    assert Q.summary(doc).startswith(f"支架轴 K1 O2001 {rel['sha256'][:16]}")


def test_no_release_no_message():
    r = cam.run(_setup(program_numbers=[2001, 2002]))           # 没设后处理：没有正式程序
    doc, miss = Q.program(r, 0)
    assert doc is None and "没出正式程序" in miss[0]
    assert Q.program(r, 9)[1][0].startswith("没有第 10 个程序")


def test_placeholder_number_and_unconfirmed_unknowns_block():
    r = cam.run({**_setup(), "post": "fanuc"})                  # 程序号占位、未知项没确认
    doc, miss = Q.program(r, 0)
    assert doc is None
    assert any("O1001 是占位" in m for m in miss) and any("未知项没逐条确认" in m for m in miss)
    r = _released({**_setup(), "post": "fanuc"})                # 未知项确认了，程序号仍是占位：照样不发
    doc, miss = Q.program(r, 0)
    assert doc is None and len(miss) == 1 and "占位" in miss[0]


def test_missing_item_and_edited_text_block():
    r = copy.deepcopy(_ok())
    r["setup"]["item"] = "  "
    rel = r["data"]["programs"][0]["release"]
    rel["text"] = rel["text"].replace("M30", "M30\nG0 X999.")   # 有人改过正文，哈希对不上
    doc, miss = Q.program(r, 0)
    assert doc is None
    assert any("零件号空" in m for m in miss) and any("SHA-256 对不上" in m for m in miss)


def test_text_over_the_servers_limit_blocks(monkeypatch):
    r = _ok()
    monkeypatch.setattr(Q, "MAX_TEXT", 10)
    doc, miss = Q.program(r, 0)
    assert doc is None and "上限 10" in miss[0]


# ---------------- 发送（假 opener，不联网） ----------------

class _Resp:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


def test_send_program_posts_with_token_and_logs(tmp_path, monkeypatch):
    import json

    from freecad_addon.core import quality_client as C

    monkeypatch.setenv("WQO_URL", "http://q.test/")
    monkeypatch.setenv("WQO_TOKEN", "tok-1")
    doc, _ = Q.program(_ok(), 0)
    seen = {}

    def opener(req, timeout):
        seen.update(url=req.full_url, method=req.method, auth=req.get_header("Authorization"),
                    body=json.loads(req.data.decode("utf-8")))
        return _Resp(b'{"program_id": 7, "status": "pending", "duplicate": false}')

    log = tmp_path / "job.cam-quality.jsonl"
    ans = C.send_program(doc, log=log, opener=opener)
    assert ans["program_id"] == 7
    assert seen["url"] == "http://q.test/api/integration/v1/programs" and seen["method"] == "POST"
    assert seen["auth"] == "Bearer tok-1" and seen["body"] == doc
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert rec["program_sha256"] == doc["program_sha256"] and rec["answer"]["status"] == "pending"
    assert "text" not in rec                                     # 日志只记摘要，不再存一份程序


def test_send_without_server_or_refused(monkeypatch):
    import io
    import urllib.error

    import pytest

    from freecad_addon.core import quality_client as C

    monkeypatch.delenv("WQO_URL", raising=False)
    monkeypatch.delenv("WQO_TOKEN", raising=False)
    with pytest.raises(C.QualityError, match="先在“质量服务器”里填地址"):
        C.call("POST", "/x", {})

    def refuse(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 422, "bad", {}, io.BytesIO(b'{"detail": "program_sha256 does not match"}'))

    with pytest.raises(C.QualityError, match="拒收（422）.*does not match"):
        C.call("POST", "/x", {}, opener=refuse, url="http://q.test", token="t")


# ---------------- 65b 工序表与特性对应 wqo-cam-operations/1 ----------------

def _plan(r, ops=("30", "40")):
    """每个程序一道工序；工步 = 程序里用到的每把刀，特征由人指定（这里按刀号给名字）。"""
    from analysis.cam import progsheet as PS

    out = []
    for p, no in zip(r["data"]["programs"], ops, strict=True):
        used = list(PS.offsets(p["release"]["text"], lathe=True))
        out.append({"operation": no, "name": p.get("title", ""),
                    "steps": [{"tool": t, "content": f"T{t} 工步", "features": [f"f{t}"]} for t in used]})
    return out


def test_operations_table_matches_the_ops_format():
    r = _ok()
    plan = _plan(r)
    first = plan[0]["steps"][-1]["features"][0]
    doc, miss = Q.operations(r, plan, {"3": [first], "5": ["没人加工"], "7": []})
    assert miss == [] and doc is not None
    # 对方文档 4 章 43b 示例的字段
    assert set(doc) <= {"format", "item_code", "drawing_no", "drawing_rev", "cam_version", "note", "operations", "characteristics"}
    assert doc["format"] == "wqo-cam-operations/1" and doc["item_code"] == "支架轴 K1"
    assert doc["drawing_no"] == "WQ-K1" and doc["drawing_rev"] == "B"
    o = doc["operations"][0]
    assert set(o) == {"operation", "name", "machine", "program_no", "steps"}
    assert o["operation"] == "30" and o["program_no"] == "O2001" and o["machine"] == r["data"]["machine"]["id"]
    assert [d["operation"] for d in doc["operations"]] == ["30", "40"]
    s = o["steps"][0]
    assert set(s) == {"step", "tool", "content", "features"} and s["step"] == "S1" and s["tool"].startswith("T")
    assert doc["characteristics"] == [{"no": "3", "features": [first]}, {"no": "5", "features": ["没人加工"]},
                                      {"no": "7", "features": []}]
    # 对得上的规则与对方 cam_rules.map_chars 一致：有特征、且有工步加工其中之一；其余照发，对方显示“未对上”
    assert Q.tied(doc) == ["3"]
    assert Q.ops_summary(doc) == f"支架轴 K1 工序表 2 道工序 · {sum(len(x['steps']) for x in doc['operations'])} 步 · 特性对上 1 / 3"


def test_operations_table_blocks_what_it_cannot_tie():
    r = _ok()
    plan = _plan(r)
    assert "每个程序一项" in Q.operations(r, plan[:1], {})[1][0]
    bad = copy.deepcopy(plan)
    bad[1]["operation"] = " "
    bad[0]["steps"].append({"tool": 99, "content": "没有这把刀", "features": ["x"]})
    doc, miss = Q.operations(r, bad, {})
    assert doc is None
    assert any("第 2 个程序没写工厂的工序号" in m for m in miss)
    assert any("T99 不在程序 O2001 里" in m for m in miss)
    dup = copy.deepcopy(plan)
    dup[1]["operation"] = "30"
    assert any("工序号 30 写了两次" in m for m in Q.operations(r, dup, {})[1])
    # 程序不能放行（同 65a）：工序表也不发
    r2 = _released({**_setup(), "post": "fanuc"})
    doc, miss = Q.operations(r2, _plan(r2), {})
    assert doc is None and any("占位" in m for m in miss)


def test_characteristic_lines_written_by_a_person():
    chars, errs = Q.parse_chars("3: needle_lo, needle_hi\n# 注释\n\n5：孔A，孔B、孔C\n坏行\n3: again\n")
    assert chars == {"3": ["needle_lo", "needle_hi"], "5": ["孔A", "孔B", "孔C"]}
    assert len(errs) == 2 and "第 5 行" in errs[0] and "写了两次" in errs[1]
    assert Q.names(" a , a,，b ") == ["a", "b"] and Q.names(None) == []


def test_send_operations_posts_and_logs_summary(tmp_path, monkeypatch):
    import json

    from freecad_addon.core import quality_client as C

    monkeypatch.setenv("WQO_URL", "http://q.test")
    monkeypatch.setenv("WQO_TOKEN", "tok-1")
    r = _ok()
    doc, _ = Q.operations(r, _plan(r), {"3": ["f1"]})
    seen = {}

    def opener(req, timeout):
        seen.update(url=req.full_url, body=json.loads(req.data.decode("utf-8")))
        return _Resp(b'{"table_id": 4, "duplicate": false, "counts": {"mapped": 1}}')

    log = tmp_path / "job.cam-quality.jsonl"
    assert C.send_operations(doc, log=log, opener=opener)["table_id"] == 4
    assert seen["url"] == "http://q.test/api/integration/v1/operations" and seen["body"] == doc
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert rec["what"] == "operations" and rec["operations"] == ["30", "40"] and rec["characteristics"] == 1
