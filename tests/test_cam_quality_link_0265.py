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


# ---------------- 65c 刀补提议与首件 ----------------

def _gov(kind="good"):
    from tests.test_cam_record_0163 import _case

    return _case(kind)


def _offset(kind="good", **kw):
    p, ctx = _gov(kind)
    p = {**p, "by": "rule"}
    args = {"item_code": "HSG-LS-U", "operation": "40", "characteristic": "3", "reason": "三件平均偏大"} | kw
    return Q.offset(p, ctx, **args)


def test_offset_matches_the_offset_format_and_carries_six_checks():
    doc, miss = _offset()
    assert miss == []
    assert doc["format"] == "wqo-cam-offset/1" and doc["item_code"] == "HSG-LS-U" and doc["operation"] == "40"
    assert doc["machine"] == "LATHE-01" and doc["tool"] == "T0101-CNMG120408"      # 缺省取检查上下文里的机床与刀
    assert doc["register"] == "T0101" and doc["axis"] == "X" and doc["drafted_by"] == "rule"
    assert [c["no"] for c in doc["checks"]] == [1, 2, 3, 4, 5, 6]
    assert {c["result"] for c in doc["checks"]} == {"pass"} and doc["characteristic"] == "3"


def test_failed_checks_are_sent_as_fail_not_withheld():
    """检查没过也照发，由质量一侧拦：方向反了 → 第 4 条 fail；累计超了 → 第 6 条 fail"""
    for kind, no in (("sign", 4), ("total", 6), ("wrong_reg", 1), ("stale_edge", 2)):
        doc, miss = _offset(kind)
        assert miss == [], kind
        res = {c["no"]: c["result"] for c in doc["checks"]}
        assert res[no] == "fail" and doc["checks"][no - 1]["text"] != "通过", kind


def test_unknowns_stay_unknown_and_uncomputed_checks_are_said():
    p, ctx = _gov()
    ctx["limits"] = {}                                   # 企业没配：3、5、6 条未知，不当通过
    doc, _ = Q.offset({**p, "by": "person"}, ctx, item_code="X")
    res = {c["no"]: c["result"] for c in doc["checks"]}
    assert res[3] == res[5] == res[6] == "unknown" and res[1] == res[4] == "pass"
    doc, _ = _offset("stale_edge")                       # 依据全是旧刃口：没往下算，3–6 写 unknown 并说明
    assert all(c["result"] == "unknown" and "没算" in c["text"] for c in doc["checks"][2:])


def test_offset_blocks_only_on_format():
    p, ctx = _gov()
    _, miss = Q.offset({**p, "by": "ai"}, ctx, item_code="")
    assert any("零件号空" in m for m in miss)
    _, miss = Q.offset({**p, "by": "AI 起草"}, ctx, item_code="X")
    assert any("起草者要写" in m for m in miss)
    _, miss = Q.offset({**p, "by": "rule", "delta_mm": 0}, ctx, item_code="X")
    assert any("不为 0" in m for m in miss)
    _, miss = _offset("nan")
    assert miss


def test_offset_is_accepted_by_the_quality_side_rules():
    """对方 cam_offsets.receive 的入口条件逐条核对（对方代码要数据库，这里按它的规则写）"""
    doc, _ = _offset("gain15")
    assert doc["format"] == "wqo-cam-offset/1"
    for k in ("item_code", "machine", "tool", "register", "axis"):
        assert doc[k] and len(doc[k]) <= 80
    assert doc["delta_mm"] != 0 and abs(doc["delta_mm"]) < 100 and doc["drafted_by"] in ("rule", "ai", "person")
    assert all(c["result"] in ("pass", "fail", "unknown") for c in doc["checks"])
    assert {c["no"] for c in doc["checks"]} == set(range(1, 7))


def test_rule_delta_from_quality_measurements():
    vals = [{"value": 40.0 - 0.0125 + 0.008, "min": 39.975, "max": 40.0} for _ in range(3)]   # 直径偏大 8 μm
    d, why = Q.rule_delta(vals, reg_mode="diameter", meas_mode="diameter")
    assert d == -0.008 and "+8.0 μm" in why
    d, _ = Q.rule_delta(vals, reg_mode="radius", meas_mode="diameter")
    assert d == -0.004                                   # 半径寄存器补一半
    d, why = Q.rule_delta([{"value": 40.0 - 0.0125 + 0.0004, "min": 39.975, "max": 40.0}], reg_mode="diameter",
                          meas_mode="diameter")
    assert d is None and "不用补" in why
    assert Q.rule_delta(vals, reg_mode=None, meas_mode="diameter")[0] is None
    assert Q.rule_delta([{"value": 1.0}], reg_mode="diameter", meas_mode="diameter")[0] is None
    d, _ = Q.rule_delta([{"value": 40.0 - 0.0125 + 0.0087, "min": 39.975, "max": 40.0}], reg_mode="diameter",
                        meas_mode="diameter")
    assert d == -0.008                                   # 往小取整，不多补


def test_first_piece_and_changes():
    doc, miss = Q.first_piece("HSG-LS-U", "40", "VMC-01", "tool_change", "T2 换了刀片")
    assert miss == [] and doc == {"item_code": "HSG-LS-U", "operation": "40", "machine": "VMC-01",
                                  "kind": "tool_change", "detail": "T2 换了刀片"}
    assert Q.first_piece("", "40", "", "tool_change")[1] and Q.first_piece("X", "40", "", "swap")[1]
    before = {"30": {"sha256": "a" * 64, "tools": {"T1": "drill-6"}, "fixture": "40, 60"},
              "40": {"sha256": "b" * 64, "tools": {"T2": "em-10"}, "fixture": "40, 60"}}
    after = copy.deepcopy(before)
    assert Q.changes({}, after) == [] and Q.changes(before, after) == []
    after["30"]["tools"]["T1"] = "drill-6.2"
    after["40"]["sha256"] = "c" * 64
    after["40"]["fixture"] = "45, 60"
    kinds = [(no, k) for no, k, _ in Q.changes(before, after)]
    assert kinds == [("30", "tool_change"), ("40", "program_change"), ("40", "fixture_change")]
    after["30"]["tools"]["T7"] = "probe"
    zh = [d for _, _, d in Q.changes(before, after)]
    en = [d for _, _, d in Q.changes(before, after, en=True)]        # 英文界面：随首件发出的说明是英文
    assert zh[0] == "换刀：T1 drill-6 → drill-6.2；新加 T7 probe" and en[0] == "tool change: T1 drill-6 → drill-6.2; added T7 probe"
    assert en[1] == f"program changed: {'b' * 16} → {'c' * 16}" and en[2] == "fixture changed: 40, 60 → 45, 60"


def test_summaries_follow_the_interface_language():
    r = _ok()
    msg = Q.program(r, 0)[0]
    ops, _ = Q.operations(r, _plan(r), {})
    assert Q.summary(msg).endswith(" 行") and Q.summary(msg, en=True).endswith(" lines")
    assert " 工序表 " in Q.ops_summary(ops) and "operations table:" in Q.ops_summary(ops, en=True)
    assert Q.ops_summary(ops, en=True).endswith(f"characteristics tied 0 / {len(ops['characteristics'])}")
    doc = {"item_code": "X", "operation": "30", "part_serial": "2", "results": [{"characteristic": "1", "value": 20.029}]}
    assert Q.probe_summary(doc) == "X 工序 30 件号 2 · 1=20.029" and Q.probe_summary(doc, en=True) == "X op 30 part 2 · 1=20.029"


def test_snapshot_from_sent_docs():
    r = _ok()
    ops, _ = Q.operations(r, _plan(r), {})
    progs = [Q.program(r, k)[0] for k in range(len(ops["operations"]))]
    snap = Q.snapshot(ops, progs, {"T1": "a"}, "40, 60")
    assert list(snap) == ["30", "40"] and snap["30"]["sha256"] == progs[0]["program_sha256"]
    assert all(v["fixture"] == "40, 60" for v in snap.values())


def test_send_offset_measurements_applied_first_piece(tmp_path, monkeypatch):
    import json

    from freecad_addon.core import quality_client as C

    monkeypatch.setenv("WQO_URL", "http://q.test")
    monkeypatch.setenv("WQO_TOKEN", "tok-1")
    seen = []
    answers = iter([b'{"item_code": "HSG-LS-U", "characteristic": "3", "values": []}',
                    b'{"id": 5, "status": "pending", "failed": [], "unknown": [3]}',
                    b'{"offsets": [{"id": 5}]}',
                    b'{"id": 5, "status": "applied", "applied_record": "lathe01-000240"}',
                    b'{"id": 9, "status": "open", "duplicate": false}'])

    def opener(req, timeout):
        seen.append((req.method, req.full_url, json.loads(req.data.decode("utf-8")) if req.data else None))
        return _Resp(next(answers))

    log = tmp_path / "job.cam-quality.jsonl"
    assert C.measurements("HSG-LS-U", "3", opener=opener)["values"] == []
    doc, _ = _offset()
    assert C.send_offset(doc, log=log, opener=opener)["id"] == 5
    assert C.approved_offsets("LATHE-01", opener=opener) == [{"id": 5}]
    assert C.offset_applied(5, "lathe01-000240", log=log, opener=opener)["status"] == "applied"
    fp, _ = Q.first_piece("HSG-LS-U", "40", "LATHE-01", "program_change", "O0040")
    assert C.send_first_piece(fp, log=log, opener=opener)["id"] == 9
    assert [s[:2] for s in seen] == [
        ("GET", "http://q.test/api/integration/v1/measurements?item=HSG-LS-U&characteristic=3"),
        ("POST", "http://q.test/api/integration/v1/offsets"),
        ("GET", "http://q.test/api/integration/v1/offsets?machine_id=LATHE-01"),
        ("POST", "http://q.test/api/integration/v1/offsets/5/applied"),
        ("POST", "http://q.test/api/integration/v1/first-piece")]
    assert seen[1][2] == doc and seen[3][2] == {"record_id": "lathe01-000240"} and seen[4][2] == fp
    recs = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert [r["what"] for r in recs] == ["offset", "offset_applied", "first_piece"]
    assert recs[0]["checks"] == {str(n): "pass" for n in range(1, 7)} and recs[0]["answer"]["unknown"] == [3]


# ---------------- 65d 在机测量结果 ----------------

# 雷尼绍打印宏输出的格式（《Inspection Plus Programming Manual》H-2000-6222 附录 G 的样子；数是本测试编的）
PRINTOUT = """---------------------------------------------------------------------
COMPONENT NO 12                     FEATURE NO 1
---------------------------------------------------------------------
SIZE D20.0000  ACTUAL 20.0090  TOL 0.0200  DEV 0.0090
POSN X30.0000  ACTUAL 30.0012  DEV 0.0012
POSN Y30.0000  ACTUAL 29.9990  DEV -0.0010
---------------------------------------------------------------------
COMPONENT NO 12                     FEATURE NO 2
---------------------------------------------------------------------
POSN X-50.0000  ACTUAL -49.9810  TOL 0.0500  DEV 0.0190
---------------------------------------------------------------------
COMPONENT NO 13                     FEATURE NO 1
---------------------------------------------------------------------
SIZE D20.0000  ACTUAL 20.0310  TOL 0.0200  DEV 0.0310
  +++++OUT OF TOL+++++ ERROR 0.0110
"""


def _probe_result(item="HSG-LS-U"):
    from tests.test_cam_probe_0245 import SIM_OK, _mach, _printing_items, _probe_op

    prog = {"number": 1, "title": "t", "ops": [_probe_op(_printing_items())]}
    rel = P.render(prog, _mach(), "fanuc", SIM_OK)
    return {"setup": {"item": item}, "data": {"machine": {"id": "VMC-01"}, "programs": [{"release": {"text": rel["text"]}}]}}


def test_printout_parsed_per_component():
    comps = Q.parse_printout(PRINTOUT)
    assert [c["component"] for c in comps] == ["12", "13"]
    assert sorted(comps[0]["features"]) == [1, 2] and comps[0]["features"][1][0].startswith("SIZE D20")
    assert "COMPONENT NO 13" in comps[1]["raw"] and "OUT OF TOL" in comps[1]["raw"] and "COMPONENT NO 12" not in comps[1]["raw"]


def test_probe_results_map_features_to_balloons():
    r = _probe_result()
    comps = Q.parse_printout(PRINTOUT)
    doc, miss, note = Q.probe_results(r, 0, comps[0], operation="40", lot_no="P-8")
    assert miss == [] and note == []
    assert doc["format"] == "wqo-probe-results/1" and doc["item_code"] == "HSG-LS-U" and doc["machine"] == "VMC-01"
    assert doc["results"] == [{"characteristic": "3", "value": 20.009, "unit": "mm"},
                              {"characteristic": "7A", "value": -49.981, "unit": "mm"}]
    assert "U_mm" not in doc["results"][0]                           # 测头不确定度没给就不写
    assert doc["part_serial"] == "12" and doc["lot_no"] == "P-8" and doc["operation"] == "40"
    assert doc["program_sha256"] == P.program_sha256(r["data"]["programs"][0]["release"]["text"])
    assert doc["raw"] == comps[0]["raw"]
    doc, miss, note = Q.probe_results(r, 0, comps[1])               # 第 13 件只打印了特征 1：特征 2 不报、不编
    assert [x["characteristic"] for x in doc["results"]] == ["3"] and note and "7A" in note[0]
    assert Q.probe_summary(doc).startswith("HSG-LS-U 工序 — 件号 13")


def test_probe_results_refuse_what_does_not_match():
    r = _probe_result()
    extra = Q.parse_printout(PRINTOUT.replace("FEATURE NO 2", "FEATURE NO 5"))[0]
    _, miss, _ = Q.probe_results(r, 0, extra)
    assert any("特征 5" in m for m in miss)                          # 程序和打印对不上就不发
    _, miss, _ = Q.probe_results(_probe_result(item=""), 0, Q.parse_printout(PRINTOUT)[0])
    assert any("零件号空" in m for m in miss)
    empty = {"setup": {"item": "X"}, "data": {"programs": [{"release": {"text": "%\nO0001\nG00 X0\n%\n"}}]}}
    _, miss, _ = Q.probe_results(empty, 0, Q.parse_printout(PRINTOUT)[0])
    assert any("没有要打印的测量项" in m for m in miss)


def test_probe_results_pass_the_quality_side_rules():
    """对方 probe.receive 的入口条件逐条核对（对方要数据库，这里按它的规则写）"""
    import re

    doc, _, _ = Q.probe_results(_probe_result(), 0, Q.parse_printout(PRINTOUT)[0])
    assert doc["format"] == "wqo-probe-results/1" and doc["item_code"]
    assert 1 <= len(doc["results"]) and all(isinstance(x["value"], float) and x["unit"] == "mm" for x in doc["results"])
    assert all(x["characteristic"] and len(x["characteristic"]) <= 20 for x in doc["results"])
    assert re.fullmatch(r"[0-9a-f]{64}", doc["program_sha256"]) and len(doc["raw"]) <= 200_000


def test_send_probe_results(tmp_path, monkeypatch):
    import json

    from freecad_addon.core import quality_client as C

    monkeypatch.setenv("WQO_URL", "http://q.test")
    monkeypatch.setenv("WQO_TOKEN", "tok-1")
    doc, _, _ = Q.probe_results(_probe_result(), 0, Q.parse_printout(PRINTOUT)[0])
    seen = {}

    def opener(req, timeout):
        seen.update(url=req.full_url, body=json.loads(req.data.decode("utf-8")))
        return _Resp(b'{"id": 3, "status": "pending", "results": [{"characteristic": "3", "verdict": "pass"}]}')

    log = tmp_path / "job.cam-quality.jsonl"
    assert C.send_probe_results(doc, log=log, opener=opener)["id"] == 3
    assert seen["url"] == "http://q.test/api/integration/v1/probe-results" and seen["body"] == doc
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert rec["what"] == "probe_results" and rec["results"] == {"3": 20.009, "7A": -49.981} and "raw" not in rec


def test_rule_delta_sign_for_inner_radius_comp():
    """ADR-0282：内孔用半径补偿时加大 D 孔变小，规则起草的符号反过来"""
    vals = [{"value": 10.016, "min": 9.99, "max": 10.01}] * 3      # 孔偏大 +16 μm（直径）
    d_out, _ = Q.rule_delta(vals, reg_mode="radius", meas_mode="diameter")
    d_in, _ = Q.rule_delta(vals, reg_mode="radius", meas_mode="diameter", sign=-1)
    assert d_out == -0.008 and d_in == 0.008
