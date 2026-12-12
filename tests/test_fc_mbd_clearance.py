"""转动副间隙进界面（wenquest-cad 细则-0.7.6 第十三节 1，对标 Adams 1.8 Joint Clearance）。

标准题：钢块挂在一根水平轴（y）上，轴过质心；重力 −z 静平衡，销偏到孔底：
偏心 = 间隙 + (W/k)^(1/e)（e = 1 线性、e = 1.5），差 < 1e-9 mm；
去掉间隙就是理想转动副（不动）；与摩擦二选一；存盘重开设置还在；英文界面无中文。
"""
from __future__ import annotations

import pytest

from tests.test_fc_mbd_study import _fixed_texts, _pump, _steel, gui  # noqa: F401

pytestmark = pytest.mark.freecad


def _doc(name):
    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_mates as MMt

    doc = App.newDocument(name)
    frame = doc.addObject("Part::Feature", "Frame")
    frame.Shape = Part.makeBox(100, 20, 100, App.Vector(-50, -40, -50))
    blk = doc.addObject("Part::Feature", "Block")
    blk.Shape = Part.makeBox(40, 40, 40, App.Vector(-20, -20, -20))
    _steel([frame, blk])
    doc.recompute()
    MMt.build_assembly(doc, [frame, blk], "Frame", [
        {"part1": "Frame", "part2": "Block", "type": "revolute", "name": "Pin", "axis": [0, 1, 0], "point_mm": [0, 0, 0]}])
    return doc


def _static(panel, gui):  # noqa: F811
    panel.kind.setCurrentIndex(panel.kind.findData("static"))
    panel.gravity.setCurrentIndex(panel.gravity.findData("-z"))
    assert panel.compute() is True
    _pump(gui, lambda: not panel.busy)
    assert panel.data is not None, panel.status.text()
    b = panel.model["bodies"][0]
    return b, panel.data["bodies"][b["id"]]["cm_mm"][-1]


def test_ui_clearance_static_eccentricity(gui, tmp_path):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _doc("clear")
    path = tmp_path / "clear.FCStd"
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        jid = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute")
        row = next(i for i in range(panel.drives.rowCount()) if panel.drives.item(i, 0).text() == jid)
        # 先设摩擦，再加间隙：摩擦被替换
        assert panel.set_friction(jid, {"mu_static": 0.2, "mu_dynamic": 0.1, "stiction_speed": 0.1, "transition_speed": 0.15,
                                        "pin_radius_mm": 5.0})
        dlg = panel.clearance_dialog(row)
        dlg.c.setText("0.05")
        dlg.k.setText("20000")
        dlg._ok()
        assert dlg.result_element, dlg.err.text()
        assert panel.set_friction(jid, dlg.result_element)
        assert panel.frictions[jid] == {"clearance": {"radial_mm": 0.05, "stiffness_n_per_mm": 20000.0}}
        assert panel.drives.item(row, 3).text() == "间隙 0.05 mm, k 20000 N/mm"
        b, cm = _static(panel, gui)
        W = b["mass_kg"] * 9.80665                                         # N
        assert b["cm_mm"][2] - cm[2] == pytest.approx(0.05 + W / 20000, abs=1e-9)
        assert abs(cm[0] - b["cm_mm"][0]) < 1e-9
        # 力指数 1.5（点接触）
        dlg = panel.clearance_dialog(row)
        dlg.e.setText("1.5")
        dlg._ok()
        assert panel.set_friction(jid, dlg.result_element)
        b, cm = _static(panel, gui)
        assert b["cm_mm"][2] - cm[2] == pytest.approx(0.05 + (W / 20000) ** (1 / 1.5), abs=1e-9)
        # 存盘重开
        panel.restore()
        doc.saveAs(str(path))
        App.closeDocument(doc.Name)
        doc = App.openDocument(str(path))
        panel2 = MbdAssemblyPanel()
        try:
            assert panel2.load_document(doc) is True
            assert panel2.frictions[jid]["clearance"]["exponent"] == 1.5
            # 去掉间隙：理想转动副，不动
            r2 = next(i for i in range(panel2.drives.rowCount()) if panel2.drives.item(i, 0).text() == jid)
            dlg = panel2.clearance_dialog(r2)
            dlg._remove()
            assert dlg.removed and panel2.set_friction(jid, None)
            b, cm = _static(panel2, gui)
            assert abs(b["cm_mm"][2] - cm[2]) < 1e-9
            panel2.restore()
        finally:
            panel2.close()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_clearance_dialog_english(gui, monkeypatch):  # noqa: F811
    from assist.i18n import has_cjk
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    monkeypatch.setenv("FAP_LANG", "en")
    panel = MbdAssemblyPanel()
    try:
        dlg = ME.ClearanceDialog(panel, "Pin", None, has_friction=True)
        bad = [t for t in _fixed_texts(dlg) if has_cjk(t)]
        assert not bad, bad
        dlg.show()
        assert dlg.width() <= 640, dlg.width()
        dlg.close()
        assert not has_cjk(ME.friction_text({"clearance": {"radial_mm": 0.05, "stiffness_n_per_mm": 1e5}}))
    finally:
        panel.close()
