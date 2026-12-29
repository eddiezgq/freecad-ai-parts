"""库自己长（ADR-0260 S31）：孔位落在同一张格上；补货单只看已经做过的件"""

import json
from pathlib import Path

from engine.fixture import endparts as EP
from engine.fixture import holes as HO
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


PLATE = {"id": "M12-1", "thread": "M12", "size_mm": [800.0, 600.0], "holes": [[x, y, None, {"old": "支承1"}] for x, y in ((0, 0), (50, 0), (100, 0), (0, 75), (300, 200))], "feet": []}


def test_pose_lands_on_the_most_holes():
    """三个定位件、两个支承点和板上五个孔同形，只差平移：全落上"""
    fixed, spots = [(7.0, 3.0), (57.0, 3.0), (7.0, 78.0)], [(107.0, 3.0), (30.0, 40.0)]
    n = HO.pose(fixed, spots, (0, 0, 110, 80), [PLATE], 12.0, 3)
    assert n.plate == "M12-1" and all(n.hit(p) for p in (*fixed, spots[0])) and not n.hit(spots[1]) and 4.0 <= n.score < 5.0
    assert n.fresh([*fixed, *spots]) == 1 and n.bad((17.0, 3.0)) and not n.bad((7.0, 3.0)) and not n.bad((31.0, 3.0))


def test_pose_keeps_off_other_threads_and_edges():
    f = [(0.0, 0.0), (50.0, 0.0), (0.0, 75.0)]
    assert HO.pose(f, [], (0, 0, 50, 75), [PLATE], 16.0, 3) is None and HO.pose(f, [], (0, 0, 50, 75), [], 12.0, 3) is None
    assert HO.pose(f, [], (-500, 0, 500, 75), [PLATE], 12.0, 3) is None                       # 零件比板还长
    near = HO.pose([(0.0, 0.0), (10.0, 0.0)], [], (0, 0, 10, 10), [PLATE], 12.0, 3)              # 两个定位件相距 10：一个落上，另一个就离它不到 2d
    assert near is None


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


def test_modes_are_off_outside_their_context():
    assert EP.GRID is None and EP.PLATES == () and EP.QUICK is None
    with EP.on_grid([PLATE]), EP.quick(0.5):
        assert EP.GRID == 25.0 and EP.PLATES == (PLATE,) and EP.QUICK == 0.5
    assert EP.GRID is None and EP.PLATES == () and EP.QUICK is None
