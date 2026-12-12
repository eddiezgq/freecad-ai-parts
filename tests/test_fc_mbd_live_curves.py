"""边算边画曲线、接触点（wenquest-cad 细则-0.7.6 第十一节 ⑤，对标 Adams 1.17、2.2）。

滑块沿竖直导轨从砧块上方 1 mm 落下（带阻尼的实体接触）：计算中途曲线已经画了一部分（点数 > 1 且 < 总数），
接触力在落地后边算边出现；算完静止时接触力 = m·g（手算）。"""

from __future__ import annotations

import numpy as np
import pytest

from tests.test_fc_mbd_assembly import STEEL, box, ground, joint
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad


def drop_doc(name="livecurves"):
    import FreeCAD as App
    import Materials

    from freecad_addon.fc.assembly_modules import load

    JointObject, _ = load()
    doc = App.newDocument(name)
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject, "mat": Materials.MaterialManager().getMaterial(STEEL)}
    frame = box(e, "Frame", (10, 10, 10), (-5, -5, 200))
    ground(e, frame)
    s = box(e, "Slider", (20, 20, 10), (-10, -10, 0))
    joint(e, "Guide", 3, frame, s, (0, 0, 5))
    anvil = box(e, "Anvil", (60, 60, 20), (-30, -30, -21))           # 上表面 z = −1：滑块底面离它 1 mm
    ground(e, anvil)
    doc.recompute()
    return doc, s, anvil


def test_ui_live_curves_and_contacts(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc, slider, anvil = drop_doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        assert panel.add_element({"id": "contact1", "type": "contact", "part_i": anvil, "part_j": slider, "stiffness_n_per_mm": 200.0,
                                  "exponent": 1.0, "damping_n_s_per_mm": 2.0, "penetration_mm": 0.01}), panel.status.text()
        bid = next(b["id"] for b in panel.model["bodies"] if "FreeCAD Slider" in b.get("source", ""))
        m = next(b["mass_kg"] for b in panel.model["bodies"] if b["id"] == bid)
        panel.gravity.setCurrentIndex(panel.gravity.findData("-z"))
        panel.kind.setCurrentIndex(panel.kind.findData("dynamic"))
        panel.end.setText("0.3")
        panel.steps.setText("600")
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        name = f"{bid} 质心 z（mm）"
        panel.curve.setCurrentIndex(panel.curve.findData(name))
        final = list(panel.data["bodies"][bid]["cm_mm"])
        assert panel.compute() is True, panel.status.text()                   # 第二次：选好的曲线边算边画
        _pump(gui, lambda: not panel.busy)
        total = len(panel.data["times_s"])
        assert any(1 < n < total for n in panel.live_counts), (panel.live_counts, total)
        assert np.allclose(panel.data["bodies"][bid]["cm_mm"], final, rtol=0, atol=1e-9)
        assert max(panel.live_contact_forces) > 0
        g = 9.80665
        fz = panel.data["contacts"]["contact1"]["normal_force_n"][-1]
        assert fz == pytest.approx(m * g, rel=1e-3)
    finally:
        panel.close()
        App.closeDocument(doc.Name)
