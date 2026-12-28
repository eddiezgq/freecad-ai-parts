"""定位板的装板孔（族 locating_plate_mount，ADR-0260 S16b）。不联网、不需要 FreeCAD"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine.fixture import boardmount as BM
from engine.fixture import family as F
from tools.fixture_m1 import board as B
from tools.fixture_m1 import drilled as DR

ROOT = Path(__file__).resolve().parents[1]
FAM = json.loads((ROOT / "schema/rules/fixture-families.json").read_text(encoding="utf-8"))
GRID = [(x * 5.0, y * 5.0) for x in range(-20, 21) for y in range(-20, 21)]


def test_numbers_follow_the_rule_table():
    fam = next(f for f in FAM["families"] if f["id"] == BM.FAMILY)
    r = {x["id"]: x["text"] for x in fam["rules"]}
    src = next(s for s in FAM["sources"] if s["id"] == "boellhoff-iso10642")["title"]
    for d, (dk, k) in BM.CSK_HEAD_MM.items():
        assert f"M{d} {dk:.2f}" in src and f"M{d} {k:.2f}" in src
    assert "、".join(str(x) for x in BM.CSK_LENGTHS) in src
    assert "M8 从 16、M12 从 20、M16 从 30 mm 起取" in r["R1"] and BM.CSK_FROM == {8: 16, 12: 20, 16: 30}
    assert "装 4 颗" in r["R1"] and "2 到 4 颗" in r["R1"] and (BM.SCREWS, BM.SCREWS_MIN) == (4, 2)
    assert "头高最大值 + 0.5 mm" in r["R3"] and "不小于 2 mm" in r["R3"] and "边长 15 mm" in r["R3"]
    assert (BM.HEAD_SPARE_MM, BM.WALL_MM, 2 * BM.PAD_HALF_MM) == (0.5, 2.0, 15.0)
    assert "每 5 mm 一步，每边最多 60 mm" in r["R4"] and (BM.GROW_STEP_MM, BM.GROW_MAX_MM) == (5.0, 60.0)


@pytest.mark.parametrize("d, thick, want", [(12, 8, 20), (12, 18, 30), (8, 6, 16), (16, 13, 30), (12, 8.5, 25), (10, 8, None)])
def test_screw_length(d, thick, want):
    """板厚 + 1.0d ≤ 长 ≤ 板厚 + 2d；M10 没写从多长起，不给"""
    assert BM.screw_length(d, thick) == want


@pytest.mark.parametrize("d, thick, want", [(12, 8, 30), (12, 18, 40), (16, 13, 45), (8, 6, 20)])
def test_standard_plate_takes_the_longest(d, thick, want):
    """标准底板孔口有一段没螺纹：取 板厚 + 2d 以内最长的"""
    assert BM.screw_length(d, thick, True) == want


def test_choose_by_hand():
    """200 × 200、厚 8 的板，M12：沉头半径 13.44 + 壁 2 → 5 mm 格上离边最近的是 ±80；销半径 6 + 2 → ±90。
    先放销：对角 (−90, −90)、(90, 90)；螺钉到销不小于 max(24, 13.44 + 6 + 2) = 24"""
    m = BM.choose([((-100, -100), (100, 100))], 8.0, 12, 12.0, GRID, GRID, least=24.0)
    assert not m.missing and m.length == 20 and len(m.screws) == 4
    assert {abs(v) for p in m.dowels for v in p} == {90.0} and math.dist(*m.dowels) == pytest.approx(180 * math.sqrt(2))
    assert all(abs(v) <= 80 for p in m.screws for v in p)
    assert min(math.dist(p, q) for p in m.screws for q in m.dowels) >= 24
    signs = {(math.copysign(1, x), math.copysign(1, y)) for x, y in m.dowels}
    for sx, sy in {(a, b) for a in (-1.0, 1.0) for b in (-1.0, 1.0)} - signs:
        assert (80 * sx, 80 * sy) in m.screws                      # 没有销的两个角，螺钉就在最靠角的地方


def test_keeps_off_pins_pads_and_notches():
    rects = [((-100, -100), (100, 0)), ((-100, 0), (0, 100))]          # 右上角开了缺口
    m = BM.choose(rects, 8.0, 12, 12.0, GRID, GRID, pins=[((-60.0, -60.0), 5.0)], pads=[(60.0, -60.0)], least=24.0)
    assert not m.missing
    for r, ps in ((13.44, m.screws), (6.0, m.dowels)):
        for x, y in ps:
            assert not (x > -r - 2 + 1e-6 and y > -r - 2 + 1e-6)       # 离缺口两条边都不到壁厚的地方不许有（缺口角按方的算，偏严）
            assert math.dist((x, y), (-60, -60)) >= r + 2 + 5 - 1e-6
            assert math.hypot(max(abs(x - 60) - 7.5, 0), max(abs(y + 60) - 7.5, 0)) >= r + 2 - 1e-6


def test_missing_is_said_not_forced():
    assert "沉不下" in BM.choose([((-100, -100), (100, 100))], 7.5, 12, 12.0, GRID, GRID).missing
    small = BM.choose([((-15, -15), (15, 15))], 8.0, 12, 12.0, GRID, GRID, least=24.0)
    assert "放得下" in small.missing and "定位销没有位置" in small.missing


def test_grown_smallest_first_and_keeps_clear():
    """20 × 20 往外加；右边有东西挡着：不许出现往右加的；第一个是只加一边 5 mm"""
    free = lambda r: r[1][0] <= 10
    ways = [by for _, by in BM.grown([((-10, -10), (10, 10))], free, (1000, 1000))]
    assert ways and all(by[1] == 0 for by in ways) and sorted(ways[0]) == [0, 0, 0, 5]
    assert all(sum(by) > 0 and max(by) <= 60 for by in ways)
    assert not list(BM.grown([((-10, -10), (10, 10))], lambda r: True, (10, 10)))      # 底板只有这么大


def _records():
    # gr302 从 S22 起、FTC-09 从 S23 起、另外七件从 S24 起不用定位板，用改之前的那份记录接着核
    for p in [*sorted((ROOT / "examples/fixtures/auto").glob("*_auto.json")), ROOT / "tests/fixtures/fixture-causes/wq_gr302_before_s22.json", ROOT / "tests/fixtures/fixture-causes/nist_ftc_09_before_s23.json", *sorted((ROOT / "tests/fixtures/before_s24/auto").glob("*_auto.json"))]:
        r = json.loads(p.read_text(encoding="utf-8"))["runs"].get("real") or {}
        if "board_mount" in r:
            yield p.stem, r


def test_records_are_complete_and_clear():
    """语料里有定位板的方案：螺钉、销都齐；沉头和销整个在板里，不碰支承垫、定位销，彼此不挤"""
    from tools.fixture_m1 import run_job as J
    rp, _ = J.real_library()
    seen = 0
    for name, r in _records():
        m, pl = r["board_mount"], F._plate_thread(B.plate_of(r, rp))
        assert "missing" not in m and len(m["dowels"]) == 2 and len(m["screws"]) >= BM.SCREWS_MIN, name
        bd, (P, _, d) = B.shape(r), pl
        mid = lambda p, P=P: (p[0] - P.L / 2, p[1] - P.W / 2)
        holes = [(mid(p), BM.CSK_HEAD_MM[d][0] / 2) for p in m["screws"]] + [(mid(p), float(m["dowel"][5:]) / 2) for p in m["dowels"]]
        inside = lambda x, y, bd=bd: any(a[0] - 1e-6 <= x <= b[0] + 1e-6 and a[1] - 1e-6 <= y <= b[1] + 1e-6 for a, b in bd["rects"])
        for (x, y), q in holes:                              # 不用挑位置的那几个函数，自己沿圆周取点核
            assert all(inside(x + (q + 1.9) * math.cos(k / 36 * math.pi), y + (q + 1.9) * math.sin(k / 36 * math.pi)) for k in range(72)), (name, x, y)
            assert all(math.dist((x, y), p) >= q + r_ + 1.98 for p, r_ in bd["pins"]) and all(max(abs(x - a), abs(y - b)) >= 7.5 + 1.4 + q / 2 ** 0.5 - 0.02 or math.dist((x, y), (a, b)) >= q + 9.4 for a, b in bd["pads"]), name
        assert all(math.dist(a[0], b[0]) >= a[1] + b[1] + BM.WALL_MM - 0.02 for i, a in enumerate(holes) for b in holes[i + 1:]), name
        if "drill" in r:
            hs = r["drill"]["holes"]
            assert "missing" not in r["drill"] and sum(h["use"] in B.WHO for h in hs) == len(holes)
            assert min(math.dist((a["x_mm"], a["y_mm"]), (b["x_mm"], b["y_mm"])) for i, a in enumerate(hs) for b in hs[i + 1:]) >= 2 * d - 0.02
        seen += 1
    assert seen >= 10


def test_aux_support_hole_only_when_there_is_one():
    """“没加辅助支承”的提醒不算缺件（ADR-0260 S16 更正）"""
    run = lambda text: {"items": {"夹得住": {"findings": [["warn", text]]}}, "assembly": {"steps": [], "shown": []}, "bom_lines": []}
    from tools.fixture_m1 import run_job as J
    ref = DR.refs(J.real_library()[0])[0]
    plate = F.drilled_plate(400, 300, ref).comp
    for text, lacks in (("压点 1 正下方没有支承，没加辅助支承", False), ("压点 1 正下方没有支承：自动加辅助支承", True)):
        r = run(text)
        DR.add_table(r, [([(4, 4)], (4, 4), "x", "支承：支承钉")], plate, {})
        assert (DR.AUX_LACK in r["drill"].get("missing", "")) is lacks


def _strap_run(landing, blocks):
    cid = "fixture_element.fap-design.css-m12-130x40x35-a40-z58-x"
    stud = {"id": cid, "solids": [[[-20, -20, 0], [20, 20, 58]], *blocks]}
    s = {"body": "css-m12-130x40x35", "landing": landing, "b": 65.0, "a": 40.0, "z": 58.0, "hr": 25.0}
    return {"straps": {cid: s}, "assembly": {"bom": {}, "columns": [{"target": "压紧", "rot": 0, "parts": [stud]}]}}


def test_widening_sees_the_whole_heel_block():
    """垫块照记录里的实体躲（审查查出过：只按一个圆算，长垫块的两头漏掉）；该有实体却没有就不加宽"""
    block = [[-140, -75, 0], [-40, 75, 50]]
    rects, discs = B._busy(_strap_run("block", [block]), 8.0)
    assert ([-140, -75], [-40, 75]) in [(list(a), list(b)) for a, b in rects] and discs == []
    assert ((-6.0, -6.0), (6.0, 6.0)) in rects                       # 螺柱只按 M12 算，不按整块方柱
    assert B._busy(_strap_run("block", []), 8.0) is None
    _, discs = B._busy(_strap_run("pad", []), 8.0)
    assert discs == [((-65.0, 0.0), 20.0)]
    assert B._busy({**_strap_run("pad", []), "straps": {}}, 8.0) is None          # 定做的压板没有后端数据：不加宽
