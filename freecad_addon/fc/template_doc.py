"""开源整机模板放进 FreeCAD 文档（ADR-0142 第 8 节四、五）：每个连杆一个网格对象，放在一个组下；关节角变了只改位置。

几何在连杆坐标系里造一次（MuJoCo 的可视几何：网格照搬，盒、球、圆柱、胶囊、椭球用 Part 造再三角化），
位置由 TemplateModel.poses()（MuJoCo 正运动学）给。放进来的模板记在 PLACED 里，关节窗口按组名找。
"""

from __future__ import annotations

from freecad_addon.core.template_model import Body, Geom, TemplateModel

PLACED: dict[tuple[str, str], TemplateModel] = {}      # (文档名, 组名) → 模型
SWAPS: dict[tuple[str, str], dict[str, dict]] = {}     # (文档名, 组名) → {关节名: {"component", "object", "parent", "local"}}（第 9 节）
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


def _world(model: TemplateModel, parent: int):
    """上一个连杆的位姿（id 0 是大地，不动）"""
    import FreeCAD

    if parent <= 0:
        return FreeCAD.Placement()
    pos, q = model.poses()[parent]
    return FreeCAD.Placement(FreeCAD.Vector(*pos), _rot(q))


def output_frame(comp: dict) -> tuple[tuple, tuple] | None:
    """执行器输出端口（转动的 out 端口）在零件坐标系里的原点（毫米）、轴向；库里没登记就是 None（不编）"""
    for p in comp.get("ports", []):
        if p.get("dir") == "out" and p.get("motion") == "rotating" and p.get("frame"):
            return tuple(p["frame"]["origin_mm"]), tuple(p["frame"]["axis"])
    return None


def swap(doc, group: str, joint: str, comp: dict, settings: dict | None = None) -> str | None:
    """把模板的一个转动关节换成库里的执行器（ADR-0142 第 9 节一）：输出端面放在关节位置、输出轴对准关节轴，
    外壳跟着关节的上一个连杆走。原来换过的先撤掉。返回新对象名；库里没登记输出端口位置的，只记换件、
    3D 里不放（放哪儿不知道，不编），返回 None。"""
    import FreeCAD

    from freecad_addon.fc.shapes import component_shape

    model = PLACED[(doc.Name, group)]
    unswap(doc, group, joint)
    anchor, axis, parent = model.joint_frame(joint)
    frame = output_frame(comp)
    if frame is None:
        SWAPS.setdefault((doc.Name, group), {})[joint] = {
            "component": comp["id"], "object": None, "parent": parent, "local": None,
            "settings": dict(settings or {}), "result": None}
        return None
    origin, out_axis = frame
    rot = FreeCAD.Rotation(FreeCAD.Vector(*out_axis), FreeCAD.Vector(*axis))
    world = FreeCAD.Placement(FreeCAD.Vector(*anchor) - rot.multVec(FreeCAD.Vector(*origin)), rot)
    o = doc.addObject("Part::Feature", "TplActuator")
    o.Shape = component_shape(comp)
    o.Label = f"{doc.getObject(group).Label} · {joint} · {comp.get('model', comp['id'])}"
    for prop, val in (("FapTemplate", group), ("FapJoint", joint), ("FapComponent", comp["id"])):
        o.addProperty("App::PropertyString", prop, "AI Parts")
        setattr(o, prop, val)
    o.Placement = world
    if getattr(o, "ViewObject", None) is not None:
        o.ViewObject.ShapeColor = (0.95, 0.55, 0.1)
    doc.getObject(group).addObject(o)
    SWAPS.setdefault((doc.Name, group), {})[joint] = {
        "component": comp["id"], "object": o.Name, "parent": parent, "local": _world(model, parent).inverse().multiply(world),
        "settings": dict(settings or {}), "result": None}
    doc.recompute()
    return o.Name


def unswap(doc, group: str, joint: str) -> bool:
    """换回原样：删掉换上的执行器"""
    rec = SWAPS.get((doc.Name, group), {}).pop(joint, None)
    if rec is None:
        return False
    if rec["object"] and doc.getObject(rec["object"]) is not None:
        doc.removeObject(rec["object"])
    doc.recompute()
    return True


def swaps(doc, group: str) -> dict[str, str]:
    """{关节名: 换上的零件 id}"""
    return {j: r["component"] for j, r in SWAPS.get((doc.Name, group), {}).items()}


def record(doc, group: str, joint: str) -> dict | None:
    """换件记录：component、settings（末端负载、安全系数、转速）、result（最近一次校验）"""
    return SWAPS.get((doc.Name, group), {}).get(joint)


def links(doc, group: str) -> dict[str, object]:
    return {o.FapBody: o for o in doc.Objects if getattr(o, "FapTemplate", None) == group and hasattr(o, "FapBody")}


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
    for rec in SWAPS.get((doc.Name, group), {}).values():
        o = doc.getObject(rec["object"]) if rec["object"] else None
        if o is not None:
            o.Placement = _world(model, rec["parent"]).multiply(rec["local"])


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
            SWAPS.pop(key, None)
    return alive
