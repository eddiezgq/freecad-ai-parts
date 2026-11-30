"""把零件从零件库拖到 3D 视图上（ADR-0142 第 7 节一）：松手处是接口标记就接上，别处就只放进文档。

零件库列表拖出的数据类型是 MIME；3D 视图上装一个事件过滤器，只认这种数据，别的拖放（打开文件等）照旧交给 FreeCAD。
"""

from __future__ import annotations

from collections.abc import Callable

from PySide import QtCore

MIME = "application/x-fap-component"
_target: list = [None]          # 当前接收拖放的回调（零件库窗口关掉重开后换成新窗口的）
FILTERS: list = []              # 已装上的过滤器


def mime(component_id: str) -> QtCore.QMimeData:
    data = QtCore.QMimeData()
    data.setData(MIME, QtCore.QByteArray(component_id.encode("utf-8")))
    return data


def component_of(data: QtCore.QMimeData | None) -> str | None:
    if data is None or not data.hasFormat(MIME):
        return None
    return bytes(data.data(MIME)).decode("utf-8") or None


def port_at(view, x: int, y: int, height: int) -> str | None:
    """3D 视图里 (x, y)（Qt 坐标，原点左上）处的接口标记，写成“实例.端口”；不是接口标记时 None"""
    import FreeCAD

    info = view.getObjectInfo((x, height - y))          # Coin 坐标原点在左下
    if not info:
        return None
    doc = FreeCAD.getDocument(info["Document"]) if info.get("Document") else FreeCAD.ActiveDocument
    obj = doc.getObject(info.get("Object", "")) if doc else None
    if obj is None or not getattr(obj, "FapPort", None):
        return None
    return f"{obj.FapInstance}.{obj.FapPort}"


class DropFilter(QtCore.QObject):
    """装在 3D 视图的绘图窗口上；松手时调用当前登记的回调 (组件 id, 接口或 None)"""

    def __init__(self, view, parent=None):
        super().__init__(parent)
        self.view = view

    def eventFilter(self, obj, event) -> bool:
        kind = event.type()
        if kind in (QtCore.QEvent.DragEnter, QtCore.QEvent.DragMove):
            if component_of(event.mimeData()):
                event.acceptProposedAction()
                return True
            return False
        if kind == QtCore.QEvent.Drop:
            cid = component_of(event.mimeData())
            if not cid:
                return False
            pos = event.pos()
            ref = port_at(self.view, pos.x(), pos.y(), obj.height())
            event.acceptProposedAction()
            if _target[0] is not None:
                _target[0](cid, ref)
            return True
        return False


def install(on_drop: Callable[[str, str | None], None]) -> list[DropFilter]:
    """登记 on_drop 为当前回调，并给当前打开的每个 3D 视图装上拖放（已装过的不重复装）。返回全部过滤器"""
    import FreeCAD
    import FreeCADGui

    _target[0] = on_drop
    FILTERS[:] = [f for f in FILTERS if _alive(f)]              # 文档关掉后视图没了，过滤器跟着作废
    for name in FreeCAD.listDocuments():
        gdoc = FreeCADGui.getDocument(name)
        for view in gdoc.mdiViewsOfType("Gui::View3DInventor"):
            try:
                widget = view.graphicsView().viewport()       # 3D 视图是 QGraphicsView，拖放落在它的绘图窗口上
            except (AttributeError, RuntimeError):            # 取不到绘图窗口的视图不装
                continue
            if widget is None or widget.property("fapDrop"):
                continue
            widget.setAcceptDrops(True)
            f = DropFilter(view, widget)
            widget.installEventFilter(f)
            widget.setProperty("fapDrop", True)
            FILTERS.append(f)
    return list(FILTERS)


def _alive(f: DropFilter) -> bool:
    try:
        return f.parent() is not None
    except RuntimeError:                                      # Qt 对象已删除
        return False
