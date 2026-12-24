"""ADR-0309：刀具库、机床窗口的按钮真的按下去（wenquest-cad 平缝机卡点 62）——clicked 信号带的 False 不能当名字、文件名"""

from __future__ import annotations

import json

import pytest

from tests.test_fc_cam_library import gui, homes  # noqa: F401 —— 同一套夹具

pytestmark = pytest.mark.freecad


def _btn(dlg, text):
    from PySide import QtWidgets

    return next(b for b in dlg.findChildren(QtWidgets.QPushButton) if b.text().startswith(text))


def test_tool_library_buttons(gui, homes, monkeypatch):  # noqa: F811
    from PySide import QtWidgets

    from freecad_addon.gui import cam_library as L

    names = iter(["车间刀具", "车间刀具二"])
    asked = []
    monkeypatch.setattr(QtWidgets.QInputDialog, "getText", lambda *a, **k: (asked.append(a[1]), (next(names), True))[1])
    dlg = L.ToolLibraryDialog()
    _btn(dlg, "另存为").click()                                   # 示例库 → 自己的库
    assert len(asked) == 1 and not dlg.readonly
    p = homes / "tools" / "车间刀具.json"
    n = len(json.loads(p.read_text(encoding="utf-8"))["tools"])
    dlg.table.selectRow(0) if hasattr(dlg, "table") else None
    dlg.btn_new.click()                                              # 新建刀具：按下拉框里的种类
    assert len(dlg.lib["tools"]) == n + 1 and dlg.lib["tools"][-1]["kind"] == dlg.new_kind.currentData()
    dlg.btn_copy.click()
    assert len(dlg.lib["tools"]) == n + 2
    dlg.btn_del.click()
    dlg.cur = dlg.lib["tools"][-1]
    dlg.btn_del.click()
    assert len(dlg.lib["tools"]) == n
    dlg.btn_save.click()
    assert len(json.loads(p.read_text(encoding="utf-8"))["tools"]) == n
    _btn(dlg, "新建刀具库").click()
    assert len(asked) == 2 and dlg.lib["name"] == "车间刀具二" and dlg.lib["tools"] == []
    opened = []
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", lambda *a, **k: (opened.append(1), ("", ""))[1])
    _btn(dlg, "导入").click()                                       # 点了会打开选文件的窗口；取消 = 不变
    assert opened and dlg.lib["tools"] == []


def test_machine_copy_button(gui, homes, monkeypatch):  # noqa: F811
    from PySide import QtWidgets

    from freecad_addon.gui import cam_library as L

    answers = iter(["my-vmc", "我的加工中心"])
    monkeypatch.setattr(QtWidgets.QInputDialog, "getText", lambda *a, **k: (next(answers, "x"), True))
    dlg = L.MachineDialog()
    dlg.list.setCurrentRow(0)
    _btn(dlg, "复制为我的机床").click()
    assert [f.name for f in (homes / "machines").glob("*my-vmc*")], dlg.status.text()
