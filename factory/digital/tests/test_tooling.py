# -*- coding: utf-8 -*-
"""刀具管理（本仓库 ADR-0323 第一期）：库存流水与手算一致、补货、问渠CAM 刀具库导入、个体（条码）状态、CSV、ERPNext 桥接。
数据库那几项要本机 PostgreSQL（WQ_TEST_DB），桥接那项要 node，没有时跳过。"""
import json
import os
from pathlib import Path

import pytest

from hub import tooling as TM

DSN = os.environ.get("WQ_TEST_DB", "postgresql://postgres@localhost:5433/wq_test")
LIB = json.loads((Path(__file__).resolve().parents[3] / "analysis" / "cam" / "tools_example.json").read_text(encoding="utf-8"))
INS = {"item_code": "CNMG120408-PM", "kind": "insert", "name": "车刀片 CNMG120408", "price": 6.5, "min_qty": 10, "reorder_qty": 20}
EM = {"item_code": "EM10-4F", "kind": "solid", "name": "Ø10 四刃立铣刀", "regrind_max": 2, "min_qty": 2}


def test_check_component():
    c = TM.check_component(dict(INS, spec="", location="A-03"))
    assert c["price"] == 6.5 and c["location"] == "A-03" and "spec" not in c and c["uom"] == "Nos"
    for bad in (dict(INS, item_code="含中文"), dict(INS, kind="drill"), dict(INS, name=""), dict(INS, price=-1),
                dict(EM, regrind_max=1.5), dict(INS, min_qty="多")):
        with pytest.raises(TM.ToolingError):
            TM.check_component(bad)
    assert "price" not in TM.check_component(dict(INS, price=None))          # 没填就不写，不当 0


def _run(seq):
    rows = []
    for m in seq:
        rows.append(TM.plan_move(TM.balances(rows), m))
    return rows


def test_moves_match_hand_count():
    """刀片：入 20、领 8、还 2、报废 3（在用）、入库检验报废 1（刀具库）、盘亏 1 → 刀具库 20 − 8 + 2 − 1 − 1 = 12，在用 8 − 2 − 3 = 3；
    立铣刀：入 3、领 2、送修磨 1、修磨回来 1 → 刀具库 2、在用 1、修磨 0"""
    rows = _run([
        {"kind": "receipt", "item_code": "INS", "qty": 20}, {"kind": "issue", "item_code": "INS", "qty": 8, "machine": "VMC-1"},
        {"kind": "return", "item_code": "INS", "qty": 2}, {"kind": "scrap", "item_code": "INS", "qty": 3},
        {"kind": "scrap", "item_code": "INS", "qty": 1, "from_place": "crib", "note": "崩刃"},
        {"kind": "adjust", "item_code": "INS", "qty": -1, "note": "盘点少 1 片"},
        {"kind": "receipt", "item_code": "EM", "qty": 3}, {"kind": "issue", "item_code": "EM", "qty": 2},
        {"kind": "regrind_out", "item_code": "EM", "qty": 1}, {"kind": "regrind_in", "item_code": "EM", "qty": 1},
    ])
    b = TM.balances(rows)
    assert b["INS"] == {"crib": 12.0, "use": 3.0, "regrind": 0.0}
    assert b["EM"] == {"crib": 2.0, "use": 1.0, "regrind": 0.0}
    assert rows[1]["machine"] == "VMC-1" and rows[5]["from_place"] == "crib" and rows[5]["to_place"] is None
    with pytest.raises(TM.ToolingError, match="不够"):
        TM.plan_move(b, {"kind": "issue", "item_code": "INS", "qty": 13})
    with pytest.raises(TM.ToolingError, match="原因"):
        TM.plan_move(b, {"kind": "adjust", "item_code": "INS", "qty": 2})
    with pytest.raises(TM.ToolingError, match="大于 0"):
        TM.plan_move(b, {"kind": "issue", "item_code": "INS", "qty": 0})
    with pytest.raises(TM.ToolingError, match="没有这个"):
        TM.plan_move(b, {"kind": "receipt", "item_code": "X", "qty": 1}, known={"INS"})


def test_reorder_rows():
    comps = [TM.check_component(INS), TM.check_component(EM), TM.check_component({"item_code": "BT40", "kind": "holder", "name": "刀柄"})]
    rows, unset = TM.reorder_rows(comps, {"CNMG120408-PM": {"crib": 4.0}, "EM10-4F": {"crib": 1.0}})
    assert [(r["item_code"], r["qty"]) for r in rows] == [("CNMG120408-PM", 20), ("EM10-4F", 1.0)]   # 立铣刀没填补货量：补到最低库存
    assert rows[0]["price"] == 6.5 and "price" not in rows[1] and unset == ["BT40"]


def test_from_cam_library():
    comps, asms = TM.from_cam_library(LIB)
    by = {c["item_code"]: c for c in comps}
    assert by["EM10"]["kind"] == "solid" and by["EM10"]["spec"].startswith("Ø10") and by["BT40-ER32"]["kind"] == "holder"
    em = next(a for a in asms if a["id"] == "EM10@BT40-ER32")
    assert [x["item_code"] for x in em["components"]] == ["EM10", "BT40-ER32"] and em["cam_tool"]["holder"]["profile_mm"]
    assert by["CNMG120408"]["kind"] == "insert" and by["PCLNR-2525-M-12"]["kind"] == "body"
    assert len(asms) == len(LIB["tools"]) and all(TM.check_component(c) for c in comps)


def test_instance_steps():
    i = {"barcode": "T-0001", "state": "crib", "used_min": 0, "regrinds": 0}
    i = TM.step_instance(i, "mount", machine="VMC-1", pocket=5)
    assert i["state"] == "machine" and i["pocket"] == 5
    i = TM.step_instance(i, "regrind_out", used_min=42.5)
    assert i["state"] == "regrind" and i["machine"] is None and i["used_min"] == 42.5
    i = TM.step_instance(i, "regrind_in", regrind_max=1)
    assert i["regrinds"] == 1 and i["used_min"] == 0.0 and i["state"] == "crib"
    i = TM.step_instance(TM.step_instance(i, "mount", machine="VMC-1"), "regrind_out")
    with pytest.raises(TM.ToolingError, match="最多修磨次数"):
        TM.step_instance(i, "regrind_in", regrind_max=1)
    with pytest.raises(TM.ToolingError, match="不能"):
        TM.step_instance(i, "mount", machine="VMC-1")
    with pytest.raises(TM.ToolingError, match="哪台机床"):
        TM.step_instance({"barcode": "x", "state": "crib"}, "mount")
    assert TM.step_instance(i, "scrap")["state"] == "scrapped"


def test_csv():
    comps = [TM.check_component(INS)]
    t = TM.csv_components(comps, {"CNMG120408-PM": {"crib": 12.0, "use": 3.0, "regrind": 0.0}})
    lines = t.strip().splitlines()
    assert lines[0].startswith("item_code,name,kind") and lines[1].endswith(",12,3,0") and ",6.5,10,20," in lines[1]
    m = TM.csv_moves([{"id": 1, "at": "2026-12-25T10:00:00", "kind": "issue", "item_code": "X", "qty": 2, "from_place": "crib",
                       "to_place": "use", "machine": "VMC-1"}])
    assert m.strip().splitlines()[1] == "1,2026-12-25T10:00:00,issue,X,2,crib,use,,,VMC-1,,"


# ------------------------------------------------------------ 数据库
class FakeAI:
    def __init__(self):
        self.props, self.decided = [], []

    def propose(self, action, preview, mode, who, title, source="ai", role=None):
        self.props.append((action, preview, title))
        return "P-{:04d}".format(len(self.props))

    def decide(self, pid, who, accept, executor=None, role=None):
        self.decided.append(pid)


@pytest.fixture()
def db():
    pytest.importorskip("psycopg")
    import psycopg
    from hub.db import DB
    base = DSN.rsplit("/", 1)[0]
    try:
        with psycopg.connect(base + "/postgres", autocommit=True) as c:
            c.execute("drop database if exists wq_tooling_test with (force)")
            c.execute("create database wq_tooling_test")
    except Exception as e:  # noqa: BLE001
        pytest.skip("没有可用的 PostgreSQL：{}".format(e))
    d = DB(base + "/wq_tooling_test")
    TM.init(d)
    return d


def test_db_flow(db):
    ai = FakeAI()
    TM.save_component(db, "prod", INS, "库管")
    TM.save_component(db, "prod", EM, "库管")
    TM.record(db, ai, "prod", {"kind": "receipt", "item_code": "CNMG120408-PM", "qty": 20}, "库管")
    TM.record(db, ai, "prod", {"kind": "issue", "item_code": "CNMG120408-PM", "qty": 12, "work_order": "WO-0007", "machine": "CK-1"}, "张师傅")
    with pytest.raises(TM.ToolingError):
        TM.record(db, ai, "prod", {"kind": "issue", "item_code": "CNMG120408-PM", "qty": 9}, "张师傅")
    o = TM.overview(db, "prod")
    ins = next(c for c in o["components"] if c["item_code"] == "CNMG120408-PM")
    assert (ins["crib"], ins["use"]) == (8.0, 12.0)
    assert o["value"] == 20 * 6.5 and o["reorder"][0]["item_code"] == "CNMG120408-PM" and o["reorder"][0]["qty"] == 20
    assert [p[0] for p in ai.props] == ["tool_move", "tool_move"] and ai.decided == ["P-0001", "P-0002"]
    pv = ai.props[1][1]
    assert pv["from"] == "crib" and pv["to"] == "use" and pv["item"]["price"] == 6.5
    mv = TM.moves(db, "prod")
    assert mv[0]["work_order"] == "WO-0007" and mv[0]["proposal_id"] == "P-0002" and TM.moves(db, "teach") == []
    r = TM.draft_reorder(db, ai, "prod", "库管")
    assert ai.props[-1][0] == "tool_reorder" and [x["item_code"] for x in r["preview"]["items"]] == ["CNMG120408-PM", "EM10-4F"]
    # 问渠CAM 刀具库导入：已有的零件不覆盖
    TM.save_component(db, "prod", {"item_code": "EM10", "kind": "solid", "name": "库房自己起的名", "price": 88}, "库管")
    out = TM.import_cam(db, "prod", LIB, "工艺员")
    assert "EM10" not in out["components_added"] and "BT40-ER32" in out["components_added"]
    assert next(c for c in TM.components(db, "prod") if c["item_code"] == "EM10")["price"] == 88
    assert "EM10@BT40-ER32" in {a["id"] for a in TM.assemblies(db, "prod")}
    # 个体：最多修磨次数取组装里零件的最小值
    TM.save_assembly(db, "prod", {"id": "EM10-SET", "components": [{"item_code": "EM10-4F"}, {"item_code": "BT40-ER32"}]})
    TM.add_instance(db, "prod", "T-0001", "EM10-SET", life_min=120)
    with pytest.raises(TM.ToolingError, match="登记过"):
        TM.add_instance(db, "prod", "T-0001", "EM10-SET")
    for _ in range(2):
        TM.act_instance(db, "prod", "T-0001", "mount", "张师傅", machine="VMC-1", pocket=3)
        TM.act_instance(db, "prod", "T-0001", "regrind_out", "张师傅", used_min=118)
        TM.act_instance(db, "prod", "T-0001", "regrind_in", "库管")
    TM.act_instance(db, "prod", "T-0001", "mount", "张师傅", machine="VMC-1")
    TM.act_instance(db, "prod", "T-0001", "regrind_out", "张师傅")
    with pytest.raises(TM.ToolingError, match="应当报废"):
        TM.act_instance(db, "prod", "T-0001", "regrind_in", "库管")
    x = TM.instance(db, "prod", "T-0001")
    assert x["regrinds"] == 2 and x["state"] == "regrind" and len(x["log"]) == 8


# ------------------------------------------------------------ ERPNext 桥接
from tests.test_eto import BRIDGE_SCRIPT, mock_erp  # noqa: E402, F401 —— 同一个 ERPNext 模拟服务


def _exec(url, action, pv):
    import subprocess
    msg = {"mode": "prod", "data": {"status": "confirmed", "proposal_id": "P-T1", "action": action, "preview": pv}}
    erp_js = Path(__file__).resolve().parents[1] / "bridge" / "lib" / "erp.js"
    r = subprocess.run([os.environ.get("WQ_NODE", "node"), "-e", BRIDGE_SCRIPT, str(erp_js), url, json.dumps(msg, ensure_ascii=False)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    first, _second = json.loads(r.stdout)
    assert not any(x["action"] == "failed" for x in first), [x.get("error") for x in first]
    return first[-1]


def test_bridge_tool_move_and_reorder(mock_erp):  # noqa: F811
    """入库 → 物料收货单（带单价）到刀具库；领用 → 库存转移单 刀具库 → 在用；报废 → 物料出库单；补货 → 请购单到刀具库。
    刀具的三个仓、物料组、物料第一次用时建"""
    url, M = mock_erp
    n_err = len(M.errors)
    item = {"item_code": "CNMG120408-PM", "item_name": "车刀片 CNMG120408", "uom": "Nos", "price": 6.5}
    last = _exec(url, "tool_move", {"kind": "receipt", "item": item, "qty": 20, "from": None, "to": "crib", "note": ""})
    se = M.db["Stock Entry"][[c for c in last["created"] if c[0] == "Stock Entry"][0][1]]
    whn = {n: w.get("warehouse_name") for n, w in M.db["Warehouse"].items()}
    crib = se["items"][0]["t_warehouse"]
    assert se["purpose"] == "Material Receipt" and se["items"][0]["basic_rate"] == 6.5 and whn[crib] == "刀具库 Tool crib"
    assert M.db["Item Group"][M.db["Item"]["CNMG120408-PM"]["item_group"]]["item_group_name"] == "刀具 Tooling"
    assert set(whn.values()) >= {"刀具库 Tool crib", "刀具在用 Tools in use", "刀具修磨 Tool regrind"}
    last = _exec(url, "tool_move", {"kind": "issue", "item": item, "qty": 8, "from": "crib", "to": "use", "note": "WO-0007"})
    se = M.db["Stock Entry"][[c for c in last["created"] if c[0] == "Stock Entry"][0][1]]
    assert se["purpose"] == "Material Transfer" and se["items"][0]["s_warehouse"] == crib and whn[se["items"][0]["t_warehouse"]] == "刀具在用 Tools in use"
    last = _exec(url, "tool_move", {"kind": "scrap", "item": item, "qty": 3, "from": "use", "to": None, "note": ""})
    se = M.db["Stock Entry"][[c for c in last["created"] if c[0] == "Stock Entry"][0][1]]
    assert se["purpose"] == "Material Issue" and "t_warehouse" not in se["items"][0]
    last = _exec(url, "tool_reorder", {"items": [{"item_code": "EM10-4F", "name": "Ø10 四刃立铣刀", "qty": 2, "uom": "Nos"}], "note": ""})
    mr = M.db["Material Request"][[c for c in last["created"] if c[0] == "Material Request"][0][1]]
    assert mr["material_request_type"] == "Purchase" and mr["items"][0]["warehouse"] == crib and "EM10-4F" in M.db["Item"]
    assert M.errors[n_err:] == []          # 字段名、必填项、链接都对得上 ERPNext v16 的定义


def test_api(db):
    """接口走一遍：登记零件、入库、领用、看总览、盘点调整要经理、补货、导入、个体、CSV"""
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from hub import tooling_api
    who = {"u": {"name": "库管", "role": "operator", "mode": "prod", "teacher": False}}
    app = FastAPI()
    H = SimpleNamespace(db=db, ai=FakeAI())
    tooling_api.mount(app, H, SimpleNamespace(who=lambda u: u["name"]), lambda: who["u"])
    c = TestClient(app)
    assert c.post("/api/tooling/components", json=INS).status_code == 200
    assert c.post("/api/tooling/components", json=dict(INS, kind="x")).status_code == 400
    assert c.post("/api/tooling/moves", json={"kind": "receipt", "item_code": INS["item_code"], "qty": 5}).status_code == 200
    r = c.post("/api/tooling/moves", json={"kind": "issue", "item_code": INS["item_code"], "qty": 6})
    assert r.status_code == 400 and "不够" in r.json()["detail"]
    assert c.post("/api/tooling/moves", json={"kind": "adjust", "item_code": INS["item_code"], "qty": 1, "note": "盘盈"}).status_code == 403
    who["u"] = dict(who["u"], role="manager")
    assert c.post("/api/tooling/moves", json={"kind": "adjust", "item_code": INS["item_code"], "qty": 1, "note": "盘盈"}).status_code == 200
    o = c.get("/api/tooling").json()
    assert o["components"][0]["crib"] == 6 and o["can_adjust"] and o["reorder"][0]["qty"] == 20
    assert c.post("/api/tooling/reorder").json()["proposal_id"].startswith("P-")
    assert c.post("/api/tooling/import/cam", json={"x": 1}).status_code == 400
    assert "BT40-ER32" in c.post("/api/tooling/import/cam", json=LIB).json()["components_added"]
    assert c.post("/api/tooling/instances", json={"barcode": "T-9", "assembly": "EM10@BT40-ER32"}).status_code == 200
    r = c.post("/api/tooling/instances/T-9/mount", json={"machine": "VMC-1", "pocket": 7})
    assert r.json()["state"] == "machine" and r.json()["pocket"] == 7
    assert c.get("/api/tooling/instances/NOPE").status_code == 404
    t = c.get("/api/tooling/export/components.csv")
    assert t.headers["content-type"].startswith("text/csv") and "CNMG120408-PM" in t.text
    assert len(c.get("/api/tooling/export/moves.csv").text.strip().splitlines()) == 3
