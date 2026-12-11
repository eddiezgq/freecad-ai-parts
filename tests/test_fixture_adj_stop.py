"""可调挡块与单螺钉装法（ADR-0207）：诺瑞勒 2022 目录 03083 的录入、连接核对、顶丝伸出量范围、外形、拼装说明、F7 误差源。
不联网、不需要 FreeCAD，不对 PDF 做文字抽取（录入表是对照原页图像核对的原文）。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from engine.fixture import connect as K
from engine.fixture.assemble import (
    ISO4032,
    Box,
    LocPoint,
    Part,
    Problem,
    _adj_why,
    _finish,
    _Search,
    elem_info,
    plate_info,
)
from engine.result import FAIL, PASS, UNKNOWN
from engine.workholding import locacc as A
from engine.workholding import locjac as J
from engine.workholding.contacts import Contact
from ingest import norelem_cat2022 as N

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "data" / "library" / "fixture_element"
PREFIX = "fixture_element.norelem-normelemente-gmbh-co-kg."


def lib(model: str) -> dict:
    return json.loads((LIB / f"{PREFIX}{model}.json").read_text(encoding="utf-8"))


def mount(comp: dict) -> dict:
    return next(p for p in comp["ports"] if p["id"] == "mount")


def grid(comp: dict) -> dict:
    return next(p for p in comp["ports"] if p["id"] == "grid_top")


PLATE12, PLATE16 = lib("01126-21240060"), lib("01126-21640060")
STOP12, STOP16 = lib("03083-12050"), lib("03083-16063")


# ---------------------------------------------------------------- 录入
def test_rows_parse_and_files_match_the_ingest():
    comps = [c for c in N.build() if c["model"].startswith("03083")]
    assert [c["model"] for c in comps] == ["03083-12050", "03083-16063"]   # M8 的配不上库里底板，不收
    for c in comps:
        on_disk = json.loads((LIB / f"{c['id']}.json").read_text(encoding="utf-8"))
        assert on_disk == json.loads(json.dumps(c))
    r = N.parse_03083("03083-12050 M12 50 40 32 60 36 M12 12 41,6 100")
    assert r == {"order": "03083-12050", "A": "M12", "B": 50.0, "C": 40.0, "D": 32.0, "E": 60.0, "F": 36.0, "G": "M12",
                 "H": 12.0, "J": 41.6, "K": 100.0}


def test_catalogue_values_and_sources():
    p = STOP12["params"]
    assert p["element_kind"]["value"] == "stop" and p["stop_screw_thread"]["value"] == "M12"
    assert p["stop_screw_length_mm"]["value"] == 100.0 and p["body_across_flats_mm"]["value"] == 36.0
    assert p["stop_screw_heights_mm"]["value"] == [32.0, 40.0, 50.0] and p["height_mm"]["value"] == 60.0
    assert p["length_mm"]["value"] == p["width_mm"]["value"] == 41.6                      # 六角对角 J
    for k in ("stop_screw_thread", "stop_screw_length_mm", "stop_screw_heights_mm", "body_across_flats_mm"):
        assert p[k]["source"]["page"] == 213 and "03083-12050" in p[k]["source"]["note"]
    spec = mount(STOP12)["spec"]
    assert spec["mount_kind"]["value"] == "screw" and spec["thread"]["value"] == "M12"
    assert "locating_bore_diameter_mm" not in spec
    assert STOP16["params"]["stop_screw_heights_mm"]["value"] == [40.0, 50.0, 63.0]
    for c in (STOP12, STOP16):                                     # 伸出量范围、质量、允许载荷目录没给，不写
        assert not {"mass_kg", "height_range_mm"} & set(c["params"])


# ---------------------------------------------------------------- 连接核对
def test_screw_mount_connects_by_thread_only():
    assert K.check(grid(PLATE12), mount(STOP12)).status == PASS
    c = K.check(grid(PLATE12), mount(STOP16))
    assert c.status == FAIL and "螺纹不同" in c.message
    g = copy.deepcopy(grid(PLATE12))
    del g["spec"]["thread"]
    c = K.check(g, mount(STOP12))
    assert c.status == UNKNOWN and "一个螺钉压在孔网上" in c.message


# ---------------------------------------------------------------- 伸出量、外形、拼装
def test_screw_reach_bounds_follow_the_design_rule():
    """下限 = ISO 4032 螺母高 m 最大值，上限 = 顶丝长 K − 公称直径 d（旋合不少于一倍直径）"""
    d, K_, hs, F, m, s = elem_info(STOP12).adj
    assert (d, K_, hs, F) == (12.0, 100.0, (32.0, 40.0, 50.0), 36.0) and (m, s) == ISO4032[12] == (10.8, 18.0)
    assert elem_info(STOP16).adj[4:] == ISO4032[16] == (14.8, 24.0)


def _search(stop=STOP12, plate=PLATE12) -> _Search:
    part = Part("块", [Box((-1000.0, -1000.0, 900.0), (-990.0, -990.0, 910.0))])
    return _Search(plate_info(plate), Problem(part, [], [], {stop["id"]: 2}, {stop["id"]: stop}))


def test_stop_reaches_a_side_point_along_a_hole_row():
    s = _search()
    pl = s.plate
    hx, hy = pl.hole(5, 3)
    P = (hx + 18.0 + 20.0, hy, 40.0)                                 # 法向 +x：本体在点的 −x 侧
    cols = s._adj_side("S", P, (1.0, 0.0, 0.0), 0.0)
    assert cols and all(10.8 - 1e-9 <= c.reach <= 88.0 + 1e-9 for c in cols)
    c = next(c for c in cols if c.cell == (5, 3))
    assert abs(c.reach - 20.0) < 1e-9 and c.contact == P
    body, screw, nut, *back = c.parts[-1].envelope
    assert abs((body.hi[0] - body.lo[0]) - 36.0) < 1e-9 and abs((body.hi[1] - body.lo[1]) - 41.6) < 1e-9
    assert abs(screw.hi[0] - P[0]) < 1e-9 and abs((screw.hi[0] - screw.lo[0]) - 20.0) < 1e-9
    assert abs((nut.hi[0] - nut.lo[0]) - 10.8) < 1e-9
    assert len(back) == 1 and abs((back[0].hi[0] - back[0].lo[0]) - (100.0 - 20.0 - 36.0)) < 1e-9
    # 拼装说明：压紧螺钉另配、顶丝孔高度、伸出量
    prob = Problem(s.prob.part, [LocPoint("S", P, (1.0, 0.0, 0.0), 0.0)], [], s.prob.stock, s.prob.comps)
    a = _finish(pl, prob, 0, (0.0, 0.0, 0.0), [c], [])
    step = next(t for t in a.steps if t.startswith("S："))
    assert "DIN 912" in step and "M12" in step and "离底板 40 mm" in step and "伸出 20 mm" in step


def test_stop_cannot_reach_off_row_or_wrong_height():
    s = _search()
    hx, hy = s.plate.hole(5, 3)
    n = (1.0, 0.0, 0.0)
    off_row = (hx + 38.0, hy + 10.0, 40.0)
    assert s._adj_side("S", off_row, n, 2.0) == []
    assert "只能沿孔排中心线顶" in _adj_why(s, off_row, n, 2.0) and "10 mm" in _adj_why(s, off_row, n, 2.0)
    high = (hx + 38.0, hy, 45.0)                                     # 顶丝孔 32、40、50，差 5 > 挪动 2
    assert s._adj_side("S", high, n, 2.0) == []
    assert "够不到点高 45 mm" in _adj_why(s, high, n, 2.0)
    assert s._adj_side("S", (hx + 38.0, hy, 45.0), n, 5.0)          # 挪动量够就够得着


def test_stop_body_must_stay_on_the_plate():
    """法向 −x 的点在底板右边缘外侧附近：本体只能放在点的 +x 侧，伸出底板的位置不要"""
    s = _search()
    pl = s.plate
    P = (pl.L / 2 - 30.0, pl.hole(0, 3)[1], 40.0)
    for c in s._adj_side("S", P, (-1.0, 0.0, 0.0), 0.0):
        assert c.parts[-1].envelope[0].hi[0] <= pl.L / 2 + 1e-6


def test_stop_with_unknown_nut_size_is_skipped():
    bad = copy.deepcopy(STOP12)
    bad["params"]["stop_screw_thread"]["value"] = "M30"
    s = _search(bad)
    assert not s.shapes["adjstop"] and any("ISO 4032" in m for m in s.skipped)


# ---------------------------------------------------------------- F7
def test_screw_mount_position_is_set_by_alignment():
    cs = [Contact.make(f"s{i}", (x, y, 0), (0, 0, 1)) for i, (x, y) in enumerate(((0, 0), (100, 0), (50, 80)))]
    cs += [Contact.make("t1", (0, -10, 5), (0, 1, 0)), Contact.make("t2", (100, -10, 5), (0, 1, 0)),
           Contact.make("u1", (-10, 40, 5), (1, 0, 0))]
    s = J.Setup("S", cs)
    src = A.add_mount_position(s, "挡块 t1", mount(STOP12)["spec"], ["t1"])
    assert len(src) == 2 and all(x.half_mm is None and "找正" in x.missing for x in src)


def test_reach_limits_are_inclusive_and_enforced():
    """伸出量边界：正好 m、正好 K − d 都要（含端点）；比 m 小、比 K − d 大的那个孔不要"""
    s = _search()
    hx, hy = s.plate.hole(5, 3)
    n = (1.0, 0.0, 0.0)
    for p in (10.8, 88.0):
        cols = s._adj_side("S", (hx + 18.0 + p, hy, 40.0), n, 0.0)
        assert any(c.cell == (5, 3) and abs(c.reach - p) < 1e-9 for c in cols)
    for p in (10.7, 88.1):                                          # 这个孔不行（别的孔离得远，伸出量也不在范围里或刚好在）
        cols = s._adj_side("S", (hx + 18.0 + p, hy, 40.0), n, 0.0)
        assert not any(c.cell == (5, 3) for c in cols)
        assert all(10.8 - 1e-9 <= c.reach <= 88.0 + 1e-9 for c in cols)
