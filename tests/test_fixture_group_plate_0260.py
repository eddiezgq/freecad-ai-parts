"""成组底板和换型表（ADR-0260 S15c）"""

import json
import math
from pathlib import Path

import pytest

from engine.fixture import groupplate as GP

ROOT = Path(__file__).resolve().parents[1]
D = 12.0


def fx(fid, pts, bore=None, half=100.0):
    return GP.Fixture(fid, tuple(GP.Hole(x, y, bore, f"{fid}{k}") for k, (x, y) in enumerate(pts)), (-half, -half, half, half))


def test_same_pattern_becomes_one_set_of_holes():
    a = fx("a", [(-50, 0), (50, 0), (0, 60)])
    b = fx("b", [(-40, 5), (60, 5), (10, 65)])                          # 同一组孔，只是在自己的板上偏了 (10, 5)
    (sh,), lost = GP.plates([a, b], [(300, 300)], D)
    assert not lost and len(sh.holes) == 3 and all(set(h[3]) == {"a", "b"} for h in sh.holes)
    assert GP.problems(sh, [a, b]) == [] and all(s.turn == 0 for s in sh.spots.values())


def test_holes_too_close_are_never_accepted():
    H = lambda bore: GP.Hole(0, 0, bore, "h")
    assert GP._join([(2 * D - 0.1, 0, H(None))], [[0, 0, None, {}]], D) is None
    assert GP._join([(2 * D, 0, H(None))], [[0, 0, None, {}]], D) == 1
    assert GP._join([(0.01, 0, H(None))], [[0, 0, None, {}]], D) == 0
    assert GP._join([(0, 0, H(16.0))], [[0, 0, 16.0, {}]], D) == GP._join([(0, 0, H(16.0))], [[0, 0, None, {}]], D) == 0
    assert GP._join([(0, 0, H(16.0))], [[0, 0, 20.0, {}]], D) is None        # 两种直径的定位孔不能共一个孔
    # 两孔距差 5 mm：只能一孔重合一孔太近，或整体错开
    b, c = fx("b", [(-50, 0), (50, 0)], half=60), fx("c", [(-50, 0), (55, 0)], half=60)
    (sh,), _ = GP.plates([b, c], [(300, 300)], D)
    assert GP.problems(sh, [b, c]) == [] and len(sh.holes) == 4


def test_bore_is_kept_when_shared():
    a, b = fx("a", [(-50, 0), (50, 0)]), fx("b", [(-50, 0), (50, 0)], bore=16.0)
    (sh,), _ = GP.plates([a, b], [(300, 300)], D)
    assert [h[2] for h in sh.holes] == [16.0, 16.0]


def test_turns_only_when_it_cannot_do_without():
    a = GP.Fixture("a", tuple(GP.Hole(x, 0, None, "h") for x in (-90, -43, 4)), (-120, -20, 30, 20))
    b = GP.Fixture("b", tuple(GP.Hole(-h.x, 0, None, "h") for h in a.holes), (-30, -20, 120, 20))
    (sh,), _ = GP.plates([a, b], [(152, 50)], D)
    assert {s.turn for s in sh.spots.values()} == {0, 180}              # 窄板上几乎挪不动，两套的孔只差几毫米：转过来才重得上
    (sh,), _ = GP.plates([a, b], [(152, 50), (400, 50)], D)
    assert {s.turn for s in sh.spots.values()} == {0} and sh.size == (400, 50)


def test_splits_into_two_plates_and_reports_what_never_fits():
    grid = lambda s, n: [(s * i, s * j) for i in range(-n, n + 1) for j in range(-n, n + 1)]
    a, b, big = fx("a", grid(24, 3), half=75), fx("b", grid(26, 3), half=79), fx("big", [(0, 0)], half=500)
    got, lost = GP.plates([a, b, big], [(210, 210)], D)
    assert len(got) == 2 and lost == ["big"] and sorted(m for g in got for m in g.spots) == ["a", "b"]
    assert all(GP.problems(g, [a, b]) == [] for g in got)


def test_problems_sees_a_broken_plate():
    a = fx("a", [(-50, 0), (50, 0)], bore=16.0)
    (sh,), _ = GP.plates([a], [(300, 300)], D)
    sh.holes[0][2] = None
    assert any("定位孔" in x for x in GP.problems(sh, [a]))
    sh.holes.pop(0)
    assert any("板上没有" in x for x in GP.problems(sh, [a]))
    sh.holes += [[140, 0, None, {}], [130, 0, None, {}]]
    text = "".join(GP.problems(sh, [a]))
    assert "离板边" in text and "孔边相距" in text


def test_changeover_pairs_nearest_first():
    I = GP.Item
    a = [I("pad", "p", "1", (0, 0), 0), I("pad", "p", "2", (100, 0), 0), I("s-1", "s", "3", (0, 50), 0), I("x", "x", "4", None, 0)]
    b = [I("pad", "p", "1", (110, 0), 0), I("pad", "p", "2", (0, 0), 0), I("s-2", "s", "3", (0, 50), 90), I("y", "y", "5", (1, 1), 0)]
    got = GP.changeover(a, b)
    assert [x.at for x, _ in got["stay"]] == [(0, 0)] and [(x.at, y.at) for x, y in got["move"]] == [((100, 0), (110, 0))]
    assert [(x.id, y.id) for x, y in got["swap"]] == [("s-1", "s-2")]
    assert [x.id for x in got["off"]] == ["x"] and [y.id for y in got["on"]] == ["y"]


def test_items_without_a_single_place_still_pair():
    I = GP.Item
    got = GP.changeover([I("plate-1", "plate", "定位板", None, 0)], [I("plate-2", "plate", "定位板", None, 0)])
    assert len(got["swap"]) == 1 and not got["off"] and not got["on"]


def test_made_parts_keep_their_family():
    from tools.fixture_m1.reuse_plan import _fam
    assert _fam("MADE-DISC-PLATE-62.4x62x8-D38.4") == _fam("MADE-DISC-PLATE-66x65x8-D35.2") == "MADE-DISC-PLATE"
    assert _fam("MADE-CENTER-PIN-D32") == "MADE-CENTER-PIN" and _fam("MADE-PIN-PLATE-a683870b") == "MADE-PIN-PLATE"


FAMILIES = sorted((ROOT / "examples/fixtures/families").glob("*.json"))


@pytest.mark.parametrize("path", FAMILIES, ids=lambda p: p.stem)
def test_saved_group_plates_hold_up(path):
    r = json.loads(path.read_text(encoding="utf-8"))
    assert sorted(m for p in r["plates"] for m in p["members"]) == sorted(r["members"])
    n = len(r["members"])
    assert len(r["changeover"]) == n * (n - 1) // 2
    for p in r["plates"]:
        if p["kind"] != "group":
            continue
        L, W, _ = p["size_mm"]
        d, hs = float(p["thread"][1:]), p["holes"]
        assert p["complete"] == (not p["missing"])
        for i, a in enumerate(hs):
            assert min(a["x_mm"], a["y_mm"], L - a["x_mm"], W - a["y_mm"]) >= 2 * d - 0.01
            assert all(math.hypot(a["x_mm"] - b["x_mm"], a["y_mm"] - b["y_mm"]) >= 2 * d - 0.02 for b in hs[i + 1:])
        for m, k in p["holes_apart"].items():
            assert sum(m in h["use"] for h in hs) == k
        # 每个成员原来要的孔、占的地方都存在文件里：用复查程序从头再查一遍
        fs = [GP.Fixture(m, tuple(GP.Hole(*h) for h in s["holes"]), tuple(s["box"])) for m, s in p["source"].items()]
        sh = GP.Shared((L, W), d, {m: GP.Spot(m, **s) for m, s in p["spots"].items()}, [[h["x_mm"] - L / 2, h["y_mm"] - W / 2, h["bore_mm"], h["use"]] for h in hs])
        assert sorted(p["source"]) == sorted(p["members"]) and GP.problems(sh, fs) == []
        nos = {h["no"]: h for h in hs}
        for m, cs in p["covers"].items():                               # 底面压着的都是别人的空孔，占的面积不大
            assert all(m not in nos[k]["use"] for c in cs for k in c["holes"]) and all(c["area_share"] < 0.1 for c in cs)
        for c in r["changeover"]:                                        # 换型表的坐标和开孔表是同一个：压板的螺柱正在孔上
            for e in (c.get("swap") or []) if c["to"] in p["members"] else []:
                if e["what"].startswith("压紧") and e["id"].startswith("csh-"):
                    assert any(math.dist(e["at_to"], (nos[k]["x_mm"], nos[k]["y_mm"])) < 0.1 for k in e["holes_to"])
        if r["mother"] in p["members"]:                                 # 母件原来的开孔表搬过来，一个不少
            was = ROOT / f"tests/fixtures/before_s24/auto/{r['mother']}_auto.json"      # 母件 S24 换了方案的，成组底板是照原来那套做的
            old = json.loads((was if was.exists() else ROOT / f"examples/fixtures/auto/{r['mother']}_auto.json").read_text(encoding="utf-8"))["runs"]["real"]["drill"]
            s = p["spots"][r["mother"]]
            sg = -1 if s["turn"] else 1
            for h in old["holes"]:
                x = sg * (h["x_mm"] - old["size_mm"][0] / 2) + s["dx"] + L / 2
                y = sg * (h["y_mm"] - old["size_mm"][1] / 2) + s["dy"] + W / 2
                g = next(g for g in hs if math.hypot(g["x_mm"] - x, g["y_mm"] - y) < 0.06)
                assert r["mother"] in g["use"] and (h["bore_mm"] or 0) <= (g["bore_mm"] or 0)
