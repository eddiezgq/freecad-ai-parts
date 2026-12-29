"""库自己长（ADR-0260 S31）：孔位落在同一张格上；补货单只看已经做过的件"""

import json
import math
from pathlib import Path

from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import restock as RS
from engine.fixture import shelf as SH
from engine.fixture import site as ST

ROOT = Path(__file__).resolve().parents[1]
SER = {"sp": [10, 16, 20, 25], "rp": [10, 16], "hb": [25, 50], "pin": [6, 8, 10, 12]}


def load(p):
    return json.loads((ROOT / p).read_text(encoding="utf-8"))


def test_lattice_points_differ_by_whole_steps():
    with EP.on_grid():
        got = ST._lattice(-30.0, 60.0, 7.0)
        assert got == [-18.0, 7.0, 32.0, 57.0] and not any(EP.off_grid((x, 7.0), (7.0, 7.0)) for x in got) and EP.off_grid((7.0, 8.0), (7.0, 7.0))
    assert EP.GRID is None


def test_neighbours_are_ordered_and_what_we_have_is_not():
    used = [{"sp-m12-d25x16": 3, "css-m12-130x40x35": 2}] * 4 + [{"pin-c8": 1}]
    got = RS.order(used, {"kit": {"sp-m12-d25x16": 3, "sp-m12-d25x20": 1}}, SER, 20, [1.0, 0.5, 0.25], 1.0)
    d = {r["what"]: r for r in got}
    assert set(d) == {"sp-m12-d25x10", "sp-m12-d25x25", "pin-c8", "pin-c6", "pin-c10", "pin-c12"}
    assert d["sp-m12-d25x10"] == {"what": "sp-m12-d25x10", "count": 3, "expect": 8.0, "because": {"sp-m12-d25x16": 4}}      # 4 × 0.5 × 20 / 5
    assert [r["expect"] for r in got] == sorted((r["expect"] for r in got), reverse=True) and d["pin-c12"]["expect"] == 1.0
    assert not RS.order(used, {"kit": {}}, SER, 20, [1.0, 0.5, 0.25], 100.0) and RS.order([], {"kit": {}}, SER, 20, [1.0], 0.0) == []


def test_restocking_leaves_the_old_shelf_alone():
    s = {"kit": {"a": 1}, "plates": []}
    t = RS.stocked(s, [{"what": "b", "count": 2}, {"what": "a", "count": 1}])
    assert s["kit"] == {"a": 1} and t["kit"] == {"a": 2, "b": 2}


def test_standard_pin_stays_on_the_shelf():
    bom = {f"{SH.K.PRE}ps-m12-c10-od25x9-b4341d5d": 1, f"{SH.K.PRE}ps-m12-r9.8-od25x9-b4341d5d": 1}
    empty = {"format": SH.FORMAT, "kit": {}, "plates": []}
    x = SH.need("a", bom, None, empty, 50.0, {}, (6, 8, 10))
    assert {(m["what"], m["why"]) for m in x["make"]} == {("seat-m12-od25x9", "架上没有"), ("pin-c10", "架上没有"), ("pin-r9.8", "专用件")}
    y = SH.need("b", bom, None, SH.use(empty, "a", x, None), 50.0, {}, (6, 8, 10))
    assert [m["what"] for m in y["make"]] == ["pin-r9.8"] and SH.need("b", bom, None, empty, 50.0, {})["n"] == 3
