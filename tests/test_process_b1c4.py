"""B1c-4a 与问渠精度分析对照、工序表、缺数据清单（ADR-0164 第 13.2.2 节“B1c-4 分方案”第 1 条）。"""

from __future__ import annotations

import json
import math

import pytest

from engine.process.check import content_sha256
from tools.process_hsg import build_b1c4 as B


@pytest.fixture(scope="module")
def rec():
    old = json.loads(B.COMPARE.read_text(encoding="utf-8"))
    return B.build(old["extract"], old["wenquest"])


def test_records_rebuild_from_b1c_records_and_extract(rec):
    assert json.loads(B.COMPARE.read_text(encoding="utf-8")) == json.loads(json.dumps(rec["compare"], ensure_ascii=False))
    assert json.loads(B.SHEET.read_text(encoding="utf-8")) == json.loads(json.dumps(rec["sheet"], ensure_ascii=False))
    assert B.SHEET_MD.read_text(encoding="utf-8") == rec["sheet_md"]
    assert json.loads(B.MISSING.read_text(encoding="utf-8")) == json.loads(json.dumps(rec["missing"], ensure_ascii=False))
    for p, k in ((B.PLAN, "plan_content_sha256"), (B.F7, "f7_content_sha256"), (B.CHAIN, "chain_content_sha256")):
        assert rec["compare"][k] == content_sha256(json.loads(p.read_text(encoding="utf-8")))


def test_every_budget_maps_to_a_characteristic_with_the_same_tolerance(rec):
    rows = [r for r in rec["compare"]["rows"] if r["budget"]]
    assert len(rows) == len(B.BUDGET_CHAR) == 11
    for r in rows:
        assert r["char"] and "ours" in r, r["budget"]
        assert r["tol_mm"] == pytest.approx(r["wq"]["T_mm"]), r["budget"]


def test_wenquest_budget_arithmetic_is_what_we_say(rec):
    """问渠：sys 相加、rand 平方和开方、合计 = sys + rand（ADR 分方案写的，从数据核实）"""
    for r in rec["compare"]["rows"]:
        if not r["budget"]:
            continue
        w = r["wq"]
        assert sum(i["range_mm"] for i in w["items"] if i["kind"] == "sys") == pytest.approx(w["sys_mm"], abs=6e-4)
        assert math.sqrt(sum(i["range_mm"] ** 2 for i in w["items"] if i["kind"] == "rand")) == pytest.approx(w["rand_mm"], abs=6e-4)
        assert w["sys_mm"] + w["rand_mm"] == pytest.approx(w["total_mm"], abs=2e-4)


def test_item_classes_are_pinned(rec):
    """51 项的归类：定位 5 项（四项测点、一项支承贴合）、不算的 6 项（对定、夹紧与弹性变形），其余机床刀具"""
    got = {(r["budget"], i["name"]): i["class"] for r in rec["compare"]["rows"] if r["budget"] for i in r["wq"]["items"]}
    assert all(B.item_class(n)[0] == c for (_, n), c in got.items())
    assert len(got) == 51
    loc = [n for (b, n), c in got.items() if c == B.LOCATING]
    assert len(loc) == 5
    assert sum("塞规" in n and "测头" not in n for n in loc) == 2 and sum(n.startswith("测头") for n in loc) == 2
    assert sum("支承钉贴合" in n for n in loc) == 1
    assert sum(c == B.EXCLUDED for c in got.values()) == 8          # 夹紧变形 4、导向套对主轴 4
    assert sum(c == B.MIXED for c in got.values()) == 2             # 支承钉对托盘（含等高）、X 轴重复性 + 导向套
    assert got[("压脚杆孔对针杆孔平行度 0.03/100", "工件在涨芯轴上的弹性变形（切削力 < 100 N）")] == B.MACHINE


def test_probe_rows_agree_with_wenquest_by_rss(rec):
    """在机测量：问渠的平方和与本仓库的概率法相同（差只在外推系数取整），极值法另报"""
    by = {r["char"]: r for r in rec["compare"]["rows"]}
    for c in ("p:C1", "p:C2"):
        r = by[c]
        assert r["ours"]["class"] == "measured"
        assert r["ours"]["rss_mm"] == pytest.approx(r["wq_locating_rss_mm"], abs=2e-4)
        assert r["ours"]["delta_mm"] > r["ours"]["rss_mm"]


def test_same_setup_rows_have_no_wenquest_locating_items(rec):
    for r in rec["compare"]["rows"]:
        if r.get("ours", {}).get("class") == "same_setup":
            assert r["wq_locating_rss_mm"] == 0.0, r["budget"]


def test_center_height_row_explains_flatness_difference(rec):
    r = next(r for r in rec["compare"]["rows"] if r["char"] == "p:C9")
    assert r["wq_locating_rss_mm"] == pytest.approx(0.02) and r["ours"]["lower_mm"] == pytest.approx(0.05)
    assert "平面度" in r["note"]


def test_scheme_iii_for_c24(rec):
    s = rec["compare"]["scheme_III"]
    assert s["ours"]["class"] == "text" and s["wq_links_sum_half_mm"] == pytest.approx(0.033, abs=1e-3)


def test_sheet_has_every_setup_and_operation(rec):
    plan = json.loads(B.PLAN.read_text(encoding="utf-8"))
    want = {(op["seq"], s["id"]) for op in plan["operations"] for s in op.get("setups", [])}
    got = {(r["op"], r["setup"]) for r in rec["sheet"]["rows"] if "setup" in r}
    assert got == want
    for op in plan["operations"]:
        assert f"| {op['seq']} |" in rec["sheet_md"]
    r1020 = next(r for r in rec["sheet"]["rows"] if r["op"] == 1020)
    assert sum(len(a) for a in r1020["aux_supports"]) == 4 and "辅助支承 4 处" in rec["sheet_md"]
    r = next(r for r in rec["sheet"]["rows"] if r["op"] == 1050)
    assert any(x["rough"] and x["features"] == ["u:arm_top"] for x in r["locating"])


def test_ours_only_rows_include_lower_bounds(rec):
    """审查：只算出下限的“基准重合”行也要列——合件 40.5、下件 62 下限已占一半"""
    only = {r["char"]: r for r in rec["compare"]["rows"] if r["budget"] is None}
    assert {"p:C15", "l:C6", "l:C4", "l:C9"} <= set(only)
    assert "50%" in only["p:C15"]["note"] and "50%" in only["l:C6"]["note"]


def test_text_only_characteristics_are_triaged(rec):
    items = rec["missing"]["items"]
    assert not any(x["what"].startswith("只有文字说明") for x in items)
    g = {x["affects"][0]: x["group"] for x in items if "只有文字说明" in x["what"]}
    assert g["p:C24"] == g["p:C41"] == "问渠" and g["u:C7"] == "none"
    assert "p:C40" not in g          # B1c-4c 结构化成 6 条位置度（ADR-0199），不再只有文字


def test_p27_position_split_and_datum_question_listed(rec):
    """ADR-0199：P27 拆成 6 条；“只写了基准 E”登记为问渠的缺数据，6 条都在“影响”里"""
    x = next(x for x in rec["missing"]["items"] if "P27 摆轴孔位置" in x["what"])
    assert x["group"] == "问渠" and x["affects"] == ["p:C40", "p:C43", "p:C44", "p:C45", "p:C46", "p:C47"]


def test_identical_requirement_questions_merge(rec):
    x = next(x for x in rec["missing"]["items"] if "公差带形状" in x["what"] and x["from"] == "B1a")
    assert x["what"].startswith("零件要求 p Q3、零件要求 u Q1") and "u:C11" in x["affects"] and "p:C17" in x["affects"]
    assert sum("公差带形状问渠没写" in y["what"] for y in rec["missing"]["items"]) == 1


def test_missing_list_has_no_duplicates_and_known_groups(rec):
    items = rec["missing"]["items"]
    assert len({x["what"] for x in items}) == len(items)
    assert {x["group"] for x in items} <= set(B.ASK_GROUP)
    cast = next(x for x in items if x["what"] == "毛坯孔径（或说明实体上钻出）")
    assert "p:b40" in cast["features"] and "u:needle_up" in cast["features"]
    assert any("Q7" in r for r in cast["related"]) and any("Q5" in r for r in cast["related"])
    assert any("未注公差" in x["what"] and "u:C12" in x["affects"] for x in items)
    assert any("粗糙度在工艺规程里没有检验项" in x["what"] for x in items)
    assert any("u:joint 平面：第 1 次 → 第 2 次" in x["what"] for x in items)
    eq = next(x for x in items if "工序 3070 装夹 S1 定位 L1 支承等高" in x["what"])
    assert "0.005" in eq["related"][0]
