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
