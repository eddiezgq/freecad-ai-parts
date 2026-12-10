"""CAD 尺寸做设计变量（wenquest-cad 细则-0.7.6 第十二节 ②，ADR-0216，对标 Adams 1.20 参数化）。

复摆：一根钢长方体杆（截面 6×6 mm，长 L）绕一端的转动副摆（重力 +Z，杆朝上伸，等于挂着）。参数研究里把杆的
Height（CAD 尺寸）当设计变量扫 L = 100、200、400 mm，线性化求频率。手算（长方体对端轴的转动惯量）：
J = m(L² + w²)/12 + m(L/2)²，f = √(m·g·L/2 / J)/2π；每次评估重算质量、惯量；扫完 CAD 恢复原值。"""

from __future__ import annotations

import math

import pytest

from tests.test_fc_mbd_assembly import STEEL, box, ground, joint
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad
W = 6.0


def rod_doc():
    import FreeCAD as App
    import Materials

    from freecad_addon.fc.assembly_modules import load

    JointObject, _ = load()
    doc = App.newDocument("cadvars")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject, "mat": Materials.MaterialManager().getMaterial(STEEL)}
    fr = box(e, "Frame", (10, 10, 10), (-5, -20, -10))
    ground(e, fr)
    rod = box(e, "Rod", (W, W, 100), (-W / 2, -W / 2, 0))
    joint(e, "R", 1, fr, rod, (0, 0, 0), z=(0, 1, 0))
    doc.recompute()
    return doc, rod


def f_hand(L_mm, g):
    L, w = L_mm * 1e-3, W * 1e-3
    J_over_m = (L ** 2 + w ** 2) / 12 + (L / 2) ** 2
    return math.sqrt(g * L / 2 / J_over_m) / (2 * math.pi)


def test_ui_cad_dimension_as_design_variable(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc, rod = rod_doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        panel.gravity.setCurrentIndex(panel.gravity.findData("+z"))
        panel.kind.setCurrentIndex(panel.kind.findData("linear"))
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        g = float(panel.g.text())
        dlg = panel.open_param_study()
        path = f"/cad:{rod.Name}/Height"
        assert any(p == path for _lab, p in dlg._cands)
        dlg.add_variable(path, 100.0, 400.0, 3, log=True)
        dlg.add_metric("f", None, "frequency", 1)
        assert dlg.start() is True, dlg.status.text()
        _pump(gui, lambda: not dlg.busy and dlg.result is not None or bool(dlg.error), timeout=300)
        _pump(gui, lambda: not dlg.timer.isActive(), timeout=10)
        assert dlg.error is None, dlg.error
        evs = dlg.result["evaluations"]
        assert [round(e["variables"]["x1"], 6) for e in evs] == [100.0, 200.0, 400.0]
        for e in evs:
            assert e["metrics"]["f"] == pytest.approx(f_hand(e["variables"]["x1"], g), rel=1e-4)
        assert rod.Height.Value == pytest.approx(100.0)                                    # 扫完恢复原值
    finally:
        panel.close()
        App.closeDocument(doc.Name)

