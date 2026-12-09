"""函数编辑器里的 IF 模板（wenquest-cad 细则-0.7.6 第九节第 3 项）：选“开关（IF）”模板，检查通过、预览两端对手算"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.freecad


@pytest.fixture(scope="module")
def qt():
    import FreeCAD  # noqa: F401
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()


def test_function_editor_if_template(qt):
    from freecad_addon.gui.mbd_elements import FunctionEditor

    dlg = FunctionEditor(None, "", t_end=1.0)
    try:
        k = next(i for i in range(dlg.tpl.count()) if (dlg.tpl.itemData(i) or "").startswith("IF(time"))
        dlg.tpl.setCurrentIndex(k)
        assert dlg.edit.text() == "IF(time - 0.5, 100, 100, 0)"
        assert dlg.preview() is True
        e = dlg.compiled()
        assert (e(0.0), e(0.5), e(1.0)) == (100.0, 100.0, 0.0)
        assert "100" in dlg.check.text()
        dlg.edit.setText("IF(time: 1, 2)")
        assert dlg.preview() is False
    finally:
        dlg.close()


def test_function_editor_if_on_measure(qt):
    from freecad_addon.gui.mbd_elements import FunctionEditor

    dlg = FunctionEditor(None, "", t_end=1.0, variables=("gap",))
    try:
        k = next(i for i in range(dlg.tpl.count()) if (dlg.tpl.itemData(i) or "").startswith("IF(gap"))
        dlg.tpl.setCurrentIndex(k)
        assert dlg.preview() is True
        assert dlg.compiled()(0.0, {"gap": 3.0}) == -200.0
    finally:
        dlg.close()
