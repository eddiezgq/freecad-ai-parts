"""两级圆柱齿轮减速器（三维装配体，渐开线齿形）：问渠 CAD 0.7.1 虚拟样机演示（对标表 1.6 齿轮副）。

    <FreeCAD>/usr/bin/freecadcmd build_reducer.py   （输出同目录 gear-reducer.FCStd）

模数 2 mm、压力角 20°，齿宽 15 mm，45 钢：
  第一级 z = 20 / 40（节圆半径 20 / 40，中心距 60），第二级 z = 17 / 51（17 / 51，中心距 68），总传动比 2 × 3 = 6。
齿形用 FreeCAD 自带的渐开线齿轮（PartDesign/fcgear）。三根轴各是一个零件（轴 + 装在轴上的齿轮），箱体固定。
装配：箱体 Grounded；三根轴各一个转动副；两对齿轮各一个“齿轮”关节，半径取节圆半径 m·z/2。
"""

from __future__ import annotations

import math
import os

import FreeCAD as App
import Materials
import Part
from fcgear import fcgear, involute

M, ALPHA, WIDTH = 2.0, 20.0, 15.0
SHAFT_R = 8.0
STAGES = [(20, 40), (17, 51)]                       # (小齿轮齿数, 大齿轮齿数)
X = [0.0, M * (20 + 40) / 2, M * (20 + 40) / 2 + M * (17 + 51) / 2]     # 三根轴的 x：0、60、128
Z1, Z2 = 0.0, 25.0                                  # 第一级、第二级齿轮所在高度（齿轮下表面）
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gear-reducer.FCStd")


def gear_solid(z, x, zpos, phase_deg=0.0):
    w = fcgear.FCWireBuilder()
    involute.CreateExternalGear(w, M, z, math.radians(ALPHA), True)
    wire = Part.Wire([o.toShape() for o in w.wire])
    s = Part.Face(wire).extrude(App.Vector(0, 0, WIDTH))
    s.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), phase_deg)
    s.translate(App.Vector(x, 0, zpos))
    return s


def tooth_at(z, phase_deg, angle_deg):
    """相位 phase 的齿轮，在 angle 方向、节圆上是不是齿（不是就是齿槽）"""
    g = gear_solid(z, 0.0, 0.0, phase_deg)
    r = M * z / 2
    a = math.radians(angle_deg)
    return g.isInside(App.Vector(r * math.cos(a), r * math.sin(a), WIDTH / 2), 1e-6, True)


def mesh_phase(z_driver, ph_driver, z_driven):
    """主动轮在 +x 方向（朝从动轮）是齿还是槽；从动轮在 −x 方向要正好相反：返回从动轮的相位"""
    t = tooth_at(z_driver, ph_driver, 0.0)
    for ph in (0.0, 180.0 / z_driven):
        if tooth_at(z_driven, ph, 180.0) != t:
            return ph
    raise RuntimeError("找不到啮合相位")


def shaft(x, z0=-20.0, z1=60.0):
    return Part.makeCylinder(SHAFT_R, z1 - z0, App.Vector(x, 0, z0))


def main():
    doc = App.newDocument("GearReducer")
    steel = next(m for m in (Materials.MaterialManager().getMaterial(u) for u in Materials.MaterialManager().Materials)
                 if m.Name == "Steel-1C45")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    asm.Label = "两级齿轮减速器"
    jg = asm.newObject("Assembly::JointGroup", "Joints")

    ph_mid1 = mesh_phase(20, 0.0, 40)              # 第一级：输入小齿轮相位 0
    ph_out = mesh_phase(17, 0.0, 51)               # 第二级：中间轴小齿轮相位 0
    shapes = {
        "InputShaft": shaft(X[0]).fuse(gear_solid(20, X[0], Z1)),
        "IntermediateShaft": shaft(X[1]).fuse(gear_solid(40, X[1], Z1, ph_mid1)).fuse(gear_solid(17, X[1], Z2)),
        "OutputShaft": shaft(X[2]).fuse(gear_solid(51, X[2], Z2, ph_out)),
    }
    labels = {"InputShaft": "输入轴", "IntermediateShaft": "中间轴", "OutputShaft": "输出轴"}
    parts = {}
    for name, sh in shapes.items():
        o = asm.newObject("Part::Feature", name)
        o.Shape = sh.removeSplitter()
        o.Label = labels[name]
        o.ShapeMaterial = steel
        parts[name] = o
    # 箱体：底板 + 前后两块轴承座板（开轴孔），固定
    base = Part.makeBox(X[2] + 120, 140, 10, App.Vector(-60, -70, -40))
    walls = Part.makeBox(X[2] + 120, 10, 110, App.Vector(-60, -70, -40)).fuse(
        Part.makeBox(X[2] + 120, 10, 110, App.Vector(-60, 60, -40)))
    housing = base.fuse(walls)
    h = asm.newObject("Part::Feature", "Housing")
    h.Shape = housing.removeSplitter()
    h.Label = "箱体"
    h.ShapeMaterial = steel

    from freecad_addon.fc.assembly_modules import load

    JO, _ = load()
    g = jg.newObject("App::FeaturePython", "GroundedJoint")
    JO.GroundedJoint(g, h)

    def place(j, o1, o2, c1, c2):
        j.Detach1 = j.Detach2 = True
        j.Reference1 = [asm, [o1.Name + ".", o1.Name + "."]]
        j.Reference2 = [asm, [o2.Name + ".", o2.Name + "."]]
        j.Placement1 = o1.Placement.inverse() * App.Placement(App.Vector(*c1), App.Rotation())
        j.Placement2 = o2.Placement.inverse() * App.Placement(App.Vector(*c2), App.Rotation())

    for name, x in zip(("InputShaft", "IntermediateShaft", "OutputShaft"), X, strict=True):
        j = jg.newObject("App::FeaturePython", "Bearing_" + name)
        JO.Joint(j, JO.JointTypes.index("Revolute"))
        place(j, h, parts[name], (x, 0, 0), (x, 0, 0))
        j.Label = "轴承 " + labels[name]
    for k, ((za, zb), (a, b), zpos) in enumerate(zip(STAGES, (("InputShaft", "IntermediateShaft"), ("IntermediateShaft", "OutputShaft")),
                                                       (Z1, Z2), strict=True), start=1):
        j = jg.newObject("App::FeaturePython", f"GearStage{k}")
        JO.Joint(j, JO.JointTypes.index("Gears"))
        xa, xb = X[0 if a == "InputShaft" else 1], X[1 if b == "IntermediateShaft" else 2]
        place(j, parts[a], parts[b], (xa, 0, zpos), (xb, 0, zpos))
        j.Distance, j.Distance2 = M * za / 2, M * zb / 2
        j.Label = f"第{'一二'[k - 1]}级齿轮 z{za}/z{zb}"
    doc.recompute()
    doc.saveAs(OUT)
    print("saved", OUT, {n: round(o.Shape.Volume) for n, o in parts.items()}, "phases", ph_mid1, ph_out)


main()
