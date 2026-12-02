"""曲柄滑块冲压机构（三维装配体）：问渠 CAD 0.7.2 演示（对标表 1.10 力、1.11 弹簧、1.15 函数、1.17 测量）。

    <FreeCAD>/usr/bin/freecadcmd build_press.py   （输出同目录 punch-press.FCStd）

平面机构在 XZ 平面里，转轴都沿 Y。曲柄半径 30 mm、连杆 120 mm（中心距），冲头行程 60 mm，45 钢。
开始时曲柄朝上（上止点）：曲柄销 (0, 0, 30)，连杆下端（冲头销）(0, 0, −90)。下止点冲头销在 −150。
冲针下端在冲头销下 80 mm：上止点 −170，下止点 −230。工件上表面 −227：下止点前 3 mm（冲头位移 −57 mm 起）开始接触。
零件：机架（底座、立柱、横梁、弹簧支架，固定）、工件（固定）、曲柄、连杆、冲头。
关节：曲柄—机架、连杆—曲柄、冲头—连杆 三个转动副（轴 Y），冲头—机架 移动副（轴 Z）。
弹簧挂点：机架支架上的顶点 (40, 0, −40)，冲头右上角的顶点 (15, 0, −80)（都在 y = 0 面上，方便在视图里点选）。
"""

from __future__ import annotations

import os

import FreeCAD as App
import Materials
import Part

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "punch-press.FCStd")
V = App.Vector


def box(x0, y0, z0, x1, y1, z1):
    return Part.makeBox(x1 - x0, y1 - y0, z1 - z0, V(x0, y0, z0))


def cyl_y(r, x, z, y0, y1):
    return Part.makeCylinder(r, y1 - y0, V(x, y0, z), V(0, 1, 0))


def main():
    doc = App.newDocument("PunchPress")
    mm = Materials.MaterialManager()
    steel = next(m for m in (mm.getMaterial(u) for u in mm.Materials) if m.Name == "Steel-1C45")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    asm.Label = "曲柄滑块冲压机构"
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    # 机架：底座、立柱（x = −80）、上横梁（托住曲柄轴）、冲头导轨两侧板、弹簧支架（顶点 (40, 0, −40)）
    frame = (box(-120, -40, -280, 120, 60, -260)
             .fuse(box(-100, -40, -280, -80, 60, 60))
             .fuse(box(-100, 20, 20, 20, 60, 40))
             .fuse(box(-45, 20, -175, -20, 60, -60)).fuse(box(20, 20, -175, 45, 60, -60))   # 导轨板在冲头后面
             .fuse(box(40, 0, -45, 70, 10, -40)).fuse(box(45, 0, -60, 70, 20, -45)))
    work = box(-40, -30, -260, 40, 50, -227)
    crank = cyl_y(40, 0, 0, 10, 20).fuse(cyl_y(8, 0, 0, 20, 40))                  # 曲柄盘 + 轴（伸进横梁）
    crank = crank.fuse(cyl_y(6, 0, 30, 0, 10))                                        # 曲柄销（前伸，接连杆）
    rod = box(-6, -10, -90, 6, 0, 30).fuse(cyl_y(9, 0, 30, -10, 0)).fuse(cyl_y(9, 0, -90, -10, 0))
    punch = box(-15, 0, -130, 15, 20, -80).fuse(box(-5, 5, -170, 5, 15, -130))       # 冲头体 + 冲针（下端 −170）
    punch = punch.fuse(cyl_y(6, 0, -90, -10, 0))                                      # 冲头销（前伸，接连杆）
    parts = {}
    for name, label, shp in (("Frame", "机架", frame), ("Workpiece", "工件", work), ("Crank", "曲柄", crank),
                             ("Rod", "连杆", rod), ("Punch", "冲头", punch)):
        o = asm.newObject("Part::Feature", name)
        o.Shape = shp.removeSplitter()
        o.Label = label
        o.ShapeMaterial = steel
        parts[name] = o

    from freecad_addon.fc.assembly_modules import load

    JO, _ = load()
    for name in ("Frame", "Workpiece"):
        g = jg.newObject("App::FeaturePython", "Ground_" + name)
        JO.GroundedJoint(g, parts[name])

    def joint(name, label, kind, a, b, at, z):
        j = jg.newObject("App::FeaturePython", name)
        JO.Joint(j, JO.JointTypes.index(kind))
        g = App.Placement(V(*at), App.Rotation(V(0, 0, 1), V(*z)))
        j.Detach1 = j.Detach2 = True
        j.Reference1 = [asm, [parts[a].Name + ".", parts[a].Name + "."]]
        j.Reference2 = [asm, [parts[b].Name + ".", parts[b].Name + "."]]
        j.Placement1 = parts[a].Placement.inverse() * g
        j.Placement2 = parts[b].Placement.inverse() * g
        j.Label = label

    joint("CrankBearing", "曲柄轴承", "Revolute", "Frame", "Crank", (0, 0, 0), (0, 1, 0))
    joint("CrankPin", "曲柄销", "Revolute", "Crank", "Rod", (0, 0, 30), (0, 1, 0))
    joint("PunchPin", "冲头销", "Revolute", "Rod", "Punch", (0, 0, -90), (0, 1, 0))
    joint("Guide", "冲头导轨", "Slider", "Frame", "Punch", (0, 10, -105), (0, 0, 1))
    doc.recompute()
    doc.saveAs(OUT)
    print("saved", OUT, {n: round(o.Shape.Volume) for n, o in parts.items()})


main()
