"""零件设计跟着组合夹具走（ADR-0260 S32）：耳放在哪、孔改多大、加上去是不是一个实体；成绩单和存下的结果对得上"""

import json
import math
from pathlib import Path

import pytest

from engine.fixture import design as D
from tools.fixture_m1 import redesign as RD

ROOT = Path(__file__).resolve().parents[1]
STD = [6, 8, 10, 12, 16]


def load(p):
    return json.loads((ROOT / p).read_text(encoding="utf-8"))


def lug(x, y, w=26.0, h=13.0):
    return D.Lug((x, y), (x - w / 2, y - w / 2, 0.0), (x + w / 2, y + w / 2, h))


def test_margin_inside_and_outside():
    t = [(0, 0), (40, 0), (0, 30)]
    assert D.margin(t, (10, 10)) == pytest.approx(10 * 0 + min(10, 10, abs(30 * 10 + 40 * 10 - 1200) / 50)) and D.margin(t, (40, 30)) < 0
    assert D.margin(t[::-1], (10, 10)) == pytest.approx(D.margin(t, (10, 10))) and D.margin([(0, 0), (1, 1), (2, 2)], (1, 1)) == -math.inf


def test_three_lugs_surround_the_centre_of_mass():
    c = [lug(-50, 0), lug(50, 0), lug(0, 50), lug(0, -50), lug(-50, 10)]
    k, t = D.stance(c, (0.0, 5.0), 26.0, 1e6, 5.0)
    assert D.margin([q.at for q in t], (0.0, 5.0)) >= 5.0 and k < D.margin([q.at for q in t], (0.0, 5.0))      # 用料要扣分
    assert D.stance(c[:2] + c[4:], (0.0, -40.0), 26.0, 1e6, 5.0) is None                          # 重心在外面
    assert D.stance([lug(0, 0), lug(20, 0), lug(0, 20)], (6.0, 6.0), 26.0, 1e6, 1.0) is None     # 挤在一起


def test_nearest_standard_hole():
    assert (D.near_standard(10.16, STD), D.near_standard(15.88, STD), D.near_standard(7.0, STD)) == (10.0, 16.0, 6.0) and D.near_standard(10.0, STD) is None


def _block(tmp_path, cyl=None):
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    s = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(120, 90, 40)).Shape()
    if cyl:
        s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(60, 45, 0), gp_Dir(0, 0, 1)), cyl / 2, 40).Shape()).Shape()
    w = STEPControl_Writer()
    w.Transfer(s, STEPControl_AsIs)
    w.Write(str(tmp_path / "b.step"))
    return RD.Part(str(tmp_path / "b.step"))


@pytest.mark.parametrize("th", ["M8", "M12"])
def test_lugs_stand_on_one_grid_and_make_one_solid(tmp_path, th):
    """三只耳底面同高、比零件低；支承点两两差整数格，离靠定位柱的侧面也差整数格；加上去是一个实体，料增加得对"""
    from tools.fixture_m1 import extract_part_occ as X
    q, p = _block(tmp_path), RD.rules()
    r = RD.lugs_at(q, th, p)[0]
    up, z = r["up"], p["lug_mm"][th]
    lo = [b[0][up] if r["sign"] > 0 else -b[1][up] for b in r["boxes"]]
    assert max(lo) - min(lo) < 1e-9 and lo[0] == pytest.approx((q.lo[up] if r["sign"] > 0 else -q.hi[up]) - p["gap_mm"])
    s = RD.fused(q, r["boxes"])
    v = X._volume(s)
    assert s is not None and q.volume < v < q.volume + sum(math.prod(b - a for a, b in zip(*b_, strict=True)) for b_ in r["boxes"]) + 1
    seats = []
    for a, b in r["boxes"]:                                                      # 耳从哪一面伸出去，支承就离那一面 seat
        k, sd = next((k, sd) for k in range(3) if k != up for sd in (1, -1) if (b[k] > q.hi[k] + z["out"] - 1e-6 if sd > 0 else a[k] < q.lo[k] - z["out"] + 1e-6))
        o = 3 - up - k
        c = {k: (b[k] if sd > 0 else a[k]) - sd * z["seat"], o: (a[o] + b[o]) / 2}
        seats.append([c[j] for j in sorted(c)])
    for t in seats[1:]:
        for j in (0, 1):
            d = (t[j] - seats[0][j]) / p["step_mm"]
            assert d == pytest.approx(round(d), abs=1e-6)


def test_lug_does_not_fill_the_inside(tmp_path):
    """耳穿过薄壁伸进孔里，那一段算占了里面的空处；从来没进过料的不算"""
    assert D.filled([10.0, 14.0, 40.0, 44.0], 20.0) == 6.0 and D.filled([10.0, 14.0, 40.0, 44.0], 50.0) == 26.0 + 6.0
    assert D.filled([10.0], 20.0) == 0.0 and D.filled([], 20.0) == 0.0


def test_hole_is_resized_both_ways(tmp_path):
    from tools.fixture_m1 import extract_part_occ as X
    for was, to in ((10.16, 10.0), (15.88, 16.0)):
        q = _block(tmp_path, was)
        s, n = RD.resized(q, was, to)
        assert n == 1 and X._volume(s) - q.volume == pytest.approx(math.pi / 4 * (was**2 - to**2) * 40, rel=1e-3)
    s, n = RD.resized(q, 9.0, 10.0)
    assert s is None and n == 0


def test_summary_is_what_the_parts_say():
    """没过的 31 件改完过 24 件；加料不超两成的只有 9 件，5 件加的料比零件还多，照实写；原来的成绩没动"""
    d = load("examples/fixtures/design/summary.json")
    assert json.loads(json.dumps(RD.summary())) == d and (d["failed_before"], d["passed_now"], d["within_volume"]) == (31, 24, 9)
    assert d["heavier_than_part"] == 5 and sum("不建议" in r["advice"] for r in d["rows"]) == 5 and d["all_on_lugs"] == 8
    assert (d["holes"]["special_pins_before"], d["holes"]["special_pins_after"]) == (9, 1)
    for r in d["rows"]:
        was = load(f"examples/fixtures/intake/{r['id']}/intake.json")["verdict"]
        assert (was == "passed") is (r["change"] == "holes"), r["id"]
        if r["verdict"] == "passed":
            assert r["s_star"] >= 3.931


def test_original_lists_are_all_there():
    ids = {p["id"] for b in ("s25", "s26", "s27", "s28", "s30") for p in load(f"examples/fixtures/blind-{b}/list.json")["parts"]}
    bad = {i for i in ids if load(f"examples/fixtures/intake/{i}/intake.json")["verdict"] != "passed"}
    assert {r["id"] for r in load("examples/fixtures/design/summary.json")["rows"] if r["change"] != "holes"} == bad - {"edm_impeller_hsg", "edm_rev_gear_c"} and {"edm_impeller_hsg", "edm_rev_gear_c"} <= bad      # 这两件 S39 才改判，改零件那一批（S32）做的时候还算过关
