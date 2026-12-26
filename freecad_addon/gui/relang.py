"""切换界面语言时，已经打开的 AI 窗口跟着换，不用重启（wenquest-cad 细则-对标SW-31 T8）。

原地换字，不重建窗口：填好的内容、查出来的方案都留着。中 → 英：现在的字就是原文，直接翻；
英 → 中：assist.i18n.tr 翻的时候记下了“英文 → 原文”，照着找回来。用户输入的不碰。
窗口有 relang() 的（表格、说明是按结果现算的）再调它重画一遍。
"""

from __future__ import annotations

from PySide import QtCore, QtWidgets

from assist import i18n

_FILTER = None
# (取, 设)：按控件类型
_PROPS = (
    (QtWidgets.QWidget, "windowTitle", "setWindowTitle"), (QtWidgets.QWidget, "toolTip", "setToolTip"),
    (QtWidgets.QLabel, "text", "setText"), (QtWidgets.QAbstractButton, "text", "setText"), (QtWidgets.QGroupBox, "title", "setTitle"),
    (QtWidgets.QLineEdit, "placeholderText", "setPlaceholderText"), (QtWidgets.QPlainTextEdit, "placeholderText", "setPlaceholderText"),
    (QtWidgets.QSpinBox, "specialValueText", "setSpecialValueText"),
)


def _new(text: str, lang: str) -> str:
    if not text:
        return text
    if lang == "en":
        out = i18n.t(text, "en")
        i18n.remember(out, text)
        return out
    return i18n.original(text)


def _items(w, lang: str) -> None:
    """表头、页签、下拉框、表格和树里的字"""
    if isinstance(w, QtWidgets.QTabWidget):
        for i in range(w.count()):
            w.setTabText(i, _new(w.tabText(i), lang))
    elif isinstance(w, QtWidgets.QComboBox) and not w.isEditable():
        w.blockSignals(True)
        for i in range(w.count()):
            w.setItemText(i, _new(w.itemText(i), lang))
        w.blockSignals(False)
    elif isinstance(w, QtWidgets.QTableWidget):
        w.blockSignals(True)
        for i in range(w.columnCount()):
            h = w.horizontalHeaderItem(i)
            if h is not None:
                h.setText(_new(h.text(), lang))
            for r in range(w.rowCount()):
                it = w.item(r, i)
                if it is not None:
                    it.setText(_new(it.text(), lang))
        w.blockSignals(False)
    elif isinstance(w, QtWidgets.QTreeWidget):
        w.blockSignals(True)
        head = w.headerItem()
        todo = [head] if head is not None else []
        todo += [w.topLevelItem(i) for i in range(w.topLevelItemCount())]
        while todo:
            it = todo.pop()
            for c in range(w.columnCount()):
                it.setText(c, _new(it.text(c), lang))
            todo += [it.child(k) for k in range(it.childCount())]
        w.blockSignals(False)


def apply(root, lang: str | None = None) -> None:
    """一个窗口里的字全换成 lang（缺省当前界面语言）"""
    lang = lang or i18n.lang()
    for w in [root, *root.findChildren(QtWidgets.QWidget)]:
        for cls, get, put in _PROPS:
            if isinstance(w, cls):
                old = getattr(w, get)()
                new = _new(old, lang)
                if new != old:
                    getattr(w, put)(new)
        _items(w, lang)


def windows() -> list[tuple[object, QtWidgets.QWidget]]:
    """现在有的 AI 窗口：[(面板对象, 窗口)]"""
    from freecad_addon.gui import ai_design_panel, robot_design_panel, workbench

    out = [(x, x) for x in workbench._state.values() if isinstance(x, QtWidgets.QWidget)]
    for panel, win in ((ai_design_panel._LAST_PANEL, ai_design_panel._DOCK), (robot_design_panel._LAST_PANEL, getattr(robot_design_panel, "_WIN", None))):
        if panel is not None and win is not None:
            out.append((panel, win))
    return out


def refresh() -> None:
    for panel, win in windows():
        try:
            apply(win)
            again = getattr(panel, "relang", None)
            if callable(again):
                again()
        except RuntimeError:                     # 窗口已经关掉、Qt 对象没了
            continue


class _Filter(QtCore.QObject):
    def eventFilter(self, obj, ev):
        if ev.type() == QtCore.QEvent.LanguageChange:
            QtCore.QTimer.singleShot(0, refresh)
        return False


def install(main_window) -> None:
    """盯住主窗口的“语言换了”。装一次就够"""
    global _FILTER
    if _FILTER is None:
        _FILTER = _Filter(main_window)
        main_window.installEventFilter(_FILTER)
