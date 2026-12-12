"""ADR-0222 C1：夹紧摩擦系数表、安全系数表（吴拓《简明机床夹具设计手册》）。

数值照书上页面手工录入；这里核对表的结构与书上的数一致，防止以后改表时抄错或漏行。
"""

import json
import math
from pathlib import Path

RULES = Path(__file__).resolve().parent.parent / "schema" / "rules"
FR = json.loads((RULES / "clamp-friction.json").read_text(encoding="utf-8"))
SF = json.loads((RULES / "clamp-safety-factors.json").read_text(encoding="utf-8"))


def _declared(t):
    return {s["id"] for s in t["sources"]}


def test_friction_seven_rows_as_in_book_p78():
    got = [(e["mu_low"], e["mu_high"], e["applies_to"]) for e in FR["entries"]]
    assert got == [(0.16, 0.16, "fixture"), (0.2, 0.25, "fixture"), (0.7, 0.7, "fixture"),
                   (0.16, 0.18, "chuck"), (0.3, 0.4, "chuck"), (0.4, 0.5, "chuck"), (0.7, 1.0, "chuck")]
    assert all(e["page"] == 78 for e in FR["entries"])


def test_friction_ids_unique_ranges_ordered_sources_declared():
    ids = [e["id"] for e in FR["entries"]]
    assert len(ids) == len(set(ids))
    for e in FR["entries"]:
        assert e["mu_low"] <= e["mu_high"] <= 1.0, e["id"]
        assert e["source"] in _declared(FR)


def test_safety_factor_options_as_in_table_3_1():
    opts = {e["factor"]: {o["id"]: (o["value_low"], o["value_high"]) for o in e["options"]}
            for e in SF["entries"]}
    assert opts == {
        "K0": {"base": (1.2, 1.5)},
        "K1": {"rough": (1.2, 1.2), "finish": (1.0, 1.0)},
        "K2": {"see_k2_table": (1.0, 1.9)},
        "K3": {"continuous": (1.0, 1.0), "interrupted": (1.2, 1.2)},
        "K4": {"manual": (1.3, 1.3), "powered": (1.0, 1.0)},
        "K5": {"handle_convenient": (1.0, 1.0), "handle_inconvenient": (1.2, 1.2)},
        "K6": {"contact_definite": (1.0, 1.0), "contact_indefinite": (1.5, 1.5)},
    }
    assert all(e["page"] == 69 for e in SF["entries"])


def test_rough_guide_p67():
    g = {o["id"]: (o["value_low"], o["value_high"]) for o in SF["rough_guide"]}
    assert g == {"rough": (2.5, 3.0), "finish": (1.5, 2.0)} and SF["rough_guide_page"] == 67


def test_k2_table_rows_within_table_3_1_range():
    # 表 3-1 说 K2 在 1.0–1.9；表 3-2 的每个数都应落在里面（抄错的数多半会出界）
    k2 = next(e for e in SF["entries"] if e["factor"] == "K2")["options"][0]
    lo, hi = k2["value_low"], k2["value_high"]
    ids = [r["id"] for r in SF["k2_table"]]
    assert len(ids) == len(set(ids)) == 16
    for r in SF["k2_table"]:
        vals = [r["cast_iron"]] if "cast_iron" in r else []
        vals += r["steel"]
        for v in vals:
            assert lo <= v["value_low"] <= v["value_high"] <= hi, r["id"]
        assert r["source"] in _declared(SF) and r["page"] in (69, 70)
        assert ("cast_iron" in r) != r.get("cast_iron_na", False), r["id"]


def test_k2_table_as_in_book():
    # 表 3-2 全部 16 行：(加工方法, 切削力情况, 铸铁, 钢)，None 为书上的“—”
    mill = [(1.6, 1.8, "含碳量小于 0.3%"), (1.2, 1.4, "含碳量大于 0.3%")]
    want = {
        "drill_mk": ("钻削", "Mk", (1.15, 1.15), [(1.15, 1.15)]),
        "drill_fc": ("钻削", "Fc", (1.0, 1.0), [(1.0, 1.0)]),
        "rough_ream_mk": ("粗扩（毛坯）", "Mk", (1.3, 1.3), [(1.3, 1.3)]),
        "rough_ream_fc": ("粗扩（毛坯）", "Fc", (1.2, 1.2), [(1.2, 1.2)]),
        "finish_ream_mk": ("精扩", "Mk", (1.2, 1.2), [(1.2, 1.2)]),
        "finish_ream_fc": ("精扩", "Fc", (1.2, 1.2), [(1.2, 1.2)]),
        "rough_turn_fc": ("粗车或粗镗", "Fc", (1.0, 1.0), [(1.0, 1.0)]),
        "rough_turn_fp": ("粗车或粗镗", "Fp", (1.2, 1.2), [(1.4, 1.4)]),
        "rough_turn_ff": ("粗车或粗镗", "Ff", (1.25, 1.25), [(1.6, 1.6)]),
        "finish_turn_fc": ("精车或精镗", "Fc", (1.05, 1.05), [(1.0, 1.0)]),
        "finish_turn_fp": ("精车或精镗", "Fp", (1.4, 1.4), [(1.05, 1.05)]),
        "finish_turn_ff": ("精车或精镗", "Ff", (1.3, 1.3), [(1.0, 1.0)]),
        "peripheral_mill_fc": ("圆周铣削（粗、精）", "Fc", (1.2, 1.4), mill),
        "face_mill_fc": ("端面铣削（粗、精）", "Fc", (1.2, 1.4), mill),
        "grind_fc": ("磨削", "Fc", None, [(1.15, 1.2)]),
        "broach_f": ("拉削", "F", None, [(1.5, 1.5)]),
    }
    got = {}
    for r in SF["k2_table"]:
        ci = (r["cast_iron"]["value_low"], r["cast_iron"]["value_high"]) if "cast_iron" in r else None
        st = [(s["value_low"], s["value_high"], s["condition"]) if "condition" in s
              else (s["value_low"], s["value_high"]) for s in r["steel"]]
        got[r["id"]] = (r["method"], r["force"], ci, st)
    assert got == want


def test_safety_entries_unique_and_sources_declared():
    factors = [e["factor"] for e in SF["entries"]]
    assert sorted(factors) == [f"K{i}" for i in range(7)]
    for e in SF["entries"]:
        assert e["source"] in _declared(SF)


def test_max_product_by_hand():
    # 各因子取最大档相乘，与手算一致（核对选档表的结构能直接相乘；选档逻辑在 C2）
    k = math.prod(max(o["value_high"] for o in e["options"]) for e in SF["entries"])
    assert math.isclose(k, 1.5 * 1.2 * 1.9 * 1.2 * 1.3 * 1.2 * 1.5)


def test_verified_tables_need_every_row_verified():
    for t, rows in ((FR, FR["entries"]), (SF, SF["entries"] + SF["k2_table"])):
        if t["status"] == "verified":
            assert all(r["verified"] for r in rows)
