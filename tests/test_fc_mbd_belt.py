"""皮带进界面（ADR-0230，wenquest-cad 细则-0.7.6 第十四节 2，对标 Adams Machinery 带传动）：面板“加皮带…”。

标准题（手算）：两个带轮 r = 50 mm、中心距 300 mm，F0 = 200 N、每段 k = 500 N/mm，主动轮锁住、从动轮负载 5 N·m：
静平衡时紧边 − 松边 = T/r = 100 N、紧边 + 松边 = 2F0；存进文档、重开还在。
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
    doc = App.newDocument("belt_ui")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject,
         "mat": Materials.MaterialManager().getMaterial(STEEL)}
    frame = box(e, "Frame", (10, 10, 10), (-5, -60, -30))
    ground(e, frame)
    a = box(e, "A", (60, 60, 10), (-30, -30, 0))
    b = box(e, "B", (60, 60, 10), (270, -30, 0))
    joint(e, "RA", 1, frame, a, (0, 0, 0))
    joint(e, "RB", 1, frame, b, (300, 0, 0))
    doc.recompute()
    return doc


def test_ui_belt_static_tension(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        bodies = {b["id"]: b.get("source", "") for b in panel.model["bodies"]}
        bid = next(k for k, v in bodies.items() if "FreeCAD B" in v)
        ra = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute" and "FreeCAD A" in bodies.get(j["body_j"], ""))
        rb = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute" and j["body_j"] == bid)
        dlg = panel.belt_dialog()
        dlg.ji.setCurrentIndex(dlg.ji.findData(ra))
        dlg.jj.setCurrentIndex(dlg.jj.findData(rb))
        dlg.ri.setText("50")
        dlg.rj.setText("50")
        dlg._ok()
        e = dlg.result_element
        assert e and e["preload_n"] == 200 and e["span_stiffness_n_per_mm"] == 500
        assert panel.add_element(e), panel.status.text()
        assert panel.add_element({"id": "load", "type": "torque", "body": bid, "point_mm": [300, 0, 10], "frame": "ground",
                                  "tx_n_m": 0.0, "ty_n_m": 0.0, "tz_n_m": 5.0}), panel.status.text()
        assert panel.set_drive(ra, "function", "0")
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.kind.setCurrentIndex(panel.kind.findData("static"))
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        mc = panel.data["machinery"][e["id"]]
        assert mc["tight_n"][-1] - mc["slack_n"][-1] == pytest.approx(100.0, rel=1e-6)
        assert mc["tight_n"][-1] + mc["slack_n"][-1] == pytest.approx(400.0, rel=1e-6)
        items = [panel.curve.itemText(i) for i in range(panel.curve.count())]
        assert any(e["id"] in x and ("紧边" in x or "tight" in x) for x in items), items
        panel.close()
        panel = MbdAssemblyPanel()
        assert panel.load_document(doc) is True
        assert any(x["type"] == "belt" and x["joint_j"] == rb for x in panel.elements)
        dlg = panel.belt_dialog()
        dlg.jj.setCurrentIndex(dlg.ji.currentIndex())
        dlg._ok()
        assert dlg.result_element is None and dlg.err.text()
    finally:
        panel.close()
        App.closeDocument(doc.Name)
