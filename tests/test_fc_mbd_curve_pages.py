"""曲线多页、多窗口（wenquest-cad 细则-0.7.6 第十一节 ④，对标 Adams 3.7）：各页各选曲线，另开曲线窗口；
存盘重开，页和窗口都还原；窗口里画的数和结果逐点一致。"""

from __future__ import annotations

import numpy as np
import pytest

from tests.test_fc_mbd_assembly import STEEL, box, ground, joint
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad


def _two_mass_doc():
    """机架 + 两块钢块，各在沿 x 的移动副上"""
    import FreeCAD as App
    import Materials

    from freecad_addon.fc.assembly_modules import load

    JointObject, _ = load()
    doc = App.newDocument("curvepages")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject, "mat": Materials.MaterialManager().getMaterial(STEEL)}
    frame = box(e, "Frame", (10, 10, 10), (-5, -5, -40))
    ground(e, frame)
    b1 = box(e, "M1", (10, 10, 10), (-35, -5, -5))
    b2 = box(e, "M2", (10, 10, 10), (25, -5, -5))
    joint(e, "S1", 3, frame, b1, (-30, 0, 0), z=(1, 0, 0))
    joint(e, "S2", 3, frame, b2, (30, 0, 0), z=(1, 0, 0))
    doc.recompute()
    return doc


def _check(panel, names):
    from PySide import QtCore

    for i in range(panel.curve_more.count()):
        it = panel.curve_more.item(i)
        if it.data(QtCore.Qt.UserRole) in names:
            it.setCheckState(QtCore.Qt.Checked)


def test_ui_curve_pages_and_windows(gui, tmp_path):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _two_mass_doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        b1 = next(b["id"] for b in panel.model["bodies"] if "FreeCAD M1" in b.get("source", ""))
        assert panel.add_element({"id": "k0", "type": "spring_damper", "body_i": "ground", "point_i_mm": [-90, 0, 0], "body_j": b1,
                                  "point_j_mm": [-35, 0, 0], "stiffness_n_per_mm": 2.0, "damping_n_s_per_mm": 0.0,
                                  "free_length_mm": 50.0, "preload_n": 0.0}), panel.status.text()
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.kind.setCurrentIndex(panel.kind.findData("dynamic"))
        panel.end.setText("0.05")
        panel.steps.setText("50")
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        cv = panel.all_curves()
        a, b, c = f"{b1} 质心 x（mm）", f"{b1} 质心 y（mm）", next(n for n in cv if n.startswith("运动副") and "反力大小" in n)
        panel.curve.setCurrentIndex(panel.curve.findData(a))
        assert panel.pages[0]["curves"] == [a]
        assert panel.new_page() == 1 and panel.page_bar.count() == 2
        panel.curve.setCurrentIndex(panel.curve.findData(b))
        _check(panel, {c})
        assert panel.pages[1]["curves"] == [b, c]
        panel.switch_page(0)
        assert panel.chosen_curves() == [a]
        panel.switch_page(1)
        assert panel.chosen_curves() == [b, c]
        w = panel.new_window([a, c])
        assert set(w.curves()) == {a, c} and len(w.figure.axes) == 2           # 不同单位上下分开
        ys = [ln.get_ydata() for ax in w.figure.axes for ln in ax.get_lines() if ln.get_linestyle() == "-" and len(ln.get_ydata()) == len(cv[a][1])]
        assert any(np.allclose(y, cv[a][1]) for y in ys) and any(np.allclose(y, cv[c][1]) for y in ys)
        path = str(tmp_path / "pages.FCStd")
        doc.saveAs(path)
    finally:
        panel.close()
        App.closeDocument(doc.Name)
    doc = App.openDocument(path)
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        assert [p["curves"] for p in panel.pages] == [[a], [b, c]] and panel.page_bar.count() == 2
        assert len(panel.windows) == 1 and set(panel.windows[0].curves()) == {a, c}
        panel.windows[0].close()
        assert panel.windows == []
    finally:
        panel.close()
        App.closeDocument(doc.Name)
