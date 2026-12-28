"""ADR-0260 S12：定位支承放到压板下面、支承钉受力、零件弯曲估算。"""
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from assist import fixture_explain as FX
from engine.fixture import dfmf as DF
from engine.fixture import zone2d as Z
from tools.fixture_m1 import bend_estimate as BE
from tools.fixture_m1 import drilled as DR


def _grid(nx, ny, p=25.0):
    return [(x * p, y * p, 0.0) for x in range(nx) for y in range(ny)]


def test_under_moves_two_supports_to_the_press_edge():
    """压紧面都在 y 小的一边：两个支承站到这一边，围住全部形心；面积相同时才比大小"""
    strip = lambda a, b: [(a, 0.0), (b, 0.0), (b, 20.0), (a, 20.0)]
    cover = [strip(20, 50), strip(80, 160), strip(200, 230)]
    pts, area, hit = DF._under(_grid(11, 9), 0, 1, cover)
    assert hit == 3 and sorted(p[1] for p in pts)[:2] == [0.0, 0.0] and area > 0
    tri = [(p[0], p[1]) for p in pts]
    assert all(Z.inside_supports(((a + b) / 2, 10.0), tri, DF.UNDER_MM) for a, b in ((20, 50), (80, 160), (200, 230)))


def test_under_falls_back_to_largest_area():
    far = [[(1000.0, 1000.0), (1010.0, 1000.0), (1010.0, 1010.0)]]
    _, area, hit = DF._under(_grid(5, 5), 0, 1, far)
    assert hit == 0 and area == pytest.approx(DF._tri_area((0, 0, 0), (100, 0, 0), (0, 100, 0), 0, 1))


def test_centroid():
    assert DF._centroid([(0, 0), (4, 0), (4, 2), (0, 2)]) == pytest.approx((2, 1))
    assert DF._centroid([(0, 0), (3, 0), (0, 3)]) == pytest.approx((1, 1))


def test_pad_loads_balance(monkeypatch):
    monkeypatch.setattr(DR.F, "strap_force_max", lambda comp, dp: 1000.0)
    pad = {"params": {"contact_diameter_mm": {"value": 20.0}}}
    sup = lambda n, x, y: SimpleNamespace(target=n, contact=(x, y, 10.0), press=None, parts=[SimpleNamespace(elem=SimpleNamespace(comp_id="pad"))])
    cl = lambda x, y, d=(0, 0, -1): SimpleNamespace(target="c", contact=None, press=(x, y, 50.0), press_dir=d, parts=[SimpleNamespace(elem=SimpleNamespace(comp_id="s"))])
    res = SimpleNamespace(items={}, designed=[("s", SimpleNamespace(pad="pad", comp={}, heel_dia=lambda comps: 10.0))],
                          assembly=SimpleNamespace(columns=[sup("L1.1", 0, 0), sup("L1.2", 100, 0), sup("L1.3", 0, 100), cl(50, 0), cl(25, 25), cl(0, 0, (1, 0, 0))]))
    got = {r["name"]: r for r in DR.pad_loads(res, {"pad": pad})}
    assert [got[k]["force_n"] for k in ("L1.1", "L1.2", "L1.3")] == [1000, 750, 250]      # 手算：50/50/0 + 50/25/25；侧压不算
    assert got["L1.1"]["mpa"] == round(1000 / (3.14159 * 100))
    res.items = {"x": SimpleNamespace(findings=[SimpleNamespace(message="压点 a：自动加辅助支承往上顶")])}
    assert DR.pad_loads(res, {"pad": pad}) == []


def test_beam_against_textbook():
    """等截面简支梁中点集中力：弯曲 FL³/48EI + 剪切 κFL/4GA，应力 FL/4·c/I"""
    L, F, b, h = 300.0, 10000.0, 30.0, 40.0
    A, In = b * h, b * h ** 3 / 12
    r = BE.beam(L, [(L / 2, F)], lambda x: (A, In, h / 2))
    G = BE.E_MPA / 2.6
    assert r["deflection_mm"] == pytest.approx(F * L ** 3 / (48 * BE.E_MPA * In) + 1.2 * F * L / (4 * G * A), rel=0.01)
    assert r["stress_mpa"] == pytest.approx(F * L / 4 * (h / 2) / In, rel=0.02)


def test_section_of_a_box():
    v = np.array([(x, y, z) for x in (0.0, 100.0) for y in (0.0, 30.0) for z in (0.0, 40.0)])
    q = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tri = np.array([[v[a], v[b], v[c]] for w in q for a, b, c in ((w[0], w[1], w[2]), (w[0], w[2], w[3]))])
    A, In, c = BE.section(tri, 41.7, 0.0, 30.0)
    assert (A, In, c) == (pytest.approx(1200), pytest.approx(30 * 40 ** 3 / 12), pytest.approx(20))
    assert BE.section(tri, 41.7, 0.0, 10.0)[0] == pytest.approx(400)                       # 只取一条
    assert BE.section(tri, 200.0, 0.0, 30.0) == (0.0, 0.0, 0.0)


def test_committed_bend_matches_the_plan():
    """弯曲估算和现在这套方案是同一套；讲解里必须说支承钉受力和弯曲"""
    root = Path(__file__).resolve().parents[1]
    case = json.loads((root / "tests/fixtures/before_s24/cases/nist_ftc_06.json").read_text(encoding="utf-8"))
    assert case["bend"]["pads_n"] == [p["force_n"] for p in case["drill"]["pad_loads"]]
    s, k = case["checks"]["夹得住_s"], case["bend"]["torque_ratio"]
    if s > 1.05 * 3.9312:                                                         # 有富余才给“力矩可以降到几成”，降完仍够
        assert k == pytest.approx(3.9312 / s, abs=0.011) and k * s >= 3.93
    else:
        assert k is None and "富余" not in case["bend"]["text"]
    run = json.loads((root / "tests/fixtures/before_s24/auto/nist_ftc_06_auto.json").read_text(encoding="utf-8"))["runs"]["real"]
    if any(p["contact"] < 1.0 for p in case["drill"]["pad_loads"]):               # S14：支承靠边放的，悬在零件外面这件事要写明
        assert any("支承钉有一部分悬在零件外面" in n for n in run["notes"])
    bad = FX.audit({"sections": [{"title": s, "text": "示意。"} for s in FX.SECTIONS]}, case)["bad"]
    assert any("pad_kn" in b for b in bad) and any("bend_mm" in b for b in bad)
    assert any("支承钉缺允许载荷" in g for g in case["gaps"])


def test_explain_must_not_invent_a_side_clamp():
    root = Path(__file__).resolve().parents[1]
    case = json.loads((root / "tests/fixtures/before_s24/cases/nist_ftc_06.json").read_text(encoding="utf-8"))
    assert case["side_clamps"] == 0
    say = lambda x: [b for b in FX.audit({"sections": [{"title": FX.SECTIONS[1], "text": x}]}, case)["bad"] if "侧面推" in b]
    assert say("另一个夹紧件从侧面把零件推向第二基准面。") and say("侧压器把零件推向挡块。")
    assert not say("这套没有侧压器，全靠压板。") and not say("再用两个侧面挡住转动。")
    case["side_clamps"] = 1
    assert not say("侧压器把零件推向挡块。")


def test_contact_share():
    """圆的一半悬出边外、压在孔上的都扣掉"""
    geom = {"bbox_mm": [[0, 0, 0], [100, 100, 10]], "faces": [{"index": 3, "outline": [[0, 0, 0], [100, 0, 0], [100, 100, 0], [0, 100, 0]],
                                                              "holes": [[[40, 40, 0], [60, 40, 0], [60, 60, 0], [40, 60, 0]]]}]}
    run = {"datums": [["L1", "F3"]], "rotation": [[1, 0, 0], [0, 1, 0], [0, 0, 1]], "assembly": {"pose": [0, 0.0, 0.0, 10.0]}}
    assert DR.contact_share((20, 20), 20, run, geom) == pytest.approx(1.0)
    assert DR.contact_share((0, 20), 20, run, geom) == pytest.approx(0.5, abs=0.01)
    assert DR.contact_share((50, 50), 10, run, geom) == 0.0


def _face(fid, normal, outline, holes=()):
    return DF.Face(fid, outline[0], normal, outline, list(holes))


def _block(cover):
    bottom = _face("F1", (0, 0, -1), [(0, 0, 0), (300, 0, 0), (300, 200, 0), (0, 200, 0)])
    s2 = _face("F2", (0, -1, 0), [(0, 0, 0), (300, 0, 0), (300, 0, 90), (0, 0, 90)])
    s3 = _face("F3", (-1, 0, 0), [(0, 0, 0), (0, 200, 0), (0, 200, 90), (0, 0, 90)])
    rs = [DF.Reach("p", 1.0, 10.0, ((20.0, 60.0),))]
    return lambda r: DF.plan([bottom, s2, s3], 3.0, 25.0, rs, cover, 0.0, under=True, pad_rs=r)


def test_pads_move_inward_only_when_the_press_faces_stay_covered():
    """工作面整个压在零件上：支承中心离边不小于半径；围不住压紧面时退回原来的余量（ADR-0260 S13）"""
    edge = lambda pts: min(min(p[0], 300 - p[0], p[1], 200 - p[1]) for p in pts)
    wide = _block([[(60, 0), (240, 0), (240, 60), (60, 60)]])                      # 形心离边 30：往里挪也围得住
    assert edge(wide(()).points[0]) < 11 <= edge(wide((11.0,)).points[0]) and edge(wide((11.0, 20.0)).points[0]) >= 20
    assert 11 <= edge(wide((11.0, 40.0)).points[0]) < 40                             # 大的围不住，试小一种
    thin = _block([[(60, 0), (240, 0), (240, 20), (60, 20)]])                      # 形心离边 10：挪到 11 就围不住了
    assert thin((11.0,)).points[0] == thin(()).points[0]


def test_equal_area_picks_the_most_central_triangle():
    """第三个支承在对边哪里面积都一样：挑让压紧面形心离边最远的（ADR-0260 S13）"""
    cover = [[(x, 10.0), (x + 20, 10.0), (x + 20, 30.0), (x, 30.0)] for x in (30.0, 200.0)]
    pts, _, hit = DF._under(_grid(11, 9), 0, 1, cover)
    far = next(p for p in pts if p[1] == 200.0)
    assert hit == 2 and 75.0 <= far[0] <= 175.0
    assert DF._edge_gap((50.0, 20.0), [(0, 0), (100, 0), (50, 100)]) == pytest.approx(20.0) and DF._edge_gap((50.0, -5.0), [(0, 0), (50, 100), (100, 0)]) == pytest.approx(-5.0)


def test_pad_pressure_wording_follows_the_number():
    root = Path(__file__).resolve().parents[1]
    case = json.loads((root / "tests/fixtures/before_s24/cases/nist_ftc_06.json").read_text(encoding="utf-8"))
    for mpa, dent in ((173, False), (377, True)):
        case["bend"]["pads_mpa"] = [12, mpa]
        f = FX.facts(case)["pad_mpa"]
        assert f["value"] == mpa and ("不要说会压出印子" not in json.dumps(f, ensure_ascii=False)) == dent
