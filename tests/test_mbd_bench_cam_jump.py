"""基准题：偏心圆凸轮 + 平底从动件的接触力、跳离转速（教材解析解，问渠 CAD 0.7.3）"""

import pytest

from analysis.mbd.benchmarks import cam_jump as C
from analysis.mbd.dae import run as R


def test_lift_off_speed_formula():
    assert C.omega_c() * 30 / 3.141592653589793 == pytest.approx(1046.07, abs=0.01)    # rpm
    assert C.lift_off_angle_deg(1400) == pytest.approx(117.21, abs=0.01)


def test_below_lift_off_the_contact_force_is_the_textbook_value():
    d, _ = R.run_model(C.model(600, output_steps=360))
    c = C.compare(d, 600)
    assert c["lift_off_deg"] is None                     # 600 r/min 低于跳离转速 1046 r/min：一直贴着
    assert c["force_err_n"] < 0.01 * c["force_max_n"]    # 实测 6e-4 N（最大 40.26 N）


def test_above_lift_off_the_follower_jumps_at_the_textbook_angle():
    d, _ = R.run_model(C.model(1400, output_steps=1440))
    c = C.compare(d, 1400)
    assert c["force_err_n"] < 0.01 * c["force_max_n"]    # 跳离之前也对得上
    assert c["lift_off_deg"] == pytest.approx(C.lift_off_angle_deg(1400), abs=0.5)
