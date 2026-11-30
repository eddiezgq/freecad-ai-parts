"""结构件实体（ADR-0142 第 2 步）：FreeCAD 造出的实体体积与手算一致，外接盒与包络一致；
每个端口位置上真有孔组，孔数、孔径对。不联网、不调用 LLM。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

pytestmark = pytest.mark.freecad
FreeCAD = pytest.importorskip("FreeCAD")

from engine import structural as S
from freecad_addon.fc.shapes import component_shape

ROOT = Path(__file__).resolve().parents[1]
XM540 = json.loads((ROOT / "data/library/smart_actuator/smart_actuator.robotis.xm540-w270.json").read_text(encoding="utf-8"))


def _parts():
    base = S.mating(next(p for p in XM540["ports"] if p["id"] == "mount_bottom"), "XM540 底面")
    return {
        "link": S.link(100, 24, 3, S.circle(12, 4, diameter_mm=2.9), S.circle(12, 4, thread="M3")),
        "link_opposite": S.link(80, 26, 4, S.circle(12, 4, diameter_mm=2.9), S.circle(16, 4, diameter_mm=3.4),
                                end_b_opposite=True, material="steel"),
        "u_bracket": S.u_bracket_for(XM540, 40, 32, 3, base),
        "flange_plate": S.flange_plate(44, 5, S.circle(22, 8, diameter_mm=2.9),
                                       S.circle(34, 4, thread="M3", offset_deg=22.5)),
        "flange_center": S.flange_plate(50, 5, S.mating(next(p for p in XM540["ports"] if p["id"] == "output_flange"),
                                                        "XM540 输出", XM540), S.circle(36, 4, thread="M3")),
    }


def _envelope_box(comp):
    p = comp["envelope"]["parts"][0]
    t = p["length_mm"]["value"]
    if p["shape"] == "cylinder":
        r = p["diameter_mm"]["value"] / 2
        return (-r, -r, 0.0, r, r, t)
    w, h = p["width_mm"]["value"], p["height_mm"]["value"]
    return (-w / 2, -h / 2, 0.0, w / 2, h / 2, t)


@pytest.mark.parametrize("name", list(_parts()))
def test_solid_volume_bbox_and_holes(name):
    comp = _parts()[name]
    shape = component_shape(comp)
    assert shape.isValid() and len(shape.Solids) == 1
    assert shape.Volume == pytest.approx(S.volume_mm3(comp), rel=1e-6)
    bb = shape.BoundBox
    assert (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax) == pytest.approx(_envelope_box(comp), abs=1e-6)
    t = comp["params"]["thickness_mm"]["value"]
    for port in comp["ports"]:
        holes = S.holes_of(port)
        cuts = [c for c in S.solid(comp)["cut"] if c["port"] == port["id"]]
        own = holes.center_d and comp["params"]["structural_kind"]["value"] != "flange_plate"   # 法兰盘两面共用一个中心孔
        assert len(cuts) == holes.count + (1 if own else 0)                                 # 中心孔（第 7 节七）
        o, a = port["frame"]["origin_mm"], port["frame"]["axis"]
        # 端口轴向指向本件实体（ADR-0142 第 6 节更正）：孔组中心沿轴向进去半个板厚是实体，开了中心孔的看孔外一点
        r = holes.center_d / 2 + 0.5 if holes.center_d else 0.0
        side = (0.0, 1.0, 0.0)
        probe = [o[k] + side[k] * r for k in range(3)]
        assert shape.isInside(FreeCAD.Vector(*[probe[k] + a[k] * t / 2 for k in range(3)]), 1e-6, True), port["id"]
        assert not shape.isInside(FreeCAD.Vector(*[probe[k] - a[k] * t / 2 for k in range(3)]), 1e-6, True), port["id"]
        for c in [c for c in cuts if c["radius_mm"] == holes.hole_d / 2]:                  # 螺栓孔
            centre = [c["base_mm"][k] + c["dir"][k] * S.MARGIN_MM for k in range(3)]          # 孔心在端口面上
            assert abs(sum((centre[k] - o[k]) * a[k] for k in range(3))) < 1e-9             # 与端口同一平面
            mid = FreeCAD.Vector(*[centre[k] + c["dir"][k] * t / 2 for k in range(3)])     # 板厚中间
            assert not shape.isInside(mid, 1e-6, True), (port["id"], centre)               # 孔是空的
            # 孔壁外 0.3 mm 是实体：沿孔组平面里与轴向垂直的一个方向偏出去
            side = (0.0, 1.0, 0.0)
            wall = FreeCAD.Vector(*[mid[k] + side[k] * (holes.hole_d / 2 + 0.3) for k in range(3)])
            assert shape.isInside(wall, 1e-6, True), (port["id"], centre)


def test_port_hole_circle_is_where_the_port_is():
    ub = _parts()["u_bracket"]
    shape = component_shape(ub)
    # 侧板 side_a：x = 24.5 面上，分度圆 Ø22 绕 (y = 0, z = 40)；孔心在板厚中间是空的
    for i in range(8):
        ang = math.radians(360 * i / 8)
        p = FreeCAD.Vector(24.5 + 1.5, 11 * math.sin(ang), 40 + 11 * math.cos(ang))
        assert not shape.isInside(p, 1e-6, True)
    assert not shape.isInside(FreeCAD.Vector(26.0, 0.0, 40.0), 1e-6, True)               # 输出侧让开凸台：中心孔 Ø11
    assert shape.isInside(FreeCAD.Vector(26.0, 0.0, 40.0 + 6.0), 1e-6, True)             # 孔外 0.5 mm 是实体
    assert shape.isInside(FreeCAD.Vector(-26.0, 0.0, 40.0), 1e-6, True)                  # 惰轮侧没有凸台：中心是实的
