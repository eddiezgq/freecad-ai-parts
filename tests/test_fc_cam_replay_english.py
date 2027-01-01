"""英文界面：“回放与程序”窗口里没有中文——程序注释、程序名、事件、整机读数、色差图例、剖切结果
（wenquest-cad 细则-功能平衡误报与回放窗口 第二节）。只换显示：行数不变，回放用的程序不变。"""

from __future__ import annotations

import pytest

from assist import i18n
from tests.test_fc_cam_english import _texts
from tests.test_fc_cam_library import gui  # noqa: F401 —— 同一套夹具

pytestmark = pytest.mark.freecad


def _shaft():
    import FreeCAD as App
    import Part

    v, z = App.Vector, App.Vector(0, 0, 1)
    s = Part.makeCylinder(20, 30, v(0, 0, -30), z)
    return s.fuse(Part.makeCylinder(15, 30, v(0, 0, -60), z)).removeSplitter()


def _plate():
    import FreeCAD as App
    import Part

    s = Part.makeBox(80, 50, 15, App.Vector(0, 0, -15))
    for x in (20, 60):
        s = s.cut(Part.makeCylinder(4.25, 30, App.Vector(x, 25, -20)))
    return s


def _left(dock):
    from PySide import QtWidgets

    w = dock.dock
    t = _texts(w) + dock.code.toPlainText().split("\n")
    t += [x.toolTip() for x in w.findChildren(QtWidgets.QWidget)]
    return sorted({x for x in t if i18n.has_cjk(x)})


@pytest.mark.parametrize("kind", ["turn", "mill"])
def test_replay_window_in_english(gui, monkeypatch, kind):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_replay
    from freecad_addon.gui.cam_dialog import comment_en

    monkeypatch.setenv("FAP_LANG", "en")
    doc = App.newDocument("ReplayEnglish" + kind)
    try:
        m = doc.addObject("Part::Feature", "Work")
        m.Shape = _shaft() if kind == "turn" else _plate()
        doc.recompute()
        job = CO.new_job(doc, m, kind)
        CO.draft(job)
        for s in CO.setups(job):
            for o in CO.ops(s):
                CO.confirm(o)
        CO.calculate(job)
        dock = cam_replay.open_for(job)
        gui.processEvents()
        left = set()
        for i in range(dock.prog.count()):
            dock.prog.setCurrentIndex(i)
            gui.processEvents()
            raw = dock.items[i]["gcode"]
            shown = dock.code.toPlainText()
            assert any(i18n.has_cjk(x) for x in raw.split("\n"))              # 内部程序照旧，只换显示
            assert dock.rp.gcode == raw and len(shown.split("\n")) == len(raw.split("\n"))
            code = [x.split("(")[0].rstrip() for x in raw.split("\n")]
            assert [x.split("(")[0].rstrip() for x in shown.split("\n")] == code
            left |= set(_left(dock))
            # 翻不全的字显示时会被去掉，窗口里看不出来：拿原注释查，一个字都不许丢
            lost = [x for x in raw.split("\n") if "(" in x and i18n.has_cjk(x) and i18n.has_cjk(comment_en(x[x.index("(") + 1:x.rindex(")")]))]
            assert not lost, lost
            line = next(k + 1 for k, x in enumerate(code) if x.startswith("G0") and k > 12)
            cur = dock.code.textCursor()                                      # 点一行：仍跳到那一行的刀路
            cur.setPosition(dock.code.document().findBlockByNumber(line - 1).position())
            dock.code.setTextCursor(cur)
            gui.processEvents()
            assert abs(dock.rp.frames[dock.frame]["line"] - line) <= 3
            dock.seek(dock.rp.duration)
            if dock.mach.isEnabled():
                dock.mach.setChecked(True)
                gui.processEvents()
                left |= set(_left(dock))
                dock.mach.setChecked(False)
            dock.dev.setChecked(True)
            gui.processEvents()
            left |= set(_left(dock))
            dock.dev.setChecked(False)
            if kind == "mill":
                dock.sec_axis.setCurrentIndex(3)
                dock.sec_pos.setValue(-5.0)
                dock._draw_section()
                left |= set(_left(dock))
                dock._show_probe()
            left |= set(_left(dock))
        dock.close()
        assert not left, "\n".join(sorted(left))
    finally:
        App.closeDocument(doc.Name)


def test_replay_window_stays_chinese(gui, monkeypatch):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_replay

    monkeypatch.setenv("FAP_LANG", "zh")
    doc = App.newDocument("ReplayChinese")
    try:
        m = doc.addObject("Part::Feature", "Work")
        m.Shape = _plate()
        doc.recompute()
        job = CO.new_job(doc, m, "mill")
        CO.draft(job)
        CO.calculate(job)
        dock = cam_replay.open_for(job)
        assert dock.code.toPlainText() == dock.items[0]["gcode"] and dock.prog.itemText(0) == dock.items[0]["title"]
        dock.close()
    finally:
        App.closeDocument(doc.Name)
