"""按尺寸生成结构件（ADR-0142 第 2 步）：端口位置、孔组、包络、质量与手算一致；尺寸不合格时拒绝并说明原因；
按 XM540-W270 生成的 U 型支架内距、孔组对。纯函数，不联网、不调用 LLM、不需要 FreeCAD。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine import structural as S
from kb import taxonomy as T
from kb.validation import errors

ROOT = Path(__file__).resolve().parents[1]
XM540 = json.loads((ROOT / "data/library/smart_actuator/smart_actuator.robotis.xm540-w270.json").read_text(encoding="utf-8"))
A = math.pi * (2.9 / 2) ** 2          # 一个 Ø2.9 孔的面积
M3 = math.pi * (3.0 / 2) ** 2          # M3 螺纹孔按公称直径开孔


def _port(comp, pid):
    return next(p for p in comp["ports"] if p["id"] == pid)


def _v(comp, name):
    return comp["params"][name]["value"]


def _spec(port):
    return {k: v["value"] for k, v in port["spec"].items()}


def _centers(comp, pid):
    """孔心落在端口面上的坐标（切孔体起点在面外 MARGIN 处，沿 dir 进板）"""
    out = []
    for c in S.solid(comp)["cut"]:
        if c["port"] == pid:
            out.append(tuple(round(c["base_mm"][k] + c["dir"][k] * S.MARGIN_MM, 6) for k in range(3)))
    return sorted(out)


def test_link_ports_holes_envelope_and_mass():
    lk = S.link(100, 24, 3, S.circle(12, 4, diameter_mm=2.9), S.circle(12, 4, thread="M3"))
    assert errors("component.schema.json", lk) == []
    a, b = _port(lk, "end_a"), _port(lk, "end_b")
    assert a["frame"] == {"origin_mm": [-50.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0]}
    assert b["frame"] == {"origin_mm": [50.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0]}
    assert (a["motion"], b["motion"]) == ("rotating", "stationary")
    assert _spec(a) == {"hole_count": 4, "pcd_mm": 12.0, "hole_angle_offset_deg": 0.0, "hole_kind": "through",
                        "hole_diameter_mm": 2.9}
    assert _spec(b)["thread"] == "M3" and _spec(b)["hole_kind"] == "threaded"
    assert _centers(lk, "end_a") == sorted([(-44.0, 0.0, 0.0), (-50.0, 6.0, 0.0), (-56.0, 0.0, 0.0), (-50.0, -6.0, 0.0)])
    env = lk["envelope"]["parts"][0]
    assert (env["shape"], env["width_mm"]["value"], env["height_mm"]["value"], env["length_mm"]["value"]) == ("box", 124, 24, 3)
    vol = 124 * 24 * 3 - 4 * A * 3 - 4 * M3 * 3
    assert S.volume_mm3(lk) == pytest.approx(vol)
    assert _v(lk, "mass_kg") == pytest.approx(2700 * vol * 1e-9, abs=1e-5)
    assert all(p["method"] == "computed" for p in lk["params"].values())


def test_link_end_b_on_the_opposite_face():
    lk = S.link(80, 24, 4, S.circle(12, 4, diameter_mm=2.9), S.circle(12, 4, diameter_mm=2.9), end_b_opposite=True,
                material="steel")
    assert _port(lk, "end_b")["frame"] == {"origin_mm": [40.0, 0.0, 4.0], "axis": [0.0, 0.0, -1.0]}
    assert _centers(lk, "end_b")[0][2] == 4.0                       # 孔从对面进板
    assert _v(lk, "mass_kg") == pytest.approx(7850 * (104 * 24 * 4 - 8 * A * 4) * 1e-9, abs=1e-5)


def test_u_bracket_for_xm540_copies_both_horns():
    base = S.mating(_port(XM540, "mount_bottom"), "XM540 底面")
    ub = S.u_bracket_for(XM540, height_mm=40, width_mm=32, thickness_mm=3, base=base)
    assert errors("component.schema.json", ub) == []
    assert _v(ub, "inner_width_mm") == 49.0                         # 输出法兰 z = 0、惰轮法兰 z = −49
    sa, sb, bs = _port(ub, "side_a"), _port(ub, "side_b"), _port(ub, "base")
    assert sa["frame"] == {"origin_mm": [24.5, 0.0, 40.0], "axis": [1.0, 0.0, 0.0]}
    assert sb["frame"] == {"origin_mm": [-24.5, 0.0, 40.0], "axis": [-1.0, 0.0, 0.0]}
    assert bs["frame"] == {"origin_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0]}
    for p in (sa, sb):                                               # 舵盘 8 × M2.5 螺纹孔 → 8 × Ø2.9 间隙孔
        want = {"hole_count": 8, "pcd_mm": 22.0, "hole_angle_offset_deg": 0.0, "hole_kind": "through",
                "hole_diameter_mm": 2.9}
        if p is sa:                                                  # 输出侧让开 Ø10 凸台：中心孔 Ø11（第 7 节）
            want["center_hole_diameter_mm"] = 11.0
            assert "boss Ø10 + 1 mm" in p["spec"]["center_hole_diameter_mm"]["source"]["formula"]
        assert _spec(p) == want
        assert p["motion"] == "rotating"
        assert "ISO 273" in p["spec"]["hole_diameter_mm"]["source"]["formula"]
    assert _spec(bs) == {"hole_count": 4, "pattern": "rect", "pitch_x_mm": 20.0, "pitch_y_mm": 16.0, "hole_diameter_mm": 2.9}
    assert bs["motion"] == "stationary"
    c = _centers(ub, "side_a")                                       # 侧板孔在 x = 24.5 面上，分度圆 22 绕 (z = 40, y = 0)
    assert (24.5, 0.0, 40.0) in c                                    # 中心孔
    c.remove((24.5, 0.0, 40.0))
    assert all(x == 24.5 and math.hypot(z - 40, y) == pytest.approx(11) for x, y, z in c) and len(c) == 8
    assert len(_centers(ub, "side_b")) == 8                          # 惰轮侧没有凸台，不开中心孔
    assert _centers(ub, "base") == sorted([(-10.0, -8.0, 0.0), (10.0, -8.0, 0.0), (10.0, 8.0, 0.0), (-10.0, 8.0, 0.0)])
    env = ub["envelope"]["parts"][0]
    assert (env["width_mm"]["value"], env["height_mm"]["value"], env["length_mm"]["value"]) == (55, 32, 56)
    vol = 55 * 32 * 3 + 2 * 3 * 32 * 53 - 20 * A * 3 - math.pi * 5.5 ** 2 * 3
    assert S.volume_mm3(ub) == pytest.approx(vol)


def test_flange_plate():
    fp = S.flange_plate(44, 5, S.circle(22, 8, diameter_mm=2.9), S.circle(34, 4, thread="M3", offset_deg=22.5))
    assert errors("component.schema.json", fp) == []
    assert _port(fp, "face_a")["frame"] == {"origin_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0]}
    assert _port(fp, "face_b")["frame"] == {"origin_mm": [0.0, 0.0, 5.0], "axis": [0.0, 0.0, -1.0]}
    first = _centers(fp, "face_b")
    assert any(x == pytest.approx(17 * math.cos(math.radians(22.5))) and y == pytest.approx(17 * math.sin(math.radians(22.5)))
               for x, y, _ in first)
    assert S.volume_mm3(fp) == pytest.approx(math.pi * 22 ** 2 * 5 - 8 * A * 5 - 4 * M3 * 5)


def test_mating_rules_follow_iso273_both_ways():
    threaded = {"type": "mechanical.flange", "spec": {"pcd_mm": {"value": 30}, "hole_count": {"value": 6},
                                                       "hole_kind": {"value": "threaded"}, "thread": {"value": "M4"}}}
    h = S.mating(threaded)
    assert (h.kind, h.diameter_mm, h.pcd_mm, h.count) == ("through", 4.5, 30.0, 6)
    through = {"type": "mechanical.flange", "spec": {"pcd_mm": {"value": 30}, "hole_count": {"value": 6},
                                                      "hole_kind": {"value": "through"}, "hole_diameter_mm": {"value": 5.6}}}
    assert (S.mating(through).kind, S.mating(through).thread) == ("threaded", "M5")


@pytest.mark.parametrize(("make", "why"), [
    (lambda: S.link(100, 10, 3, S.circle(22, 8, diameter_mm=2.9), S.circle(16, 4, thread="M3")), "离板边不到 3 mm"),
    (lambda: S.link(0, 24, 3, S.circle(12, 4, diameter_mm=2.9), S.circle(12, 4, diameter_mm=2.9)), "尺寸要为正：孔心距"),
    (lambda: S.link(14, 24, 3, S.circle(12, 4, diameter_mm=2.9), S.circle(12, 4, diameter_mm=2.9)), "相距太近"),
    (lambda: S.flange_plate(25, 5, S.circle(22, 8, diameter_mm=2.9), S.circle(10, 4, thread="M3")), "离外圆不到 3 mm"),
    (lambda: S.flange_plate(60, 5, S.circle(22, 8, diameter_mm=2.9), S.circle(22, 8, thread="M3")), "相距太近"),
    (lambda: S.u_bracket(49, 10, 32, 3, S.circle(22, 8, diameter_mm=2.9), S.circle(22, 8, diameter_mm=2.9),
                         S.rect(20, 16, diameter_mm=2.9)), "孔不能碰底板"),
    (lambda: S.u_bracket(20, 40, 32, 3, S.circle(22, 8, diameter_mm=2.9), S.circle(22, 8, diameter_mm=2.9),
                         S.rect(20, 16, diameter_mm=2.9)), "底板两侧板之间"),
    (lambda: S.u_bracket_for({"model": "X", "ports": []}, 40, 32, 3, S.rect(20, 16, diameter_mm=2.9)), "没有同轴、反向"),
    (lambda: S.mating({"type": "mechanical.flange", "spec": {"hole_count": {"value": 4}}}, "甲"), "甲缺少分度圆"),
    (lambda: S.flange_plate(40, 3, S.circle(10, 12, diameter_mm=2.9), S.circle(30, 4, thread="M3")), "放不下"),
    (lambda: S.link(100, 24, 3, S.circle(12, 4, thread="M7"), S.circle(12, 4, thread="M3")), "不在 ISO 273"),
    (lambda: S.link(100, 24, 3, S.circle(12, 4, diameter_mm=2.9), S.circle(12, 4, thread="M3"), material="wood"), "材料"),
])
def test_bad_dimensions_are_refused_with_a_reason(make, why):
    with pytest.raises(S.StructuralError, match=why):
        make()


def test_same_input_same_part_and_ids_differ_by_holes():
    a = S.link(100, 24, 3, S.circle(12, 4, diameter_mm=2.9), S.circle(12, 4, diameter_mm=2.9))
    b = S.link(100, 24, 3, S.circle(12, 4, diameter_mm=2.9), S.circle(12, 4, diameter_mm=2.9))
    c = S.link(100, 24, 3, S.circle(12, 4, diameter_mm=2.9), S.circle(12, 4, thread="M3"))
    assert a == b and a["id"] != c["id"] and a["model"].startswith("LK-100x24x3-")


def test_generated_parts_land_in_the_structural_leaves():
    tree = T.load()
    parts = [S.link(100, 24, 3, S.circle(12, 4, diameter_mm=2.9), S.circle(12, 4, diameter_mm=2.9)),
             S.u_bracket_for(XM540, 40, 32, 3, S.rect(20, 16, diameter_mm=2.9)),
             S.flange_plate(44, 5, S.circle(22, 8, diameter_mm=2.9), S.circle(34, 4, thread="M3", offset_deg=22.5))]
    groups = T.classify(tree, parts)
    assert [len(groups[k]) for k in ("st_link", "st_u_bracket", "st_flange_plate")] == [1, 1, 1]


def test_center_hole_rules():
    """第 7 节：照对接端口开孔时让开对面凸台；人给的中心孔与螺栓孔太近时拒绝；法兰盘两面共用一个中心孔"""
    out = S.mating(_port(XM540, "output_flange"), "XM540 输出", XM540)
    assert out.center_d == 11.0
    assert S.mating(_port(XM540, "output_flange"), "XM540 输出").center_d is None     # 不给零件就不判
    assert S.mating(_port(XM540, "idler_flange"), "XM540 惰轮", XM540).center_d is None
    assert S.protrusion(XM540, _port(XM540, "mount_bottom")) is None                  # 不沿 z 轴的端口不判
    with pytest.raises(S.StructuralError, match="中心孔 Ø16 离螺栓孔不到 2 mm"):
        S.flange_plate(50, 5, S.Holes("circle", 8, "through", 2.9, pcd_mm=22, center_d=16),
                       S.circle(34, 4, thread="M3"))
    fp = S.flange_plate(50, 5, out, S.circle(36, 4, thread="M3"))
    assert _spec(_port(fp, "face_a"))["center_hole_diameter_mm"] == 11.0
    assert _spec(_port(fp, "face_b"))["center_hole_diameter_mm"] == 11.0              # 同一个通孔
    centre = [c for c in S.solid(fp)["cut"] if c["port"] == "center"]
    assert len(centre) == 1 and centre[0]["radius_mm"] == 5.5
    assert errors("component.schema.json", fp) == []
    plate = math.pi * 25 ** 2 * 5 - 8 * math.pi * 1.45 ** 2 * 5 - 4 * math.pi * 1.5 ** 2 * 5 - math.pi * 5.5 ** 2 * 5
    assert S.volume_mm3(fp) == pytest.approx(plate)
