"""FreeCAD Assembly 工作台装配体 → 中性描述 → 多体模型（ADR-0097 D5a，补充九）。需要 FreeCAD，不需要界面。

只读 FreeCAD 里的事实（实体、材料、运动副坐标系），换算和检查都在 analysis/mbd/assembly.py。
"""

from __future__ import annotations

import FreeCAD as App
import Part

from analysis.mbd import assembly as A

SKIP_TYPES = {"Assembly::JointGroup", "Assembly::ViewGroup", "Assembly::BomGroup", "App::Origin", "App::Line", "App::Plane",
              "App::Point", "App::DocumentObjectGroup"}


def find_assembly(doc):
    for o in doc.Objects:
        if o.TypeId == "Assembly::AssemblyObject" and not any(p.TypeId == "Assembly::AssemblyObject" for p in o.InList):
            return o
    return None


def _density(obj):
    """(材料名, 密度 kg/m³)；没有材料属性时 (None, None)"""
    mat = getattr(obj, "ShapeMaterial", None)
    if mat is None:
        return None, None
    rho = mat.PhysicalProperties.get("Density") if hasattr(mat, "PhysicalProperties") else None
    if not rho:
        return mat.Name, None
    try:                                  # 细则-0.7.6 第十三节 4：PhysicalProperties 的字符串只有 6 位有效数字（2925.375 → 2925.38），取原值
        q = mat.getPhysicalValue("Density")
        return mat.Name, float(App.Units.Quantity(q).getValueAs("kg/m^3"))
    except Exception:  # noqa: BLE001 — 老版本没有 getPhysicalValue
        return mat.Name, float(App.Units.Quantity(rho).getValueAs("kg/m^3"))


def _leaves(obj):
    """一个装配件里带形状的“叶子”零件（App::Part 往下找；被别的子对象用掉的中间特征不算）"""
    lk = obj.getLinkedObject(True) if hasattr(obj, "getLinkedObject") else obj
    if lk.TypeId == "App::Part":
        group = [c for c in lk.Group if c.TypeId not in SKIP_TYPES]
        names = {c.Name for c in group}
        out = []
        for c in group:
            if any(p.Name in names for p in c.InList if p is not lk):
                continue                      # 被组里别的对象用掉了（例如布尔运算的输入）
            out += [(f"{c.Name}.{s}", leaf) for s, leaf in _leaves(c)] if c.TypeId == "App::Part" else [(f"{c.Name}.", c)]
        return out
    return [("", lk)]


def _solid_props(assembly, top, sub, leaf):
    shape = Part.getShape(assembly, f"{top.Name}.{sub}", needSubElement=False, transform=True)
    solids = shape.Solids
    if not solids:
        return None
    V = sum(s.Volume for s in solids)
    c = App.Vector()
    for s in solids:
        c += s.CenterOfMass * s.Volume
    c = c * (1.0 / V)
    I = [[0.0] * 3 for _ in range(3)]
    for s in solids:                          # 各实体对自身质心的张量 + 平行轴移到总质心（单位密度）
        M = s.MatrixOfInertia
        d = s.CenterOfMass - c
        dd = d.x * d.x + d.y * d.y + d.z * d.z
        dv = (d.x, d.y, d.z)
        for r in range(3):
            for k in range(3):
                I[r][k] += M.A[4 * r + k] + s.Volume * ((dd if r == k else 0.0) - dv[r] * dv[k])
    mat, rho = _density(leaf)
    return {"label": leaf.Label, "volume_mm3": V, "cm_mm": [c.x, c.y, c.z], "inertia_unit_mm5": I,
            "material": mat, "density_kg_m3": rho}


def _members(assembly):
    """装配体下面所有对象（含关节组里的关节）。不用 OutListRecursive：FreeCAD 1.1 里关节反过来引用装配体，
    OutListRecursive 报“cyclic dependency detected”"""
    seen, out, stack = {assembly.Name}, [], list(getattr(assembly, "Group", []))
    while stack:
        o = stack.pop(0)
        if o is None or o.Name in seen:
            continue
        seen.add(o.Name)
        out.append(o)
        if o.TypeId.startswith("Assembly::") or o.isDerivedFrom("App::DocumentObjectGroup"):
            stack.extend(getattr(o, "Group", []))
    return out


# 缺材料时给零件选的材料（细则-0.7.6 第十三节 2，对标 Adams 1.1）：FreeCAD 材料库里的名字（不写死 UUID）；自填密度另建材料
MATERIAL_CHOICES = (("钢", "Steel-Generic"), ("铝合金", "Aluminum-Generic"), ("铜", "Copper-Generic"),
                    ("ABS 塑料", "ABS-Generic"), ("PLA 塑料", "PLA-Generic"), ("尼龙 PA6", "PA6-Generic"))
DENSITY_MODEL = "454661e5-265b-4320-8e6f-fcf6223ac3af"   # FreeCAD 材料库的 Density 物理模型


def missing_material(assembly) -> list:
    """装配体里没设材料（或是 Default、没有密度）的零件实体对象，按出现顺序、不重复"""
    from analysis.mbd.assembly import DEFAULT_MATERIALS

    out, seen = [], set()
    for top in assembly.Group:
        if top.TypeId in SKIP_TYPES or top.TypeId.startswith("Assembly::") or not (hasattr(top, "Shape") or top.TypeId == "App::Link"):
            continue
        from freecad_addon.fc.template_assembly import mass_props

        if mass_props(top):
            continue
        for _sub, leaf in _leaves(top):
            name, rho = _density(leaf)
            if (name in DEFAULT_MATERIALS or not rho) and leaf.Name not in seen and getattr(leaf, "Shape", None) is not None \
                    and leaf.Shape.Solids:
                seen.add(leaf.Name)
                out.append(leaf)
    return out


def material(choice=None, density_kg_m3=None):
    """材料库里按名字取一个材料；给了密度就新建一个只有密度的材料（名字写上密度）"""
    import Materials

    if density_kg_m3 is not None:
        if density_kg_m3 <= 0:
            raise ValueError("密度要大于 0")
        m = Materials.Material()
        m.Name = f"Density {density_kg_m3:g} kg/m^3"                    # 名字取 6 位；数值写全（%g 只有 6 位有效数字，会差 1e-6）
        m.addPhysicalModel(DENSITY_MODEL)
        m.setPhysicalValue("Density", f"{float(density_kg_m3)!r} kg/m^3")
        return m
    same = [m for m in Materials.MaterialManager().Materials.values() if m.Name == choice]
    if same:                                      # 26.3 的加工材料里另有几张同名、没有密度的卡（Steel-Generic 等）：取有密度的
        return next((m for m in same if m.PhysicalProperties.get("Density")), same[0])
    raise ValueError(f"材料库里没有 {choice}")


def assign_material(objs, choice=None, density_kg_m3=None):
    """给这些零件设材料（覆盖原来的 Default）"""
    mat = material(choice, density_kg_m3)
    for o in objs:
        o.ShapeMaterial = mat


def describe(assembly, mass_overrides=None) -> dict:
    """装配体 → 中性描述（见 analysis/mbd/assembly.py）"""
    from freecad_addon.fc.assembly_modules import load, moving_part

    JointObject, UtilsAssembly = load()

    mass_overrides = mass_overrides or {}
    grounded, joints = set(), []
    for o in _members(assembly):
        proxy = getattr(o, "Proxy", None)
        if isinstance(proxy, JointObject.GroundedJoint) and o.ObjectToGround is not None:
            grounded.add(o.ObjectToGround.Name)
        elif isinstance(proxy, JointObject.Joint):
            if getattr(o, "Suppressed", False) or getattr(o, "Activated", True) is False:
                continue
            p1 = moving_part(UtilsAssembly, assembly, o.Reference1)
            p2 = moving_part(UtilsAssembly, assembly, o.Reference2)
            g1 = UtilsAssembly.getJcsGlobalPlc(o.Placement1, o.Reference1)
            g2 = UtilsAssembly.getJcsGlobalPlc(o.Placement2, o.Reference2)
            jd = {"id": o.Name, "label": o.Label, "type": o.JointType,
                  "part1": p1.Name if p1 else None, "part2": p2.Name if p2 else None,
                  "frame1": _frame(g1), "frame2": _frame(g2)}
            if o.JointType in ("Gears", "Belt", "Screw", "RackPinion"):     # 半径、导程（0.7.1 细则 V-1）
                jd["distance_mm"] = _mm(o.Distance)
                if hasattr(o, "Distance2"):
                    jd["distance2_mm"] = _mm(o.Distance2)
            joints.append(jd)
    parts = []
    for top in assembly.Group:
        if top.TypeId in SKIP_TYPES or top.TypeId.startswith("Assembly::"):
            continue
        if getattr(top, "Proxy", None) is not None and not hasattr(top, "Shape"):
            continue
        if not hasattr(top, "Shape") and top.TypeId != "App::Link":
            continue
        from freecad_addon.fc.template_assembly import mass_props

        given = mass_props(top)                    # 模板转来的零件：质量属性按 MJCF（0.7.3），不按网格估
        solids = [] if given else [sp for sp in (_solid_props(assembly, top, sub, leaf) for sub, leaf in _leaves(top)) if sp]
        part = {"id": top.Name, "label": top.Label, "grounded": top.Name in grounded, "solids": solids}
        if given:
            part["mass_props"] = given
        if top.Name in mass_overrides:
            part["mass_kg"] = float(mass_overrides[top.Name])
        parts.append(part)
    out = {"name": assembly.Label, "parts": parts, "joints": joints}
    if getattr(assembly, "FapCouplers", ""):        # 模板的关节联动（夹爪两指，0.7.3）
        import json

        out["couplers"] = json.loads(assembly.FapCouplers)
    return out


def _mm(v) -> float:
    """长度属性 → mm（FreeCAD 1.0 是 PropertyFloat，1.1 是 PropertyLength）"""
    return float(v.getValueAs("mm")) if hasattr(v, "getValueAs") else float(v)


def _frame(plc):
    r = plc.Rotation
    z, x = r.multVec(App.Vector(0, 0, 1)), r.multVec(App.Vector(1, 0, 0))
    return {"origin_mm": [plc.Base.x, plc.Base.y, plc.Base.z], "z": [z.x, z.y, z.z], "x": [x.x, x.y, x.z]}


def model_from_assembly(assembly, **kw):
    """装配体 → (mbd-model/1, 消息)；有问题抛 analysis.mbd.assembly.AssemblyError（列出全部问题）。
    kw 里给 meshes=[] 时收集齿轮啮合几何（算完用 analysis.mbd.assembly.mesh_forces 补啮合力）"""
    return A.to_model(describe(assembly, kw.pop("mass_overrides", None)), **kw)
