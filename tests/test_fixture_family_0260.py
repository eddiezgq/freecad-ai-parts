"""ADR-0260 S4 第 4 项：自研压板（族 clamp_strap_heel）、自研 V 形块（族 v_block_grid）的生成与能力。不联网、不需要 FreeCAD。

压板手算对照题（NIST FTC-09 测试库那一套的缺口：压紧点离底板面 13.04 mm，螺钉离压紧点至少 36.69 mm；底板诺瑞勒 01126，M12、孔距 50；
后端支承钉取库里 02040-110，H 10、工作面直径 22）：
- R2：槽宽 B1 = 12 + 2 = 14，E2 = 12，板宽 B = ceil5(14 + 24) = 40
- R1：a = ceil5(max(36.69, 12 + 7 + 12)) = 40
- R3：支承钉 H 10 ≤ 13.04 里最高 → 台阶 3.04
- R4：k = 1，b = 50，脚的前端离螺钉 50 − 11 − 12 = 27 ≥ 7；总长 L = ceil5(40 + 50 + 11) = 105
- R5：d2 = 12 − 0.649519 × 1.75 = 10.86334；T = 48900 × (0.16 × 1.75 + 0.58 × 10.86334 × 0.08 + 7 × 0.08)/1000
  = 48900 × 1.344059/1000 = 65.72 → 65 N·m
- strap_clamp_force：FM,min = 65000/(0.28 + 0.58 × 10.86334 × 0.16 + 9 × 0.16) = 65000/2.728118 = 23825.9 N；
  Fz,min = 23825.9 × 39/(40 + 39) = 11762.2 N
- strap_bolt_tension：FM,max = 65000/1.344059 = 48361.0 N ≤ Fp 48900 N → 判不了（扭转应力没出处）
- strap_bending：M = 48361.0 × 40 × 61/(40 + 61) = 1168324 N·mm；t = 25 时 σ = 6 × 1168324/(26 × 625) = 431.4 > 345 不行，
  t = 30 时 σ = 6 × 1168324/(26 × 900) = 299.6 ≤ 345 → R6 取 30
- 要求夹紧力下限 15000 N 时：k = 1 只有 11762 N，k = 2（b = 100）Fz,min = 23825.9 × 89/129 = 16438.1 N；
  M = 48361.0 × 40 × 111/151 = 1421999 N·mm，t = 30 时 σ = 364.6 > 345，t = 35 时 267.9 → 155 × 40 × 35

V 形块手算对照题（缝纫机下轴外圆约 44.8）：v = ceil5(44.8) = 45；Dmin 44.8 ≥ max(22.5, √2 × 20 = 28.28)；
让空槽 9；tg = ceil5(max(12.5 + 6, 10)) = 20；H = 20 + 22.5 = 42.5；L = ceil5(50 + 48) = 100；W = ceil5(45 + 24) = 70；
外圆轴线离底面 20 + 44.8/√2 = 51.68，接触线离底面 20 + 44.8/(2√2) = 35.84
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from engine.fixture import assemble as A
from engine.fixture import chain
from engine.fixture import family as FM
from engine.result import FAIL, PASS, UNKNOWN
from tests.test_schema import _validator
from tools.fixture_m1 import run_job as J

D2 = 12 - 0.649519 * 1.75


@pytest.fixture(scope="module")
def lib():
    plates, comps = J.real_library()
    plate = next(p for p in plates if p["id"].endswith("01126-21240060"))
    return plate, comps


def _ids(m):
    return {c.id: c for c in m.checks}


def test_table_values_used_by_code():
    fam = FM.family("clamp_strap_heel")
    assert {c["id"] for c in fam["capacities"]} == {"strap_clamp_force", "strap_bolt_tension", "strap_bending"}
    assert FM._strap_value("strap_clamp_force", "μG") == 0.16 and FM._strap_value("strap_clamp_force", "μK") == 0.16
    assert FM._strap_value("strap_bolt_tension", "μmin") == 0.08
    assert FM._strap_value("strap_bending", "ReH") == 355 and FM._strap_value("strap_bending", "ReH,16–40") == 345
    assert FM.family("v_block_grid")["capacities"] == []        # 承载没有出处，不写能力


def test_hand_calculation_preload_torque_and_checks():
    t, text = FM.strap_torque(12, 14.0)
    exact = 48900 * (0.16 * 1.75 + 0.58 * D2 * 0.08 + 7 * 0.08) / 1000
    assert exact == pytest.approx(65.72, abs=0.01) and t == 65.0 and "R5" in text
    fmin, _ = FM.screw_preload(65.0, 12, 1.75, 0.16, 9.0)
    assert fmin == pytest.approx(65000 / (0.28 + 0.58 * D2 * 0.16 + 1.44), rel=1e-9)
    assert fmin == pytest.approx(23825.9, abs=0.1)
    f, _ = FM.strap_force_min(d=12, torque_nm=65.0, a_mm=40.0, b_mm=50.0, pad_mm=22.0)
    assert f == pytest.approx(23825.9 * 39 / 79, rel=1e-5) and f == pytest.approx(23825.9 * 39 / (45 + 39), abs=0.1)
    cks = {c.id: c for c in FM.strap_checks(d=12, torque_nm=65.0, a_mm=40.0, b_mm=50.0, pad_mm=22.0, width_mm=40.0,
                                            slot_mm=14.0, t_mm=30.0)}
    assert cks["strap_clamp_force"].status == UNKNOWN and "需求没给夹紧力下限" in cks["strap_clamp_force"].text
    assert cks["strap_bolt_tension"].status == UNKNOWN and "48361.0 N ≤ Fp = 48900" in cks["strap_bolt_tension"].text
    assert cks["strap_bending"].status == UNKNOWN and "299.6 MPa" in cks["strap_bending"].text
    thin = {c.id: c for c in FM.strap_checks(d=12, torque_nm=65.0, a_mm=40.0, b_mm=50.0, pad_mm=22.0, width_mm=40.0,
                                             slot_mm=14.0, t_mm=25.0)}
    assert thin["strap_bending"].status == FAIL and "431.4 MPa" in thin["strap_bending"].text
    # 16 < t ≤ 40 用表里的 ReH 345：t = 27.8 时 σ = 6 × 1168324/(26 × 27.8²) = 348.9，按 355 会过、按 345 不行
    mid = {c.id: c for c in FM.strap_checks(d=12, torque_nm=65.0, a_mm=40.0, b_mm=50.0, pad_mm=22.0, width_mm=40.0,
                                            slot_mm=14.0, t_mm=27.8)}
    assert mid["strap_bending"].status == FAIL and "348.9 MPa，ReH = 345 MPa" in mid["strap_bending"].text
    thin16 = {c.id: c for c in FM.strap_checks(d=12, torque_nm=65.0, a_mm=40.0, b_mm=50.0, pad_mm=22.0, width_mm=40.0,
                                               slot_mm=14.0, t_mm=16.0)}
    assert "ReH = 355 MPa（S355J2，t ≤ 16）" in thin16["strap_bending"].text
    hard = {c.id: c for c in FM.strap_checks(d=12, torque_nm=84.0, a_mm=40.0, b_mm=50.0, pad_mm=22.0, width_mm=40.0,
                                             slot_mm=14.0, t_mm=30.0, need_force_n=10000.0)}
    assert hard["strap_bolt_tension"].status == FAIL                        # 84 N·m 按 μ 0.08 预紧力超过保证载荷
    assert hard["strap_clamp_force"].status == PASS


def test_ftc09_strap(lib):
    plate, comps = lib
    m = FM.clamp_strap(13.04, 36.69, plate, comps)
    c = m.comp
    assert c is not None and m.pad.endswith("02040-110")
    assert c["status"] == "design" and c["vendor"].startswith("问渠自研设计")
    assert not list(_validator("component.schema.json").iter_errors(c))
    p = {k: v["value"] for k, v in c["params"].items()}
    assert p["element_kind"] == "clamp_strap" and p["thread"] == "M12"
    assert (p["length_mm"], p["width_mm"], p["height_mm"]) == (110.0, 40.0, 30.0)          # 40 + 半个凸台 5 + 50 + 11 = 106 → 110（R4、R9）
    assert p["clamp_reach_mm"] == 40.0 and p["clamp_height_range_mm"] == [13.04, 13.04]
    assert p["max_tightening_torque_nm"] == 65.0 and p["strength_class"] == "8.8"
    assert p["clamping_force_n"] == pytest.approx(23825.9 * 39 / (45 + 39), abs=0.1)
    cf = c["params"]["clamping_force_n"]
    assert cf["method"] == "computed" and cf["when"] == {"tightening_torque_nm": 65.0} and "23825.9×39/(45 + 39)" in cf["source"]["formula"]
    for k in ("length_mm", "width_mm", "height_mm", "clamp_reach_mm", "clamp_height_range_mm", "max_tightening_torque_nm",
              "material", "strength_class"):
        assert c["params"][k]["method"] == "design" and c["params"][k]["source"]["doc"] == "src-fap-fixture-families"
        assert "clamp_strap_heel R" in c["params"][k]["source"]["note"]
    port = c["ports"][0]
    assert port["frame"]["origin_mm"] == [10.0, 0.0, 0.0]                  # 110/2 − 45：+x 指向鼻端
    assert port["spec"]["positions_mm"] == [[0.0, 0.0], [-50.0, 0.0]]      # 第二个是支承钉的孔
    assert "台阶高 4.04" in c["note"] or "阶梯脚高 4.04" in c["note"]
    assert "脚底长 38" in c["note"]                                        # 110 − 45 − (50 − 11 − 12) = 38 ≥ 22 + 12
    env = c["envelope"]["parts"]                                          # 板体比压紧点 13.04 高一个凸台（1 mm），不从 0 起
    assert len(env) == 1 and env[0]["z_start_mm"] == 14.04 and env[0]["length_mm"]["value"] == 30.0
    assert (env[0]["width_mm"]["value"], env[0]["height_mm"]["value"]) == (110.0, 40.0)
    assert m.foot == ((-55.0, -20.0, 10.0), (-17.0, 20.0, 14.04))         # 阶梯脚：后端 38 长，从支承钉顶 10 到板底 14.04
    assert FM.strap_foot_box(105.0, 40.0, 10.0, 10.0, 38.0) is None       # 台阶高 0：没有脚
    st = _ids(m)
    assert st["strap_bolt_tension"].status == UNKNOWN and st["strap_bending"].status == UNKNOWN
    assert FM.clamp_strap(13.04, 36.69, plate, comps).comp["id"] == c["id"]   # 同样的需求同一件
    e = A.elem_info(c)                                                     # 拼装器认得：压紧距离、压紧高度都有
    assert e.clamp_lack() == [] and e.reach == 40.0 and e.clamp_h == (13.04, 13.04)
    assert chain.can(c, "clamp") and chain.group(c) == "clamp"
    same = FM.clamp_strap_for_need(SimpleNamespace(height_mm=13.04, reach_mm=36.69), plate, comps)
    assert same.comp["id"] == c["id"]


def test_force_need_moves_the_heel_back(lib):
    plate, comps = lib
    m = FM.clamp_strap(13.04, 36.69, plate, comps, force_need_n=15000.0)
    p = {k: v["value"] for k, v in m.comp["params"].items()}
    assert (p["length_mm"], p["width_mm"], p["height_mm"]) == (160.0, 40.0, 35.0)          # 45 + 100 + 11 = 156 → 160
    assert m.comp["ports"][0]["spec"]["positions_mm"][1] == [-100.0, 0.0]
    assert p["clamping_force_n"] == pytest.approx(23825.9 * 89 / 134, abs=0.2)
    assert _ids(m)["strap_clamp_force"].status == PASS
    bend = _ids(m)["strap_bending"]
    assert bend.status == UNKNOWN and "48361.0×45×111/(45 + 111)" in bend.text
    assert "291.7 MPa，ReH = 345 MPa（S355J2，t > 16）" in bend.text
    no = FM.clamp_strap(13.04, 36.69, plate, comps, force_need_n=30000.0)   # 超过 FM,min，再长也不够
    assert no.comp is None and "第 3 个孔都不行" in no.why


def test_strap_refusals(lib):
    plate, comps = lib
    assert "空孔" in FM.clamp_strap(13.04, None, plate, comps).why
    low = FM.clamp_strap(8.0, 40.0, plate, comps)                           # 库里最矮的 M12 支承钉 10 mm
    assert low.comp is None and "支承钉" in low.why
    assert FM.clamp_strap(13.04, 36.69, plate, {}).comp is None
    tall = FM.clamp_strap(230.0, 30.0, plate, comps)                        # 等高支承最高 200 + 支承钉 15 也垫不到
    assert tall.comp is None and "R3、R6" in tall.why
    long = FM.clamp_strap(215.0, 30.0, plate, comps)                        # 垫得到，但 g = 245：螺钉最长 120、螺柱伸出最长 185
    assert long.comp is None and "螺柱伸出底板最长 185" in long.why


def test_v_block_lowershaft(lib):
    plate, _ = lib
    m = FM.v_block(44.8, 44.8, plate)
    c = m.comp
    assert c is not None and c["status"] == "design"
    assert not list(_validator("component.schema.json").iter_errors(c))
    p = {k: v["value"] for k, v in c["params"].items()}
    assert p["element_kind"] == "v_block" and p["v_angle_deg"] == 90.0 and p["v_width_mm"] == 45.0
    assert (p["length_mm"], p["width_mm"], p["height_mm"]) == (100.0, 70.0, 42.5)
    assert c["ports"][0]["frame"]["origin_mm"] == [-25.0, 0.0, 0.0]
    assert c["ports"][0]["spec"]["positions_mm"] == [[0.0, 0.0], [50.0, 0.0]]
    assert f"{20 + 44.8 / math.sqrt(2):.2f}" == "51.68" and "外圆轴线离 V 块底面 51.68" in c["note"]
    assert "接触线离底面 35.84" in c["note"] and "让空槽宽 9" in c["note"]
    for k in ("v_angle_deg", "v_width_mm", "height_mm", "length_mm", "width_mm", "material"):
        assert c["params"][k]["method"] == "design" and "v_block_grid R" in c["params"][k]["source"]["note"]
    assert "max_load_n" not in c["params"]                                  # 承载没有出处，不写
    assert FM.v_block(44.8, 44.8, plate).comp["id"] == c["id"]
    assert FM.v_block(42.0, 44.8, plate).comp["id"] != c["id"]              # 适用范围不同是另一件


def test_v_block_refusals(lib):
    plate, _ = lib
    wide = FM.v_block(20.0, 44.8, plate)                                   # 20 < 45/2
    assert wide.comp is None and "让空槽" in wide.why
    small = FM.v_block(12.0, 12.0, plate)                                  # 12 < √2 × 20
    assert small.comp is None and "沉孔" in small.why
    assert FM.v_block(30.0, 20.0, plate).comp is None
