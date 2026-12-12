"""模型树里的零件、运动副（问渠 CAD 0.7.6 第十一节⑥，对标 Adams 模型树 1.19）。

    问渠动力学：<装配体>
      ├─ 零件            WqMbdRefGroup
      │    └─ 连杆       WqMbdRef → 装配体里的零件（链接，不搬家）
      ├─ 运动副          WqMbdRefGroup
      │    └─ 转动副     WqMbdRef → 装配体里的关节；“参加计算”去掉勾 = 关节停用（FreeCAD 的 Activated）
      ├─ 弹簧、力、测量……（mbd_doc 的 WqMbdElement）

在树里点一项，三维里选中它指的零件 / 关节；双击零件选中并缩放到它，双击关节打开 FreeCAD 的关节编辑。
零件、运动副以装配体为准：每次读装配体（面板“用当前文档的装配体”）时 sync() 增删，标签跟着改。
"""

from __future__ import annotations

import FreeCAD as App

from assist.i18n import tr as T
from freecad_addon.fc.mbd_doc import _VP, GROUP, _add, _attach

REF, REFGROUP = "WqMbdRef", "WqMbdRefGroup"
KINDS = ("part", "joint")
GROUP_LABEL = {"part": "零件", "joint": "运动副"}


class RefGroupProxy:
    Type = REFGROUP

    def __init__(self, obj):
        obj.Proxy = self
        _add(obj, "App::PropertyString", "RefKind", "part / joint", hidden=True)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class RefProxy:
    Type = REF

    def __init__(self, obj):
        obj.Proxy = self
        self.setup(obj)

    def setup(self, obj):
        _add(obj, "App::PropertyLinkGlobal", "Target", "指向装配体里的零件或关节")
        _add(obj, "App::PropertyString", "RefKind", "part / joint", hidden=True)
        _add(obj, "App::PropertyBool", "Active", "参加计算（运动副：不勾 = 停用这个关节）", True)

    def onChanged(self, obj, prop):
        if prop != "Active" or getattr(obj, "RefKind", "") != "joint":
            return
        t = getattr(obj, "Target", None)
        if t is not None and joint_active(t) != bool(obj.Active):
            set_joint_active(t, bool(obj.Active))

    def dumps(self):
        return None

    def loads(self, state):
        return None


class RefGroupVP(_VP):
    def claimChildren(self):
        return list(getattr(self.Object, "Group", []) or [])

    def getIcon(self):
        self.icon = "wq-mbd-joint.svg" if getattr(self.Object, "RefKind", "") == "joint" else "wq-mbd.svg"
        return super().getIcon()


class RefVP(_VP):
    def getIcon(self):
        self.icon = "wq-mbd-joint.svg" if getattr(self.Object, "RefKind", "") == "joint" else "wq-mbd.svg"
        return super().getIcon()

    def doubleClicked(self, vobj):
        return open_target(vobj.Object)


def is_ref(o) -> bool:
    return getattr(getattr(o, "Proxy", None), "Type", "") == REF


def is_ref_group(o) -> bool:
    return getattr(getattr(o, "Proxy", None), "Type", "") == REFGROUP


def group(study, kind, create=True):
    g = next((o for o in study.Group if is_ref_group(o) and o.RefKind == kind), None)
    if g is None and create:
        g = study.Document.addObject("App::DocumentObjectGroupPython", REFGROUP)
        RefGroupProxy(g)
        g.RefKind = kind
        _attach(g, RefGroupVP)
        g.Label = T(GROUP_LABEL[kind])
        study.addObject(g)
    return g


def refs(study, kind) -> list:
    g = group(study, kind, create=False) if study is not None else None
    return [o for o in (g.Group if g is not None else []) if is_ref(o)]


def sync(study, parts, joints) -> None:
    """模型树里的零件、运动副对上装配体：多的删、少的加、标签和“参加计算”跟着关节走"""
    doc = study.Document
    for kind, targets in (("part", parts), ("joint", joints)):
        g = group(study, kind)
        have = {o.Target.Name: o for o in refs(study, kind) if o.Target is not None}
        want = {t.Name: t for t in targets}
        for name, o in have.items():
            if name not in want:
                doc.removeObject(o.Name)
        for o in refs(study, kind):
            if o.Target is None:
                doc.removeObject(o.Name)
        for name, t in want.items():
            o = have.get(name)
            if o is None:
                o = doc.addObject("App::FeaturePython", REF)
                RefProxy(o)
                o.RefKind = kind
                o.Target = t
                _attach(o, RefVP)
                g.addObject(o)
            if o.Label != label(t):
                o.Label = label(t)
            if kind == "joint" and bool(o.Active) != joint_active(t):
                o.Active = joint_active(t)


def joint_active(t) -> bool:
    """关节参不参加计算：FreeCAD 1.0 用 Activated；1.1 起有 Suppressed（两个都有时任一表示停用就算停用）"""
    return not getattr(t, "Suppressed", False) and getattr(t, "Activated", True) is not False


def set_joint_active(t, on: bool) -> None:
    """停用 / 启用关节：两个属性都在就两个都设，和 mbd_assembly 读的规则一致"""
    if hasattr(t, "Suppressed"):
        t.Suppressed = not on
    if hasattr(t, "Activated"):
        t.Activated = on


def label(target) -> str:
    """树里引用的名字：“→ 零件名”（FreeCAD 一个文档里标签不能重名，原样照抄会被改成“名001”）"""
    return f"→ {target.Label}"


def assembly_parts_and_joints(assembly):
    """装配体里的零件（有形状、不是关节）和关节（FreeCAD Assembly 的 Joint，接地关节不算）"""
    from freecad_addon.fc.assembly_modules import load
    from freecad_addon.fc.mbd_assembly import _members

    JointObject, _ = load()
    parts, joints = [], []
    for o in _members(assembly):
        proxy = getattr(o, "Proxy", None)
        if isinstance(proxy, JointObject.GroundedJoint):
            continue
        if isinstance(proxy, JointObject.Joint):
            joints.append(o)
        elif hasattr(o, "Shape") and not o.isDerivedFrom("App::DocumentObjectGroup") and not o.TypeId.startswith("Assembly::"):
            parts.append(o)
    return parts, joints


def selected_targets(objs) -> list:
    """树里选中的引用 → 它们指的零件 / 关节（选择同步用）"""
    return [o.Target for o in objs if is_ref(o) and o.Target is not None]


def open_target(ref) -> bool:
    """双击：零件选中并缩放到它；关节打开 FreeCAD 的关节编辑"""
    t = getattr(ref, "Target", None)
    if t is None:
        return False
    try:
        import FreeCADGui as Gui

        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(t)
        if ref.RefKind == "joint":
            Gui.ActiveDocument.setEdit(t)
        else:
            Gui.SendMsgToActiveView("ViewSelection")
    except Exception as exc:  # noqa: BLE001 — 没界面（测试）时只是不打开
        App.Console.PrintLog(f"{GROUP}: {exc}\n")
        return False
    return True


class SelectionSync:
    """选择观察者：在树里点了零件 / 运动副的引用，就把它指的对象也选上（三维里高亮）"""

    def addSelection(self, doc, obj, sub, pnt):
        try:
            import FreeCADGui as Gui

            o = App.getDocument(doc).getObject(obj)
            if is_ref(o) and o.Target is not None:
                Gui.Selection.addSelection(o.Target)
        except Exception as exc:  # noqa: BLE001 — 观察者里出错不能打断选择
            App.Console.PrintLog(f"{GROUP}: {exc}\n")


_OBSERVER = None


def watch_selection() -> None:
    global _OBSERVER
    if _OBSERVER is not None:
        return
    try:
        import FreeCADGui as Gui

        _OBSERVER = SelectionSync()
        Gui.Selection.addObserver(_OBSERVER)
    except Exception:  # noqa: BLE001 — 没界面
        _OBSERVER = None
