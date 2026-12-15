"""ADR-0215 G2：拼装搜索按种类功能表分组，新旧比对。

旧规则（G2 之前 engine/fixture/assemble.py 里写死的分组）原样抄在这里，对库里全部元件、测试元件库全部元件逐个比对：
分组、是否垫底件必须完全一致。比对全绿才算表与代码一一对应（表的状态才可改 verified）。
"""

import json
from pathlib import Path

import pytest

from engine.fixture import assemble as A
from engine.fixture import chain

ROOT = Path(__file__).resolve().parent.parent


def _old_group(comp):
    """G2 之前的分组原样：可调挡块按 elem_info 的 adj 认（顶丝参数全、螺纹在 ISO 4032 表里）；
    参数写了却不合格的（adj_lack）旧代码在分组前就跳过了，返回 skip"""
    kind = comp["params"]["element_kind"]["value"]
    adj, lack = A._adj_stop(comp)
    if lack:
        return "skip"
    if kind in A.RIGID:
        return None
    g = {"adjustable_support": "adjust", "stop": "side", "locating_plate": "side", "rest_pad": "pad",
         **dict.fromkeys(A.CLAMPS, "clamp"), **dict.fromkeys(A.WORK, "work")}.get(kind)
    if adj is not None:
        g = "adjstop"
    return g


def _new_group(comp):
    """新代码：按表分组；归可调挡块组的再看顶丝参数，不合格的跳过（_Search 里 adj_lack 照旧先跳过）"""
    g = chain.group(comp)
    if chain.row(comp) is not None and "when_param" in chain.row(comp) and A._adj_stop(comp)[1]:
        return "skip"
    return g


NEW_SINCE_G2 = {"side_clamp": "sidepush"}               # ADR-0222 C2b：侧压器推压面


def _comps():
    out = [json.loads(p.read_text(encoding="utf-8")) for p in (ROOT / "data/library/fixture_element").glob("*.json")]
    from assist import (
        fixture_design as D,  # 测试元件库（examples/fixtures/stock.json）按尺寸生成的元件
    )
    _, _, comps, _ = D.load_stock(ROOT / "examples" / "fixtures" / "stock.json")
    return out + list(comps.values())


@pytest.mark.parametrize("comp", _comps(), ids=lambda c: c["id"])
def test_new_grouping_matches_old_library(comp):
    kind = comp["params"]["element_kind"]["value"]
    if kind in NEW_SINCE_G2:                             # G2 之后新加分组的种类（库里有真实件了）：照新定的组核，不和旧代码比
        assert _new_group(comp) == NEW_SINCE_G2[kind]
    else:
        assert _new_group(comp) == _old_group(comp)
    assert chain.stackable(comp) == (comp["params"]["element_kind"]["value"] in A.RIGID)


def test_compared_enough():
    kinds = {c["params"]["element_kind"]["value"] for c in _comps()}
    assert len(_comps()) >= 200 and len(kinds) >= 5


def test_every_kind_grouping_matches_old():
    # 每个种类造一个只有种类名的元件比对（覆盖库里没有真实件的种类）
    for e in chain.kind_table()["entries"]:
        comp = {"params": {"element_kind": {"value": e["kind"]}}}
        if "when_param" in e:
            comp["params"][e["when_param"]] = {"value": "M12"}
        if e["kind"] in NEW_SINCE_G2:                    # G2 之后新加分组的种类：照新定的组核，不和旧代码比
            assert _new_group(comp) == NEW_SINCE_G2[e["kind"]], e["kind"]
        else:
            assert _new_group(comp) == _old_group(comp), e["kind"]
        assert chain.stackable(comp) == (e["kind"] in A.RIGID), e["kind"]


def test_max_base_from_table():
    assert chain.max_base() == A.MAX_BASE


def _stop(**params):
    return {"params": {"element_kind": {"value": "stop"}, **{k: {"value": v} for k, v in params.items()}}}


def test_adjustable_stop_edge_cases_match_old():
    """顶丝参数写了但值不是字符串：旧代码当普通挡块，新代码也是；螺纹不在 ISO 4032 表里、参数不全：两边都跳过"""
    full = {"stop_screw_length_mm": 50.0, "body_across_flats_mm": 30.0, "stop_screw_heights_mm": [32.0]}
    cases = [_stop(stop_screw_thread=12), _stop(stop_screw_thread=None), _stop(stop_screw_thread="M12"),
             _stop(stop_screw_thread="M12", **full), _stop(stop_screw_thread="M7", **full)]
    for c in cases:
        for k in ("stop_screw_length_mm", "body_across_flats_mm"):
            if k in c["params"]:
                c["params"][k] = {"value": c["params"][k]["value"], "unit": "mm"}
        assert _new_group(c) == _old_group(c), c["params"]
    assert _new_group(cases[0]) == "side" and _new_group(cases[3]) == "adjstop" and _new_group(cases[4]) == "skip"


def test_other_kinds_with_screw_param_are_no_longer_adjustable_stops():
    """有意的改变（ADR-0215 G2 实现记录）：只有表里写了覆盖行的种类（挡块）按顶丝认；库里没有别的种类写这个参数"""
    comp = {"params": {"element_kind": {"value": "locating_plate"}, "stop_screw_thread": {"value": "M12"}}}
    assert chain.group(comp) == "side"
    assert not any("stop_screw_thread" in c["params"] and c["params"]["element_kind"]["value"] != "stop" for c in _comps())


def test_height_range_need_matches_old_rule():
    for e in chain.kind_table()["entries"]:
        comp = {"params": {"element_kind": {"value": e["kind"]}}}
        if "when_param" in e:
            comp["params"][e["when_param"]] = {"value": "M12"}
        old = e["kind"] in ("adjustable_support", *A.WORK)
        assert ("height_range_mm" in chain.needs(comp)) == old, e["kind"]
