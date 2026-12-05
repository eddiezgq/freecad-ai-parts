"""诺瑞勒第 2 批（ingest/norelem_v2.py，A3 PR ③，ADR-0177）。不联网、不调用 AI。

诺瑞勒保留了文本与数据挖掘，测试不对数据表 PDF 做自动文字抽取：只核对录入表自身（订货号与原文、尺寸档）、组件合 schema、
与零件库文件一致、公差按 ISO 286 查得对；有数据表 PDF（data/raw/norelem/，不入库）时核对 SHA-256 与登记一致。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

from engine.fixture.assemble import elem_info
from ingest import iso286
from ingest import norelem_v2 as N
from kb.validation import errors

ROOT = Path(__file__).parents[1]
LIB = ROOT / "data" / "library" / "fixture_element"


def test_components_are_valid_and_match_the_library():
    comps = N.build()
    kinds = {}
    for c in comps:
        kinds[c["params"]["element_kind"]["value"]] = kinds.get(c["params"]["element_kind"]["value"], 0) + 1
        assert not list(errors("component.schema.json", c)), c["id"]
        saved = json.loads((LIB / f"{c['id']}.json").read_text(encoding="utf-8"))
        assert saved == json.loads(json.dumps(c)), f"{c['id']}：零件库文件与录入表不一致，重跑 python -m ingest.norelem_v2"
    assert kinds == {"drill_bushing_press_fit": 54, "drill_bushing_renewable": 52, "t_slot_bolt": 80,
                     "locating_pin_round": 14, "locating_pin_diamond": 14}
    assert len({c["id"] for c in comps}) == len(comps)


def test_rows_are_the_promised_selection():
    for rows in (N.ROWS_08900, N.ROWS_08920):
        d1 = [N._f(q.split()[2]) for _, q in rows]
        assert all(d == int(d) and 3 <= d <= 20 for d in d1) and set(d1) == set(range(3, 21))
    assert all(q.split()[0].startswith("07040-") for _, q in N.ROWS_07040)
    assert not any(q.split()[0] == "07040-1080" for _, q in N.ROWS_07040)      # E1/E2、K 是“-”，不收
    assert [q.split()[1] for _, q in N.ROWS_02020].count("A") == 4                # A 型（支承钉）在表里但不收


def test_tolerances_follow_iso286_and_quotes():
    c = next(x for x in N.build() if x["model"] == "08900-A1000X20")
    p = c["params"]
    es, ei = iso286.deviations("F7", 10.0)
    assert p["bushing_bore_diameter_mm"]["nominal"] == 10.0
    assert (p["bushing_bore_diameter_mm"]["tol_upper"], p["bushing_bore_diameter_mm"]["tol_lower"]) == (es / 1000, ei / 1000)
    assert p["bushing_outer_diameter_mm"]["nominal"] == 15.0 and p["bushing_length_mm"]["value"] == 20.0
    assert p["coaxiality_mm"]["value"] == 0.02 and "跳动" in p["coaxiality_mm"]["condition"]
    assert "08900-A1000X20 A 10 15 20 medium 2 0,02" in p["bushing_length_mm"]["source"]["note"]
    b = next(x for x in N.build() if x["model"] == "07040-14100")
    assert b["params"]["strength_class"]["value"] == "10.9" and b["params"]["thread"]["value"] == "M12"   # 槽宽 14 配 M12
    assert next(x for x in N.build() if x["model"] == "07040-16631")["params"]["strength_class"]["value"] == "8.8"
    pin = next(x for x in N.build() if x["model"] == "02020-510")
    assert pin["params"]["element_kind"]["value"] == "locating_pin_diamond" and pin["params"]["pin_land_width_mm"]["value"] == 2.5


def test_pins_work_with_the_assembler():
    pin = next(x for x in N.build() if x["model"] == "02020-310")
    info = elem_info(pin)
    assert info.kind == "locating_pin_round"


def test_registered_documents_and_pinned_sha():
    src = yaml.safe_load((ROOT / "data" / "sources.yaml").read_text(encoding="utf-8"))
    s = next(x for x in src["sources"] if x["id"] == "norelem")
    docs = {d["id"]: d for d in s["documents"]}
    for fam, (doc_id, fname) in N.DOCS.items():
        assert doc_id in docs, fam
        raw = N.RAW / fname
        if raw.exists():
            assert hashlib.sha256(raw.read_bytes()).hexdigest() == docs[doc_id]["sha256"]


def test_renewable_bush_columns():
    """08920 Form L 的列：D3 头部直径、L2 头部厚度、T1 跳动（数据表第 14 列），别和 08900 的列错位。"""
    p = next(x for x in N.build() if x["model"] == "08920-L1000X28")["params"]
    assert p["bushing_head_diameter_mm"]["value"] == 26.0
    assert p["bushing_head_thickness_mm"]["value"] == 10.0
    assert p["bushing_length_mm"]["value"] == 28.0
    assert p["coaxiality_mm"]["value"] == 0.02
    assert p["bushing_outer_fit"]["value"] == "m6" and p["bushing_bore_fit"]["value"] == "F7"


def test_press_fit_parts_do_not_plug_into_a_grid():
    """压装件（定位轴 n6/m6）要压进铰好的孔，不能判成能插在基础板 F7 孔系上（PR③ 审查）。"""
    from engine.fixture.connect import check
    from engine.result import PASS

    grid = next(p for p in json.loads((LIB / "fixture_element.norelem-normelemente-gmbh-co-kg.01126-21240060.json")
                                      .read_text(encoding="utf-8"))["ports"] if p["type"] == "mechanical.grid_hole")
    d = grid["spec"]["locating_bore_diameter_mm"]
    d = d.get("nominal", d.get("value"))
    for model in ("02020-220", "08900-A1000X20", "08920-L1000X28"):
        c = next(x for x in N.build() if x["model"] == model)
        mount = json.loads(json.dumps(next(p for p in c["ports"] if p["id"] == "mount")))
        mount["spec"]["locating_bore_diameter_mm"] = {"value": d}       # 直径故意对上，只剩配合这一条
        r = check(grid, mount)
        assert r.status != PASS, model
        assert "压装" in r.message
