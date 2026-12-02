"""开源整机模板放进 FreeCAD 文档（ADR-0142 第 8 节四、五）：每个连杆一个网格对象，放在一个组下；关节角变了只改位置。

几何在连杆坐标系里造一次（MuJoCo 的可视几何：网格照搬，盒、球、圆柱、胶囊、椭球用 Part 造再三角化），
位置由 TemplateModel.poses()（MuJoCo 正运动学）给。放进来的模板记在 PLACED 里，关节窗口按组名找。

存取（第 10 节）：组上存模板 id、关节角、换件（JSON 文字），随文档保存；打开文档时从本机缓存读模型恢复（restore），
本机没有缓存不联网，记进 STALE，关节窗口显示“重新下载”。模型文件本身不进文档（ADR-0092）。
"""

from __future__ import annotations

from freecad_addon.core.template_model import Body, Geom, TemplateModel

PLACED: dict[tuple[str, str], TemplateModel] = {}      # (文档名, 组名) → 模型
SWAPS: dict[tuple[str, str], dict[str, dict]] = {}     # (文档名, 组名) → {关节名: {"component", "object", "parent", "local"}}（第 9 节）
STALE: dict[tuple[str, str], dict] = {}                # (文档名, 组名) → {"reason": "no_cache" | "not_in_library", "id", "template"}
LISTENERS: list = []                                   # 放进新模板、恢复后通知（关节窗口刷新）
PROPS = ("FapTemplateId", "FapJointAngles", "FapSwaps")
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


def place(model: TemplateModel, label: str, doc=None, template_id: str | None = None) -> str:
    """把模板放进文档，返回组名；给了模板 id 的随文档存取（第 10 节）"""
    import FreeCAD

    _ensure()
    doc = doc or FreeCAD.ActiveDocument or FreeCAD.newDocument("FapTemplates")
    grp = doc.addObject("App::DocumentObjectGroup", "Template")
    grp.Label = label
    if template_id:
        for prop in PROPS:
            grp.addProperty("App::PropertyString", prop, "AI Parts")
        grp.FapTemplateId = template_id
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
    save(doc, grp.Name)
    _notify()
    return grp.Name


def _notify() -> None:
    for fn in LISTENERS[:]:
        fn()


# ------------------------------------------------------------ 存取（第 10 节）

def save(doc, group: str) -> None:
    """把关节角、换件写到组上（只写带模板 id 的组；结论不存，打开时重算）"""
    import json

    grp = doc.getObject(group)
    model = PLACED.get((doc.Name, group))
    if grp is None or model is None or not hasattr(grp, "FapTemplateId"):
        return
    grp.FapJointAngles = json.dumps(model.angles(), sort_keys=True)
    grp.FapSwaps = json.dumps({j: {"component": r["component"], "settings": r["settings"],
                                   **({"set": r["set"]} if r.get("set") else {})}
                               for j, r in SWAPS.get((doc.Name, group), {}).items()}, sort_keys=True)


def _catalog(tid: str):
    from kb import templates

    return templates.by_id(templates.load()["templates"], tid)


def restore(doc, catalog=None, root=None) -> list[str]:
    """打开文档后：带模板 id、还没登记的组，从本机缓存读模型，按存的角度摆好、接回换件。返回恢复了的组名。
    缓存没有（不联网）或模板已不在库里的记进 STALE，外形照旧在。catalog：模板 id → 索引条目（测试可换）。"""
    from freecad_addon.core import template_fetch

    _ensure()
    catalog = catalog or _catalog
    done = []
    for grp in doc.Objects:
        tid = getattr(grp, "FapTemplateId", "")
        key = (doc.Name, grp.Name)
        if not tid or key in PLACED:
            continue
        t = catalog(tid)
        if t is None:
            STALE[key] = {"reason": "not_in_library", "id": tid, "template": None}
            continue
        path = template_fetch.cached(t, root) if root is not None else template_fetch.cached(t)
        if path is None:
            STALE[key] = {"reason": "no_cache", "id": tid, "template": t}
            continue
        _attach(doc, grp, TemplateModel(path))
        done.append(grp.Name)
    if done:
        _notify()
    return done


def _attach(doc, grp, model: TemplateModel) -> None:
    """模型接到已有的组上：按存的角度摆，换件按文档里的外壳接回"""
    import json

    key = (doc.Name, grp.Name)
    STALE.pop(key, None)
    names = {j.name for j in model.joints}
    angles = json.loads(grp.FapJointAngles or "{}")
    model.set({k: float(v) for k, v in angles.items() if k in names})
    PLACED[key] = model
    shells = {o.FapJoint: o for o in grp.Group if hasattr(o, "FapJoint")}
    recs = {}
    for joint, sw in json.loads(grp.FapSwaps or "{}").items():
        if joint not in names:
            continue
        parent = model.joint_frame(joint)[2]
        o = shells.get(joint)
        recs[joint] = {"component": sw["component"], "object": o.Name if o is not None else None, "parent": parent,
                       "local": _world(model, parent).inverse().multiply(o.Placement) if o is not None else None,
                       "settings": dict(sw.get("settings") or {}), "result": None}
        if sw.get("set"):                          # 电机 + 减速器成套（第 11 节四）
            recs[joint]["set"] = sw["set"]
    SWAPS[key] = recs
    update(doc, grp.Name)


def redownload(doc, group: str, **kw) -> bool:
    """缓存没有的模板：下载（人点了才下）后接上。kw 传给 template_fetch.download（测试用假的取文件函数）"""
    from freecad_addon.core import template_fetch

    st = STALE.get((doc.Name, group))
    if st is None or st["template"] is None:
        return False
    path = template_fetch.download(st["template"], progress=lambda i, n: None, **kw)
    _attach(doc, doc.getObject(group), TemplateModel(path))
    _notify()
    return True


def stale(doc_names=None) -> list[tuple[str, str]]:
    """恢复不了的模板（文档或组没了的从登记里去掉）"""
    import FreeCAD

    alive = []
    for key in list(STALE):
        d, g = key
        if d in FreeCAD.listDocuments() and FreeCAD.getDocument(d).getObject(g) is not None:
            alive.append(key)
        else:
            del STALE[key]
    return alive


class _Watcher:
    """文档观察者：打开文档后恢复模板。FreeCAD 1.0 没有“读完文档”的回调：打开后会激活这个文档，就在激活时查
    （已接上的、已记下的不再查，重复激活不费事）；建文档时也排一次（界面线程空下来时，文档已读完）。"""

    def slotActivateDocument(self, doc):  # FreeCAD 文档观察者的回调名
        _safe_restore(doc)

    def slotDeletedDocument(self, doc):  # FreeCAD 文档观察者的回调名：关掉的文档从登记里去掉（同名再打开不混）
        forget(doc.Name)

    def slotCreatedDocument(self, doc):  # FreeCAD 文档观察者的回调名
        try:
            from PySide import QtCore, QtWidgets
        except ImportError:
            return
        if QtWidgets.QApplication.instance() is not None:
            name = doc.Name
            QtCore.QTimer.singleShot(0, lambda: _safe_restore_named(name))


def _safe_restore_named(name: str) -> None:
    import FreeCAD

    if name in FreeCAD.listDocuments():
        _safe_restore(FreeCAD.getDocument(name))


def _safe_restore(doc) -> None:
    if not any(getattr(o, "FapTemplateId", "") and (doc.Name, o.Name) not in PLACED and (doc.Name, o.Name) not in STALE
               for o in doc.Objects):
        return
    try:
        restore(doc)
    except Exception as exc:  # noqa: BLE001 —— 恢复不了不影响打开文档
        import FreeCAD

        FreeCAD.Console.PrintWarning(f"AI Parts: {exc}\n")


_WATCHER: list = []


def forget(doc_name: str) -> None:
    for reg in (PLACED, SWAPS, STALE):
        for key in [k for k in reg if k[0] == doc_name]:
            del reg[key]


def _ensure() -> None:
    import FreeCAD

    if not _WATCHER:
        _WATCHER.append(_Watcher())
        FreeCAD.addDocumentObserver(_WATCHER[0])


def watch() -> None:
    """工作台启动时调一次：已经开着的文档先恢复，以后打开的由观察者恢复"""
    import FreeCAD

    _ensure()
    for name in FreeCAD.listDocuments():
        _safe_restore(FreeCAD.getDocument(name))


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
        save(doc, group)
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
    save(doc, group)
    doc.recompute()
    return o.Name


def swap_combo(doc, group: str, joint: str, system: dict, resolve, settings: dict | None = None) -> str | None:
    """把模板的一个转动关节换成“伺服电机 + 减速器”成套（ADR-0142 第 11 节三）：电机、转接件、减速器按连接关系
    布局拼成一体，减速器输出法兰端面放在关节位置、轴线对准关节轴，整体跟着关节的上一个连杆走；驱动器不画。
    system：组合（compose 的系统写法，含驱动器）；resolve：id → 零件（含按尺寸生成的转接件）。
    布局不了（端口位置没登记）的只记换件、3D 里不放，返回 None。"""
    import FreeCAD
    import Part

    from freecad_addon.core import template_combo as C
    from freecad_addon.core.geometry import LayoutError
    from freecad_addon.core.system_layout import layout_system
    from freecad_addon.fc.shapes import instance_shape

    model = PLACED[(doc.Name, group)]
    unswap(doc, group, joint)
    anchor, axis, parent = model.joint_frame(joint)
    parts = {c["instance"]: c["component"] for c in system["components"]}
    stored = {"system": {"components": [dict(c) for c in system["components"]],
                         "connections": [dict(c) for c in system["connections"]]}}
    rec = {"component": f"{parts.get('motor')}+{parts.get('reducer')}", "object": None, "parent": parent,
           "local": None, "settings": dict(settings or {}), "result": None, "set": stored}
    try:
        scene, _ = layout_system(C.mechanical_system(system), resolve)
        _, org, out_axis = scene.port_world("reducer.output_flange")
    except (LayoutError, KeyError, ValueError):
        SWAPS.setdefault((doc.Name, group), {})[joint] = rec
        save(doc, group)
        return None
    shape = Part.makeCompound([instance_shape(scene.component(i), scene.pose(i)) for i in scene.instances])
    rot = FreeCAD.Rotation(FreeCAD.Vector(*out_axis), FreeCAD.Vector(*axis))
    world = FreeCAD.Placement(FreeCAD.Vector(*anchor) - rot.multVec(FreeCAD.Vector(*org)), rot)
    o = doc.addObject("Part::Feature", "TplActuator")
    o.Shape = shape
    o.Label = f"{doc.getObject(group).Label} · {joint} · {C.summary(parts, {k: v for k in parts.values() if (v := resolve(k))})}"
    for prop, val in (("FapTemplate", group), ("FapJoint", joint), ("FapComponent", rec["component"])):
        o.addProperty("App::PropertyString", prop, "AI Parts")
        setattr(o, prop, val)
    o.Placement = world
    if getattr(o, "ViewObject", None) is not None:
        o.ViewObject.ShapeColor = (0.95, 0.55, 0.1)
    doc.getObject(group).addObject(o)
    rec.update(object=o.Name, local=_world(model, parent).inverse().multiply(world))
    SWAPS.setdefault((doc.Name, group), {})[joint] = rec
    save(doc, group)
    doc.recompute()
    return o.Name


def unswap(doc, group: str, joint: str) -> bool:
    """换回原样：删掉换上的执行器"""
    rec = SWAPS.get((doc.Name, group), {}).pop(joint, None)
    if rec is None:
        return False
    if rec["object"] and doc.getObject(rec["object"]) is not None:
        doc.removeObject(rec["object"])
    save(doc, group)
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
    save(doc, group)
    return model.angles()


def reset(doc, group: str) -> dict[str, float]:
    model = PLACED[(doc.Name, group)]
    model.reset()
    update(doc, group)
    save(doc, group)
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
