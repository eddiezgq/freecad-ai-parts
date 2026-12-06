"""F8 条件检查（ADR-0164 第 12 节十之 1、ADR-0181）：工况对得上才用、拧紧力矩查表进 F3、接触力上下界对限值、零点卡盘。
数值都是测试用，不是厂商数据。"""

from __future__ import annotations

import copy

import pytest

from engine.fixture import conditions as C
from engine.fixture import f8 as F
from engine.fixture.assemble import checks, elem_info, search
from engine.result import FAIL, PASS, UNKNOWN
from engine.workholding.clamping import Clamp, Friction, Load, LoadCase, Support
from engine.workholding.contacts import Contact
from tests.test_fixture_assemble import box_part

SRC = {"doc": "src-test-vendor", "page": 1}


def pv(value, when=None, reviewed=True, **kw):
    d = {"value": value, "condition": "测试用", "source": SRC, "method": "extracted", "confidence": 1, "reviewed": reviewed}
    if when is not None:
        d["when"] = when
    return {**d, **kw}


def comp(**params):
    return {"id": "test.fixture_element.x", "params": params}


# ---------------------------------------------------------------- 工况对不对得上
def test_without_when_is_unknown_and_empty_when_needs_review():
    cap = C.cap_of(comp(max_load_n=pv(5000.0)), "max_load_n")
    assert C.scalar(cap, C.Actual()) == (None, "允许载荷的工况没写成能核的格式（只有文字：测试用）")
    cap = C.cap_of(comp(max_load_n=pv(5000.0, {}, reviewed=False)), "max_load_n")
    assert C.scalar(cap, C.Actual())[0] is None
    cap = C.cap_of(comp(max_load_n=pv(5000.0, {})), "max_load_n")
    assert C.scalar(cap, C.Actual()) == (5000.0, "")


def test_pressure_exact_range_and_state():
    cap = C.cap_of(comp(retention_force_n=pv(25000.0, {"pressure_mpa": 0.6, "state": "locked"})), "retention_force_n")
    assert C.scalar(cap, C.Actual(pressure_mpa=0.6, state="locked"))[0] == 25000.0
    assert C.scalar(cap, C.Actual(pressure_mpa=0.6 * (1 + 1e-9), state="locked"))[0] == 25000.0   # 只防浮点误差
    v, why = C.scalar(cap, C.Actual(pressure_mpa=0.5, state="locked"))
    assert v is None and "样本 0.6 MPa，实际 0.5 MPa" in why
    v, why = C.scalar(cap, C.Actual(pressure_mpa=0.6, state="unpressurized"))
    assert v is None and "样本锁住，实际断压后" in why
    assert "不知道实际状态" in C.scalar(cap, C.Actual(pressure_mpa=0.6))[1]
    rng = C.cap_of(comp(max_lateral_force_n=pv(3000.0, {"pressure_max_mpa": 25.0})), "max_lateral_force_n")
    assert C.scalar(rng, C.Actual(pressure_mpa=25.0))[0] == 3000.0                          # 含端点
    assert C.scalar(rng, C.Actual(pressure_mpa=10.0))[0] == 3000.0
    assert "样本 –25 MPa，实际 30 MPa" in C.scalar(rng, C.Actual(pressure_mpa=30.0))[1]


def test_holding_force_scales_down_farther_never_up():
    """DESTACO 的算法：保持力 × 样本距离 ÷ 实际距离（4450 N 在 49.5 mm → 80.5 mm 处约 2736 N）"""
    cap = C.cap_of(comp(holding_force_n=pv(4450.0, {"distance_mm": 49.5, "state": "locked"})), "holding_force_n")
    v, why = C.scalar(cap, C.Actual(distance_mm=80.5, state="locked"))
    assert v == pytest.approx(2736.3, abs=0.1) and "按力矩折减" in why
    assert C.scalar(cap, C.Actual(distance_mm=30.0, state="locked"))[0] == 4450.0
    assert "不知道实际压点离转轴多远" in C.scalar(cap, C.Actual(state="locked"))[1]


# ---------------------------------------------------------------- 拧紧力矩
VISE = comp(clamping_force_torque_table=pv([[20, 10000], [40, 20000], [60, 28000]]),
            tightening_torque_range_nm=pv([20, 60], {}), max_tightening_torque_nm=pv(60.0, {}))


def test_torque_table_interpolates_and_checks_limits():
    caps = C.caps_of(VISE)
    f, src, found = F.torque_clamp("虎钳", caps, 50.0)
    assert f == pytest.approx(24000.0) and "50 N·m" in src
    assert [x.status for x in found] == [PASS, PASS, PASS]
    f, src, found = F.torque_clamp("虎钳", caps, 70.0)
    assert f is None and {x.status for x in found} == {FAIL, UNKNOWN}
    assert any("不外推" in x.message for x in found)
    f, _, found = F.torque_clamp("虎钳", caps, None)
    assert f is None and found[0].status == UNKNOWN and "没给拧紧力矩" in found[0].message
    assert F.torque_for("vise", {"*": 25.0}) == 25.0 and F.torque_for("vise", {"vise": 40, "*": 25}) == 40.0
    assert F.torque_for("vise", {}) is None


# ---------------------------------------------------------------- 接触力上下界对限值
def three_point(mu=0.0):
    s = [Support(Contact.make(n, p, (0, 0, 1)), Friction(mu, "测试")) for n, p in
         zip("ABC", [(0, 0, 0), (90, 0, 0), (0, 90, 0)], strict=True)]
    cl = [Clamp(Contact.make("P", (30, 30, 10), (0, 0, -1)), 3000.0, Friction(mu, "测试"), "测试")]
    return s, cl, [LoadCase("空", ())]


def test_determinate_supports_pass_or_fail_against_max_load():
    s, cl, cases = three_point()
    ok = F.contact_limits(s, cl, cases, {"A": [F.Limit("A 的支承块", "max_load_n", 1200.0)]}, {})
    assert ok[0].status == PASS and "1000 N" in ok[0].message
    bad = F.contact_limits(s, cl, cases, {"A": [F.Limit("A 的支承块", "max_load_n", 800.0)]}, {})
    assert bad[0].status == FAIL and "最小也超过" in bad[0].message


def test_indeterminate_support_straddling_the_limit_is_unknown():
    """四角支承 + 中心压 2000 N：每点在 [0, 1000] N；限值 600 N 夹在中间，取决于刚度，交 F9"""
    s = [Support(Contact.make(n, p, (0, 0, 1)), Friction(0.0, "测试")) for n, p in
         zip("ABCD", [(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)], strict=True)]
    cl = [Clamp(Contact.make("P", (50, 50, 10), (0, 0, -1)), 2000.0, Friction(0.0, "测试"), "测试")]
    r = F.contact_limits(s, cl, [LoadCase("空", ())], {"A": [F.Limit("A", "max_load_n", 600.0)]}, {})
    assert r[0].status == UNKNOWN and "交 F9" in r[0].message


def test_clamp_lateral_and_holding():
    s, cl, cases = three_point(mu=0.1)
    r = F.contact_limits(s, cl, cases, {}, {"P": [F.Limit("压板", "max_lateral_force_n", 400.0)]})
    assert r[0].status == PASS and "300 N" in r[0].message
    r = F.contact_limits(s, cl, cases, {}, {"P": [F.Limit("压板", "max_lateral_force_n", 200.0)]})
    assert r[0].status == UNKNOWN
    r = F.contact_limits(s, cl, cases, {}, {"P": [F.Limit("快速夹钳", "holding_force_n", 2000.0)]})
    assert r[0].status == FAIL and "比保持力" in r[0].message
    r = F.contact_limits(s, cl, cases, {}, {"P": [F.Limit("快速夹钳", "holding_force_n", 5000.0)]})
    assert r[0].status == UNKNOWN and "交 F9" in r[0].message


# ---------------------------------------------------------------- 零点卡盘
def chuck(name, p, **caps):
    return F.Chuck(name, p, (0, 0, 1), C.caps_of(comp(**caps)))


ZP = {"max_lateral_force_n": pv(10000.0, {"state": "locked"}), "retention_force_n": pv(25000.0, {"state": "locked"}),
      "max_torque_nm": pv(500.0, {"state": "locked"}), "max_moment_nm": pv(1000.0, {"state": "locked"})}
LOCKED = C.Actual(state="locked")


def test_single_chuck_against_hand_computed_wrench():
    """铣削力 (3000, 0, 2000) N 作用在卡盘上方 (100, 0, 150) mm：侧向 3000 N；拉脱 2000 N；
    力矩 r × F = (0, 150·3000 − 100·2000, 0) = (0, 250000, 0) N·mm → 倾覆 250 N·m，绕轴扭矩 0"""
    cs = [LoadCase("铣削", (Load("Fc", (3000.0, 0.0, 2000.0), (100.0, 0.0, 150.0)),))]
    w = Load("夹具自重", (0.0, 0.0, -200.0), (0.0, 0.0, 50.0))               # 重心在卡盘轴上：只减拉脱，不加倾覆
    r = F.check_zero_point([chuck("K1", (0, 0, 0), **ZP)], cs, LOCKED, w)
    assert {x.status for x in r} == {PASS}
    assert any("侧向力 3000 N" in x.message for x in r) and any("拉脱力 1800 N" in x.message for x in r)
    assert any("倾覆力矩 250 N·m" in x.message for x in r)


def test_single_chuck_overload_fails_and_wrong_state_is_unknown():
    cs = [LoadCase("重铣", (Load("Fc", (12000.0, 0.0, 0.0), (0.0, 0.0, 100.0)),))]
    w = Load("夹具自重", (0.0, 0.0, -100.0), (0.0, 0.0, 30.0))
    r = F.check_zero_point([chuck("K1", (0, 0, 0), **ZP)], cs, LOCKED, w)
    assert any(x.status == FAIL and "侧向力 12000 N" in x.message for x in r)
    assert any(x.status == FAIL and "倾覆力矩 1200 N·m" in x.message for x in r)
    r = F.check_zero_point([chuck("K1", (0, 0, 0), **ZP)], cs, C.Actual(state="unpressurized"), w)
    assert r and all(x.status == UNKNOWN for x in r)


def test_multi_chuck_forces_by_sum_moments_unknown():
    cs = [LoadCase("铣削", (Load("Fc", (25000.0, 0.0, 0.0), (0.0, 0.0, 100.0)),))]
    two = [chuck("K1", (-100, 0, 0), **ZP), chuck("K2", (100, 0, 0), **ZP)]
    r = F.check_zero_point(two, cs, LOCKED, Load("夹具自重", (0.0, 0.0, -100.0), (0.0, 0.0, 30.0)))
    assert any(x.status == FAIL and "超过 2 个卡盘能力之和 20000 N" in x.message for x in r)
    assert any(x.status == UNKNOWN and "力偶" in x.message for x in r)          # 倾覆不按能力之和判


def test_fixture_weight_unknown():
    cs = [LoadCase("铣削", (Load("Fc", (3000.0, 0.0, 2000.0), (100.0, 0.0, 150.0)),))]
    r = F.check_zero_point([chuck("K1", (0, 0, 0), **ZP)], cs, LOCKED, None)                   # 重力压向卡盘
    st = {("拉脱" in x.message, "倾覆" in x.message): x.status for x in r}
    assert st[(True, False)] == PASS and st[(False, True)] == UNKNOWN
    r = F.check_zero_point([F.Chuck("K1", (0, 0, 0), (1, 0, 0), C.caps_of(comp(**ZP)))],      # 卡盘横着装
                           [LoadCase("铣削", (Load("Fc", (2000.0, 0.0, 0.0), (0.0, 0.0, 0.0)),))], LOCKED, None)
    assert any(x.status == UNKNOWN and "拉脱" in x.message and "自重" in x.message for x in r)


# ---------------------------------------------------------------- 接到拼好的夹具上
def with_caps():
    prob = box_part(150, 100, 80, 20)
    prob.comps = {k: copy.deepcopy(v) for k, v in prob.comps.items()}       # 元件字典是测试模块共用的，不改原件
    for c in prob.comps.values():
        k = c["params"]["element_kind"]["value"]
        if k == "clamp_strap":
            c["params"].pop("clamping_force_n", None)                   # 只有力矩表：F3 判得出就说明用的是表
            c["params"]["clamping_force_torque_table"] = pv([[20, 2000], [60, 6000]])
            c["params"]["max_tightening_torque_nm"] = pv(60.0, {})
            c["params"]["max_lateral_force_n"] = pv(2000.0, {})
        elif k in ("support_block", "stop", "locating_plate", "spacer"):
            c["params"]["max_load_n"] = pv(50000.0, {})
    return prob


def cases_of(a):
    p = (a.pose[1] + 75, a.pose[2] + 50, a.pose[3] + 80)
    return [LoadCase("铣削", (Load("Fc", (300.0, 200.0, -100.0), p),))]


def test_assembly_uses_torque_table_for_f3_and_checks_limits():
    prob = with_caps()
    a = search(_plates(), prob)
    assert a.status == "ok"
    r = checks(a, Friction(0.15, "测试用"), cases_of(a), torque={"clamp_strap": 40.0})
    f8 = r["F8 条件"]
    assert any("40 N·m 时夹紧力 4000 N" in x.message for x in f8.findings)
    assert any(x.status == PASS and "允许载荷" in x.message for x in f8.findings)
    assert any("允许侧向力" in x.message for x in f8.findings)
    assert r["F3"].status in (PASS, FAIL)
    r = checks(a, Friction(0.15, "测试用"), cases_of(a))                         # 没给力矩：有表却查不出，不拿单值顶替
    assert any("没给拧紧力矩" in x.message for x in r["F8 条件"].findings)
    assert r["F3"].status == UNKNOWN


def test_elem_info_carries_caps_and_without_caps_no_f8():
    c = copy.deepcopy(next(iter(with_caps().comps.values())))
    assert isinstance(elem_info(c).caps, tuple)
    prob = box_part(150, 100, 80, 20)
    a = search(_plates(), prob)
    f8 = checks(a, Friction(0.15, "测试用"), cases_of(a))["F8 条件"]         # 旧数据的夹紧力没写 when：照用，F8 照实说
    assert {x.status for x in f8.findings} == {UNKNOWN} and all("F3 仍按这个数算" in x.message for x in f8.findings)


def _plates():
    from tests.test_fixture_assemble import PLATES
    return PLATES


def test_new_settings_survive_the_fixture_record_round_trip():
    """ADR-0181 影响一节：拧紧力矩、自锁摩擦系数要存进夹具记录，读回来一样（原来 SETTING_KEYS 没有会悄悄丢掉）"""
    from dataclasses import replace

    from engine.fixture import inventory as I
    from engine.fixture import plan as P

    s = replace(P.Settings(), tightening_torque_nm={"vise": 40.0, "*": 25.0},
                self_lock_friction={"eccentric": {"mu": 0.1, "source": "人给"},
                                    "wedge": {"mu_1": 0.1, "mu_2": 0.05, "source": "人给"}})
    d = I.settings_dict(s)
    assert d["tightening_torque_nm"] == {"vise": 40.0, "*": 25.0} and d["self_lock_friction"]["wedge"]["mu_2"] == 0.05
    back = I.settings_from(d)
    assert back.tightening_torque_nm == s.tightening_torque_nm and back.self_lock_friction == s.self_lock_friction
    assert "tightening_torque_nm" not in I.settings_dict(P.Settings())                # 空的不写


def test_review_keeps_when():
    from kb import review

    assert "when" in review._VALUE_KEYS


def test_pull_off_above_pull_in_warns():
    caps = {**ZP, "pull_in_force_table": pv([[0.5, 8000], [0.6, 10000]])}
    cs = [LoadCase("铣削", (Load("Fc", (0.0, 0.0, 12000.0), (0.0, 0.0, 100.0)),))]
    w = Load("夹具自重", (0.0, 0.0, -100.0), (0.0, 0.0, 30.0))
    r = F.check_zero_point([chuck("K1", (0, 0, 0), **caps)], cs, C.Actual(pressure_mpa=0.6, state="locked"), w)
    assert any(x.status == "warn" and "离缝" in x.message and "拉紧力 10000 N" in x.message for x in r)


def test_limits_not_in_the_model_are_said_not_skipped():
    s, cl, cases = three_point()
    r = F.contact_limits(s, cl, cases, {"Z": [F.Limit("Z 的支承块", "max_load_n", 100.0)]},
                         {"Q": [F.Limit("Q 的压板", "max_lateral_force_n", 100.0)]})
    assert [x.status for x in r] == [UNKNOWN, UNKNOWN] and "不在受力模型里" in r[0].message


def test_torque_for_rejects_bad_values():
    with pytest.raises(ValueError, match="正的有限数"):
        F.torque_for("vise", {"vise": -5})


def test_assembly_missing_friction_is_said_and_clamp_force_conditions_checked():
    prob = box_part(150, 100, 80, 20)
    prob.comps = {k: copy.deepcopy(v) for k, v in prob.comps.items()}
    for c in prob.comps.values():
        k = c["params"]["element_kind"]["value"]
        if k == "clamp_strap":
            c["params"]["clamping_force_n"]["when"] = {"tightening_torque_nm": 40.0}
        else:
            c["params"]["max_load_n"] = pv(50000.0, {})
    a = search(_plates(), prob)
    r = checks(a)                                                              # 没给摩擦、工况
    assert any("没核" in x.message for x in r["F8 条件"].findings)
    r = checks(a, Friction(0.15, "测试用"), cases_of(a), torque={"clamp_strap": 30.0})    # 单值是 40 N·m 时的
    assert any("样本 40 N·m，实际 30 N·m" in x.message for x in r["F8 条件"].findings)
    assert r["F3"].status == UNKNOWN                                           # 对不上：不拿这个数进 F3
    r = checks(a, Friction(0.15, "测试用"), cases_of(a), torque={"clamp_strap": 40.0})
    assert r["F3"].status in (PASS, FAIL)


def test_work_support_without_capacity_still_in_the_bounds():
    """审查反例：液压支撑没有承载表（F3 不计它），但自身写了允许载荷 100 N——不能因为它不在受力模型里就静默通过"""
    from engine.workholding.clamping import gravity
    from tests.test_fixture_powered import PLATES as PP
    from tests.test_fixture_powered import WORK_SUPPORT, box_problem

    ws = copy.deepcopy(WORK_SUPPORT)
    ws["params"].pop("support_load_table", None)
    ws["params"]["max_load_n"] = pv(100.0, {})
    prob = box_problem()
    prob.comps = {k: (ws if k == ws["id"] else v) for k, v in prob.comps.items()}
    a = search(PP, prob)
    assert a.status == "ok"
    cases = [LoadCase("横向", (Load("切削", (800, 300, -200), (75, 50, 80)), gravity(9.4, (75, 50, 40))))]
    r = checks(a, Friction(0.15, "测试用"), cases, 2.0, prob.pressures)
    mine = [x for x in r["F8 条件"].findings if "液压支撑" in x.message or ws["id"] in x.message]
    assert mine and all(x.status != PASS for x in mine)


def test_screw_clamp_self_lock_in_the_assembly():
    prob = box_part(150, 100, 80, 20)
    prob.comps = {k: copy.deepcopy(v) for k, v in prob.comps.items()}
    for c in prob.comps.values():
        if c["params"]["element_kind"]["value"] == "clamp_strap":
            c["params"]["thread"] = pv("M12")
    a = search(_plates(), prob)
    r = checks(a, self_lock={"thread": {"mu": 0.15, "source": "测试：VDI 2230 摩擦等级 B"}})
    assert r["F8 自锁"].status == PASS and all("能自锁" in x.message for x in r["F8 自锁"].findings)
    assert checks(a)["F8 自锁"].status == UNKNOWN                              # 没给摩擦系数：判不了
