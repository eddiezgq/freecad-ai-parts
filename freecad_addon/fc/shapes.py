"""由布局场景生成 FreeCAD 实体（ADR-0032）：包络各段合并，减去 cyl_female 孔，再按实例位姿放置。

只能在 FreeCAD 的 Python 中导入。
"""

from __future__ import annotations

import FreeCAD
import Part

from freecad_addon.core.geometry import bores, part_extent, parts
from freecad_addon.core.pose import Pose, dot

# 孔从孔口前 MARGIN 处开始、贯穿时多切 MARGIN，避免与包络端面共面导致布尔运算残片
MARGIN_MM = 1.0


def vec(v) -> FreeCAD.Vector:
    return FreeCAD.Vector(float(v[0]), float(v[1]), float(v[2]))


def placement(pose: Pose) -> FreeCAD.Placement:
    w, x, y, z = pose.rotation
    return FreeCAD.Placement(vec(pose.translation), FreeCAD.Rotation(x, y, z, w))


def part_solid(p) -> Part.Shape:
    if p.shape == "cylinder":
        return Part.makeCylinder(p.diameter / 2, p.length, FreeCAD.Vector(0, 0, p.z_start))
    return Part.makeBox(p.width, p.height, p.length, FreeCAD.Vector(-p.width / 2, -p.height / 2, p.z_start))


def _fuse(solids: list) -> Part.Shape:
    shape = solids[0]
    for s in solids[1:]:
        shape = shape.fuse(s)
    return shape.removeSplitter() if len(solids) > 1 else shape


def bore_solid(comp: dict, bore) -> Part.Shape:
    """孔的切除体：从孔口前 MARGIN 起，长度为 depth（未知时贯穿包络）。"""
    if bore.depth is not None:
        length = bore.depth
    else:
        far = max(part_extent(p, Pose(), bore.axis)[1] for p in parts(comp))
        length = max(0.0, far - dot(bore.origin, bore.axis))
    start = vec(bore.origin) - vec(bore.axis) * MARGIN_MM
    extra = MARGIN_MM * (2 if bore.depth is None else 1)
    return Part.makeCylinder(bore.diameter / 2, length + extra, start, vec(bore.axis))


def _primitive(p: dict, extra: float = 0.0) -> Part.Shape:
    if p["shape"] == "box":
        return Part.makeBox(*p["size_mm"], vec(p["min_mm"]))
    if p["shape"] == "prism":                          # y–z 面内的多边形沿 x 拉伸（夹具元件的 V 槽，ADR-0164）
        pts = [vec((p["x0_mm"], y, z)) for y, z in p["points_yz_mm"]]
        face = Part.Face(Part.makePolygon(pts + [pts[0]]))
        return face.extrude(vec((p["length_mm"], 0.0, 0.0)))
    if p["shape"] == "bar":                            # 压臂：水平长条，起点一端为半圆（绕缸轴转），底面在 start 的 z
        import math

        x0, y0, z0 = p["start_mm"]
        x1, y1, _ = p["end_mm"]
        w, h = p["width_mm"], p["height_mm"]
        length = math.hypot(x1 - x0, y1 - y0)
        bar = Part.makeCylinder(w / 2, h, vec((0.0, 0.0, 0.0)))
        if length > 0:
            bar = bar.fuse(Part.makeBox(length + w / 2, w, h, vec((0.0, -w / 2, 0.0))))
        bar.rotate(vec((0.0, 0.0, 0.0)), vec((0.0, 0.0, 1.0)), math.degrees(math.atan2(y1 - y0, x1 - x0)))
        bar.translate(vec((x0, y0, z0)))
        return bar
    return Part.makeCylinder(p["radius_mm"], p["length_mm"] + extra, vec(p["base_mm"]), vec(p["dir"]))


def structural_shape(comp: dict) -> Part.Shape:
    """结构件（ADR-0142 第 2 步）：照 engine.structural.solid 的描述造实体——板相加、孔相减。
    孔的切除体从端口面外 MARGIN 起，穿过板厚再多 MARGIN。"""
    from engine.structural import MARGIN_MM, solid

    d = solid(comp)
    shape = _fuse([_primitive(p) for p in d["add"]])
    for c in d["cut"]:
        shape = shape.cut(_primitive(c, 2 * MARGIN_MM))
    return shape.removeSplitter()


def fixture_shape(comp: dict) -> Part.Shape:
    """夹具元件（ADR-0164）：照 engine.fixture.elements.solid 的描述造实体；孔网的孔只做显示。"""
    from engine.fixture.elements import solid

    d = solid(comp)
    shape = _fuse([_primitive(p) for p in d["add"]])
    for c in d["cut"]:
        shape = shape.cut(_primitive(c))
    return shape.removeSplitter()


def component_shape(comp: dict) -> Part.Shape:
    """组件坐标系中的包络实体（已减去孔）；结构件、夹具元件按参数造出真实形状。"""
    if comp.get("category") == "structural":
        return structural_shape(comp)
    if comp.get("category") == "fixture_element":
        return fixture_shape(comp)
    shape = _fuse([part_solid(p) for p in parts(comp)])
    for b in bores(comp):
        shape = shape.cut(bore_solid(comp, b))
    return shape


def instance_shape(comp: dict, pose: Pose) -> Part.Shape:
    shape = component_shape(comp).copy()
    shape.Placement = placement(pose)
    return shape
