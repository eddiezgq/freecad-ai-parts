"""ADR-0260 S7：厂商目录系列总表的数据、查询和两处接入（不联网）"""
import json
from pathlib import Path

import jsonschema
import pytest

from assist import fixture_supply as S
from ingest import catalog_index as CI
from ingest.catalog_index import build as B

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "data" / "catalog_index" / "norelem_2022_b1.json"


def test_file_matches_schema_and_tables():
    d = json.loads(FILE.read_text(encoding="utf-8"))
    jsonschema.validate(d, json.loads((ROOT / "schema" / "catalog-index.schema.json").read_text(encoding="utf-8")))
    assert d == B.build()                                    # 改了录入表要重新生成


def test_every_library_series_from_book_1_is_listed():
    """元件库里从第 1 册录的系列，总表里都要有（目录组 01–05、08，07 的 T 形槽件）"""
    listed = {e["series"][:5] for e in CI.load()}
    assert not {s for s in CI.in_library() if s[:2] in ("01", "02", "03", "04", "05", "07", "08")} - listed


def test_unregistered_source_is_refused(monkeypatch):
    monkeypatch.setattr(B.yaml, "safe_load", lambda _t: {"sources": [{"id": "norelem", "terms_checked": False}]})
    with pytest.raises(ValueError, match="条款没核过"):
        B.build()


def test_gap_lookup():
    c = CI.for_gap("侧推件不能用")["candidates"]
    by = {x["series"]: x for x in c}
    assert by["04515"]["mounting"] == "thread_hole" and by["04515"]["missing"] == [] and by["04515"]["in_library"] == 1
    assert by["04524"]["missing"] == [] and not by["04524"]["in_library"]
    assert by["04460"]["in_library"] and "press_face_height" in by["04460"]["missing"]
    assert [x["mounting"] for x in c] == sorted((x["mounting"] for x in c), key=CI.ORDER.index)
    sup = CI.for_gap("支承高度叠不出来")
    assert "02390" in {x["series"] for x in sup["candidates"]} and "04204" not in {x["series"] for x in sup["candidates"]}
    assert not set(sup["not_checked"]) & {x["series"] for x in sup["candidates"]}
    assert CI.for_gap("定位点落不到孔网上") == {"candidates": [], "not_checked": []}


def test_coverage_lists_catalog_series():
    gaps = {g["gap"]: g for g in json.loads((ROOT / "examples/fixtures/auto/library_coverage.json").read_text(encoding="utf-8"))["gaps"]}
    for name, g in gaps.items():
        assert g["catalog"] == CI.for_gap(name)              # 总表、元件库变了要重出清单


def test_supply_options_from_index():
    gap = {"gap": "侧推件不能用", "count": 2, "family": "侧压器", "suggestion": "补", "examples": ["缺推压面高度范围"],
           "catalog": CI.for_gap("侧推件不能用")}
    opts = S.for_gap(gap, S.options())
    ids = [o["id"] for o in opts]
    assert "index:04524" in ids and "index:04460" not in ids and "index:04515" not in ids and "catalog:04515" in ids and len(ids) == len(set(ids))      # 库里已录的走 catalog:，不重复
    ok = {"choices": ["index:04524"], "reasons": ["r"], "what_to_add": "录 04524 的 M12 规格"}
    assert S.verify(ok, gap, opts) == []
    assert "没有的数" in S.verify(ok | {"what_to_add": "录 04524-1112"}, gap, opts)[0]                       # 选项里没有的规格号照退
    assert all(o["kind"] in S.GAP_KINDS["侧推件不能用"] for o in opts if o["id"].startswith("index:"))
