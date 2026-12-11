"""ADR-0222 C2a：安全系数按吴拓手册表 3-1、3-2 选档、摩擦系数按第 78 页的表选，F3 按 K 判；表 3-6 的三道手算对照题。

手算对照题的构造让 F3 的两处近似不起作用（ADR-0222 B 节）：重力取 0；外力方向固定；摩擦方向对准摩擦锥内接 8 棱锥的棱
（法向 ±z 时棱在 ±x、±y 和对角线上）。线性规划的 s* 与手算 Wk/(K·F) 换算后相差 < 0.1%。"""

from __future__ import annotations

import copy
import math

import pytest

from engine.result import FAIL, PASS, UNKNOWN
from engine.workholding.clamp_factors import (
    check_saved,
    friction_for,
    rough_guide,
    safety_factor,
)
from engine.workholding.clamping import Clamp, Friction, Load, LoadCase, Support, check_clamping
from engine.workholding.contacts import Contact

C = Contact.make
CHOICE = {"K0": "base", "K1": "rough", "K2": {"row": "peripheral_mill_fc", "material": "steel", "condition": "含碳量小于 0.3%"},
          "K3": "interrupted", "K4": "manual", "K5": "handle_convenient", "K6": "contact_definite"}
K_BY_HAND = 1.5 * 1.2 * 1.8 * 1.2 * 1.3 * 1.0 * 1.0          # 区间取上端：K0 1.2–1.5 取 1.5，K2 1.6–1.8 取 1.8


def mu(v):
    return Friction(v, "测试用")


# ---------------------------------------------------------------- 选档、选行
def test_safety_factor_takes_upper_end_and_multiplies():
    k = safety_factor(CHOICE)
    assert not k.missing and math.isclose(k.value, K_BY_HAND)
    assert [t.factor for t in k.tiers] == ["K0", "K1", "K2", "K3", "K4", "K5", "K6"]
    assert {t.page for t in k.tiers} == {69, 70} and k.draft
    assert k.to_dict()["choice"] == CHOICE


def test_k2_by_table_3_2():
    c = dict(CHOICE, K2={"row": "drill_mk", "material": "cast_iron"})
    assert math.isclose(safety_factor(c).tiers[2].value, 1.15)
    c = dict(CHOICE, K2={"row": "peripheral_mill_fc", "material": "steel", "condition": "含碳量大于 0.3%"})
    assert math.isclose(safety_factor(c).tiers[2].value, 1.4)
    with pytest.raises(ValueError, match="要写条件"):
        safety_factor(dict(CHOICE, K2={"row": "peripheral_mill_fc", "material": "steel"}))
    with pytest.raises(ValueError, match="没有铸铁"):
        safety_factor(dict(CHOICE, K2={"row": "grind_fc", "material": "cast_iron"}))
    with pytest.raises(ValueError, match="没有这一行"):
        safety_factor(dict(CHOICE, K2={"row": "x", "material": "steel"}))


def test_bad_option_is_an_input_error_missing_factor_is_recorded():
    with pytest.raises(ValueError, match="K1 没有这一档"):
        safety_factor(dict(CHOICE, K1="medium"))
    with pytest.raises(ValueError, match="没有这些因子"):
        safety_factor(dict(CHOICE, K7="x"))
    c = dict(CHOICE)
    del c["K3"]
    k = safety_factor(c)
    assert k.missing == ("K3",) and k.value is None


def test_friction_rows_lower_end_and_safe_default():
    assert friction_for(True).mu == 0.16 and "加工过的表面" in friction_for(True).source
    assert friction_for(False, "spherical").mu == 0.2                   # 0.2–0.25 取下限
    assert friction_for(False, "flat").mu == 0.16 and "偏安全" in friction_for(False, "flat").source
    assert friction_for(None, "spherical").mu == 0.16                    # 不知道是不是毛坯：取最小
    assert friction_for().mu == 0.16 and friction_for().ok()
    assert friction_for(True, serrated=True).mu == 0.16                  # 齿纹要“较大的相互作用力”才取 0.7
    assert friction_for(True, serrated=True, high_force=True).mu == 0.7
    assert all("第 78 页" in friction_for(m, s).source for m in (True, False, None) for s in ("flat", "spherical"))
    with pytest.raises(ValueError):
        friction_for(True, "knurled")


def test_saved_safety_factor_is_rechecked():
    d = safety_factor(CHOICE).to_dict()
    assert check_saved(d).value == pytest.approx(K_BY_HAND)
    bad = copy.deepcopy(d)
    bad["k"] = 2.0
    with pytest.raises(ValueError, match="不一致"):
        check_saved(bad)
    bad = copy.deepcopy(d)
    bad["tiers"][0]["value"] = 1.2
    with pytest.raises(ValueError, match="不一致"):
        check_saved(bad)


# ---------------------------------------------------------------- F3 按 K 判
def _slide(w):
    """第 75 页第 2 式的构造（见下）：s* = W(μ1 + μ2)/F，μ1 = 0.16、μ2 = 0.2、F = 1000 N"""
    sup = [Support(C(f"A{i}", (x, y, 0), (0, 0, 1)), mu(0.2)) for i, (x, y) in enumerate(((-200, -50), (200, -50), (-200, 50), (200, 50)))]
    cl = [Clamp(C(f"Q{i}", (0, y, 20), (0, 0, -1)), w / 2, mu(0.16), "测试用") for i, y in enumerate((-50, 50))]
    return sup, cl, [LoadCase("铣削", (Load("F", (1000.0, 0.0, 0.0), (0.0, 0.0, 10.0)),))]


def test_default_unchanged_with_rough_guide_hint():
    r = check_clamping(*_slide(5000.0))
    assert r.status == PASS and r.s_star == pytest.approx(5000 * 0.36 / 1000, rel=1e-6) and r.required == 1.0
    assert r.result.findings[-1].message == rough_guide() and r.safety is None
    r2 = check_clamping(*_slide(2000.0))                                 # s* = 0.72 < 1
    assert r2.status == FAIL and r2.result.findings[-1].status == FAIL


def test_k_makes_it_stricter_and_is_recorded():
    k = safety_factor(CHOICE)
    w = 5000.0                                                           # s* = 1.8：过 1，不过 K ≈ 5.05
    r = check_clamping(*_slide(w), safety=k)
    assert r.status == FAIL and r.required == pytest.approx(K_BY_HAND)
    assert r.safety["k"] == pytest.approx(K_BY_HAND) and len(r.safety["tiers"]) == 7
    assert "安全系数 K" in r.result.findings[-1].message and "草稿" in r.result.findings[-1].message
    r = check_clamping(*_slide(w), required_safety=6.0, safety=k)        # 两样都给取大的
    assert r.required == 6.0


def test_k_tiers_missing_is_unknown():
    c = dict(CHOICE)
    del c["K4"]
    r = check_clamping(*_slide(5000.0), safety=safety_factor(c))
    assert r.status == UNKNOWN and "K4" in r.result.findings[0].message


# ---------------------------------------------------------------- 表 3-6 手算对照题
def _boundary(make, wk):
    """W 取 Wk（手算）的 1.001 倍过、0.999 倍不过；并核对 s* 与 Wk/(K·F) 换算一致"""
    k = safety_factor(CHOICE)
    for factor, want in ((1.001, PASS), (0.999, FAIL)):
        r = check_clamping(*make(wk * factor), safety=k)
        assert r.status == want, (factor, r.result.findings[0].message)
        assert r.s_star == pytest.approx(K_BY_HAND * factor, rel=1e-6)       # 远小于验收的 0.1%


def test_p75_plane_locating_clamp_perpendicular_to_cut():
    """第 75 页：工件以平面定位、夹紧力与切削力方向垂直，Wk = K·F/(μ1 + μ2)。
    四个支承钉 (±200, ±50, 0)，μ2 = 0.2；两个压紧点 (0, ±50, 20) 各压 Wk/2，μ1 = 0.16；F = 1000 N 沿 +x，作用在高 10 mm 处
    （支承相距 400 mm，翻倒远比滑动难，滑动先到）"""
    wk = K_BY_HAND * 1000 / (0.16 + 0.2)
    _boundary(_slide, wk)


def test_p75_tipping_over_a():
    """第 75 页：夹紧力与切削力方向垂直、高处受力绕 A 翻倒，Wk = K·F·L/(μ1·H + l)。
    支承 (±l, ±50, 0)（A 是 x = +l 那条边），μ2 = 0.7（不让滑动先到）；压紧点 (0, ±50, H) 各 Wk/2，μ1 = 0.16；
    F = 1000 N 沿 +x 作用在高 L 处。l = 20、H = 100、L = 100 mm。支承面上的摩擦力过 A 的转轴，不产生力矩"""
    l, H, L = 20.0, 100.0, 100.0

    def make(w):
        sup = [Support(C(f"A{i}", (x, y, 0), (0, 0, 1)), mu(0.7)) for i, (x, y) in enumerate(((-l, -50), (l, -50), (-l, 50), (l, 50)))]
        cl = [Clamp(C(f"Q{i}", (0, y, H), (0, 0, -1)), w / 2, mu(0.16), "测试用") for i, y in enumerate((-50, 50))]
        return sup, cl, [LoadCase("铣削", (Load("F", (1000.0, 0.0, 0.0), (0.0, 0.0, L)),))]

    wk = K_BY_HAND * 1000 * L / (0.16 * H + l)
    assert wk * (0.16 + 0.7) / (K_BY_HAND * 1000) > 1.5                   # 滑动的余量远大于翻倒：翻倒先到
    _boundary(make, wk)


def test_p75_several_faces_loaded():
    """第 75 页：工件多面同时受力，Wk = K(√(F1² + F3²) + F2·μ2)/(μ1 + μ2)。
    夹紧点在底面中心 (0, 0, 0) 向上顶 Wk，μ1 = 0.16；零件被顶在上方四个支承 (±200, ±200, 50) 上（法向 −z），μ2 = 0.2；
    F2 = 300 N 向下，把零件拉离上方支承（削弱那里的正压力，所以是 +F2·μ2）；F1 = F3 = 500 N 分别沿 +x、+y，
    合力沿对角线（也是棱锥的棱）"""
    f1 = f3 = 500.0
    f2 = 300.0

    def make(w):
        sup = [Support(C(f"T{i}", (x, y, 50), (0, 0, -1)), mu(0.2)) for i, (x, y) in enumerate(((-200, -200), (200, -200), (-200, 200), (200, 200)))]
        cl = [Clamp(C("Q", (0, 0, 0), (0, 0, 1)), w, mu(0.16), "测试用")]
        return sup, cl, [LoadCase("铣削", (Load("F1", (f1, 0.0, 0.0), (0.0, 0.0, 25.0)), Load("F3", (0.0, f3, 0.0), (0.0, 0.0, 25.0)),
                                            Load("F2", (0.0, 0.0, -f2), (0.0, 0.0, 25.0))))]

    wk = K_BY_HAND * (math.hypot(f1, f3) + f2 * 0.2) / (0.16 + 0.2)
    _boundary(make, wk)


# ---------------------------------------------------------------- 接进拼装与夹具记录
def _settings():
    from dataclasses import replace

    from tests.test_fixture_plan import SETTINGS
    return replace(SETTINGS, friction_by_rule=True, safety_factor=CHOICE,
                   cases=(LoadCase("铣削", (Load("F", (50.0, 0.0, 0.0), (100.0, 60.0, 10.0)),)),))


def test_plan_runs_f3_with_rule_friction_and_k_and_record_keeps_them():
    from engine.fixture import inventory as I
    from engine.fixture import plan as P
    from kb.validation import errors as schema_errors
    from tests.test_fixture_plan import COMPS, HUMAN, PLATES, STOCK, part

    s = _settings()
    ev = P.evaluate(HUMAN["box-b"], part("box-b"), PLATES, STOCK, COMPS, s)
    f3 = ev.results["F3"]
    assert f3.status == PASS and "要求不小于 5.0544 倍" in f3.findings[0].message and "安全系数 K" in f3.findings[1].message
    rec = I.build_record("FX-0222", part("box-b"), HUMAN["box-b"], s, ev, COMPS, PLATES, "李工", "2026-12-10T00:00:00Z")
    assert not schema_errors("fixture-record.schema.json", rec)
    assert rec["settings"]["friction_by_rule"] is True and rec["settings"]["safety_factor"]["k"] == pytest.approx(K_BY_HAND)
    back = I.settings_from(rec["settings"])
    assert back.safety_factor == CHOICE and back.friction_by_rule and back.friction is None
    bad = copy.deepcopy(rec["settings"])
    bad["safety_factor"]["k"] = 1.0
    with pytest.raises(I.InventoryError, match="不一致"):
        I.settings_from(bad)


def test_friction_given_and_by_rule_is_an_input_error():
    from dataclasses import replace

    from engine.fixture import plan as P
    from tests.test_fixture_plan import COMPS, HUMAN, PLATES, STOCK, part
    s = replace(_settings(), friction=mu(0.1))
    with pytest.raises(ValueError, match="两样都给"):
        P.evaluate(HUMAN["box-b"], part("box-b"), PLATES, STOCK, COMPS, s)


def test_review_fixes_partial_choice_bad_record_silent_skip_bad_condition():
    from dataclasses import replace

    from engine.fixture import inventory as I
    from engine.fixture import plan as P
    from tests.test_fixture_plan import COMPS, HUMAN, PLATES, SETTINGS, STOCK, part
    with pytest.raises(I.InventoryError, match="没选全档"):
        I.settings_dict(replace(SETTINGS, safety_factor={"K0": "base"}))
    good = I.settings_dict(_settings())
    for broken in ({"k": 1.0}, {"choice": dict(CHOICE, K2="x")}, {"choice": "x"}):
        d = copy.deepcopy(good)
        d["safety_factor"].update(broken)
        with pytest.raises(I.InventoryError):
            I.settings_from(d)
    d = copy.deepcopy(good)
    del d["safety_factor"]["tiers"]
    with pytest.raises(I.InventoryError):
        I.settings_from(d)
    ev = P.evaluate(HUMAN["box-b"], part("box-b"), PLATES, STOCK, COMPS, replace(SETTINGS, safety_factor=CHOICE))
    assert ev.results["F3"].status == UNKNOWN and "没算" in ev.results["F3"].findings[0].message
    with pytest.raises(ValueError, match="只有一档"):
        safety_factor(dict(CHOICE, K2={"row": "broach_f", "material": "steel", "condition": "zzz"}))
