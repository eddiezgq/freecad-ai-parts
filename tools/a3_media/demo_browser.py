"""A3 汇报图（ADR-0177）：FreeCAD 里的零件库浏览器——八大类分类树、钻套、T 形螺栓、定位销的参数与出处。

    FC=/home/claude/.freecad/squashfs-root
    FAP_LANG=zh PYTHONPATH=$FC/usr/lib xvfb-run -a -s "-screen 0 1920x1200x24" \\
        $FC/usr/bin/python tools/a3_media/demo_browser.py <输出目录>
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import FreeCADGui as Gui

Gui.showMainWindow()
from PySide import QtWidgets

from freecad_addon.gui.browser import LibraryBrowser
from freecad_addon.gui.host import ToolsHost
from kb.library import JsonLibrary

APP = QtWidgets.QApplication.instance()
OUT = Path(sys.argv[1])
OUT.mkdir(parents=True, exist_ok=True)


def pump(t=0.4):
    end = time.time() + t
    while time.time() < end:
        APP.processEvents()
        time.sleep(0.01)


def shot(w, name):
    pump()
    w.grab().save(str(OUT / name))
    print("saved", name)


def main():
    host = ToolsHost(lambda: JsonLibrary(ROOT / "data" / "library"), note="零件库：公开厂商目录（诺瑞勒）与按尺寸生成的元件")
    dock = LibraryBrowser(host=host)
    dock.setFloating(True)
    dock.resize(1500, 1100)
    dock.show()
    i = dock.library_choice.findData("fixture")
    dock.library_choice.setCurrentIndex(i)
    pump(1.0)
    shot(dock, "a3_tree.png")
    for key, text, name in (("fx_bushing_press_fit", "A1000X20", "a3_bushing.png"), ("fx_t_slot_bolt", "18100", "a3_tbolt.png"),
                            ("fx_pin_diamond", "510", "a3_pin.png"), ("fx_bushing_renewable", "L1000X28", "a3_renewable.png")):
        assert dock.select_node(key), key
        dock.text.setText(text)
        pump(0.6)
        if dock._rows:
            dock.table.selectRow(0)
        shot(dock, name)
    dock.close()


main()
sys.exit(0)
