"""诺瑞勒 2022 目录 S4 补砖（ingest/norelem_vblocks.py，ADR-0260）：圆柱定心销 4 件。不联网、不调用 AI。

诺瑞勒保留了文本与数据挖掘，测试不对目录 PDF 做自动文字抽取：只核对录入表自身（订货号与原文）、组件合 schema、
与零件库文件一致、公差按 ISO 286 查得对、没写的字段确实没写。
"""

from __future__ import annotations

import json
from pathlib import Path

from engine.fixture.assemble import elem_info
from ingest import iso286
from ingest import norelem_vblocks as N
from kb.validation import errors

LIB = Path(__file__).parents[1] / "data" / "library" / "fixture_element"


def _by(model: str) -> dict:
    return next(c for c in N.build() if c["model"] == model)


def test_components_are_valid_and_match_the_library():
    comps = N.build()
    assert sorted(c["model"] for c in comps) == ["03108-16", "03108-162", "03120-12", "03120-121"]
    for c in comps:
        assert not list(errors("component.schema.json", c)), c["id"]
        saved = json.loads((LIB / f"{c['id']}.json").read_text(encoding="utf-8"))
        assert saved == json.loads(json.dumps(c)), f"{c['id']}：零件库文件与录入表不一致，重跑 python -m ingest.norelem_vblocks"
        assert elem_info(c)  # 引擎认得
    assert len({c["id"] for c in comps}) == len(comps)


def test_rows_parse_to_the_quoted_numbers():
    assert N.parse_03120("03120-121 20 12 8 14 3") == {"order": "03120-121", "D1": 20.0, "D2": 12.0, "L1": 8.0, "L2": 14.0, "L3": 3.0}
    r = N.parse_03108(N.ROWS_03108_D[0][1], True)
    assert (r["A"], r["B"], r["E"], r["K"], r["G"], r["stainless"]) == (16.0, 12.0, 16.0, 4.3, "M5", "03108-5162")
    assert N.parse_03108(N.ROWS_03108_B[0][1], False)["K"] is None
    # 只收销柄 12 的（压得进 Ø12 定位孔）
    assert all(N.parse_03120(q)["D2"] == 12.0 for _, q in N.ROWS_03120)
    assert all(N.parse_03108(q, False)["B"] == 12.0 for _, q in N.ROWS_03108_B)


def test_key_dimensions_match_the_rows():
    a = _by("03120-12")["params"]
    assert a["element_kind"]["value"] == "locating_pin_round"
    assert a["pin_diameter_mm"]["nominal"] == 18.0 and a["height_mm"]["value"] == 8.0 and a["coaxiality_mm"]["value"] == 0.02
    es, ei = iso286.deviations("g6", 18.0)
    assert (a["pin_diameter_mm"]["tol_upper"], a["pin_diameter_mm"]["tol_lower"]) == (es / 1000, ei / 1000)
    assert "03120-12 18 12 8 12 3" in a["height_mm"]["source"]["note"]
    assert _by("03120-121")["params"]["pin_diameter_mm"]["nominal"] == 20.0
    b = _by("03108-16")["params"]
    assert b["element_kind"]["value"] == "locating_pin_round" and b["height_mm"]["value"] == 16.0
    assert b["coaxiality_mm"]["value"] == 0.01 and "pin_land_width_mm" not in b
    d = _by("03108-162")["params"]
    assert d["element_kind"]["value"] == "locating_pin_diamond" and d["pin_land_width_mm"]["value"] == 4.3


def test_mount_port_is_a_press_fit_into_the_phi12_locating_hole():
    for c in N.build():
        (port,) = c["ports"]
        s = port["spec"]
        assert port["type"] == "mechanical.grid_hole" and s["mount_kind"]["value"] == "pin"
        assert s["locating_bore_diameter_mm"].get("nominal", s["locating_bore_diameter_mm"].get("value")) == 12.0
    p6 = _by("03120-12")["ports"][0]["spec"]
    assert p6["locating_fit"]["value"] == "p6" and "tol_upper" not in p6["locating_bore_diameter_mm"]   # 表里没有 p6，不估
    n6 = _by("03108-16")["ports"][0]["spec"]["locating_bore_diameter_mm"]
    assert (n6["tol_upper"], n6["tol_lower"]) == tuple(x / 1000 for x in iso286.deviations("n6", 12.0))


def test_unavailable_fields_are_absent_not_guessed():
    for c in N.build():
        assert not {"mass_kg", "max_load_n", "v_angle_deg", "v_width_mm", "material_id"} & set(c["params"])
    assert not any(c["params"]["element_kind"]["value"] == "v_block" for c in N.build())   # 目录里没有装得到孔系的 V 形块
