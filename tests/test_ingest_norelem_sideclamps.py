"""诺瑞勒 04460、04515 侧压器（ingest/norelem_sideclamps.py，ADR-0260 S4）。不联网、不对 PDF 做文字抽取：只核对录入表、生成的元件与零件库文件。"""

from __future__ import annotations

import json
from pathlib import Path

from ingest import norelem_sideclamps as N
from kb.validation import errors

LIB = Path(__file__).parents[1] / "data" / "library" / "fixture_element"


def test_rows_are_the_promised_selection():
    assert [p for p, _ in N.ROWS_04460] == [524, 524]
    rows = [N.parse_04460(q) for _, q in N.ROWS_04460]
    assert [r["D"] for r in rows] == ["M12", "M16"]          # M8 配不上孔系底板，不收
    assert [r["F"] for r in rows] == [15000.0, 21500.0]
    assert [(r["B"], r["H"], r["L"], r["L1"]) for r in rows] == [(48.0, 37.0, 72.0, 40.0), (68.0, 47.0, 86.0, 41.0)]


def test_components_valid_and_match_library():
    comps = N.build()
    assert [c["model"] for c in comps] == ["04460-114", "04460-214", "04460-118", "04460-218", "04515-121"]
    assert len({c["id"] for c in comps}) == 5
    for c in comps:
        assert not list(errors("component.schema.json", c)), c["id"]
        saved = json.loads((LIB / f"{c['id']}.json").read_text(encoding="utf-8"))
        assert saved == json.loads(json.dumps(c)), f"{c['id']}：零件库文件与录入表不一致，重跑 python -m ingest.norelem_sideclamps"


def test_key_dimensions_and_missing_fields_not_invented():
    for c in N.build()[:4]:                                  # 04460 的四件
        p = c["params"]
        assert p["element_kind"]["value"] == "side_clamp"
        thread = c["ports"][0]["spec"]["thread"]["value"]
        row = N.ROWS_04460[0 if thread == "M12" else 1][1]
        assert row in p["clamping_force_n"]["source"]["note"] and "Clamping force" in p["clamping_force_n"]["condition"]
        assert p["height_mm"]["value"] == (37.0 if thread == "M12" else 47.0)
        assert p["length_mm"]["value"] == (72.0 if thread == "M12" else 86.0)
        # 目录没标的推压面参数不能出现
        for k in ("push_face_height_range_mm", "push_face_width_mm", "push_reach_range_mm", "push_open_reach_mm", "mass_kg"):
            assert k not in p
        assert c["ports"][0]["spec"]["mount_kind"]["value"] == "screw"


def test_04515_push_parameters_come_from_labelled_dimensions():
    """第 536 页 M12 一档：H1 30、H2 12 → 推压面 18–30；B 46；L1 39.5 收回时钳口前端；S 5.5；7 kN；70 N·m"""
    from engine.fixture import assemble as A
    c = N.build()[-1]
    v = {k: x["value"] for k, x in c["params"].items()}
    assert (v["push_face_height_range_mm"], v["push_face_width_mm"], v["push_reach_range_mm"], v["push_open_reach_mm"]) == ([18.0, 30.0], 46.0, [0.0, 5.5], 0.0)
    assert (v["length_mm"], v["width_mm"], v["height_mm"], v["clamping_force_n"], v["max_tightening_torque_nm"]) == (79.0, 46.0, 35.0, 7000.0, 70.0)
    assert A._push(c) == ((18.0, 30.0, 46.0, 0.0, 5.5, 0.0), None)      # 拼装搜索认得
    assert N.ROWS_04515[0] in c["params"]["clamping_force_n"]["source"]["note"]
