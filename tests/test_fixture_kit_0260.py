"""常备件（ADR-0260 S29）：按实物数、最少备哪些、底板共用、只许用系列高度"""

import itertools
import json
import random
from pathlib import Path

import pytest

from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import groupplate as GP
from engine.fixture import kit as K
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parents[1]
D = K.PRE
OD = 50.0


@pytest.fixture(scope="module")
def plate():
    ref = next(p for p in DR.refs(J.real_library()[0]) if F._plate_thread(p)[2] == 12)
    return F.drilled_plate(400, 400, ref).comp


# ---------------------------------------------------------------- 按实物数
def test_settings_are_not_kinds():
    a, b = f"{D}css-m12-130x40x35-a35-z60-1cabc98883", f"{D}css-m12-130x40x35-a40-z110-28e24dba0e"
    assert K.bodies(a, OD) == K.bodies(b, OD) == [("stock", "css-m12-130x40x35")]
    assert K.bodies(f"{D}ps-m12-c9.842-od25x9-85a677a9", OD) == [("stock", "seat-m12-od25x9"), ("part", "pin-c9.842")]
    assert K.bodies(f"{D}ps-m12-c95.25-od93x9-9c7364db", OD) == [("part", "spigot-m12-95.25")]          # 大孔轴头和座是一件
    assert K.bodies(f"{D}dbp-m12-600x600x50", OD)[0][0] == "blank" and K.bodies(f"{D}hs-m12-d40-100x105x39.5-b74b745e", OD)[0][0] == "part"
    assert K.bodies("fixture_element.kurt-manufacturing-company.dx6", OD) == [("stock", "kurt-manufacturing-company.dx6")]
    assert K.bodies(f"{D}zz-new-thing", OD)[0][0] == "part" and K.bodies("MADE-PIN-PLATE-1", OD)[0][0] == "part"      # 认不出的不算常备件
    s = K.split({a: 2, b: 1, f"{D}ps-m12-r9.842-od25x9-ad929f42": 1}, OD)
    assert s["stock"] == {"css-m12-130x40x35": 3, "seat-m12-od25x9": 1} and s["part"] == {"pin-r9.842": 1}


# ---------------------------------------------------------------- 最少备哪些
def test_cover_is_the_true_optimum():
    """和穷举比：每个零件几种做法，备 n 种最多夹几件"""
    r = random.Random(5)
    types = "abcdefgh"
    ways = {f"p{i}": [r.sample(types, r.randint(1, 4)) for _ in range(r.randint(1, 3))] for i in range(12)}
    for n in range(1, 8):
        best = max(len(K.covered(ways, k)) for k in itertools.combinations(types, n))
        got = K.cover(ways, n)
        assert got["optimal"] and len(got["parts"]) == best == got["best"] and len(got["kit"]) <= n


def test_cover_does_not_stock_what_nobody_needs():
    ways = {"x": [["a", "b"], ["c"]], "y": [["c", "d"]]}
    assert K.cover(ways, 4) == {"parts": ["x", "y"], "kit": ["c", "d"], "best": 2, "optimal": True}
    assert K.cover(ways, 1)["parts"] == ["x"] and K.cover(ways, 3, must=["a"])["kit"] == ["a", "c", "d"]


# ---------------------------------------------------------------- 底板共用
def _fx(i, pts, bore=None, feet=()):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return GP.Fixture(i, tuple(GP.Hole(x, y, bore, "支承") for x, y in pts), (min(xs) - 10, min(ys) - 10, max(xs) + 10, max(ys) + 10), tuple(feet))


def test_same_pattern_shares_every_hole():
    a, b = _fx("a", [(0, 0), (60, 0), (0, 60)]), _fx("b", [(100, 0), (160, 0), (100, 60)])
    out, bad = K.plates([a, b], (400, 400), 12.0)
    assert not bad and len(out) == 1 and len(out[0].holes) == 3 and not GP.problems(out[0], [a, b])


def test_random_fixtures_pass_the_independent_check():
    r = random.Random(3)
    fs = []
    for i in range(14):
        pts = []
        while len(pts) < 9:
            p = (round(r.uniform(-120, 120), 1), round(r.uniform(-120, 120), 1))
            if all((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 >= 24.0**2 for q in pts):
                pts.append(p)
        fs.append(_fx(f"f{i}", pts, 12.0 if i % 2 else None, [(150.0, 0.0, 15.0)] if i % 3 == 0 else ()))
    out, bad = K.plates(fs, (500, 500), 12.0)
    assert not bad and len(out) < len(fs) and sorted(i for s in out for i in s.spots) == sorted(f.id for f in fs)
    for sh in out:
        assert not GP.problems(sh, [f for f in fs if f.id in sh.spots])


def test_too_big_is_reported_not_dropped():
    assert K.plates([_fx("big", [(-300, 0), (300, 0)])], (400, 400), 12.0) == ([], ["big"])


# ---------------------------------------------------------------- 只许用系列高度
def test_series_heights_only_inside_the_switch(plate):
    assert EP.side_post(18.0, plate, 30.0)[2] == 25.0 and EP.rest_post(33.0, plate).comp is not None
    with EP.kit_only():
        assert EP.side_post(18.0, plate, 30.0)[2] == 25.0                                      # 照样高出接触点 5 以上（R1）
        assert EP.side_post(18.0, plate, 22.0)[2] == 20.0                                      # 被上沿卡住才许少
        assert EP.side_post(18.0, plate, None)[2] == 25.0 and EP.series_post(124.0, None) is None
        mk, _, h = EP.side_post(20.5, plate, 21.5)
        assert mk.comp is None and h == 0.0 and "没有合适的高度" in mk.why                    # 系列里没有：放不下，不临时做
        assert EP.rest_post(33.0, plate).comp is None and EP.rest_post(31.5, plate).comp is not None
        assert EP.raised(33.0) == 40.0 and EP.raises((30.0, 45.0)) == (31.5, 50)
    assert EP.KIT is None and EP.raised(33.0) == 35.0 and EP.raises((30.0, 45.0)) == (30.0, 45.0)


def test_contact_moves_down_only_when_it_must():
    zs = [10.5, 12.0, 14.8, 18.0]
    assert EP.touch(zs, 19.0, 15.5) == 15.5
    with EP.kit_only():
        assert EP.touch([10.0, 25.0], 40.0, 25.0) == 25.0                                      # 有 31.5 可用：不挪
        assert EP.touch(zs, 19.0, 15.5) == 14.8                                                # 只有 16 能用：挪到零件上真有的、最近的高度
        assert EP.touch([17.0, 18.0], 19.0, 18.5) == 18.5                                      # 挪不到：不动，后面自然放不下


# ---------------------------------------------------------------- 存下的结果
def test_rules_agree_with_the_generator():
    from tools.fixture_m1 import kit as TK
    p = TK.params()
    assert p["pin_od_max_mm"] == EP.SPIGOT_OVER_MM and set(p["seat_shank_mm"]) == set(p["shared_plates_mm"]) == {"M8", "M12", "M16"}
    assert all(a in F.DRILL_LENGTHS and b in F.DRILL_WIDTHS for s in p["shared_plates_mm"].values() for a, b in s)


def test_saved_summary_is_recomputed():
    """从每件的结果重新算一遍，和存下的一字不差（覆盖曲线每一点都证到最优）"""
    from tools.fixture_m1 import kit as TK
    d = json.loads((TK.HOME / "kit.json").read_text(encoding="utf-8"))
    assert json.loads(json.dumps(TK.summary())) == d and all(c["optimal"] and c["parts"] == c["best"] for c in d["curve"]) and d["least_before"]["optimal"]
    assert (TK.HOME / "README.md").read_text(encoding="utf-8") == TK.markdown(d)


def test_saved_summary_is_consistent():
    from tools.fixture_m1 import kit as TK
    d = json.loads((TK.HOME / "kit.json").read_text(encoding="utf-8"))
    od = TK.params()["pin_od_max_mm"]
    opts = {}
    for p in sorted((TK.HOME / "parts").glob("*.json")):
        x = json.loads(p.read_text(encoding="utf-8"))
        assert set(x["before"]) <= {m["family"] for m in x["methods"]}                         # 以前过关的族都重套过
        if o := TK.options(x, od):
            opts[x["id"]] = o
    assert d["passed"] == len(opts) and d["passed"] + len(d["lost"]) == d["parts"] == 72
    side, rest = TK.params()["side_post_heights_mm"], TK.params()["rest_post_heights_mm"]
    for o in (o for v in opts.values() for o in v):
        for t in o["need"]["stock"]:
            if t[:3] in ("sp-", "rp-"):
                assert float(t.rsplit("x", 1)[1]) in (side if t[:2] == "sp" else rest), t       # 没有混进系列外的高度
    ways = {p: [sorted(o["need"]["stock"]) for o in v] for p, v in opts.items()}
    for c in d["curve"]:
        assert len(K.covered(ways, c["kit"])) == c["parts"] and len(c["kit"]) <= c["n"]
    assert d["curve"][-1]["parts"] == d["passed"]
    fx = {p: {tuple(h[:2]) for o in v if o.get("plate") for h in o["plate"]["holes"]} for p, v in opts.items()}
    on = [i for s in d["shared"]["plates"] for i in s["parts"]]
    assert len(on) == len(set(on)) and set(on) | set(d["shared"]["no_plate"]) == set(opts) and all(fx[i] for i in on)
    kit = set(d["curve"][-1]["kit"])
    for s in d["shared"]["plates"]:                                                            # 底板上每一套只用常备的那些件，孔从头再查一遍
        fs = []
        for i in s["parts"]:
            o = next(o for o in opts[i] if o["family"] == d["shared"]["family"][i])
            assert set(o["need"]["stock"]) <= kit
            q = o["plate"]
            fs.append(GP.Fixture(i, tuple(GP.Hole(*h) for h in q["holes"]), tuple(q["box"]), tuple(map(tuple, q["feet"]))))
        sh = GP.Shared(tuple(s["size_mm"][:2]), float(s["thread"][1:]), {i: GP.Spot(i, *s["spots"][i]) for i in s["parts"]}, [list(h) for h in s["holes"]])
        assert not GP.problems(sh, fs)
