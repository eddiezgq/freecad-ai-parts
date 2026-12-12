"""电机进界面（ADR-0230，wenquest-cad 细则-0.7.6 第十四节 5，对标 Adams Machinery 电机）：面板“加电机…”。

标准题（解析解）：钢飞轮（100 × 100 × 20 mm）绕 z 轴装在机架上，直流电机堵转 0.5 N·m、空载 3000 rpm、减速比 1：
ω(t) = ω0(1 − e^{−t/τ})，τ = J·ω0 / Ts（J 由材料和尺寸算）。存进文档、重开还在；零件库伺服电机选上后按包络特性。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from tests.test_fc_mbd_assembly import STEEL, box, ground, joint
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad


def _doc():
    import FreeCAD as App
    import Materials

    from freecad_addon.fc.assembly_modules import load

    JointObject, _ = load()
    doc = App.newDocument("motor_ui")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject,
         "mat": Materials.MaterialManager().getMaterial(STEEL)}
    frame = box(e, "Frame", (10, 10, 10), (-5, -5, -30))
    ground(e, frame)
    fly = box(e, "Fly", (100, 100, 20), (-50, -50, 0))
    joint(e, "R", 1, frame, fly, (0, 0, 0))
    doc.recompute()
    return doc


def test_ui_dc_motor_startup_and_persistence(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        jid = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute")
        fly = next(b for b in panel.model["bodies"] if "FreeCAD Fly" in b.get("source", ""))
        J = fly["inertia_kg_m2"]["izz"]
        motors = [{"id": "servo_motor.test", "label": "Test M1", "values": {"peak_torque_nm": 1.11, "max_speed_rpm": 6000.0}}]
        dlg = panel.motor_dialog(motors=motors)
        assert dlg is not None and dlg.joint.currentData() == jid
        dlg.part.setCurrentIndex(dlg.part.findData("servo_motor.test"))
        assert dlg.law.currentData() == "envelope" and dlg.tp.text() == "1.11"
        dlg.law.setCurrentIndex(dlg.law.findData("dc"))
        dlg.ts.setText("0.5")
        dlg.n0.setText("3000")
        dlg._ok()
        e = dlg.result_element
        assert e["law"] == "dc" and "part" not in e
        assert panel.add_element(e), panel.status.text()
        w0 = 3000 * 2 * math.pi / 60
        tau = J * w0 / 0.5
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.kind.setCurrentIndex(panel.kind.findData("dynamic"))
        panel.end.setText(f"{2 * tau:.6g}")
        panel.steps.setText("40")
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        t = np.asarray(panel.data["times_s"])
        w = np.radians(panel.data["measures"][f"speed_{jid}"]["values"])
        assert np.max(np.abs(np.abs(w) - w0 * (1 - np.exp(-t / tau)))) < 1e-6 * w0
        items = [panel.curve.itemText(i) for i in range(panel.curve.count())]
        assert any(e["id"] in x and ("转速" in x or "speed" in x) for x in items), items
        panel.close()
        panel = MbdAssemblyPanel()
        assert panel.load_document(doc) is True
        assert any(x["type"] == "motor" and x["stall_torque_n_m"] == 0.5 for x in panel.elements)
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_motor_dialog_validation(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        dlg = panel.motor_dialog(motors=[])
        dlg.law.setCurrentIndex(dlg.law.findData("curve"))
        dlg.curve.setText("100 1; 200 0.5")
        dlg._ok()
        assert dlg.result_element is None and dlg.err.text()
        dlg.curve.setText("0 1; 3000 1; 6000 0.3")
        dlg.eff.setText("80")
        dlg._ok()
        assert dlg.result_element is None
        dlg.eff.setText("0.8")
        dlg.ratio.setText("50")
        dlg._ok()
        assert dlg.result_element["curve_points"] == [[0, 1], [3000, 1], [6000, 0.3]]
        assert (dlg.result_element["ratio"], dlg.result_element["efficiency"]) == (50, 0.8)
    finally:
        panel.close()
        App.closeDocument(doc.Name)
