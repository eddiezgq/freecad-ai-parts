"""模板关节换成“伺服电机 + 减速器”成套（ADR-0142 第 11 节）：引擎缺转速、缺连续扭矩的写法，推荐与自己挑。不联网。

标准题：减速器效率只给曲线、需求不给转速时，C4 电机侧力矩 = SF·T/(i·η最低)，C6 用 η最高（整条曲线，偏保守）。
"""

from __future__ import annotations

import copy

import pytest
from engine_helpers import FIXTURES, case_by_id, resolver

from engine.efficiency import whole_curve
from engine.validate import validate
from freecad_addon.core import template_combo as C
from freecad_addon.core import template_load as L
from tests.test_engine_efficiency import CURVE


def _check(report, cid):
    return next(c for c in report["checks"] if c["check"] == cid)


def _curve_system(drop=()):
    system = copy.deepcopy(case_by_id("valid/m200-adapters-r25-d400")["system"])
    rid = next(c["component"] for c in system["components"] if c["instance"] == "reducer")
    red = copy.deepcopy(FIXTURES[rid])
    src = red["params"]["efficiency_ratio"]["source"]
    red["params"].pop("efficiency_ratio")
    red["params"]["efficiency_curve"] = {"points": CURVE["points"], "condition": "额定扭矩、脂润滑", "source": src,
                                         "method": "manual", "confidence": 1, "reviewed": True}
    system["requirement"].pop("ambient_temp_c", None)
    for k in drop:
        system["requirement"].pop(k)
    return system, red


def test_whole_curve_takes_the_lowest_and_highest_of_all_speed_lines():
    lo, hi, note = whole_curve(CURVE, None)
    assert (lo, hi) == (0.33, 0.78) and "没给转速" in note
    assert whole_curve(CURVE, 0) == (0.47, 0.72, pytest.approx(whole_curve(CURVE, 0)[2]))
    assert whole_curve(CURVE, 25) is None and whole_curve(None, None) is None


def test_without_speed_c4_uses_the_lowest_and_c6_the_highest_efficiency_and_c7_is_unknown():
    system, red = _curve_system(drop=("output_speed_rpm",))
    report = validate(system, resolver({red["id"]: red}))
    req = system["requirement"]
    i = red["params"]["ratio"]["value"]
    c4 = _check(report, "C4")
    motor_side = next(f for f in c4["findings"] if "电机侧" in f["message"])
    assert motor_side["measured"] == pytest.approx(req["output_torque_cont_nm"] * req["safety_factor"] / (i * 0.33))
    assert "没给转速" in motor_side["message"]
    c6 = _check(report, "C6")
    motor = FIXTURES[next(c["component"] for c in system["components"] if c["instance"] == "motor")]
    peak = motor["params"]["peak_torque_nm"]["value"]
    assert c6["measured"] == pytest.approx(peak * i * 0.78)
    c7 = _check(report, "C7")
    assert c7["status"] == "unknown" and "没给转速" in c7["message"]
    assert report["overall"] != "pass"


def test_without_continuous_torque_c4_is_unknown_not_a_crash():
    system, red = _curve_system(drop=("output_torque_cont_nm", "output_torque_peak_nm"))
    report = validate(system, resolver({red["id"]: red}))
    assert _check(report, "C4")["status"] == "unknown"
    assert report["overall"] in ("unknown", "fail")


# ------------------------------------------------------------ 推荐与自己挑（测试零件，生成转接板）

LIB = list(FIXTURES.values())
M200, R14, R25 = (FIXTURES[f"test.{k}"] for k in ("servo_motor.test-vendor.m200", "reducer.test-vendor.r14-100",
                                                 "reducer.test-vendor.r25-100"))


def _need(cont, peak):
    return L.Need(joint="elbow", cont_nm=cont, peak_nm=peak)


def test_recommended_sets_have_no_failing_check_and_are_at_most_ten():
    sets, tried = C.recommend(_need(8.0, 20.0), LIB, speed_rpm=20.0)
    assert tried == len(C.motors(LIB)) * len(C.reducers(LIB))
    assert 0 < len(sets) <= C.TOP
    for r in sets:
        assert r["overall"] != "fail" and all(c["status"] != "fail" for c in r["checks"])
        assert r["parts"]["motor"] and r["parts"]["reducer"] and r["parts"]["drive"]
        assert "驱动器" in r["note"] and "质量没算进模型" in r["note"]


def test_a_picked_reducer_too_small_fails_on_its_rated_torque():
    r = C.judge_pair(_need(8.0, 20.0), M200, R14, LIB, speed_rpm=20.0)      # 8 × 1.2 = 9.6 > 7.8 N·m
    assert r["overall"] == "fail"
    c4 = _check(r, "C4")
    bad = [f for f in c4["findings"] if f["status"] == "fail"]
    assert any("减速器额定扭矩" in f["message"] for f in bad)
    ok = C.judge_pair(_need(8.0, 20.0), M200, R25, LIB, speed_rpm=20.0)      # 9.6 N·m 不超过 R25 的额定
    assert all(f["status"] != "fail" for f in _check(ok, "C4").get("findings", [_check(ok, "C4")])
               if "减速器" in f.get("message", ""))


def test_unknown_need_gives_unknown_c4_c5_not_pass():
    r = C.judge_pair(L.Need(joint="elbow", reason="link2 没写惯性参数"), M200, R25, LIB, speed_rpm=20.0)
    assert _check(r, "C4")["status"] == "unknown"
    c5 = _check(r, "C5")
    assert c5["status"] == "unknown" and "link2 没写惯性参数" in c5["message"]
    assert r["overall"] != "pass"


def test_saved_set_is_rejudged_with_a_regenerated_adapter_and_missing_parts_give_unknown():
    lib = [c for c in LIB if "plate" not in c["id"]]                         # 库里没有转接板：只能按尺寸生成
    r = C.judge_pair(_need(8.0, 20.0), M200, R25, lib, speed_rpm=20.0)
    assert r["generated"], "这一对要按尺寸生成转接件"
    lookup = {c["id"]: c for c in lib}
    comps, missing = C.regenerate(r["system"], lookup.get)
    assert not missing and set(r["generated"]) <= set(comps)
    again = C.judge_saved(_need(8.0, 20.0), r["system"], lookup.get, 1.2, 20.0)
    assert again["overall"] == r["overall"]
    assert [c["status"] for c in again["checks"]] == [c["status"] for c in r["checks"]]
    gone = {k: v for k, v in lookup.items() if k != R25["id"]}
    lost = C.judge_saved(_need(8.0, 20.0), r["system"], gone.get, 1.2, 20.0)
    assert lost["overall"] == "unknown" and R25["id"] in lost["note"]


def test_mechanical_system_drops_the_drive_for_3d():
    r = C.judge_pair(_need(8.0, 20.0), M200, R25, LIB, speed_rpm=20.0)
    mech = C.mechanical_system(r["system"])
    assert "drive" not in {c["instance"] for c in mech["components"]}
    assert all(not (c["a"].startswith("drive.") or c["b"].startswith("drive.")) for c in mech["connections"])
