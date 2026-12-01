"""开源整机模板放进 FreeCAD 文档（ADR-0142 第 8 节四、五）：每个连杆一个网格对象，放在一个组下；关节角变了只改位置。

几何在连杆坐标系里造一次（MuJoCo 的可视几何：网格照搬，盒、球、圆柱、胶囊、椭球用 Part 造再三角化），
位置由 TemplateModel.poses()（MuJoCo 正运动学）给。放进来的模板记在 PLACED 里，关节窗口按组名找。
"""

from __future__ import annotations

from freecad_addon.core.template_model import Body, Geom, TemplateModel

PLACED: dict[tuple[str, str], TemplateModel] = {}      # (文档名, 组名) → 模型
LISTENERS: list = []                                   # 放进新模板后通知（关节窗口刷新）
TESS_MM = 0.5


def _rot(q):
    import FreeCAD

    w, x, y, z = q
    return FreeCAD.Rotation(x, y, z, w)


def _primitive(g: Geom):
    import FreeCAD
    import Part

    s = g.size_mm
    if g.kind == "box":
        return Part.makeBox(2 * s[0], 2 * s[1], 2 * s[2], FreeCAD.Vector(-s[0], -s[1], -s[2]))
    if g.kind == "sphere":
        return Part.makeSphere(s[0])
    if g.kind == "cylinder":
        return Part.makeCylinder(s[0], 2 * s[1], FreeCAD.Vector(0, 0, -s[1]))
    if g.kind == "capsule":
        body = Part.makeCylinder(s[0], 2 * s[1], FreeCAD.Vector(0, 0, -s[1]))
        ends = [Part.makeSphere(s[0], FreeCAD.Vector(0, 0, z)) for z in (-s[1], s[1])]
        return body.fuse(ends)
    if g.kind == "ellipsoid":
        m = FreeCAD.Matrix()
        m.scale(s[0], s[1], s[2])
        return Part.makeSphere(1.0).transformGeometry(m)
    raise ValueError(g.kind)


def body_mesh(body: Body):
    """连杆坐标系里的网格（毫米）"""
    import FreeCAD
    import Mesh

    tris = []
    for g in body.geoms:
        place = FreeCAD.Placement(FreeCAD.Vector(*g.pos_mm), _rot(g.quat))
        if g.kind == "mesh":
            pts = [FreeCAD.Vector(*v) for v in g.vertices_mm]
            faces = g.faces
        else:
            pts, faces = _primitive(g).tessellate(TESS_MM)
        world = [place.multVec(p) for p in pts]
        tris += [[(world[i].x, world[i].y, world[i].z) for i in f] for f in faces]
    return Mesh.Mesh(tris)


def place(model: TemplateModel, label: str, doc=None) -> str:
    """把模板放进文档，返回组名"""
    import FreeCAD

    doc = doc or FreeCAD.ActiveDocument or FreeCAD.newDocument("FapTemplates")
    grp = doc.addObject("App::DocumentObjectGroup", "Template")
    grp.Label = label
    poses = model.poses()
    for b in model.bodies:
        if not b.geoms:
            continue
        o = doc.addObject("Mesh::Feature", "TplLink")
        o.Label = f"{label} · {b.name}"
        o.Mesh = body_mesh(b)
        for prop, val in (("FapTemplate", grp.Name), ("FapBody", b.name)):
            o.addProperty("App::PropertyString", prop, "AI Parts")
            setattr(o, prop, val)
        pos, q = poses[b.id]
        o.Placement = FreeCAD.Placement(FreeCAD.Vector(*pos), _rot(q))
        rgba = next((g.rgba for g in b.geoms if g.rgba[3] > 0), (0.7, 0.7, 0.7, 1.0))
        if getattr(o, "ViewObject", None) is not None:
            o.ViewObject.ShapeColor = tuple(rgba[:3])
        grp.addObject(o)
    doc.recompute()
    PLACED[(doc.Name, grp.Name)] = model
    for fn in LISTENERS[:]:
        fn()
    return grp.Name


def links(doc, group: str) -> dict[str, object]:
    return {o.FapBody: o for o in doc.Objects if getattr(o, "FapTemplate", None) == group}


def update(doc, group: str) -> None:
    """按模型当前关节角改各连杆的位置"""
    import FreeCAD

    model = PLACED[(doc.Name, group)]
    poses = model.poses()
    objs = links(doc, group)
    for b in model.bodies:
        o = objs.get(b.name)
        if o is None:
            continue
        pos, q = poses[b.id]
        o.Placement = FreeCAD.Placement(FreeCAD.Vector(*pos), _rot(q))


def set_joints(doc, group: str, values: dict[str, float]) -> dict[str, float]:
    model = PLACED[(doc.Name, group)]
    model.set(values)
    update(doc, group)
    return model.angles()


def reset(doc, group: str) -> dict[str, float]:
    model = PLACED[(doc.Name, group)]
    model.reset()
    update(doc, group)
    return model.angles()


def placed(doc_names=None) -> list[tuple[str, str]]:
    """还在文档里的模板 (文档名, 组名)；文档或组没了的从登记里去掉"""
    import FreeCAD

    alive = []
    for key in list(PLACED):
        d, g = key
        if d in FreeCAD.listDocuments() and FreeCAD.getDocument(d).getObject(g) is not None:
            alive.append(key)
        else:
            del PLACED[key]
    return alive
