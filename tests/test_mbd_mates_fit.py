"""过盈配合与两级容差（问渠 CAD 0.6 细则第 7 项；《多体动力学》书线索第 64、65 条）。

第 64 条：Ø20 轴、Ø19.98 孔（画出了过盈量）原来没有候选、零件进 unconnected；Ø20 轴、Ø20 孔当成转动副。
第 65 条：容差只有一级，Ø10 销轴线偏 0.01 mm、或 Ø10 销在 Ø11.2 孔里，候选消失，AI 草稿里不出现。
"""

from analysis.mbd import mates as MT
from assist import mbd_mates as AM


def cyl(p, a, r, t, convex):
    return {"kind": "cylinder", "point": list(p), "axis": list(a), "radius": r, "t": list(t), "convex": convex}


def part(pid, faces, vol=1000.0):
    return {"id": pid, "label": pid, "volume_mm3": vol, "faces": faces}


def pair(r_shaft, r_hole, offset=0.0, tilt=0.0):
    hub = part("hub", [cyl((0, 0, 0), (0, 0, 1), r_hole, (0, 20), False)], 5000)
    pin = part("pin", [cyl((offset, 0, -5), (tilt, 0, 1), r_shaft, (0, 40), True)], 300)
    return [hub, pin]


def test_drawn_interference_is_fixed_with_the_amount():
    found = MT.find_candidates(pair(10.0, 9.99))
    (c,) = found["candidates"]
    assert c["type"] == "fixed" and "过盈" in c["evidence"] and "0.02" in c["evidence"]
    assert found["unconnected"] == [] and found["review"] == []


def test_nominal_size_is_revolute_with_fixed_as_alternative():
    (c,) = MT.find_candidates(pair(10.0, 10.0))["candidates"]
    assert c["type"] == "revolute" and "fixed" in c["alternatives"] and "不能确定" in c["evidence"]


def test_small_clearance_fit_unchanged():
    (c,) = MT.find_candidates(pair(10.0, 10.05))["candidates"]
    assert c["type"] == "revolute" and c["alternatives"] == ["cylindrical"]


def test_offset_axis_goes_to_review_with_deviation():
    found = MT.find_candidates(pair(5.0, 5.0, offset=0.01))
    assert found["candidates"] == [] and found["unconnected"] == ["hub", "pin"]          # 不自动采用
    (r,) = found["review"]
    assert r["status"] == "review" and r["id"] == "r1" and r["type"] == "revolute"
    assert r["deviation"]["axis_offset_mm"] == 0.01 and "轴线偏 0.01 mm" in r["evidence"]
    assert MT.mobility(pair(5.0, 5.0, offset=0.01), found)["dof"] == 6                   # 待核对的不算约束


def test_loose_pin_in_oversize_hole_goes_to_review():
    found = MT.find_candidates(pair(5.0, 5.6))                                           # Ø10 销在 Ø11.2 孔里
    (r,) = found["review"]
    assert r["deviation"]["radius_gap_mm"] == 0.6 and "超出配合范围" in r["evidence"]


def test_beyond_second_tier_still_nothing():
    for kw in ({"offset": 0.2}, {"tilt": 0.01}):
        found = MT.find_candidates(pair(5.0, 5.0, **kw))
        assert found["candidates"] == [] and found["review"] == []
    assert MT.find_candidates(pair(5.0, 6.5))["review"] == []                              # 半径差 > 孔径 10 %


def test_review_shows_in_drafts_and_can_be_built_after_confirmation():
    parts = pair(5.0, 5.0, offset=0.01)
    found = MT.find_candidates(parts)
    d = AM.draft(parts, found)
    assert d["accept"] == [] and any("待核对 r1" in n for n in d["notes"])
    d = AM.draft(parts, found, AM.FakeClient({"ground": "hub", "accept": [], "explanation": ""}))
    assert any("待核对 r1" in n for n in d["notes"])
    assert "待核对" in AM.build_request(parts, found)["user"]
    (j,) = MT.to_assembly_joints(found, [{"id": "r1"}])
    assert j["type"] == "revolute" and {j["part1"], j["part2"]} == {"hub", "pin"}


def test_request_unchanged_when_nothing_to_review():
    parts = pair(5.0, 5.05)
    assert "待核对" not in AM.build_request(parts, MT.find_candidates(parts))["user"]
