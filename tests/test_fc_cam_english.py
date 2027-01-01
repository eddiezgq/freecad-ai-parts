"""英文界面：刀具库、机床、后处理三个窗口里机床、刀具、后处理的名字是英文，用户自己起的名字原样
（wenquest-cad 细则-智能尺寸与英文界面 第二节）"""

from __future__ import annotations

import json

import pytest

from assist import i18n
from tests.test_fc_cam_library import gui, homes  # noqa: F401 —— 同一套夹具

pytestmark = pytest.mark.freecad


def _texts(dlg) -> list[str]:
    """窗口里看得到的字（刀具库最后一列是样本页码、出处，照录原文，不算）"""
    from PySide import QtWidgets

    out = [dlg.windowTitle()]
    for w in dlg.findChildren(QtWidgets.QWidget):
        if isinstance(w, QtWidgets.QTableWidget):
            out += [w.horizontalHeaderItem(c).text() for c in range(w.columnCount()) if w.horizontalHeaderItem(c)]
            out += [w.item(r, c).text() for r in range(w.rowCount()) for c in range(w.columnCount() - 1) if w.item(r, c)]
        elif isinstance(w, QtWidgets.QListWidget):
            out += [w.item(i).text() for i in range(w.count())]
        elif isinstance(w, QtWidgets.QComboBox):
            out += [w.itemText(i) for i in range(w.count())]
        elif isinstance(w, QtWidgets.QTabWidget):
            out += [w.tabText(i) for i in range(w.count())]
        elif isinstance(w, (QtWidgets.QLabel, QtWidgets.QAbstractButton)):
            out.append(w.text())
        elif isinstance(w, QtWidgets.QGroupBox):
            out.append(w.title())
    return out


@pytest.mark.parametrize("name", ["ToolLibraryDialog", "MachineDialog", "PostDialog"])
def test_no_chinese_in_the_english_windows(gui, homes, monkeypatch, name):  # noqa: F811
    monkeypatch.setenv("FAP_LANG", "en")
    from freecad_addon.gui import cam_library as L

    dlg = getattr(L, name)()
    left: set[str] = set()
    n = dlg.libs.count() if name == "ToolLibraryDialog" else 1
    for i in range(n):                                    # 每个刀具库都翻一遍
        if name == "ToolLibraryDialog":
            dlg.libs.setCurrentIndex(i)
            if dlg.table.rowCount():
                dlg.table.selectRow(0)
        left |= {t for t in _texts(dlg) if i18n.has_cjk(t)}
    dlg.close()
    assert not left, "\n".join(sorted(left)[:40])


def test_names_typed_by_the_user_stay(gui, homes, monkeypatch):  # noqa: F811
    from freecad_addon.gui import cam_library as L

    def pick(tool):
        dlg.table.selectRow(next(r for r in range(dlg.table.rowCount()) if dlg.table.item(r, 1).text() == tool))

    monkeypatch.setenv("FAP_LANG", "en")
    dlg = L.ToolLibraryDialog()
    assert dlg.save_as("三车间刀具（虚构）")
    pick("EM6")
    assert dlg.f_name.text() == "Ø6 3-flute square end mill (fictional)"
    dlg.f_name.setText("Ø6 三刃平底立铣刀（李工磨过）")
    assert dlg.save(), dlg.status.text()
    pick("DR9")
    dlg.f_number.setText("77")                           # 只改刀号：名字存回去还是数据里的，不会变成英文
    assert dlg.save(), dlg.status.text()
    lib = json.loads(next((homes / "tools").glob("*.json")).read_text(encoding="utf-8"))
    names = {t["id"]: t.get("name") for t in lib["tools"]}
    assert names["EM6"] == "Ø6 三刃平底立铣刀（李工磨过）" and names["DR9"] == "Ø9 麻花钻（虚构）"
    texts = _texts(dlg)
    assert any("三车间刀具（虚构）" in t for t in texts) and "Ø6 三刃平底立铣刀（李工磨过）" in texts
    dlg.close()


def test_gcode_window_in_english(gui, tmp_path, monkeypatch):  # noqa: F811
    """“检查 G 代码”窗口：车、铣、检查三页在英文界面各走一遍，窗口和存出来的程序里没有中文。原来整个窗口没接对照表"""
    import time
    from pathlib import Path

    from PySide import QtWidgets

    from freecad_addon.gui.cam_dialog import CamDialog

    monkeypatch.setenv("FAP_LANG", "en")
    dlg = CamDialog()

    def seen():
        out = _texts(dlg) + [dlg.gcode.toPlainText()]
        for w in dlg.findChildren(QtWidgets.QWidget):
            if isinstance(w, (QtWidgets.QLineEdit, QtWidgets.QPlainTextEdit)) and hasattr(w, "placeholderText"):
                out.append(w.placeholderText())
        return sorted({ln for t in out for ln in t.split("\n") if i18n.has_cjk(ln)})

    def run(tab):
        dlg.tabs.setCurrentIndex(tab)
        assert dlg.start() is True, dlg.status.text()
        t0 = time.time()
        while dlg.busy and time.time() - t0 < 120:
            QtWidgets.QApplication.processEvents()
            time.sleep(0.02)
        assert dlg.result and not dlg.busy, dlg.status.text()

    assert not seen(), seen()
    dlg.segments.setText("x")
    assert dlg.start() is False and not seen(), seen()
    dlg.segments.setText("30x40, 40x60, 30x30")
    run(0)
    assert not seen(), "\n".join(seen())
    saved = dlg.save(str(tmp_path))
    assert saved and all(Path(p).read_text(encoding="utf-8").isascii() for p in saved) and not seen()
    dlg.box.setText("0 0 60 40")
    dlg.features.setPlainText("pocket 10 10 50 30 0 3\nhole 8.5 12 5 5 full depth tip angle 118")
    run(1)
    assert not seen(), "\n".join(seen())
    assert dlg.open_file(saved[0])
    dlg.check_machine.setCurrentIndex(dlg.check_machine.findData("EX-LATHE"))
    run(2)
    assert not seen(), "\n".join(seen())
    dlg.close()
