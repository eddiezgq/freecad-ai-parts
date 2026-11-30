"""工作周期（问渠 CAD 0.6 细则第 5 项；《多体动力学》书线索第 20 条）。

单杆臂（500 mm、2 kg 均布，从水平放下 90°—停—抬回—停）：抬回、放下的功都是 m·g·L/2 = 4.905 J（动能首尾为 0），
一个周期平均功率约 0；放下时重力倒拖电机，负功 −4.905 J。停在下垂位置时重力矩为 0，停留时间变了只改分母：
rms² · T 不变。
"""

import pytest

import analysis
from analysis import mbd

ARM = {"kind": "arm", "base_height_mm": 0, "links": [{"length_mm": 500, "mass_kg": 2.0}], "joint_masses_kg": [0.0], "payload_kg": 0.0}
MGL2 = 2.0 * 9.81 * 0.25


def run(dwell_down=2.0, cycle=None, duration=None, solver="inverse"):
    up0 = 2.0 + dwell_down
    segs = [{"to": -90, "t0_s": 0, "t1_s": 2}, {"to": 0, "t0_s": up0, "t1_s": up0 + 2}]
    setup = {"model": ARM, "duration_s": duration or up0 + 4, "sample_hz": 500, "force_solver": solver,
             "drives": [{"joint": "j1", "kind": "hold"}, {"joint": "j2", "kind": "path", "segments": segs}]}
    if cycle:
        setup["duty_cycle"] = cycle
    r = analysis.run("mbd", setup)
    assert r["status"] == "ok", r.get("error")
    return r, next(d for d in r["data"]["drives"] if d["joint"] == "j2")


@pytest.mark.parametrize("solver", ["inverse", "soft"])
def test_cycle_work_and_mean_power(solver):
    _, d = run(cycle={"period_s": 8}, duration=10, solver=solver)
    c = d["cycle"]
    assert c["work_positive_j"] == pytest.approx(MGL2, rel=2e-3)
    assert c["work_negative_j"] == pytest.approx(-MGL2, rel=2e-3)
    assert abs(c["power_mean_w"]) < 1e-3
    assert c["rms"] != pytest.approx(d["rms"], rel=1e-3)                  # 整段 10 s 与 8 s 周期不同


def test_hold_window_rms_is_the_gravity_torque():
    _, d = run(cycle={"t0_s": 6.2, "period_s": 1.8}, duration=8)
    assert d["cycle"]["rms"] == pytest.approx(MGL2, rel=1e-6)


def test_longer_dwell_at_zero_torque_only_changes_the_denominator():
    _, a = run(dwell_down=2.0, cycle={"period_s": 8})
    _, b = run(dwell_down=6.0, cycle={"period_s": 12})
    assert a["cycle"]["rms"] ** 2 * 8 == pytest.approx(b["cycle"]["rms"] ** 2 * 12, rel=1e-4)
    assert b["cycle"]["rms"] < a["cycle"]["rms"]


def test_requirement_uses_cycle_rms_and_says_so():
    r, d = run(cycle={"period_s": 8}, duration=10)
    req = mbd.requirement(r, "j2")
    assert req["output_torque_cont_nm"] == round(d["cycle"]["rms"], 3)
    assert "工作周期 0–8 s" in req["statement"] and "负功" in req["statement"]
    r0, d0 = run(duration=10)
    req0 = mbd.requirement(r0, "j2")
    assert req0["output_torque_cont_nm"] == round(d0["rms"], 3) and "duty_cycle" in req0["statement"]


def test_cycle_outside_the_run_is_a_setup_error():
    setup = {"model": ARM, "duration_s": 4, "drives": [{"joint": "j1", "kind": "hold"}, {"joint": "j2", "kind": "hold"}],
             "duty_cycle": {"t0_s": 1, "period_s": 4}}
    r = analysis.run("mbd", setup)
    assert r["status"] == "failed" and "超出仿真时长" in r["messages"][0]
