"""库自己长（ADR-0260 S31）：孔位落在同一张格上；补货单只看已经做过的件"""

import json
from pathlib import Path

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
    assert set(d) == {"sp-m12-d25x10", "sp-m12-d25x25", "sp-m12-d25x20", "css-m12-130x40x35", "pin-c8", "pin-c6", "pin-c10", "pin-c12"}
    assert d["sp-m12-d25x20"]["count"] == 2 and d["css-m12-130x40x35"]["count"] == 2                 # 架上有 1 根、一套最多用 3 根：补足；压板不成系列，只推它自己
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


def _hold(stop=None):
    from engine.workholding.clamping import Clamp, Friction, Load, LoadCase, Support, check_clamping
    from engine.workholding.contacts import Contact
    mu = Friction(0.2, "测试")
    sup = [Support(Contact.make(f"S{k}", p, (0.0, 0.0, 1.0)), mu) for k, p in enumerate(((0, 0, 0), (100, 0, 0), (0, 100, 0)))]
    cl = [Clamp(Contact.make("C", (33.0, 33.0, 20.0), (0.0, 0.0, -1.0)), 1000.0, mu, "测试")]
    cases = [LoadCase(n, (Load(n, (f, 0.0, 0.0), (33.0, 33.0, 10.0)),)) for n, f in (("轻", 10.0), ("重", 1000.0), ("中", 100.0))]
    return check_clamping(sup, cl, cases, 2.0, stop_below=stop)


def test_giving_up_early_never_passes_a_bad_one():
    """早停只省时间：不够倍数的照样判不过；够的和算到底一样"""
    from engine.result import FAIL
    full, cut = _hold(), _hold(1.0)
    assert full.result.status == FAIL and cut.result.status == FAIL and set(cut.per_case) == {"轻", "重"} and full.worst_case == cut.worst_case == "重"
    low = _hold(full.s_star * 0.5)                                                            # 没有工况低于门槛：全算，结果一样
    assert low.per_case == full.per_case and low.s_star == full.s_star


def test_giving_up_early_threshold_is_never_above_the_need():
    """门槛给高了也不会把夹不住的判成夹得住：只在工况够不到要求时才停"""
    full, cut = _hold(), _hold(50.0)
    assert full.result.status == cut.result.status == "fail" and cut.worst_case == full.worst_case


def test_only_what_can_be_made_is_ordered():
    from tools.fixture_m1 import grow as G
    assert not G.makes("sp-m12-d25x125") and G.makes("sp-m12-d25x100") and not G.makes("hb-m16-165x50x25-r") and G.makes("hb-m16-165x50x125-r") and not G.makes("hb-m12-100x40x125-r")
    assert all(G.makes(r["what"]) for f in ("grow", "restock") for r in (load(f"examples/fixtures/kit/{f}.json").get("items") or load(f"examples/fixtures/kit/{f}.json")["buy"]["bought"]))


def test_modes_are_off_outside_their_context():
    with EP.on_grid(), EP.quick(0.5):
        assert EP.GRID == 25.0 and EP.QUICK == 0.5
    assert EP.GRID is None and EP.QUICK is None


def test_replay_result_is_what_the_record_says():
    """补货以后新做 61 比 79 样，少 23%，没到定的三成；打孔几乎没变；补的货过半用上（S39 卡盘重算，两件会压坏的不再算，S31 当时是 63 比 81）。结果能从存下的数据重算出来"""
    from tools.fixture_m1 import grow as G
    d = load("examples/fixtures/kit/grow.json")
    a, b = d["s30"]["sum"], d["buy"]["sum"]
    assert (a["parts"], b["parts"], a["new"], b["new"]) == (62, 62, 79, 61) and b["new"] > 0.7 * a["new"] and b["holes"] > 0.7 * a["holes"]
    assert b["bought_used"] * 2 >= b["bought"] == len(d["buy"]["bought"]) and [r["id"] for r in d["s30"]["rows"]] == [r["id"] for r in d["buy"]["rows"]]
    assert json.loads(json.dumps({"s30": G.replay(False), "buy": G.replay(True)})) == {k: d[k] for k in ("s30", "buy")}
    assert json.loads(json.dumps(G.now())) == load("examples/fixtures/kit/restock.json")


def test_restocking_never_looks_ahead():
    """每批以后的补货单只用到那时为止做过的零件"""
    d = load("examples/fixtures/kit/grow.json")["buy"]
    seen, i = {}, 0
    for b in dict.fromkeys(r["batch"] for r in d["rows"]):
        i += sum(r["batch"] == b for r in d["rows"])
        seen[b] = i
    assert all(max(r["because"].values()) <= seen[r["after"]] for r in d["bought"]) and all(set(r["used_by"]) <= {q["id"] for q in d["rows"][seen[r["after"]]:]} for r in d["bought"])
