"""ADR-0260 S8：底板按螺纹分组、M12 没过关才试 M16、更好才换；02390 录入与偏心安装"""
from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from engine.fixture import assemble as A
from engine.fixture import family as FM
from ingest import norelem_supports as N
from kb.validation import errors
from tests.test_fixture_more_clamps_0260 import _fake, _s
from tools.fixture_m1 import auto_plan as AU
from tools.fixture_m1 import library_coverage as LC

ROOT = Path(__file__).resolve().parents[1]


def _plate(name, th=None):
    return {"id": name, "ports": [{"id": "grid_top", "spec": {"thread": {"value": th}} if th else {}}]}


def test_plate_groups_small_thread_first():
    got = AU.plate_groups([_plate("a", "M16"), _plate("b", "M12"), _plate("c"), _plate("d", "M12")])
    assert [[p["id"] for p in g] for g in got] == [["b", "d", "c"], ["a"]]
    assert AU.plate_groups([_plate("c")]) == [[_plate("c")]]


def _ok(s, fails=()):
    r = _fake(s, fails=fails)
    r.assembly = NS(bom={}, status="ok")
    return r


def test_bigger_plate_only_when_better():
    names = ["M12", "M16"]
    a, b = _ok(1.10), _ok(1.72)
    got, rounds = AU.bigger_plate(a, [1], b, [2], names)
    assert got is b and rounds == [2] and "用 M16 那套" in b.notes[-1]
    a, b = _ok(0.44), _ok(-2e-9, fails=("没有压紧件",))
    assert AU.bigger_plate(a, [1], b, [2], names)[0] is a and "用 M12 那套" in a.notes[-1]
    a, b = _ok(-1.97e-8), _ok(-1.94e-8)                                   # 都压不上：数值噪声不算更好
    assert AU.bigger_plate(a, [1], b, [2], names)[0] is a
    a, b = _ok(1.0), _ok(3.0, fails=("定位板碰压板",))                        # s* 大但多出别的不通过：不换
    assert _s(AU.bigger_plate(a, [1], b, [2], names)[0]) == 1.0


def test_02390_rows_and_library():
    comps = N.build()
    assert [c["model"] for c in comps if "-12" in c["model"][5:8]] == [f"02390-12{h:03d}" for h in (20, 25, 32, 40, 50, 63, 80, 100, 125)]
    assert len(comps) == 17
    for c in comps:
        assert not list(errors("component.schema.json", c))
        saved = json.loads((ROOT / "data/library/fixture_element" / f"{c['id']}.json").read_text(encoding="utf-8"))
        assert saved == json.loads(json.dumps(c))
        assert "mass_kg" not in c["params"] and "承载" in c["note"]


def test_02390_top_swings_around_its_hole_and_is_not_a_strap_heel():
    c = N.support(N.ROWS[0])
    e = A.elem_info(c)
    assert e.mount == (7.0, 0.0) and e.H == 20.0
    plate = json.loads(next((ROOT / "data/library/fixture_element").glob("*01126-21240060.json")).read_text(encoding="utf-8"))
    seen = set()
    for rot in A.ROTS:
        b = A._shape(A.plate_info(plate), (), e, rot).top.box()
        x, y = (b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2
        assert math.hypot(x, y) == pytest.approx(7.0)
        seen.add((round(x), round(y)))
    assert len(seen) == 4
    assert FM.heel_pads([c], "M12") == []                                 # 安装孔偏心，压板后端对不正：不拿来垫后端


def test_support_point_over_the_counterbore_does_not_count():
    """支承点正对螺钉沉孔口：那里没有料，不算；离孔口远的照算"""
    e = A.elem_info(N.support(N.ROWS[0]))
    top = A.Placed(e, (0.0, 0.0, 0.0), 0)                                 # 圆心在原点，孔心在 (7, 0)
    assert not math.isfinite(A._top_contact(top, (7.0, 0.0, 20.0))[0])
    assert A._top_contact(top, (-10.0, 0.0, 20.0)) == (-10.0, 0.0, 20.0)
    turned = A.Placed(e, (0.0, 0.0, 0.0), 90)                              # 转 90°，孔心到 (0, 7)
    assert A._top_contact(turned, (0.0, -10.0, 20.0)) == (0.0, -10.0, 20.0)
    assert not math.isfinite(A._top_contact(turned, (0.0, 7.0, 20.0))[0])


def test_long_m16_studs():
    f, _ = FM.strap_fastener(16, 240.0)
    assert f.kind == "stud" and f.length_mm == 315.0 and f.engage_mm == 19.0
    assert "315、350（B2 32、50、63、75、100、125、160、180、200），L 500 的 B1 20、B2 315" in next(
        s["title"] for s in json.loads((ROOT / "schema/rules/fixture-families.json").read_text(encoding="utf-8"))["sources"]
        if s["id"] == "norelem-07030")


def test_pads_on_the_locating_plate_are_not_a_library_gap():
    import re
    hit = lambda m: [n for rx, n, _, _ in LC.GAPS if re.search(rx, m)]
    assert hit("库里的支承落不到支承点上（L1.1：叠不到 10 mm）：支承全部改成定位板上的支承垫（要做）") == ["支承垫做在定位板上"]
    assert hit("库里的支承放不到螺孔正下方（L1.1：叠不到 10 mm）：支承全部改成定位支承板上的支承垫（要做）") == ["支承垫做在定位板上"]
    assert hit("L1.1：叠不到 33 mm") == ["支承高度叠不出来"]
