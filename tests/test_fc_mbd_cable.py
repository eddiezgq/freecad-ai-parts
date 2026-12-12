"""绳索进界面（ADR-0230，wenquest-cad 细则-0.7.6 第十四节 6，对标 Adams Machinery 绳索与滑轮）：面板“加绳索…”。

标准题（手算）：钢块沿竖直移动副滑动，两股竖直绳吊着（机架两点 → 钢块两点，n = 2），EA = 2e5 N：
静平衡每股拉力 W/2，钢块下降 W·L0/(4EA)；存进文档、重开还在。
"""

from __future__ import annotations

import pytest

from tests.test_fc_mbd_assembly import STEEL, box, ground, joint
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad


def _doc():
    import FreeCAD as App
    import Materials

    from freecad_addon.fc.assembly_modules import load

    JointObject, _ = load()
    doc = App.newDocument("cable_ui")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject,
         "mat": Materials.MaterialManager().getMaterial(STEEL)}
    frame = box(e, "Frame", (200, 20, 20), (-100, -10, 1000))
    ground(e, frame)
    blk = box(e, "Block", (100, 40, 40), (-50, -20, -20))
    joint(e, "S", 3, frame, blk, (0, 0, 0), (0, 0, 1))
    doc.recompute()
    return doc


def test_ui_cable_two_falls(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        blk = next(b for b in panel.model["bodies"] if "FreeCAD Block" in b.get("source", ""))
        jid = next(j["id"] for j in panel.model["joints"] if j["type"] == "translational")
        pts = [{"name": "Frame", "body": "ground", "point_mm": [-50, 0, 1000]}, {"name": "Block", "body": blk["id"], "point_mm": [-50, 0, 0]},
               {"name": "Block", "body": blk["id"], "point_mm": [50, 0, 0]}, {"name": "Frame", "body": "ground", "point_mm": [50, 0, 1000]}]
        dlg = panel.cable_dialog(pts)
        dlg.ea.setText("200000")
        dlg._ok()
        e = dlg.result_element
        assert e and len(e["points"]) == 4
        assert panel.add_element(e), panel.status.text()
        got = next(x for x in panel.elements if x["type"] == "cable")
        assert got["points"][1]["body"] == blk["id"] and got["points"][3]["point_mm"] == pytest.approx([50, 0, 1000])
        panel.gravity.setCurrentIndex(panel.gravity.findData("-z"))
        panel.kind.setCurrentIndex(panel.kind.findData("static"))
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        W = blk["mass_kg"] * 9.80665
        L0 = 2 * 1000 + 100
        y = -panel.data["measures"][f"disp_{jid}"]["values"][-1]
        assert abs(y) == pytest.approx(W * L0 / (4 * 2e5), rel=1e-6)
        assert panel.data["machinery"][e["id"]]["tension_n"][-1] == pytest.approx(W / 2, rel=1e-6)
        panel.close()
        panel = MbdAssemblyPanel()
        assert panel.load_document(doc) is True
        assert any(x["type"] == "cable" for x in panel.elements)
    finally:
        panel.close()
        App.closeDocument(doc.Name)
