"""诺瑞勒 01126 孔系底板的录入（ingest/norelem_grid.py，ADR-0164 第 1b 步）。不联网、不调用 AI。

诺瑞勒保留了文本与数据挖掘（见 data/sources.yaml 的 norelem 条），测试不对数据表 PDF 做自动文字抽取：
只核对录入表自身（每个数都在该行原文里、孔数与 N1 一致）、组件合 schema、与零件库文件一致、能放进布局场景。
有数据表 PDF（data/raw/norelem/，不入库）时核对 SHA-256 与登记一致。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest
import yaml

from ingest import norelem_grid as N
from kb.validation import errors

ROOT = Path(__file__).parents[1]
LIB = ROOT / "data" / "library" / "fixture_element"


def test_components_are_valid_and_match_the_library():
    comps, skip = N.build()
    assert len(comps) == 12 and set(skip) == {"01126-21245090", "01126-21645090"}
    assert {p.name for p in LIB.glob("*01126-*.json")} == {f"{c['id']}.json" for c in comps}   # 同目录还有第 2 批（norelem_v2）
    for c in comps:
        assert not list(errors("component.schema.json", c)), c["id"]
        saved = json.loads((LIB / f"{c['id']}.json").read_text(encoding="utf-8"))
        assert saved == json.loads(json.dumps(c)), f"{c['id']}：零件库文件与录入表不一致，重跑 python -m ingest.norelem_grid"


def test_every_number_is_in_its_row_quote():
    for page, quote, order, *vals in N.ROWS:
        cells = quote.split()
        assert cells[0] == order and page in (1, 2)
        L, B, H, D, D1, N1, NL, NB = vals
        # 表头次序 L B H L6 D D1 D2 N1 NL NB
        assert [cells[1], cells[2], cells[3], cells[5], cells[6], cells[8], cells[9], cells[10]] == \
            [str(L), str(B), str(H), str(D), D1, str(N1), str(NL), str(NB)], order
        assert D1 == f"M{D}"


def test_hole_counts_follow_the_drawing():
    """NL × 50 是首末孔中心距：孔数 NL + 1；收进来的每一种 N1 = (NL+1)(NB+1)，孔网落在板内"""
    comps = {c["model"]: c for c in N.build()[0]}
    for _page, _quote, order, L, B, _H, _D, D1, N1, NL, NB in N.ROWS:
        if order not in comps:
            continue
        spec = comps[order]["ports"][0]["spec"]
        assert (spec["count_x"]["value"], spec["count_y"]["value"]) == (NL + 1, NB + 1)
        assert spec["count_x"]["value"] * spec["count_y"]["value"] == N1
        assert NL * 50 < L and NB * 50 < B
        assert spec["locating_fit"]["value"] == "F7" and spec["thread"]["value"] == D1
        for name in ("pitch_x_mm", "pitch_y_mm", "locating_bore_diameter_mm", "thread"):
            assert spec[name]["source"]["doc"] == N.DOC and spec[name]["method"] == "manual"
        assert "mass_kg" not in comps[order]["params"]                 # 数据表不给质量，不写


def test_skipped_rows_say_why():
    for why in N.skipped().values():
        assert re.search(r"N1 = 158.*162", why)


def test_a_catalog_plate_carries_a_generated_block():
    """厂商底板和第 1a 步生成的支承块按孔对接：同一孔系（孔距 50、定位孔 12、M12）"""
    from engine.fixture import elements as E
    from freecad_addon.core.scene import Scene

    plate = next(c for c in N.build()[0] if c["model"] == "01126-21240060")
    block = E.element("support_block", system=E.HoleSystem(50, 50, 12, "M12"), length_mm=100, width_mm=50,
                      height_mm=40)
    s = Scene()
    s.place("plate", plate, None)
    s.place("blk", block, None)
    r = s.connect("plate.grid_top", "blk.mount", cell=(10, 7))      # 12 × 8 孔：最后一列的前一列、最后一行
    assert r["cell"] == [10, 7]
    _, origin, _ = s.port_world("blk.mount")
    assert origin == pytest.approx((225.0, 175.0, 50.0))


def test_registered_document_and_pinned_sha():
    src = yaml.safe_load((ROOT / "data" / "sources.yaml").read_text(encoding="utf-8"))
    s = next(x for x in src["sources"] if x["id"] == "norelem")
    assert s["terms_checked"] is True and s["license"] == "params-only" and "§44b" in s["terms_note"]
    doc = next(d for d in s["documents"] if d["id"] == N.DOC)
    assert re.fullmatch(r"[0-9a-f]{64}", doc["sha256"]) and doc["url"].startswith("https://norelem.de/medias/")
    if N.RAW.exists():
        assert hashlib.sha256(N.RAW.read_bytes()).hexdigest() == doc["sha256"]
