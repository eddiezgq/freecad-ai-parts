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


def test_f_holes_and_n_shafts():
    """F7 孔、n6 轴（ISO 286-2 表）：Ø8 F7 = +13/+28，Ø10 F7（6–10 段）同；Ø15 F7 = +16/+34；Ø15 n6 = +12/+23；Ø6 n6 = +8/+16。
    只查偏差，不参与由偏差反查公差带。"""
    from ingest import iso286 as iso

    assert iso.deviations("F7", 8) == (28, 13) and iso.deviations("F7", 10) == (28, 13)
    assert iso.deviations("F7", 15) == (34, 16) and iso.deviations("F7", 50) == (50, 25)
    assert iso.deviations("n6", 15) == (23, 12) and iso.deviations("n6", 6) == (16, 8)
    assert "F7" not in iso.HOLE_ZONES and "n6" not in iso.SHAFT_ZONES
