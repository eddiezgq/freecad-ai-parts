"""CAM 计算用的临时 FreeCAD 文档的关闭（ADR-0234）。

FreeCAD 1.0 带界面时，关闭任何一个文档会提交当前打开的撤销事务——CAM 的一步操作（如“添加工序”）里重算刀路要开临时文档，
一关就把这一步提前提交了：之后的改动不在这一步里，取消、出错也撤不回。所以撤销步骤进行中时临时文档先不关，
等最外层的撤销步骤结束（提交或撤回）后再关。不在撤销步骤里就当场关。
"""

from __future__ import annotations

import contextlib

_HOLD = 0
_PENDING: list[str] = []
_ACTIVE: str | None = None
_WINDOW = None                 # 开临时文档以前用户正看着的窗口


def _mdi():
    """界面里放文档窗口的区域；没有界面时 None"""
    import FreeCAD

    if not getattr(FreeCAD, "GuiUp", False):
        return None
    import FreeCADGui
    from PySide import QtWidgets

    mw = FreeCADGui.getMainWindow()
    return mw.findChild(QtWidgets.QMdiArea) if mw is not None else None


def _note_window() -> None:
    global _WINDOW
    a = _mdi()
    _WINDOW = a.activeSubWindow() if a is not None else None


def _back_to_window() -> None:
    """关掉临时文档后，窗口区会把“下一个”窗口顶到前面：文档里有工程图时，三维画面就自己跳成了图纸。换回用户原来看的那个"""
    global _WINDOW
    w, _WINDOW = _WINDOW, None
    a = _mdi() if w is not None else None
    if a is not None and w in a.subWindowList() and a.activeSubWindow() is not w:
        a.setActiveSubWindow(w)


def hold() -> None:
    """最外层撤销步骤开始时调：记下当前文档，临时文档攒着不关时把它设回当前"""
    global _HOLD, _ACTIVE
    if _HOLD == 0:
        try:
            import FreeCAD
        except ImportError:                           # 不在 FreeCAD 里（单元测试的假文档）
            FreeCAD = None
        _ACTIVE = FreeCAD.ActiveDocument.Name if (FreeCAD is not None and FreeCAD.ActiveDocument) else None
        if FreeCAD is not None:
            _note_window()
    _HOLD += 1


def release() -> None:
    """最外层撤销步骤结束时调：关掉这期间攒下的临时文档"""
    global _HOLD
    _HOLD = max(0, _HOLD - 1)
    if _HOLD == 0:
        flush()


def flush() -> None:
    if not _PENDING:
        return
    import FreeCAD

    while _PENDING:
        name = _PENDING.pop()
        if name in FreeCAD.listDocuments():
            FreeCAD.closeDocument(name)
    _back_to_window()


def close(doc) -> None:
    """关临时文档：撤销步骤进行中就先攒着"""
    import FreeCAD

    if _HOLD > 0:
        _PENDING.append(doc.Name)
        if _ACTIVE and _ACTIVE in FreeCAD.listDocuments() and (FreeCAD.ActiveDocument is None or FreeCAD.ActiveDocument.Name == doc.Name):
            FreeCAD.setActiveDocument(_ACTIVE)
    else:
        FreeCAD.closeDocument(doc.Name)
        _back_to_window()


@contextlib.contextmanager
def opened(name: str):
    """开一个临时文档做 FreeCAD CAM 的计算：设为当前文档，期间刀具工厂换成无界面的那个——
    带界面时 FreeCAD CAM 的 ToolBitGuiFactory.Create 自己开、提交一个事务（Path/Tool/Gui/Bit.py），会把用户文档正在进行的
    撤销步骤提前提交（FreeCAD 1.0.2 实测）。结束后恢复刀具工厂和当前文档，文档按 close() 的规则关"""
    import FreeCAD

    prev = FreeCAD.ActiveDocument.Name if FreeCAD.ActiveDocument else None
    if _HOLD == 0:
        _note_window()
    bit = fac = None
    try:
        import Path.Tool.Bit as bit

        fac = bit.Factory
        bit.Factory = bit.ToolBitFactory()
    except (ImportError, AttributeError):
        bit = None
    reuse = [n for n in _PENDING if n in FreeCAD.listDocuments()]
    if reuse:                                         # 这一步里已有攒着没关的临时文档：清空了接着用（再开一个，FreeCAD CAM 会把作业建到旧的里）
        doc = FreeCAD.getDocument(reuse[-1])
        _PENDING.remove(doc.Name)
        doc.clearDocument()
    else:
        doc = FreeCAD.newDocument(name, temp=True)   # 不能隐藏：隐藏文档在界面里设不成当前文档，FreeCAD CAM 按当前文档找作业会找错
    FreeCAD.setActiveDocument(doc.Name)
    try:
        yield doc
    finally:
        if bit is not None:
            bit.Factory = fac
        if prev and prev in FreeCAD.listDocuments():
            FreeCAD.setActiveDocument(prev)
        close(doc)
