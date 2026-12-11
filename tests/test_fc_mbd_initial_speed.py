"""驱动表“不驱动，给初速度”（wenquest-cad 细则-0.7.6 第十三节 6，对标 Adams 运动副初始条件）：
钢块绕过质心的水平轴（不计重力）自由转，初速度 90 °/s：没有力矩，1 s 后转过 90°（手算 ω·t），转速不变。"""
from __future__ import annotations

import math

import pytest

from tests.test_fc_mbd_study import _pump, _steel, gui  # noqa: F401

pytestmark = pytest.mark.freecad


def test_ui_initial_speed_free_rotation(gui):  # noqa: F811
    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_mates as MMt
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = App.newDocument("v0")
    frame = doc.addObject("Part::Feature", "Frame")
    frame.Shape = Part.makeBox(100, 20, 100, App.Vector(-50, -40, -50))
    blk = doc.addObject("Part::Feature", "Block")
    blk.Shape = Part.makeBox(40, 40, 40, App.Vector(-20, -20, -20))
    _steel([frame, blk])
    doc.recompute()
    MMt.build_assembly(doc, [frame, blk], "Frame", [
        {"part1": "Frame", "part2": "Block", "type": "revolute", "name": "Pin", "axis": [0, 1, 0], "point_mm": [0, 0, 0]}])
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        jid = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute")
        assert panel.set_drive(jid, "initial", "90")
        drives, _an = panel.settings()
        assert drives == [{"joint": jid, "kind": "initial", "value": 90.0}]
        panel.kind.setCurrentIndex(panel.kind.findData("dynamic"))
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.end.setText("1")
        panel.steps.setText("10")
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        assert not panel.data.get("motions")                          # 不是驱动：没有驱动力曲线
        q = panel.data["bodies"][panel.model["bodies"][0]["id"]]["euler_parameters"][-1]
        ang = math.degrees(2 * math.acos(max(-1.0, min(1.0, abs(q[0])))))
        assert ang == pytest.approx(90.0, abs=1e-6)
        panel.restore()
    finally:
        panel.close()
        App.closeDocument(doc.Name)
