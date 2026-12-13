"""ADR-0240：在制毛坯的剖切与测量（对标清单 F8）"""

import pytest

from analysis.cam import dexel as DX
from analysis.cam import section as SC
from tests.verification import record

H = 0.5
EM10 = DX.Tool.from_spec({"kind": "endmill", "d": 10.0})


def _slot(depth):
    """60 × 40 × 20 的毛坯（顶面 Z0），沿 X 在 Y20 铣一条 10 宽、depth 深的通槽"""
    dx = DX.Dexel.box((0, 0, -20), (60, 40, 0), H, pad=6)
    dx.cut(EM10, (-8, 20, -depth), (68, 20, -depth))
    return dx


def test_box_section_area_and_perimeter():
    """剖长方体：X 剖面面积 40 × 20，边界总长 2 × (40 + 20)；Z 剖面面积 60 × 40"""
    dx = DX.Dexel.box((0, 0, -20), (60, 40, 0), H, pad=6)
    s = SC.section(dx, "X", 30.0)
    assert s["area_mm2"] == pytest.approx(800.0) and s["u"] == "Y" and s["v"] == "Z"
    per = sum(abs(a - c) + abs(b - d) for a, b, c, d in s["edges"])
    assert per == pytest.approx(120.0)
    assert SC.section(dx, "z", -10.0)["area_mm2"] == pytest.approx(2400.0)
    record(("剖切：长方体 X 剖面面积", "section: box X-section area"), s["area_mm2"], 800.0, tol=1e-9, formula="40 × 20 mm²")


def test_slot_section_and_probe():
    """铣过 5 深的槽：X 剖面少了 10 × 5；槽中间竖直量是 [-20, -5]，槽外是 [-20, 0]；Y 剖面在槽里只剩 15 高"""
    dx = _slot(5.0)
    s = SC.section(dx, "X", 30.0)
    assert s["area_mm2"] == pytest.approx(800.0 - 50.0, abs=2 * H * 5)        # 槽壁落在格子中间时差半格
    assert SC.probe(dx, 30.0, 20.0) == [pytest.approx((-20.0, -5.0))]
    assert SC.probe(dx, 30.0, 5.0) == [pytest.approx((-20.0, 0.0))]
    y = SC.section(dx, "Y", 20.1)
    assert y["area_mm2"] == pytest.approx(60.0 * 15.0, abs=60 * H)
    with pytest.raises(SC.SectionError, match="网格外"):
        SC.section(dx, "X", 500.0)
    with pytest.raises(SC.SectionError):
        SC.section(dx, "W", 0.0)


def test_compare_left_and_gouge():
    """零件槽深 6、毛坯只铣到 5：留料最多 1.000 mm（按区间精确，不受栅格影响）、没有过切；反过来零件槽深 4：过切 1.000 mm"""
    stock = _slot(5.0)
    c = SC.compare_section(stock, _slot(6.0), "X", 30.0)
    assert c["left_max_mm"] == pytest.approx(1.0, abs=1e-9) and c["gouge_max_mm"] == 0.0
    assert c["left"].sum() > 0 and c["gouge"].sum() == 0 and abs(c["left_at"][1] - 20.0) < 5
    g = SC.compare_section(stock, _slot(4.0), "X", 30.0)
    assert g["gouge_max_mm"] == pytest.approx(1.0, abs=1e-9) and g["left_max_mm"] == 0.0
    z = SC.compare_section(stock, _slot(6.0), "Z", -5.5)
    assert z["left_max_mm"] == pytest.approx(1.0, abs=1e-9)
    record(("剖切比对：槽底留料", "section compare: leftover at slot floor"), c["left_max_mm"], 1.0, tol=1e-9, formula="零件槽深 6 − 毛坯槽深 5")
    with pytest.raises(SC.SectionError, match="网格"):
        SC.compare_section(stock, DX.Dexel.box((0, 0, -20), (60, 40, 0), 1.0), "X", 30.0)
