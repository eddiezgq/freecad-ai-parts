"""CAM 工作台的进度框与取消（ADR-0235，对标清单 H7）。

长计算（计算并检查、重算刀路、起草、添加工序）在界面线程里跑，计算模块每隔一会儿调进度钩子（analysis.common.progress）：
钩子刷新进度框、处理界面事件（窗口能重画、能点“取消”），点了“取消”就抛 Cancelled，计算退出；
CAM 的撤销步骤（ADR-0234）随之整步撤回，文档回到算之前的样子。
"""

from __future__ import annotations

from analysis.common import progress as PG
from assist.i18n import tr as T

Cancelled = PG.Cancelled
SCALE = 1000


def _label(title: str, text: str) -> str:
    return T(title) + ("\n" + "：".join(T(p) for p in text.split("：")) if text else "")


def make_hook(title: str, set_value, set_label, pump, canceled):
    """进度钩子（不碰 Qt，便于测试）：set_value(0–SCALE 或 None 表示不知道进度)、set_label(文字)、pump()（处理界面事件）、
    canceled() → 用户点了取消没有"""
    def hook(frac, text):
        set_value(None if frac is None else round(frac * SCALE))
        set_label(_label(title, text))
        pump()
        if canceled():
            raise Cancelled(CANCELLED_TEXT)
    return hook


def run(parent, title: str, fn, *a, **kw):
    """带进度框跑 fn(*a, **kw)：超过 0.4 s 才弹出；取消时抛 Cancelled（调用方显示“已取消”）"""
    from PySide import QtCore, QtWidgets

    dlg = QtWidgets.QProgressDialog(T(title), T("取消"), 0, SCALE, parent)
    dlg.setWindowTitle(T("问渠CAM"))
    dlg.setWindowModality(QtCore.Qt.WindowModal)
    dlg.setMinimumDuration(400)
    dlg.setAutoClose(False)
    dlg.setValue(0)

    def set_value(v):
        if v is None:
            dlg.setRange(0, 0)
        else:
            if dlg.maximum() == 0:
                dlg.setRange(0, SCALE)
            dlg.setValue(min(v, SCALE - 1))

    hook = make_hook(title, set_value, dlg.setLabelText, QtWidgets.QApplication.processEvents, dlg.wasCanceled)
    try:
        with PG.reporting(hook):
            return fn(*a, **kw)
    finally:
        dlg.close()
        dlg.deleteLater()


CANCELLED_TEXT = "已取消：这一步的改动都撤回了"
