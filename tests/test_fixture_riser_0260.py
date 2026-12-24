"""ADR-0260 S5：自研等高支承（族 riser_block_grid）与压板后端垫高、紧固件长度（族 clamp_strap_heel R3、R5）。不联网、不需要 FreeCAD。

手算对照题（底板诺瑞勒 01126，M12、孔距 50；支承钉 02040-115 高 15、工作面直径 22）：
- 等高支承最小高（R2）：max(tb + 头高 + 0.5, 2d, 20) = max(12 + 12 + 0.5, 24, 20) = 24.5 → 25（中间螺纹孔与沉孔孔边相距 50 − 10 − 6.5 = 33.5，不干涉）；装块螺钉（R1）：ISO 4762 M12 里不小于
  tb + 1.0d = 24 的最短一档 25，拧进底板 13；外形 L = ceil5(100 + 48) = 150，W = ceil5(48) = 50；顶面只做 M12 螺纹孔，攻深 2d = 24，下接通孔；H = 25 时螺纹孔下还有 1 mm 通孔
- 机壳下件（压紧点 72、螺钉离压紧点至少 24.67；凸台高 1，板底 73，ADR-0260 S14）：R3 不加垫高台阶 73 − 15 = 58 > 10 → 等高支承 hr = 5·floor(58/5) = 55，台阶 3；
  R1 a = ceil5(max(24.67, 12 + 7 + 12)) = 35；R4 b = 50，L = ceil5(35 + 5 + 50 + 11) = 105（5：半个凸台长）；
  弯曲 按凸台前沿 M = 48361.0 × 40 × 61/101 = 1168324 N·mm，t = 25 时 σ = 6M/(26 × 625) = 431.4 > 345 不行，t = 30 时 299.6 → 30；
  力下限 Fz,min = 23825.9 × 39/(40 + 39) = 11762.2 N；R5 紧固件：g = 73 + 30 = 103，螺钉不小于 115 → M12 × 120，拧进底板 17
- 高件（142、28.53）：板底 143，hr = 5·floor(128/5) = 125，台阶 3；a = 35，压板 105 × 40 × 30，力下限同上 11762.2 N；
  g = 173，螺钉要 185 > 120 → 双头螺柱：L − 15 ≥ 173 + 10.8 = 183.8，M12 × 200（L − B1 = 185）；螺纹从 200 − 15 − 125 = 60 起 < 173。FTC-07 的 143.3 加凸台后 g = 174.3，要 185.1 > 185，M12 生成不了
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.fixture import assemble as A
from engine.fixture import family as FM
from engine.result import UNKNOWN
from tests.test_schema import _validator
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parent.parent
FAM = json.loads((ROOT / "schema" / "rules" / "fixture-families.json").read_text(encoding="utf-8"))
SRC = {s["id"]: s["title"] for s in FAM["sources"]}


@pytest.fixture(scope="module")
def lib():
    plates, comps = J.real_library()
    return next(p for p in plates if p["id"].endswith("01126-21240060")), comps


def test_code_tables_match_source_titles():
    t = SRC["engineersedge-iso4762"]
    assert "M12 20–70（每 5）、80–120（每 10）" in t and FM.ISO4762_LENGTHS[12] == (*range(20, 71, 5), *range(80, 121, 10))
    assert "M16 25–70（每 5）、80–160（每 10）" in t and FM.ISO4762_LENGTHS[16][-1] == 160
    n = SRC["wermac-iso4032"]
    for d, (s, m) in FM.ISO4032_NUT.items():
        assert f"M{d} {s:g}" in n and f"M{d} {m:g}" in n
    st = SRC["norelem-07030"]
    assert "50/15/25、63/15/32、80/15/50、100/15/63、125/15/75、160/15/100、200/15/125" in st
    assert FM.DIN6379_STUDS[12] == ((50, 15, 25), (63, 15, 32), (80, 15, 50), (100, 15, 63), (125, 15, 75), (160, 15, 100),
                                    (200, 15, 125))
    assert FM.DIN6379_CLASS[12] == "10.9" and "M6–M12 调质到 10.9 级" in st
    assert FM.family("riser_block_grid")["capacities"] == []              # 受压承载没有出处，不写


def test_fastener_rule():
    f, _ = FM.strap_fastener(12, 43.04)
    assert f.kind == "screw" and f.length_mm == 60.0 and f.engage_mm == pytest.approx(16.96)
    f, _ = FM.strap_fastener(12, 108.0)                                   # 108 + 12 = 120 → 正好 120
    assert f.kind == "screw" and f.length_mm == 120.0
    f, _ = FM.strap_fastener(12, 108.5)                                   # 要 120.5：螺柱 L − 15 ≥ 119.3 → 160（125 − 15 = 110 不够）
    assert f.kind == "stud" and f.length_mm == 160.0 and f.strength_class == "10.9"
    f, _ = FM.strap_fastener(12, 173.3)
    assert f.kind == "stud" and f.length_mm == 200.0 and "L − B1 = 185 ≥ g + m = 173.3 + 10.8" in f.text
    f, why = FM.strap_fastener(12, 175.0)                                 # 175 + 10.8 = 185.8 > 185
    assert f is None and "185" in why


def test_riser_block(lib):
    plate, comps = lib
    assert FM.riser_min_height(12) == 25.0
    m = FM.riser_block(55.0, plate)
    c = m.comp
    assert c is not None and c["status"] == "design" and not list(_validator("component.schema.json").iter_errors(c))
    p = {k: v["value"] for k, v in c["params"].items()}
    assert p["element_kind"] == "support_block" and (p["length_mm"], p["width_mm"], p["height_mm"]) == (150.0, 50.0, 55.0)
    assert c["ports"][0]["frame"]["origin_mm"] == [-50.0, 0.0, 0.0] and c["ports"][0]["spec"]["positions_mm"] == [[0.0, 0.0], [100.0, 0.0]]
    assert "M12×25" in c["note"] and "拧进底板 13 mm" in c["note"] and "M12 螺纹孔（不做定位孔" in c["note"] and "攻深 24" in c["note"]
    for k in ("length_mm", "width_mm", "height_mm", "material"):
        assert c["params"][k]["method"] == "design" and "riser_block_grid R" in c["params"][k]["source"]["note"]
    assert "max_load_n" not in c["params"]
    g = next(q for q in c["ports"] if q["id"] == "grid_top")               # 顶面只有 M12 螺纹孔，1 × 1；定位孔径只为合格式
    assert {k: g["spec"][k]["value"] for k in ("locating_bore_diameter_mm", "thread", "count_x", "count_y")} == \
        {"locating_bore_diameter_mm": 12.0, "thread": "M12", "count_x": 1, "count_y": 1}
    assert "locating_fit" not in g["spec"] and "只为合元件格式" in g["spec"]["locating_bore_diameter_mm"]["condition"]
    assert "不能插定位销" in g["spec"]["locating_bore_diameter_mm"]["source"]["note"]
    assert g["frame"]["origin_mm"] == [0.0, 0.0, 55.0]
    e = A.elem_info(c)
    assert e.mount_pos == ((0.0, 0.0), (100.0, 0.0)) and e.H == 55.0 and e.top == (0.0, 0.0, 1, 1) and e.top_thread == "M12"
    pad = A.elem_info(next(v for k, v in comps.items() if k.endswith("02040-115")))
    assert A._fits_top(e, pad, (50.0, 50.0))                                # 支承钉拧得上去（拼装器认）
    for bad in (20.0, 57.0, 205.0):                                       # 低于 25、不是 5 的倍数、高于 200
        assert FM.riser_block(bad, plate).comp is None


def _case(lib, z, r):
    plate, comps = lib
    m = FM.clamp_strap(z, r, plate, comps)
    assert m.comp is not None, m.why
    assert not list(_validator("component.schema.json").iter_errors(m.comp))
    return m, {k: v["value"] for k, v in m.comp["params"].items()}


def test_housing_lower_72(lib):
    m, p = _case(lib, 72.0, 24.67)
    assert (p["length_mm"], p["width_mm"], p["height_mm"], p["clamp_reach_mm"]) == (105.0, 40.0, 30.0, 35.0)
    assert p["clamp_height_range_mm"] == [72.0, 72.0] and p["strength_class"] == "8.8"
    assert p["clamping_force_n"] == pytest.approx(23825.9 * 39 / 79, abs=0.2) and p["clamping_force_n"] == pytest.approx(11762.2, abs=0.1)
    assert m.pad.endswith("02040-115") and m.riser["params"]["height_mm"]["value"] == 55.0
    assert m.fastener.kind == "screw" and m.fastener.length_mm == 120.0 and m.fastener.engage_mm == pytest.approx(17.0)
    assert m.extra_parts() == {m.pad: 1, m.riser["id"]: 1}
    assert m.comp["ports"][0]["spec"]["positions_mm"] == [[0.0, 0.0], [-50.0, 0.0], [-50.0, -50.0], [-50.0, 50.0]]
    assert m.comp["ports"][0]["frame"]["origin_mm"] == [12.5, 0.0, 0.0]
    assert m.riser_box == ((-62.5, -75.0, 0.0), (-12.5, 75.0, 55.0))     # 螺钉在 x 12.5，等高支承中心在 12.5 − 50
    assert m.foot == ((-52.5, -20.0, 70.0), (-14.5, 20.0, 73.0))          # 55 + 15 = 70 到 73
    env = m.comp["envelope"]["parts"]
    assert env[0]["z_start_mm"] == 73.0 and env[0]["length_mm"]["value"] == 30.0
    ck = {c.id: c for c in m.checks}
    assert ck["strap_bending"].status == UNKNOWN and "1168324 N·mm" in ck["strap_bending"].text and "299.6 MPa" in ck["strap_bending"].text
    assert ck["strap_bolt_tension"].status == UNKNOWN
    e = A.elem_info(m.comp)
    assert e.clamp_lack() == [] and e.clamp_h == (72.0, 72.0)
    assert "等高支承" in m.comp["note"] and "M12×120 内六角圆柱头螺钉" in m.comp["note"]


def test_tall_part_142(lib):
    got = FM.clamp_strap(143.3, 28.53, *lib)                              # FTC-07 的高度：加了 1 mm 凸台，M12 螺柱差 0.1 mm
    assert got.comp is None and "185.1" in got.why
    m, p = _case(lib, 142.0, 28.53)
    assert (p["length_mm"], p["width_mm"], p["height_mm"], p["clamp_reach_mm"]) == (105.0, 40.0, 30.0, 35.0)
    assert p["clamping_force_n"] == pytest.approx(11762.2, abs=0.1)
    assert m.riser["params"]["height_mm"]["value"] == 125.0 and m.foot[0][2] == 140.0 and m.foot[1][2] == 143.0
    assert m.fastener.kind == "stud" and m.fastener.length_mm == 200.0 and p["strength_class"] == "10.9"
    assert "双头螺柱" in m.comp["params"]["max_tightening_torque_nm"]["condition"]
    assert "螺母下上油" in m.comp["params"]["clamping_force_n"]["condition"]


def test_low_heights_unchanged(lib):
    """不加等高支承的老情形照旧：FTC-09（13.04）、挑线杆（14）；台阶不超过 10 不加，超过 10 加"""
    m, _ = _case(lib, 13.04, 36.69)
    assert m.riser is None and m.extra_parts() == {m.pad: 1} and m.comp["ports"][0]["spec"]["positions_mm"] == [[0.0, 0.0], [-50.0, 0.0]]
    m, _ = _case(lib, 14.0, 30.0)
    assert m.riser is None and m.fastener.length_mm == 60.0
    m, _ = _case(lib, 26.0, 40.0)                                        # 板底 27 − 15 = 12 > 10，hr = 10 < 25；支承钉 10：hr 15 < 25 → 退回台阶 12
    assert m.riser is None and m.foot[0][2] == 15.0
    m, _ = _case(lib, 59.0, 40.0)                                        # 板底 60：60 − 15 = 45 → hr 45，台阶 0、没有脚
    assert m.riser["params"]["height_mm"]["value"] == 45.0 and m.foot is None


@pytest.mark.parametrize("h", [25.0, 30.0])
def test_riser_lowest_heights(lib, h):
    """最低两档：螺钉头沉得进（12 + 12 + 0.5 ≤ H）、顶面螺纹孔 24 放得下（≤ H），都能生成；不再要求定位孔深"""
    plate, _ = lib
    c = FM.riser_block(h, plate).comp
    assert c is not None and not list(_validator("component.schema.json").iter_errors(c))
    assert c["params"]["height_mm"]["value"] == h and "攻深 24" in c["note"]
    assert 12.0 + 12.0 + 0.5 <= h and 24.0 <= h
    assert FM.riser_min_height(12) == 25.0 and FM.riser_min_height(16) == _ceil5(max(16 + 16 + 0.5, 32, 20))


def _ceil5(v):
    import math
    return 5.0 * math.ceil(v / 5.0 - 1e-9)


def test_stud_notes_nut_class(lib):
    m, _ = _case(lib, 142.0, 28.53)
    note = m.comp["params"]["strength_class"]["source"]["note"]
    assert "螺母不低于 8 级" in note and "按 8.8 级保证载荷算（螺柱 10.9 偏保守）" in note
    assert "不低于 8 级" in m.fastener.text
    f, why = FM.strap_fastener(12, 175.0)
    assert f is None and "二手表" in why
