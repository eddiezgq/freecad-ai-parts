"""只上下滚的停靠窗内容：屏幕矮时窗口里滚动，不把主窗口撑出屏幕；宽度始终够放内容，左右不裁（细则-对标SW-33）。"""

from __future__ import annotations

from PySide import QtCore, QtWidgets


class VScroll(QtWidgets.QScrollArea):
    def __init__(self, body, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.setWidget(body)
        self._fit()

    def _fit(self) -> None:
        body = self.widget()
        if body is not None:
            self.setMinimumWidth(body.minimumSizeHint().width() + self.verticalScrollBar().sizeHint().width())

    def eventFilter(self, obj, ev):
        # 内容变宽（表格出了数、换了语言、换了字体）时跟着变
        if ev.type() in (QtCore.QEvent.LayoutRequest, QtCore.QEvent.Show):
            self._fit()
        return super().eventFilter(obj, ev)
