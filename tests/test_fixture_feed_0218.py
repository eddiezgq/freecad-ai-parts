"""ADR-0218 S12：走刀方向、主轴转向进面铣工况（engine/workholding/cutting.milling_cases、realpins 的 “auto”）。"""

from __future__ import annotations

import math

import pytest

from engine.workholding import cutting as CUT


def _dirs(cases):
    return [c.loads[0].force for c in cases]


def test_without_spindle_and_feed_nothing_changes():
    a, _ = CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3)
    b, _ = CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3, spindle=None, feed=None)
    assert [c.name for c in a] == [c.name for c in b] and _dirs(a) == _dirs(b)
    assert len(a) == CUT.DIRECTIONS * 4


def test_m03_force_follows_tooth_velocity_hand_calc():
    """刀轴（面外法向、指向主轴）+z。M03 从主轴往下看顺时针，角速度 (0, 0, −1)；切削点径矢 (1, 0, 0) 处刀齿速度 = ω × r = (0, −1, 0)。
    工件受力 = −Fc·ŷ + 径向 0.4·Fc·x̂ + 轴向 0.3·Fc·(−ẑ)"""
    cs, _ = CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3, spindle="M03")
    assert len(cs) == CUT.DIRECTIONS                                        # 主切削力、轴向力方向都定了
    at = [c for c in cs if c.loads[0].point == pytest.approx((25.0, 0.0, 0.0), abs=1e-9)]
    assert len(at) == 1 and at[0].loads[0].force == pytest.approx((400.0, -1000.0, -300.0), abs=1e-6)
    m4, _ = CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3, spindle="M04")
    at4 = [c for c in m4 if c.loads[0].point == pytest.approx((25.0, 0.0, 0.0), abs=1e-9)]
    assert at4[0].loads[0].force == pytest.approx((400.0, 1000.0, -300.0), abs=1e-6)


def test_feed_keeps_only_the_front_half():
    cs, _ = CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3, spindle="M03", feed=(1.0, 0.0, 0.5))
    assert len(cs) == CUT.DIRECTIONS // 2 + 1                              # 前半圈含两端
    assert all(c.loads[0].point[0] >= -1e-9 for c in cs)                    # 走刀 +x（投到面内）：切削点都在刀心前面
    with pytest.raises(ValueError, match="M03、M04"):
        CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3, spindle="CW")


def test_auto_feed_picks_the_best_direction(part, lib):  # noqa: F811
    """合成方块铣端面：“auto” 选出的方向的最小 s* 不小于 8 个方向里任何一个，也不小于包络算法（不给转向、走刀）"""
    from engine.fixture import realpart as R
    from tests.test_fixture_pins_0218 import go
    mill = R.Cut("mill", ("t:end",), 2000.0, "测试", d_mm=40.0, radial_ratio=0.5, axial_ratio=0.5, name="铣端面")
    env = go(part, lib, cond=R.Conditions(cuts=(mill,), pull_force=(5000.0, "测试")))
    auto = go(part, lib, cond=R.Conditions(cuts=(R.Cut(**{**mill.__dict__, "spindle": "M03", "feed": "auto"}),),
                                           pull_force=(5000.0, "测试")))
    assert len(auto.feed_choice) == 1
    cut, dp, best, worst = auto.feed_choice[0]
    assert cut == "铣端面" and abs(dp[0]) < 1e-9 and math.hypot(*dp) == pytest.approx(1.0)   # 端面法向 +x：走刀在 yz 面内
    s_env = min(v for v in env.checks["F3"].per_case.values())
    s_auto = min(v for v in auto.checks["F3"].per_case.values())
    assert s_auto == pytest.approx(best, rel=1e-9) and best >= worst - 1e-12 and s_auto >= s_env - 1e-9
    assert all("走刀" in c.name for c in auto.cases) and len({c.name.split(" F")[0] for c in auto.cases}) == 1
    assert any("走刀方向由系统选" in f.message for f in auto.checks["F3"].findings)


from tests.test_fixture_pins_0218 import lib, part  # noqa: F401  (pytest 夹具)
