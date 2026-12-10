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
    kind = comp["params"]["element_kind"]["value"]
    if kind in A.RIGID:
        return None
    g = {"adjustable_support": "adjust", "stop": "side", "locating_plate": "side", "rest_pad": "pad",
         **dict.fromkeys(A.CLAMPS, "clamp"), **dict.fromkeys(A.WORK, "work")}.get(kind)
    if A._text(comp, "stop_screw_thread") is not None:
        g = "adjstop"
    return g


def _comps():
    out = [json.loads(p.read_text(encoding="utf-8")) for p in (ROOT / "data/library/fixture_element").glob("*.json")]
    from assist import (
        fixture_design as D,  # 测试元件库（examples/fixtures/stock.json）按尺寸生成的元件
    )
    _, _, comps, _ = D.load_stock(ROOT / "examples" / "fixtures" / "stock.json")
    return out + list(comps.values())


@pytest.mark.parametrize("comp", _comps(), ids=lambda c: c["id"])
def test_new_grouping_matches_old_library(comp):
    assert chain.group(comp) == _old_group(comp)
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
        assert chain.group(comp) == _old_group(comp), e["kind"]
        assert chain.stackable(comp) == (e["kind"] in A.RIGID), e["kind"]


def test_max_base_from_table():
    assert chain.max_base() == A.MAX_BASE
