"""开源整机模板转成 FreeCAD 装配体（问渠 CAD 0.7.3 工业演示，Eddie 12-03“按建议”）。

模板放进文档时是“每个连杆一个网格对象 + MuJoCo 正运动学”，不是装配体，问渠动力学用不上。这里按当前关节角建：
- 一个 Assembly 装配体；没有关节的底座并成一个固定零件（Grounded）；
- 每个连杆一个 Part::Feature（形状由可视网格转来，摆在连杆位姿上），质量属性按 MJCF 的 <inertial> 存在零件上
  （FapMassKg、FapCmMm、FapInertia——连杆坐标系，零件挪了也对），问渠动力学直接用，不按网格体积 × 密度估；
- 每个关节一个装配体运动副（转动 → Revolute，滑动 → Slider），位置、轴向取 MuJoCo 的 xanchor、xaxis；
- 关节之间的一次等式约束（夹爪两指反向）存在装配体的 FapCouplers 上，导出动力学模型时变成传动比约束。
之后和自己建的装配体一样：模型树、加力元、加接触、边算边动。
"""

from __future__ import annotations

import json

import numpy as np

from assist.i18n import tr as T
from freecad_addon.core import template_mbd as TM


def _rot(q):
    import FreeCAD

    w, x, y, z = q
    return FreeCAD.Rotation(x, y, z, w)


def _shape(mesh):
    import Part

    sh = Part.Shape()
    sh.makeShapeFromMesh(mesh.Topology, 0.01)
    try:
        solid = Part.makeSolid(Part.Shell(sh.Faces))
    except Exception:  # noqa: BLE001 — 网格不封闭时用壳，显示和动力学（质量属性另给）都够用
        return sh
    return solid if solid.isValid() and solid.Volume > 0 else sh


def _local_props(b, placement):
    """地面系的质心、惯量 → 零件坐标系（零件之后挪动，describe 再按零件位置转回地面系）"""
    import FreeCAD

    inv = placement.inverse()
    c = inv.multVec(FreeCAD.Vector(*b["cm_mm"]))
    R = np.array(placement.Rotation.Matrix.A).reshape(4, 4)[:3, :3]
    I = b["inertia_kg_m2"]
    Iw = np.array([[I["ixx"], I["ixy"], I["ixz"]], [I["ixy"], I["iyy"], I["iyz"]], [I["ixz"], I["iyz"], I["izz"]]])
    Il = R.T @ Iw @ R
    return [c.x, c.y, c.z], [float(Il[0, 0]), float(Il[1, 1]), float(Il[2, 2]),
                             float(Il[0, 1]), float(Il[0, 2]), float(Il[1, 2])]


def to_assembly(doc, group: str, label: str | None = None):
    """把放进来的模板组转成装配体，返回装配体对象。模板组原样留着（藏起来）"""
    import FreeCAD

    from freecad_addon.fc import template_doc as TD
    from freecad_addon.fc.assembly_modules import load

    JO, _ = load()
    key = (doc.Name, group)
    tm = TD.PLACED.get(key)
    if tm is None:
        raise ValueError("这个模板的模型不在本机缓存里（关节窗口里点“重新下载”）")
    grp = doc.getObject(group)
    label = label or T("{} 装配体").format(grp.Label)
    lk = TM.links(tm)
    by_body = {b.id: b for b in tm.bodies}
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    asm.Label = label
    jg = asm.newObject("Assembly::JointGroup", "Joints")

    # 地面：没有关节的连杆（底座）并成一个零件
    import Mesh

    poses = tm.poses()
    base = Mesh.Mesh()
    for bid in lk["ground_bodies"]:
        b = by_body.get(bid)
        if b is None or not b.geoms:
            continue
        mm = TD.body_mesh(b)
        pos, q = poses[bid]
        mm.Placement = FreeCAD.Placement(FreeCAD.Vector(*pos), _rot(q))
        base.addMesh(mm)
    gpart = asm.newObject("Part::Feature", "Base")
    gpart.Label = T("{} · 底座").format(grp.Label)
    gpart.Shape = _shape(base)
    if getattr(gpart, "ViewObject", None) is not None:
        gpart.ViewObject.DisplayMode = "Shaded"
    gnd = jg.newObject("App::FeaturePython", "GroundedJoint")
    JO.GroundedJoint(gnd, gpart)

    parts = {"ground": gpart}
    for b in lk["bodies"]:
        body = by_body[b["mj_body"]]
        p = asm.newObject("Part::Feature", "Link")
        p.Label = body.name.split("/")[-1]
        plc = FreeCAD.Placement(FreeCAD.Vector(*b["pos_mm"]), _rot(b["quat"]))
        if body.geoms:
            p.Shape = _shape(TD.body_mesh(body))
        p.Placement = plc
        cm, inertia = _local_props(b, plc)
        for prop, typ, val in (("FapMassKg", "App::PropertyFloat", b["mass_kg"]),
                               ("FapCmMm", "App::PropertyVector", FreeCAD.Vector(*cm)),
                               ("FapInertia", "App::PropertyFloatList", inertia),
                               ("FapSource", "App::PropertyString", f"MJCF {tm.path.name}：{body.name} 的 <inertial>")):
            p.addProperty(typ, prop, "AI Parts", "质量属性（来自模板，问渠动力学直接用）")
            setattr(p, prop, val)
        rgba = next((g.rgba for g in body.geoms if g.rgba[3] > 0), None)
        vo = getattr(p, "ViewObject", None)
        if vo is not None:
            if rgba:
                vo.ShapeColor = tuple(rgba[:3])
            vo.DisplayMode = "Shaded"              # 网格转来的面很多，带边线显示全是三角形边
        parts[b["id"]] = p

    kinds = {"revolute": 1, "translational": 3, "fixed": 0}
    names = {}
    for j in lk["joints"]:
        o = jg.newObject("App::FeaturePython", j["id"])
        JO.Joint(o, kinds[j["type"]])
        o.Label = j["id"]
        a, c = parts[j["body_i"]], parts[j["body_j"]]
        z = FreeCAD.Vector(*(j.get("axis") or (0, 0, 1)))
        g = FreeCAD.Placement(FreeCAD.Vector(*j["point_mm"]), FreeCAD.Rotation(FreeCAD.Vector(0, 0, 1), z))
        o.Detach1 = o.Detach2 = True
        o.Reference1 = [asm, [a.Name + ".", a.Name + "."]]
        o.Reference2 = [asm, [c.Name + ".", c.Name + "."]]
        o.Placement1 = a.Placement.inverse() * g
        o.Placement2 = c.Placement.inverse() * g
        names[j["id"]] = o.Name
    asm.addProperty("App::PropertyString", "FapCouplers", "AI Parts", "关节联动（来自模板的等式约束，JSON）")
    asm.FapCouplers = json.dumps([{**c, "joint_i": names[c["joint_i"]], "joint_j": names[c["joint_j"]]}
                                  for c in lk["couplers"]])
    asm.addProperty("App::PropertyString", "FapTemplateGroup", "AI Parts", "从哪个模板组转来")
    asm.FapTemplateGroup = group
    for o in grp.Group:
        vo = getattr(o, "ViewObject", None)
        if vo is not None:
            vo.Visibility = False
    doc.recompute()
    return asm


def mass_props(part) -> dict | None:
    """零件上存的质量属性 → 地面系 {"mass_kg", "cm_mm", "inertia_kg_m2": 3×3}；没有就 None"""
    if not hasattr(part, "FapMassKg"):
        return None
    plc = part.Placement
    c = plc.multVec(part.FapCmMm)
    R = np.array(plc.Rotation.Matrix.A).reshape(4, 4)[:3, :3]
    ixx, iyy, izz, ixy, ixz, iyz = part.FapInertia
    Il = np.array([[ixx, ixy, ixz], [ixy, iyy, iyz], [ixz, iyz, izz]])
    return {"mass_kg": float(part.FapMassKg), "cm_mm": [c.x, c.y, c.z], "inertia_kg_m2": (R @ Il @ R.T).tolist(),
            "source": part.FapSource}
