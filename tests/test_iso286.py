"""ISO 286 公差带反查（ADR-0044）。数值取自 ISO 286-2 表格。"""

import pytest

from ingest import iso286


@pytest.mark.parametrize(("d", "u", "lo", "hole", "zone"), [
    (8, 0, -0.009, False, "h6"),      # 安川 SGM7J-01A 轴径 8
    (14, 0, -0.011, False, "h6"),
    (19, 0, -0.013, False, "h6"),     # SGM7J-08A 轴径 19
    (30, 0, -0.021, False, "h7"),     # 止口 30 0 -0.021
    (25, 0.015, 0.002, False, "k6"),
    (40, -0.009, -0.025, False, "g6"),
    (10, 0.007, -0.002, False, "j6"),
    (20, 0.0065, -0.0065, False, "js6"),
    (20, 0.021, 0, True, "H7"),
    (12, 0.027, 0, True, "H8"),
])
def test_match(d, u, lo, hole, zone):
    assert iso286.match(d, u, lo, hole=hole) == zone


@pytest.mark.parametrize(("d", "u", "lo"), [(8, 0, -0.010), (2, 0, -0.006), (120, 0, -0.022), (8, 0.0004, -0.009)])
def test_no_match(d, u, lo):
    assert iso286.match(d, u, lo, hole=False) is None


def test_k_lower_deviation_zero_outside_it4_to_it7():
    """k8：ei = 0（k 的下偏差只在 IT4–IT7 取表值）；3–6 mm 段 IT8 = 18 µm。"""
    assert iso286.deviations("k8", 5) == (18, 0)
    assert iso286.deviations("k6", 5) == (9, 1)


def test_js_odd_it_is_not_guessed():
    """js7 在 IT7 为奇数的尺寸段（6–10 mm：15 µm）各版次取值不同，查不到；偶数段照常。"""
    assert iso286.deviations("JS7", 8) is None
    assert iso286.deviations("JS7", 15) == (9, -9)
