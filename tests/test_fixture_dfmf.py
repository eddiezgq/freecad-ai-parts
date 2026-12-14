"""面向成组夹具的设计（ADR-0210）：按孔距模数取点、侧面点高度取在元件顶得到的高度上、够不到时给修改建议。
不联网、不需要 FreeCAD。"""

from __future__ import annotations

import json
from pathlib import Path

from engine.fixture import dfmf as D
from engine.workholding.faces import Face

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "data" / "library" / "fixture_element"


def plate(model: str) -> dict:
    return json.loads((LIB / f"fixture_element.norelem-normelemente-gmbh-co-kg.{model}.json").read_text(encoding="utf-8"))


def box_faces(L=400.0, W=150.0, H=60.0):
    """长方体零件：底面 z = 0（外法向 −z）、前侧面 y = 0（外法向 −y）、左端面 x = 0（外法向 −x）"""
    bottom = Face.make("B", (0, 0, 0), (0, 0, -1), [(0, 0, 0), (0, W, 0), (L, W, 0), (L, 0, 0)], [])
    front = Face.make("F", (0, 0, 0), (0, -1, 0), [(0, 0, 0), (L, 0, 0), (L, 0, H), (0, 0, H)], [])
    left = Face.make("E", (0, 0, 0), (-1, 0, 0), [(0, 0, 0), (0, 0, H), (0, W, H), (0, W, 0)], [])
    return [bottom, front, left]


def test_pitch_is_common_or_none():
    assert D.pitch_of([plate("01126-21240060"), plate("01126-21640080")]) == 50.0
    p = plate("01126-21240060")
    odd = json.loads(json.dumps(p))
    grid = next(x for x in odd["ports"] if x["id"] == "grid_top")
    grid["spec"]["pitch_x_mm"]["value"] = 40.0
    assert D.pitch_of([p, odd]) is None


def test_points_on_one_grid_and_heights_reachable():
    faces = box_faces()
    r = D.Reach("板", 1.0, 10.0, ((20.0, 45.0),))           # 零件底面离底板 10，侧面元件能顶 20–45 → 离零件底面 10–35
    got = D.plan(faces, 5.0, 50.0, [r])
    assert got.points is not None and got.reach is r
    bottom, front, left = got.points
    ox, oy = got.offset
    for p in bottom + front:
        assert abs((p[0] - ox) / 50.0 - round((p[0] - ox) / 50.0)) < 1e-9
    for p in bottom + left:
        assert abs((p[1] - oy) / 50.0 - round((p[1] - oy) / 50.0)) < 1e-9
    assert all(10.0 - 1e-9 <= p[2] <= 35.0 + 1e-9 for p in front + left)
    assert front[0][2] == front[1][2] and abs(front[1][0] - front[0][0]) >= 300.0   # 两点拉开、同高
    assert all(s == "pass" for s, _ in got.findings)


def test_adjustable_stop_heights_are_exact():
    """可调挡块顶丝孔是一点：侧面点正好取在那个高度上"""
    r = D.Reach("板", 1.0, 15.0, ((47.0, 47.0), (55.0, 55.0)))
    got = D.plan(box_faces(), 5.0, 50.0, [r])
    assert {p[2] for p in got.points[1] + got.points[2]} <= {32.0, 40.0}


def test_unreachable_height_gives_advice():
    """侧面元件只能顶到离零件底面 70 mm 以上，零件才 60 高：判不通过，建议具体到数"""
    r = D.Reach("板", 1.0, 10.0, ((80.0, 90.0),))
    got = D.plan(box_faces(), 5.0, 50.0, [r])
    assert got.reach is None
    fails = [m for s, m in got.findings if s == "fail"]
    assert len(fails) == 2 and all("70 mm" in m and "差 15" in m and "抬高" in m for m in fails)


def test_bottom_too_small_for_the_grid():
    faces = box_faces(L=40.0, W=40.0)
    got = D.plan(faces, 5.0, 50.0, [D.Reach("板", 1.0, 10.0, ((0.0, 100.0),))])
    assert got.points is None and got.findings[0][0] == "fail" and "放不下 3 个" in got.findings[0][1]
