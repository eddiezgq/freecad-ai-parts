"""F7 教材公式（ADR-0164 第 13.2.1 节）：与问渠 hub/tolerance.py 同输入同输出、教材例题、ISO 8062-3 查表、判定。"""

import math

import pytest

from engine.result import FAIL, PASS, UNKNOWN, WARN
from engine.workholding import locerr as L
from ingest.iso8062 import dct_mm

# 问渠仓库 factory/digital/hub/tolerance.py（问渠提交 0e6f288）用同样输入算出的数（2026-12-04 在问渠仓库里跑出）
WENQUEST = {
    ("v", 60, "center"): 0.03900000000000001, ("v", 60, "top"): 0.05850000000000001, ("v", 60, "bottom"): 0.019500000000000007,
    ("v", 90, "center"): 0.027577164466275356, ("v", 90, "top"): 0.047077164466275356,
    ("v", 90, "bottom"): 0.008077164466275356, ("v", 120, "center"): 0.022516660498395406,
    ("v", 120, "top"): 0.042016660498395406, ("v", 120, "bottom"): 0.0030166604983954057,
    "pin any": 0.04100000000000037, "pin one": 0.017, "pin8 any": 0.029000000000000803,
    "two_pins": {"X1max": 0.029000000000000803, "X2max": 0.03, "rot_deg": 0.007682843115934805,
                 "rot_mm_per_100": 0.01340909090909109},
    "two_pins_point": {"perp": 0.02968181818181818, "along": 0.029},
    "diamond": {"X2min": 0.03, "d2max": 7.97, "d2min": 7.960999999999999, "X2max": 0.05400000000000116},
    "center_hole": 0.17320508075688776,
}


@pytest.mark.parametrize("alpha", [60, 90, 120])
@pytest.mark.parametrize("measure", ["center", "top", "bottom"])
def test_v_block_same_as_wenquest(alpha, measure):
    assert L.v_block(0.039, alpha, measure) == pytest.approx(WENQUEST[("v", alpha, measure)], rel=1e-12)


def test_pins_same_as_wenquest():
    h20, p20 = (20, 0.021, 0), (20, -0.007, -0.020)
    h8, p8 = (8, 0.015, 0), (8, -0.005, -0.014)
    assert L.pin_clearance(h20, p20) == pytest.approx(WENQUEST["pin any"], rel=1e-12)
    assert L.pin_clearance(h20, p20, "one") == pytest.approx(WENQUEST["pin one"], rel=1e-12)
    assert L.pin_clearance(h8, p8) == pytest.approx(WENQUEST["pin8 any"], rel=1e-12)
    tp = L.two_pins(220, h8, p8, 0.03)
    for k, v in WENQUEST["two_pins"].items():
        assert tp[k] == pytest.approx(v, rel=1e-12)
    pt = L.two_pins_point(150, 220, 0.029, 0.03)
    for k, v in WENQUEST["two_pins_point"].items():
        assert pt[k] == pytest.approx(v, rel=1e-12)
    dp = L.diamond_pin(h8, 3, 0.03, 0.01, 0.009)
    for k, v in WENQUEST["diamond"].items():
        assert dp[k] == pytest.approx(v, rel=1e-12)
    assert L.center_hole_axial(0.2) == pytest.approx(WENQUEST["center_hole"], rel=1e-12)


def test_hand_values():
    """手算：90° V 形块 Td = 0.1 → 轴心 0.1/√2；Ø10 H7/g6 → Xmax = 0.015 + 0.014；削边销反算 b 与正算互逆。"""
    assert L.v_block(0.1) == pytest.approx(0.1 / math.sqrt(2), rel=1e-12)
    assert L.pin_clearance((10, 0.015, 0), (10, -0.005, -0.014)) == pytest.approx(0.029, abs=1e-12)
    dp = L.diamond_pin((10, 0.015, 0), 4, 0.05, 0.01, 0.009)
    assert L.diamond_pin_b_max((10, 0.015, 0), dp["X2min"], 0.05, 0.01) == pytest.approx(4)
    assert L.diamond_pin_b_max((10, 0.015, 0), 0.01, 0, 0) == math.inf


def test_textbook_examples():
    """《机床夹具设计与应用实例》2.3 节，数据在正文里完整的例题。"""
    # 例 2-4：以底面定位，尺寸 A 的设计基准是顶面，联系尺寸 S = 40 ± 0.14 → ΔD = ΔB = 0.28
    assert L.datum_mismatch([L.Link("S", 40, 0.14, -0.14)]) == pytest.approx(0.28)
    # 例 2-8：连杆盖，尺寸 31.5 ± 0.2：ΔB = 0.2（两销中心距 29.5 ± 0.1）；ΔY = X1max = 0.027 + 0.017 → ΔD = 0.244
    assert L.locate_error(L.datum_mismatch([L.Link("销距", 29.5, 0.1, -0.1)]), 0.027 + 0.017) == pytest.approx(0.244)
    # 例 2-14：V 形块铣键槽，设计基准与定位基准反向移动：ΔY ≈ 0.0177、ΔB ≈ 0.0125 → ΔD = ΔY − ΔB ≈ 0.0052
    assert L.locate_error(0.0125, 0.0177, same_dir=False) == pytest.approx(0.0052)


def test_v_block_contact_matches_formula():
    """按接触几何求轴心（不用公式）：直径两极限之间轴心的变动 = 公式。"""
    for alpha in (60, 90, 120):
        y1 = L.v_block_contact(20.0, alpha)[1]
        y2 = L.v_block_contact(20.0 - 0.0195, alpha)[1]
        assert y1 - y2 == pytest.approx(L.v_block(0.039, alpha), rel=1e-9)
    assert abs(L.v_block_contact(20.0, 90, wear_left=0.01)[0]) > 0.005


def test_bad_inputs():
    with pytest.raises(ValueError):
        L.pin_clearance((10, 0, 0.015), (10, -0.005, -0.014))    # 上偏差小于下偏差
    with pytest.raises(ValueError):
        L.pin_clearance((10, 0.015, 0), (10, 0.02, 0.01))        # 过盈，装不进
    with pytest.raises(ValueError):
        L.v_block(0.1, 180)
    with pytest.raises(ValueError):
        L.v_block(0.1, 90, "side")
    with pytest.raises(ValueError):
        L.two_pins(0, (10, 0.015, 0), (10, -0.005, -0.014), 0.03)


def test_judge_bands():
    assert L.judge(0.01, 0.05).status == PASS
    assert L.judge(0.05 / 3, 0.05).status == PASS
    assert L.judge(0.02, 0.05).status == WARN
    assert L.judge(0.05, 0.05).status == WARN
    assert L.judge(0.06, 0.05).status == FAIL
    f = L.judge(None, 0.05, ["削边销宽度 b"])
    assert f.status == UNKNOWN and "削边销宽度" in f.message
    with pytest.raises(ValueError):
        L.judge(0.01, 0)


def test_iso8062_dct():
    assert dct_mm(10, 350) == 4.4           # ISO 8062-3 第 5.2 条的例子：350 mm、DCTG10 → 4.4（±2.2）
    assert dct_mm(10, 10) == 2.0 and dct_mm(10, 10.001) == 2.2    # 段的上限含在本段
    assert dct_mm(1, 200) is None           # 标准没规定
    assert dct_mm(10, 20000) is None
    assert dct_mm(16, 63) == 16
    with pytest.raises(ValueError):
        dct_mm(17, 100)
    with pytest.raises(ValueError):
        dct_mm(10, 0)
