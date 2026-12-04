"""对外接口：组合夹具的库存台账、夹具记录、找旧夹具（ADR-0164 第 11 节）。企业目录用临时目录；不联网、不需要 FreeCAD。"""

from __future__ import annotations

import asyncio
import json

from fastmcp import Client

from assist import fixture_design as D
from mcp_server import tools
from mcp_server.server import mcp
from tests.test_fixture_plan import HUMAN, PLATES, STOCK, as_tool

STOCK_FILE = str(D.CASES / "stock.json")


def _part(name):
    return json.loads((D.CASES / f"{name}.json").read_text(encoding="utf-8"))


def test_record_mount_dismount_and_find_old_through_the_tools(tmp_path):
    d = str(tmp_path)
    tools.fixture_receive(d, {**STOCK, **{p["id"]: 1 for p in PLATES}}, "张工", "首次入库")
    before = tools.fixture_stock(d)["stock"]
    bad = tools.fixture_save_record(d, STOCK_FILE, _part("box-b"), {**as_tool(HUMAN["box-b"]), "clamp_face": "right"}, "李工")
    assert bad["saved"] is None and bad["feedback"]
    got = tools.fixture_save_record(d, STOCK_FILE, _part("box-b"), as_tool(HUMAN["box-b"]), "李工", "A")
    assert got["saved"] == "FX-0001" and got["steps"]
    tools.fixture_mount(d, "FX-0001", "王工")
    s = tools.fixture_stock(d)
    assert s["records"][0]["state"] == "mounted" and s["stock"] != before
    tools.fixture_dismount(d, "FX-0001", "王工")
    assert tools.fixture_stock(d)["stock"] == before
    v = _part("box-b")
    v["boxes"] = [[0, 0, 0, 210, 120, 60]]
    f = tools.fixture_find_old(d, STOCK_FILE, v)
    assert f["matches"][0]["record"] == "FX-0001" and f["reuse"]["usable"] and f["reuse"]["steps"]


def test_tool_errors_are_messages(tmp_path):
    d = str(tmp_path)
    tools.fixture_receive(d, {next(iter(STOCK)): 1}, "张工")
    for call in (lambda: tools.fixture_mount(d, "FX-0404", "王工"), lambda: tools.fixture_receive(d, {"x": 0}, "张工"),
                 lambda: tools.fixture_stock("")):
        try:
            call()
        except tools.ToolInputError as exc:
            assert str(exc)
        else:
            raise AssertionError("应报错")


def test_tools_are_listed():
    async def run():
        async with Client(mcp) as client:
            return {t.name for t in await client.list_tools()}

    names = asyncio.run(run())
    assert {"fixture_stock", "fixture_receive", "fixture_mount", "fixture_dismount", "fixture_save_record",
            "fixture_find_old"} <= names
