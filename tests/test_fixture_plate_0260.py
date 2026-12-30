"""标准孔系底板上的工艺耳、耳根强度、挡刀（ADR-0260 S33）"""

import json
import math
from pathlib import Path

import numpy as np
import pytest

from engine.fixture import design as D
from engine.fixture import endparts as EP
from tests.test_fixture_design_0260 import _block
from tools.fixture_m1 import access as AC
from tools.fixture_m1 import redesign as RD

ROOT = Path(__file__).resolve().parents[1]
CROSS = [((20, 0, 5), (1, 0, 0), (0, 0, 5)), ((80, 0, 5), (-1, 0, 0), (100, 0, 5)), ((50, -30, 5), (0, 1, 0), (50, -50, 5)), ((50, 30, 5), (0, -1, 0), (50, 50, 5))]


def _cross(section):
    return [D.Root(c, i, section) for c, i, _ in CROSS], [(k, t) for k, (_, _, t) in enumerate(CROSS)]


def test_root_stress_matches_the_beam_formula():
    """四只一样的耳，正中压下去：每只分四分之一，悬臂 20 mm。矩形 6FL/(bh²)、1.5F/A；圆 32FL/(πd³)、4F/(3A)"""
    down = [[((0.0, 0.0, -4000.0), (50.0, 0.0, 5.0))]]
    s = D.roots(*_cross((30.0, 10.0)), down, (0, 0, 1))
    assert s == pytest.approx([math.sqrt((6 * 1000 * 20 / (30 * 100)) ** 2 + 3 * (1.5 * 1000 / 300) ** 2)] * 4, rel=1e-6)
    s = D.roots(*_cross((20.0,)), down, (0, 0, 1))
    a = math.pi * 100
    assert s == pytest.approx([math.sqrt((32 * 1000 * 20 / (math.pi * 8000)) ** 2 + 3 * (4 * 1000 / (3 * a)) ** 2)] * 4, rel=1e-6)


def test_partly_joined_root():
    """全接上是 1；少一半宽：面积一半，上下弯一半，左右弯四分之一；对半分两条、中间空：左右弯按 1 − 1/8"""
    on = np.ones((24, 10), dtype=bool)
    assert D.worn(on) == pytest.approx((1, 1, 1))
    half = on.copy()
    half[12:] = False
    assert D.worn(half) == pytest.approx((0.5, 0.5, 0.25))
    gap = on.copy()
    gap[6:18] = False
    assert D.worn(gap) == pytest.approx((0.5, 0.5, 1 - 1 / 8))
    assert D.worn(np.zeros((4, 4), dtype=bool)) == (0.0, 0.0, 0.0)
    down = [[((0.0, 0.0, -4000.0), (50.0, 0.0, 5.0))]]
    rs, ts = _cross((30.0, 10.0))
    weak = [D.Root(r.center, r.into, r.section, (0.5, 0.5, 0.5)) for r in rs]
    assert D.roots(weak, ts, down, (0, 0, 1)) == pytest.approx([2 * x for x in D.roots(rs, ts, down, (0, 0, 1))])


def test_root_load_is_balanced_and_goes_to_the_near_lug():
    rs, ts = _cross((30.0, 10.0))
    s = D.roots(rs, ts, [[((0.0, 0.0, -1000.0), (20.0, 0.0, 5.0))]], (0, 0, 1))
    assert s[0] > s[2] > 0 and s[2] == pytest.approx(s[3], rel=1e-6)
    twice = D.roots(rs, ts, [[((0.0, 0.0, -2000.0), (20.0, 0.0, 5.0))]], (0, 0, 1))
    assert twice == pytest.approx([2 * x for x in s], rel=1e-9)


def test_margin_of_four_lugs():
    sq = [D.Lug(p, (0, 0, 0), (1, 1, 1)) for p in ((0, 50), (50, 0), (100, 50), (50, 100))]
    assert D.margin([q.at for q in sq], (50, 50)) == pytest.approx(50 / math.sqrt(2))
    assert D.around(sq, (50, 50), 1e9, 5) == pytest.approx(50 / math.sqrt(2), abs=1e-3)
    assert D.around(sq, (0, 0), 1e9, 5) is None
    dent = [sq[0], D.Lug((60, 60), (0, 0, 0), (1, 1, 1)), sq[2], sq[3]]
    assert D.around(dent, (50, 70), 1e9, 5) is None


def test_cutter_reach():
    """100×100 的平面：旁边隔 2 mm 有高的东西，粗刀也铣得全；压在面上的盖住多少就少多少"""
    ray = lambda x, y: 20.0
    z, at = AC.height_map(ray, (0, 0, 0), (100, 100, 20), 1.0, 60.0)
    beside = AC.with_boxes(z, at, 1.0, [((-60, 30, 0), (-2, 70, 60))])
    assert AC.share(z, beside, 1.0, 20.0, 50.0) == (1.0, 1.0)
    on = AC.with_boxes(z, at, 1.0, [((-60, 30, 0), (20, 70, 60))])
    a, b = AC.share(z, on, 1.0, 20.0, 10.0)
    assert a == 1.0 and 0.90 < b <= 0.92 + 1e-9
    low = AC.with_boxes(z, at, 1.0, [((-60, 30, 0), (20, 70, 20))])
    assert AC.share(z, low, 1.0, 20.0, 50.0) == (1.0, 1.0)
    assert AC.share(z, z, 1.0, 7.0, 10.0) is None


def test_grid_plate_is_strict_and_puts_things_back():
    was = (EP.GRID, EP.STRICT, EP.SYSTEM, EP.ONLY)
    with EP.grid_plate(50, 16, [((0, 0, 0), (1, 1, 1))]):
        assert (EP.GRID, EP.STRICT, EP.SYSTEM, len(EP.ONLY)) == (50.0, True, 16.0, 1)
        assert not EP.off_grid((150, -50), (0, 0)) and EP.off_grid((25, 0), (0, 0))
    assert (EP.GRID, EP.STRICT, EP.SYSTEM, EP.ONLY) == was


def test_lugs_for_the_plate_sit_on_its_holes(tmp_path):
    """支承之间差整数格；靠柱的侧边离支承正好是孔距减柱半径，所以柱孔也在格上"""
    p, q = RD.rules(), _block(tmp_path, 10.0)
    z, g = p["plate_lug_mm"]["M16"], p["plate_pitch_mm"]
    got = RD.plate_lugs_at(q, "M16", p, 14)
    assert {r["kind"][0] for r in got} == {3, 4}
    for r in got:
        plan = [k for k in range(3) if k != r["up"]]
        t = [x for _, x in r["tips"]]
        assert len(t) == len(r["boxes"]) == r["kind"][0]
        for a in t[1:]:
            for k in plan:
                assert (a[k] - t[0][k]) / g == pytest.approx(round((a[k] - t[0][k]) / g), abs=1e-6)
        for (_, into, _), (lo, hi), a in zip(r["roots"], r["boxes"], t, strict=True):
            o = next(k for k in plan if not into[k])
            assert max(hi[o] - a[o], a[o] - lo[o]) == pytest.approx(g - z["post"])


def test_plate_results_keep_their_word():
    """过关的：一个孔都不用另打、耳根够、顶面铣得全、夹得住"""
    s = json.loads((ROOT / "examples/fixtures/design/summary.json").read_text(encoding="utf-8"))["plate"]
    n = 0
    for f in sorted((ROOT / "examples/fixtures/design/parts").glob("*-plate.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if d["verdict"] != "passed":
            continue
        n, c = n + 1, d["chosen"]
        assert c["off_grid"] == 0 and d["method"]["s_star"] >= 3.931
        assert max(c["root"]["stress_mpa"]) <= c["root"]["allow_mpa"] and c["access"]["top_tool_mm"] >= 10
        on = d["method"]["on_added"]
        assert on["support"] == on["clamp"] == [len(c["boxes"])] * 2                 # 每只耳下面有支承、上面有压板
        assert RD._off(d["method"], 50) == 0 and np.isfinite(c["added"])
    assert n == s["passed"]


def test_last_round_is_corrected():
    """S32 的 24 件回头核：9 件载荷落在加的料上，10 件耳根不够，4 件耳不承重，只有 1 件两样都够"""
    d = json.loads((ROOT / "examples/fixtures/design/recheck-s32.json").read_text(encoding="utf-8"))
    assert (d["parts"], d["load_on_part"], d["root_pass"], d["root_fail"], d["root_unknown"]) == (24, 15, 1, 10, 4)
