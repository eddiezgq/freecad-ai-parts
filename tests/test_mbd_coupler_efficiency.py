"""传动比约束计入效率，正驱、反驱分开（ADR-0160；问渠 CAD 0.7 细则第 1 项；《多体动力学》书第 24 章）。

- 两级齿轮、每级 η = 0.97：匀速时输出功率 / 输入功率 = 0.9409，与负载大小无关；负载倒拖时输入端收回的功率 = 0.9409 × 负载功率。
- 单头蜗杆（书第 24 章）：μ = 0.05 正驱 0.649、反驱 0.465，可反驱；μ = 0.1 正驱 0.479、反驱 −0.0635，自锁。
  倒拖加速度 q̈₂ = T / (I₂ + I₁ / (η反 r²))；正驱 q̈₂ = (η正 T_in / r − T_L) / (I₂ + η正 I₁ / r²)；自锁时负载推不动。
"""

from __future__ import annotations

import math

import pytest

from analysis.mbd.dae.model import ModelError
from analysis.mbd.dae.run import run_model
from tests.test_mbd_screw_coupler import shafts

WORM_R = 1 / 30                       # 单头蜗杆、30 齿蜗轮
I1, I2 = 1e-4, 2e-2


def _a(d, k):
    v = d["measures"][f"a{k}"]
    return v["values"] if isinstance(v, dict) else v


def gears(eta, load):
    cps = [{"id": "c1", "joint_i": "R1", "joint_j": "R2", "ratio": -2}, {"id": "c2", "joint_i": "R2", "joint_j": "R3", "ratio": -3}]
    if eta is not None:
        for c in cps:
            c["efficiency"] = eta
    m = shafts(cps)
    m["forces"] = [{"id": "L", "type": "torque", "body": "s3", "tz_n_m": load}]
    d, msgs = run_model(m)
    e = d["motions"]["m"]["effort"]
    return e[len(e) // 2], msgs


@pytest.mark.parametrize("load", [-2.0, -20.0])
def test_two_stage_gear_power_ratio(load):
    lossless, _ = gears(None, load)
    lossy, msgs = gears(0.97, load)
    assert lossless / lossy == pytest.approx(0.97 ** 2, rel=1e-9)
    assert any("传动比约束 c1：正驱效率 0.97" in m for m in msgs)
    assert not any("没计入" in m for m in msgs)


def test_two_stage_gear_back_driven_by_load():
    lossless, _ = gears(None, 2.0)                   # 负载顺着转：输入端在制动、收回功率
    lossy, _ = gears(0.97, 2.0)
    assert lossless < 0 and lossy / lossless == pytest.approx(0.97 ** 2, rel=1e-9)


def worm(ef, eb, load, *, motion=False, kind="dynamic", integrator=None, t_in=None):
    c = {"id": "w", "joint_i": "R1", "joint_j": "R2", "ratio": WORM_R, "efficiency": ef, "efficiency_back": eb}
    m = shafts([c], motion=motion, inertias=(I1, I2), kind=kind)
    m["forces"] = [{"id": "L", "type": "torque", "body": "s2", "tz_n_m": load}]
    if t_in is not None:
        m["forces"].append({"id": "M", "type": "torque", "body": "s1", "tz_n_m": t_in})
    m["analysis"]["end_time_s"] = 0.5
    if integrator:
        m["analysis"]["integrator"] = integrator
    return run_model(m)


def test_worm_forward_drive_torque():
    d, _ = worm(0.649, 0.465, -5.0, motion=True, kind="kinematic")
    e = d["motions"]["m"]["effort"]
    assert e[len(e) // 2] == pytest.approx(5.0 * WORM_R / 0.649, rel=1e-9)


def test_worm_forward_acceleration():
    t_in, t_l = 0.3, 5.0                             # 0.5 s 内转不到半圈（转角量测在 ±180° 之间）
    d, _ = worm(0.649, 0.465, -t_l, t_in=t_in)
    acc = (0.649 * t_in / WORM_R - t_l) / (I2 + 0.649 * I1 / WORM_R ** 2)
    assert math.radians(_a(d, 2)[-1]) == pytest.approx(0.5 * acc * 0.25, rel=1e-6)


def test_worm_back_driven_when_not_self_locking():
    d, msgs = worm(0.649, 0.465, 5.0)
    acc = 5.0 / (I2 + I1 / (0.465 * WORM_R ** 2))
    assert math.radians(_a(d, 2)[-1]) == pytest.approx(0.5 * acc * 0.25, rel=1e-6)
    assert any("不自锁" in m for m in msgs)


def test_self_locking_worm_holds_the_load():
    d, msgs = worm(0.479, -0.0635, 5.0)
    assert max(abs(x) for x in _a(d, 2)) < 1e-6
    assert any("自锁（负载倒拖不动）" in m for m in msgs)


def test_self_locking_worm_and_explicit_hht_is_a_setup_error():
    with pytest.raises(ModelError, match="HHT"):
        worm(0.479, -0.0635, 5.0, integrator="HHT")


def test_back_efficiency_alone_is_a_setup_error():
    m = shafts([{"id": "w", "joint_i": "R1", "joint_j": "R2", "ratio": WORM_R, "efficiency_back": 0.5}])
    with pytest.raises(ModelError, match="efficiency_back"):
        run_model(m)
