"""AI 设计零件工程图的公差规则（ADR-0318）：对照 NSK 样本 E1103c Part A 第 A164、A270 页。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from assist import shaft_tolerance as T

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def lib():
    from kb.library import JsonLibrary

    return JsonLibrary(ROOT / "data" / "library")


def _case(name, lib):
    from freecad_addon.core import ai_design as C

    res = json.loads((ROOT / "examples" / "ai-design" / name / "out" / "result.json").read_text(encoding="utf-8"))
    return res, C.segments(res, lib.get), C.drawing_extras(res).get("bore", 0.0)


@pytest.mark.parametrize("d, ratio, code", [
    (12, 0.03, "js5"), (17.9, 0.049, "js5"), (18, 0.03, "js6"), (99, 0.03, "js6"), (100, 0.03, "k6"), (200, 0.03, None),
    (12, 0.08, "js5"), (18, 0.05, "k5"), (55, 0.12, "k5"), (100, 0.1, "m5"), (140, 0.1, "m6"), (200, 0.1, "n6"), (280, 0.1, None),
    (55, 0.13, None)])                                     # 重载荷：球轴承一栏是空的
def test_shaft_fit_table_8_3(d, ratio, code):
    assert T.shaft_fit(d, ratio) == code


def test_it_values():
    """ISO 286-1：Ø12 的 IT3 = 3、IT4 = 5；Ø55 的 IT3 = 5、IT4 = 8（µm）"""
    assert (T.it_um(12, 3), T.it_um(12, 4), T.it_um(55, 3), T.it_um(55, 4), T.it_um(300, 3)) == (3, 5, 5, 8, None)


def test_load_ratio_from_life():
    """上轴 6201：C = 7500 N，5500 r/min 寿命 25118 h → P = 371 N（与校核里写的当量载荷一致），P/C = 0.0494"""
    items = [{"item": "轴承 6201（z 27）5000 r/min 寿命", "value": 48878.0}, {"item": "轴承 6201（z 27）5500 r/min 寿命", "value": 25118.0},
             {"item": "轴承 6001（z 252）5000 r/min 寿命", "value": 100.0}]
    r = T.load_ratio(items, 27.0)
    assert r * 7500 == pytest.approx(371, abs=1)
    assert T.load_ratio(items, 100.0) is None and T.load_ratio([], 27.0) is None


def test_upper_shaft(lib):
    res, segs, bore = _case("ls-upper-shaft", lib)
    p = T.plan(res, segs, lib.get, bore)
    assert [(s["z0"], s["z1"], s["code"], s["cylindricity_mm"], s["runout_mm"], s["shoulder_z"], s["ra_um"]) for s in p["seats"]] == [
        (22, 32, "js5", 0.0025, 0.003, 32, 0.8), (248, 256, "js5", 0.0025, 0.003, 248, 0.8)]
    assert all("A164" in s["basis"][0] and "A270" in s["basis"][1] for s in p["seats"])
    text = "\n".join(p["todo"])
    for w in ("曲柄座 Ø12", "凸轮、偏心轮座 Ø16", "带轮座 Ø12", "其余表面的粗糙度", "调质后的硬度"):
        assert w in text, w
    from assist import shaft_model

    assert T.seat_note(p["seats"], shaft_model.runs(segs)).count("–") == 2


def test_hollow_joint_shaft_gets_no_fit(lib):
    """空心轴：公差带不标、写进请人补；圆柱度 IT4/2 = 0.004、跳动 IT3 = 0.005 照标，外侧轴承位没有轴肩就没有跳动"""
    res, segs, bore = _case("cobot-j2", lib)
    p = T.plan(res, segs, lib.get, bore)
    assert [(s["d"], s["code"], s["cylindricity_mm"], s["runout_mm"], s["shoulder_z"]) for s in p["seats"]] == [
        (55, None, 0.004, 0.005, 10), (55, None, 0.004, None, None)]
    assert sum("空心轴" in t for t in p["todo"]) == 2
    from assist import shaft_model

    assert "10–28, 52–70" in T.seat_note(p["seats"], shaft_model.runs(segs))


def test_missing_life_is_not_guessed(lib):
    res, segs, _ = _case("ls-upper-shaft", lib)
    rd = res["rounds"][res["chosen_round"] - 1]
    rd["items"] = [i for i in rd["items"] if "寿命" not in i["item"]]
    p = T.plan(res, segs, lib.get)
    assert [s["code"] for s in p["seats"]] == [None, None] and sum("算不出载荷大小" in t for t in p["todo"]) == 2


@pytest.mark.parametrize("case", ["ls-upper-shaft", "cobot-j2"])
def test_every_line_has_english(case, lib):
    from assist import i18n, shaft_model

    res, segs, bore = _case(case, lib)
    p = T.plan(res, segs, lib.get, bore)
    for x in [b for s in p["seats"] for b in s["basis"]] + p["todo"] + [T.seat_note(p["seats"], shaft_model.runs(segs))]:
        assert not i18n.has_cjk(i18n.t(x)), i18n.t(x)
