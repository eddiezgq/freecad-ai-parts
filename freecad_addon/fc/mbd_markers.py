"""标记点（问渠 CAD 0.7.4，对标 Adams 1.3 Marker）：零件上的一个点 + 坐标系，跟着零件动。

    问渠动力学：<装配体>
      ├─ 标记点 M1          WqMbdMarker：零件（空 = 机架）+ 零件坐标系里的位姿（Local）
      └─ 弹簧 spring1       作用点可以挂在标记点上（MarkerI / MarkerJ），标记点挪了，弹簧跟着挪

三维里画成红绿蓝三根轴（x、y、z），画在零件上面、不被实体挡住（同 Adams 的 Marker 显示；0.7.5：原来轴伸进零件里就看不到）。
形状建在原点，对象的 Placement = 零件的全局位姿 × Local：
动画、边算边动时只改 Placement，不重建形状。导出动力学模型时标记点换算成坐标（不改 schema）。
需要 FreeCAD，不需要界面。
"""

from __future__ import annotations

import FreeCAD as App
import Part

from assist.i18n import tr as T

MARKER = "WqMbdMarker"
GROUP = "问渠动力学"


def _add(obj, typ, name, doc, value=None):
    if not hasattr(obj, name):
        obj.addProperty(typ, name, T(GROUP), T(doc))     # 分组名、说明按界面语言（0.7.4：英文界面原来显示中文分组名）
        if value is not None:
            setattr(obj, name, value)


class MarkerProxy:
    Type = MARKER

    def __init__(self, obj):
        obj.Proxy = self
        self.setup(obj)

    def setup(self, obj):
        _add(obj, "App::PropertyString", "MarkerId", "id（力元、测量、轨迹线引用用这个名字）")
        _add(obj, "App::PropertyLinkGlobal", "Part", "在哪个零件上（空 = 机架）")
        _add(obj, "App::PropertyPlacement", "Local", "在零件坐标系里的位置和方向（mm）")
        _add(obj, "App::PropertyFloat", "AxisLength", "画的坐标轴长 mm（0 = 按装配体大小）", 0.0)
        obj.setEditorMode("Placement", 1)                  # 位置由零件和 Local 定，不在这里改

    def onDocumentRestored(self, obj):
        self.setup(obj)

    def execute(self, obj):
        obj.Shape = triad(axis_length(obj))
        follow(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


COLORS = [(0.85, 0.15, 0.15), (0.15, 0.65, 0.2), (0.15, 0.35, 0.95)]     # x 红、y 绿、z 蓝


class MarkerVP:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object
        try:
            vobj.LineWidth = 3.0
            vobj.PointSize = 6.0
            vobj.LineColorArray = COLORS
        except Exception:  # noqa: BLE001, S110 — 旧版 FreeCAD 没有逐边颜色：用一种颜色
            pass
        self._overlay(vobj)

    def _overlay(self, vobj):
        """画在最上层的三色轴（SoAnnotation：在整个场景之后画、不做深度测试）。挂在 RootNode 下，跟着 Placement 走；
        对象隐藏时用自己的开关一起藏（RootNode 里显示模式开关之外的节点不跟着 Visibility 走）"""
        try:
            from pivy import coin
        except ImportError:
            return
        self.on_top = coin.SoSwitch()
        ann = coin.SoAnnotation()
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        style = coin.SoDrawStyle()
        style.lineWidth = 3.0
        mat = coin.SoMaterial()
        mat.diffuseColor.setValues(0, 3, COLORS)
        bind = coin.SoMaterialBinding()
        bind.value = coin.SoMaterialBinding.PER_PART
        self.on_top_coords = coin.SoCoordinate3()
        lines = coin.SoLineSet()
        lines.numVertices.setValues(0, 3, [2, 2, 2])
        for n in (light, style, mat, bind, self.on_top_coords, lines):
            ann.addChild(n)
        self.on_top.addChild(ann)
        vobj.RootNode.addChild(self.on_top)
        self._sync(vobj)

    def _sync(self, vobj):
        if getattr(self, "on_top", None) is None:
            return
        try:
            L = axis_length(vobj.Object)
        except Exception:  # noqa: BLE001 — 打开文件时还没恢复完
            L = 20.0
        self.on_top_coords.point.setValues(0, 6, [(0, 0, 0), (L, 0, 0), (0, 0, 0), (0, L, 0), (0, 0, 0), (0, 0, L)])
        self.on_top.whichChild = 0 if vobj.Visibility else -1

    def onChanged(self, vobj, prop):
        if prop == "Visibility":
            self._sync(vobj)

    def updateData(self, obj, prop):
        if prop == "Shape":
            try:
                obj.ViewObject.LineColorArray = COLORS
            except Exception:  # noqa: BLE001, S110
                pass
            if getattr(obj, "ViewObject", None) is not None:
                self._sync(obj.ViewObject)

    def getIcon(self):
        from pathlib import Path

        p = Path(__file__).resolve().parents[1] / "gui" / "icons" / "wq-mbd-marker.svg"
        return str(p) if p.is_file() else ""

    def doubleClicked(self, vobj):
        from freecad_addon.gui import mbd_elements as ME

        return ME.edit_marker(vobj.Object)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def is_marker(o) -> bool:
    return getattr(getattr(o, "Proxy", None), "Type", "") == MARKER


def markers(study) -> list:
    return [o for o in (study.Group if study is not None else []) if is_marker(o)]


def by_id(study, mid):
    return next((m for m in markers(study) if m.MarkerId == mid), None)


def triad(length):
    o = App.Vector()
    edges = [Part.LineSegment(o, App.Vector(*d) * length).toShape() for d in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
    return Part.Compound([*edges, Part.Vertex(o)])


def axis_length(obj):
    if obj.AxisLength > 0:
        return obj.AxisLength
    try:
        from freecad_addon.fc.mbd_doc import _model_size

        return 0.10 * _model_size(obj)                     # 0.7.5：原来 6%，在 Eddie 电脑上太短看不清
    except Exception:  # noqa: BLE001
        return 20.0


def global_placement(m) -> App.Placement:
    base = m.Part.getGlobalPlacement() if m.Part is not None else App.Placement()
    return base.multiply(m.Local)


def origin(m) -> App.Vector:
    return global_placement(m).Base


def follow(m):
    """零件动了：标记点摆到新位置（只改 Placement）"""
    try:
        p = global_placement(m)
    except Exception:  # noqa: BLE001 — 打开文件时链接还没恢复
        return
    if not m.Placement.isSame(p, 1e-12):
        m.Placement = p


def follow_all(study):
    for m in markers(study):
        follow(m)


def frame(z=None, x=None) -> App.Rotation:
    """给 z 轴（和可选的 x 轴）方向 → 旋转；没给就和地面系一样"""
    if z is None:
        return App.Rotation()
    zv = App.Vector(*z)
    if zv.Length < 1e-12:
        raise ValueError(T("标记点的 z 轴方向是零向量"))
    zv.normalize()
    if x is not None:
        xv = App.Vector(*x)
        xv = xv - zv * xv.dot(zv)
        if xv.Length > 1e-9:
            xv.normalize()
            return App.Rotation(xv, zv.cross(xv), zv, "ZXY")
    return App.Rotation(App.Vector(0, 0, 1), zv)


def add_marker(study, mid, part, origin_mm, z=None, x=None):
    """在零件上放标记点：原点、轴向都是地面系（装配位置），存成零件坐标"""
    if not mid or not str(mid)[0].isalpha():
        raise ValueError(T("标记点的名字要字母开头"))
    if by_id(study, mid) is not None:
        raise ValueError(T("已经有叫 {} 的标记点").format(mid))
    from freecad_addon.fc import mbd_doc as MD

    if any(o.ElementId == mid for o in MD.elements(study)):
        raise ValueError(T("已经有叫 {} 的力元或测量").format(mid))
    g = App.Placement(App.Vector(*origin_mm), frame(z, x))
    base = part.getGlobalPlacement() if part is not None else App.Placement()
    doc = study.Document
    m = doc.addObject("Part::FeaturePython", MARKER)
    MarkerProxy(m)
    m.MarkerId = mid
    m.Part = part
    m.Local = base.inverse().multiply(g)
    study.addObject(m)
    if getattr(m, "ViewObject", None) is not None:
        MarkerVP(m.ViewObject)
    m.Label = T("标记点 {}").format(mid)
    m.recompute()
    return m


def frame_from_pick(item) -> tuple[list, list | None]:
    """选中的东西 → (原点, z 轴)：顶点 = 那一点；面 = 面中心、z 沿法向；圆边 = 圆心、z 沿轴；直边 = 中点、z 沿边"""
    return item["point_mm"], item.get("normal") or item.get("dir")
