"""库浏览器里的夹具元件库（ADR-0164 第 1a 步）：切到夹具元件库，叶节点标“按尺寸生成”；生成基础板放进文档，
再生成支承块直接接到基础板的孔网上（实体贴在顶面）。数值是测试用的，不是厂商数据。"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from kb.library import JsonLibrary

ROOT = Path(__file__).resolve().parent.parent
REAL = JsonLibrary(ROOT / "data" / "library")
SYS = {"pitch_x_mm": "50", "pitch_y_mm": "50", "locating_bore_diameter_mm": "12", "thread": "M12"}


@pytest.fixture(scope="module")
def gui():
    import FreeCAD  # noqa: F401
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from PySide import QtWidgets

    return QtWidgets.QApplication.instance()


def _pump_until(app, cond, timeout=120):
    deadline = time.time() + timeout
    while not cond() and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert cond(), "超时"


@pytest.mark.freecad
def test_fixture_library_generate_and_dock(gui):
    import FreeCAD

    from freecad_addon.gui.browser import LibraryBrowser
    from freecad_addon.gui.fixture_dialog import FixtureDialog
    from freecad_addon.gui.host import ToolsHost

    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    dock = LibraryBrowser(host=host)
    try:
        dock.library_choice.setCurrentIndex(dock.library_choice.findData("fixture"))
        assert dock.select_node("fx_base_plate") and dock.generator_kind() == "fixture:base_plate"
        assert "按尺寸生成" in dock.tree.currentItem().text(0) and not dock.generate_button.isHidden()
        dlg = FixtureDialog("base_plate")
        for k, v in SYS.items():
            dlg.system[k].setText(v)
        assert dock.generate(dlg.build_args()) == "plate"
        _pump_until(gui, lambda: "已生成" in dock.status.text() or "没有生成" in dock.status.text())
        assert "已生成并放入 plate" in dock.status.text(), dock.status.text()

        dock.status.setText("")
        dlg = FixtureDialog("support_block")
        assert dlg.system["pitch_x_mm"].text() == "50"                      # 带上次的孔系
        assert dock.generate(dlg.build_args(), "plate.grid_top") == "block"
        _pump_until(gui, lambda: "已生成" in dock.status.text() or "没有生成" in dock.status.text())
        assert "接在 plate.grid_top" in dock.status.text(), dock.status.text()
        conn = next(c for c in host.layout["connections"] if {c["a"], c["b"]} == {"plate.grid_top", "block.mount"})
        assert conn["kind"] == "grid" and conn["cell"] == [0, 0]
        doc = FreeCAD.getDocument("FapLayout")
        obj = next(o for o in doc.Objects if getattr(o, "FapInstance", None) == "block" and getattr(o, "FapComponent", None))
        bb = obj.Shape.BoundBox
        assert bb.ZMin == pytest.approx(40.0, abs=1e-6) and bb.ZMax == pytest.approx(80.0, abs=1e-6)   # 贴在 40 高的基础板顶面

        dock.library_choice.setCurrentIndex(dock.library_choice.findData("robot"))  # 切回机器人库
        assert dock.node_key() == "components"
    finally:
        dock.close()
        dock.deleteLater()
