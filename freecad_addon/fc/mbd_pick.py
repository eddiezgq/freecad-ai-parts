"""从 FreeCAD 选中的东西里取点、方向和零件（问渠 CAD 0.7.2：界面里加弹簧、力、测量，对标 Adams 选点建力元）。

选中的顶点给点（地面系 mm，t = 0 的装配位置），选中的直线边给方向；点在哪个零件上按装配体的顶层成员找，
固定（Grounded）的零件算机架 "ground"。只读选中内容，不改文档。"""

from __future__ import annotations

import FreeCAD as App
import FreeCADGui as Gui
import Part


class PickError(ValueError):
    pass


def _top_member(assembly, obj, sub):
    """选中的对象 + 子路径 → (装配体顶层成员名, 剩下的子元素名)"""
    if obj is assembly or obj.TypeId == "Assembly::AssemblyObject":
        parts = sub.split(".")
        return parts[0], parts[-1]
    top = obj
    for _ in range(20):
        if any(p is assembly for p in top.InList):
            return top.Name, sub.split(".")[-1]
        par = [p for p in top.InList if p.TypeId not in ("Assembly::JointGroup",)]
        if not par:
            break
        top = par[0]
    return obj.Name, sub.split(".")[-1]


def picks(assembly):
    """当前选中 → [{"member", "kind": vertex|edge|face|other, "point_mm", "dir", "normal"}]，按选中的先后顺序"""
    out = []
    for sel in Gui.Selection.getSelectionEx("", 0):
        obj = sel.Object
        for k, sub in enumerate(sel.SubElementNames or [""]):
            member, elem = _top_member(assembly, obj, sub)
            item = {"member": member, "kind": "other", "point_mm": None, "dir": None}
            try:
                shp = Part.getShape(obj, sub, needSubElement=True, transform=True)
            except Exception:  # noqa: BLE001 — 拿不到形状：只留点击点
                shp = None
            if elem.startswith("Vertex") and shp is not None and shp.Vertexes:
                p = shp.Vertexes[0].Point
                item.update(kind="vertex", point_mm=[p.x, p.y, p.z])
            elif elem.startswith("Edge") and shp is not None and shp.Edges:
                e = shp.Edges[0]
                d = e.Vertexes[-1].Point - e.Vertexes[0].Point if len(e.Vertexes) > 1 else App.Vector()
                if d.Length > 1e-9 and isinstance(e.Curve, Part.Line):
                    d.normalize()
                    item.update(kind="edge", dir=[d.x, d.y, d.z])
                c = e.CenterOfMass
                if isinstance(e.Curve, Part.Circle):         # 圆、圆弧：圆心和轴（放标记点用，0.7.4）
                    c, a = e.Curve.Center, e.Curve.Axis
                    item.update(kind="edge", dir=[a.x, a.y, a.z])
                item["point_mm"] = [c.x, c.y, c.z]
            elif elem.startswith("Face") and shp is not None and shp.Faces:
                f = shp.Faces[0]
                c = f.CenterOfMass
                item.update(kind="face", point_mm=[c.x, c.y, c.z])
                try:                                          # 面中心的法向（放标记点用，0.7.4）
                    u, v = f.Surface.parameter(c)
                    n = f.normalAt(u, v)
                    item["normal"] = [n.x, n.y, n.z]
                except Exception:  # noqa: BLE001, S110 — 拿不到法向：只给点
                    pass
            if item["point_mm"] is None and k < len(sel.PickedPoints or []):
                p = sel.PickedPoints[k]
                item["point_mm"] = [p.x, p.y, p.z]
            out.append(item)
    return out


def body_of(model, member: str, grounded: set) -> str:
    """装配体顶层成员名 → 模型里的构件 id（固定零件 → ground）"""
    if member in grounded:
        return "ground"
    for b in model["bodies"]:
        if b.get("source", "").split("，")[0] == f"FreeCAD {member}":
            return b["id"]
    raise PickError(f"选中的“{member}”不是装配体里的运动零件（先点“用当前文档的装配体”）")


def grounded_members(assembly) -> set:
    from freecad_addon.fc.assembly_modules import load
    from freecad_addon.fc.mbd_assembly import _members

    JointObject, _ = load()
    return {o.ObjectToGround.Name for o in _members(assembly)
            if isinstance(getattr(o, "Proxy", None), JointObject.GroundedJoint) and o.ObjectToGround is not None}
