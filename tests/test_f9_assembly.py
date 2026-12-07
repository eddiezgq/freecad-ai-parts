"""F9 受力接到拼好的夹具上（ADR-0184 第 4、5 节）：齐全时定案，缺范围、缺刚体声明、缺刚度时只作估计或判不了。数值是测试用。"""

from __future__ import annotations

import copy

import pytest

from engine.fixture.assemble import checks, search
from engine.result import FAIL, PASS, UNKNOWN
from engine.workholding.clamping import Friction, Load, LoadCase
from tests.test_fixture_assemble import PLATES, box_part

SRC = {"doc": "src-test-vendor", "page": 1}
MATS = {"45-QT": {"elastic_modulus_mpa": 210000, "poisson_ratio": 0.30},
        "6061-T6": {"elastic_modulus_mpa": 68900, "poisson_ratio": 0.33}}
SPREAD = {"low": 0.3, "high": 1.0, "source": "测试用"}
RIGID = {"value": True, "source": "测试：实心块"}


def pv(v, when=None):
    d = {"value": v, "condition": "测试用", "source": SRC, "method": "extracted", "confidence": 1, "reviewed": True}
    if when is not None:
        d["when"] = when
    return d


def prob_with(limit_n=50000.0, contact=True, lateral=True):
    prob = box_part(150, 100, 80, 20)
    prob.comps = {k: copy.deepcopy(v) for k, v in prob.comps.items()}
    for c in prob.comps.values():
        p = c["params"]
        p["material_id"] = pv("45-QT")
        if contact:
            p["contact_shape"] = pv("flat")
            p["contact_diameter_mm"] = pv(12.0)
        if lateral:
            p["lateral_stiffness_n_per_mm"] = pv(2.0e5)
        if p["element_kind"]["value"] != "clamp_strap":
            p["max_load_n"] = pv(limit_n, {})
            p.setdefault("stiffness_n_per_mm", pv(5.0e5))
    return prob


def cases_of(a):
    p = (a.pose[1] + 75, a.pose[2] + 50, a.pose[3] + 80)
    return [LoadCase("铣削", (Load("Fc", (-300.0, -200.0, -100.0), p),))]        # 推向前面、左面的定位点


def run(prob, mu=0.0, **kw):
    """μ = 0：切向不传力，接触状态不变时角点结论严格（ADR-0184 第 4 节）"""
    a = search(PLATES, prob)
    assert a.status == "ok"
    return checks(a, Friction(mu, "测试用"), cases_of(a), materials=MATS, part_material="6061-T6", **kw)


def test_complete_data_decides():
    r = run(prob_with(), stiffness_spread=SPREAD, rigid_workpiece=RIGID)["F9 受力"]
    assert r.findings and all(x.status == PASS for x in r.findings), [x.message for x in r.findings]
    r = run(prob_with(limit_n=1.0), stiffness_spread=SPREAD, rigid_workpiece=RIGID)["F9 受力"]
    assert any(x.status == FAIL for x in r.findings)


def test_without_spread_or_rigid_declaration_is_only_an_estimate():
    for kw in ({"rigid_workpiece": RIGID}, {"stiffness_spread": SPREAD}):
        r = run(prob_with(), **kw)["F9 受力"]
        assert r.findings and all(x.status == UNKNOWN and "只作估计" in x.message for x in r.findings)


def test_sliding_contacts_make_it_an_estimate():
    """有摩擦时零件微小倾转让侧面定位点微滑：角点结论不严格，只作估计"""
    r = run(prob_with(), mu=0.15, stiffness_spread=SPREAD, rigid_workpiece=RIGID)["F9 受力"]
    assert r.findings and all(x.status == UNKNOWN for x in r.findings)
    assert any("滑动" in x.message for x in r.findings)


def test_missing_contact_data_gives_no_numbers():
    r = run(prob_with(contact=False), stiffness_spread=SPREAD, rigid_workpiece=RIGID)["F9 受力"]
    assert [x.status for x in r.findings] == [UNKNOWN] and "算不出" in r.findings[0].message


def test_estimates_stay_inside_rigid_bounds():
    """弹性分力必须落在 F8 刚体最小—最大界里（ADR-0184 第 4 节的自检）"""
    from engine.workholding.clamping import Clamp, Support
    from engine.workholding.contacts import Contact
    from engine.workholding.elastic import Spring, solve
    from engine.workholding.loadbounds import contact_bounds

    pts = [(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)]
    ks = (1e5, 3e5, 2e5, 4e5)
    sp = [Spring(n, p, (0, 0, 1), 0.0, k_n=k) for n, p, k in zip("ABCD", pts, ks, strict=True)]
    sp.append(Spring("P", (40, 60, 10), (0, 0, -1), 0.0, clamp_force=3000.0))
    r = solve(sp, [((0, 0, -500.0), (70, 20, 10))])
    s = [Support(Contact.make(n, p, (0, 0, 1)), Friction(0.0, "t")) for n, p in zip("ABCD", pts, strict=True)]
    from engine.workholding.clamping import LoadCase as LC
    b = contact_bounds(s, [Clamp(Contact.make("P", (40, 60, 10), (0, 0, -1)), 3000.0, Friction(0.0, "t"), "t")],
                       LC("x", (Load("F", (0, 0, -500.0), (70, 20, 10)),)))
    for n in "ABCD":
        assert b[n].lo - 1e-6 <= r.normal[n] <= b[n].hi + 1e-6


def test_part_material_and_settings_round_trip():
    from dataclasses import replace

    from engine.fixture import inventory as I
    from engine.fixture import plan as P

    s = replace(P.Settings(), stiffness_spread=SPREAD, rigid_workpiece=RIGID)
    back = I.settings_from(I.settings_dict(s))
    assert back.stiffness_spread == SPREAD and back.rigid_workpiece == RIGID
    part = P.PartDef("x", [], [], (), None, "6061-T6")
    assert I.part_from(I.part_dict(part)).material_id == "6061-T6"
    assert pytest.approx(1.0) == 1.0


def test_bad_spread_or_unsourced_declaration_is_an_estimate_not_a_crash():
    for spread, rigid in (({"low": 1.5, "high": 2.0, "source": "x"}, RIGID), ({"low": "0.3", "high": 1, "source": "x"}, RIGID),
                          ({"low": 0.3, "high": 1.0, "source": " "}, RIGID), (SPREAD, {"value": True, "source": ""})):
        r = run(prob_with(), stiffness_spread=spread, rigid_workpiece=rigid)["F9 受力"]
        assert r.findings and all(x.status == UNKNOWN for x in r.findings)


def test_conditional_limit_that_does_not_apply_is_reported():
    prob = prob_with()
    for c in prob.comps.values():
        if "max_load_n" in c["params"]:
            c["params"]["max_load_n"]["when"] = {"pressure_mpa": 6.0}
    r = run(prob, stiffness_spread=SPREAD, rigid_workpiece=RIGID)["F9 受力"]
    assert any(x.status == UNKNOWN and "F9 没核" in x.message for x in r.findings)


def test_deformation_adds_to_the_f7_budget():
    """定位 0.01 + 让刀 0.03 + 回弹 0.005 = 0.045 mm，公差 0.05：超过 1/3 提醒；让刀 0.06 时不通过；
    有限元可信度没过：变形当缺，定位误差 0.01 不超公差，判 unknown"""
    from engine.fixture.f9 import deformation_findings
    from engine.result import WARN

    f = deformation_findings("散热片顶面", 0.05, 0.01, 0.03, -0.005, True)[0]
    assert f.status == WARN and f.measured == pytest.approx(0.045)
    assert deformation_findings("散热片顶面", 0.05, 0.01, 0.06, 0.0, True)[0].status == FAIL
    f = deformation_findings("散热片顶面", 0.05, 0.01, 0.06, 0.0, False)[0]
    assert f.status == UNKNOWN and "可信度" in f.message
    assert deformation_findings("散热片顶面", 0.05, 0.002, 0.004, 0.004, True)[0].status == PASS
    assert deformation_findings("散热片顶面", 0.05, None, 0.08, 0.0, True)[0].status == FAIL     # 缺定位误差，变形已超公差


def test_deformation_trust_is_per_quantity():
    """网格收敛逐量判：让刀收敛（0.158 mm）、回弹没收敛——让刀照样进预算，缺定位误差也已超公差，判不通过；
    让刀没收敛、回弹收敛且小——判不了，消息点名哪一量可信度没过；消息说“误差合计”，不说“定位误差”"""
    from engine.fixture.f9 import deformation_findings

    f = deformation_findings("筋侧面", 0.05, None, 0.158, 0.0145, True, cut_ok=True, spring_ok=False)[0]
    assert f.status == FAIL and f.measured == pytest.approx(0.158)
    assert "误差合计已有" in f.message and "夹紧回弹（有限元可信度没过）" in f.message
    f = deformation_findings("筋侧面", 0.05, None, 0.158, 0.0145, True, cut_ok=False, spring_ok=True)[0]
    assert f.status == UNKNOWN and "切削让刀（有限元可信度没过）" in f.message and "至少 0.0145" in f.message
    f = deformation_findings("筋顶面", 0.05, 0.002, 0.004, 0.004, True, cut_ok=True, spring_ok=True)[0]
    assert f.status == PASS and "误差合计 0.01 mm" in f.message
    f = deformation_findings("筋顶面", 0.05, 0.01, 0.01, 0.01, False, cut_ok=True, spring_ok=True)[0]
    assert f.status == UNKNOWN                                        # 整体不可信（如接触没收敛）时逐量的也不用
