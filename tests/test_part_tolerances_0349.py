"""ADR-0349：法兰图的公差取值；库件进装配图带的资料。"""

from assist import part_tolerances as PT


def test_disc_has_a_tolerance_for_every_size():
    r = PT.disc({"diameter_mm": 80.0, "thickness_mm": 9.0, "boss_height_mm": 3.0, "bore_mm": 18.0})
    assert r["fits"] == {"outer": "h8", "total": "±0.1", "hole_a": "H13", "boss": "h11", "boss_h": "±0.1", "bore": "H11"}
    assert any("0.50 mm/m" in m for m in r["marks"])              # 0.04 / 80 mm
    plain = PT.disc({"diameter_mm": 80.0, "thickness_mm": 9.0, "boss_height_mm": 0.0, "bore_mm": 0.0})
    assert set(plain["fits"]) == {"outer", "total", "hole_a"}      # 没有的特征不写
