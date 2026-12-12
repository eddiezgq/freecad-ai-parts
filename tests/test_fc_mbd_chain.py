"""滚子链进界面（ADR-0230，wenquest-cad 细则-0.7.6 第十四节 3，对标 Adams Machinery 链传动）：面板“加链…”。

标准题（多边形效应）：11 齿主动链轮、节距 12.7 mm，60 rpm：链速最大 ωR、最小 ωR·cos(π/11)，R = p/(2 sin(π/11))。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from tests.test_fc_mbd_belt import _doc
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad


def test_ui_chain_polygon_speed(gui):  # noqa: F811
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
        dlg = panel.chain_dialog()
        dlg.ji.setCurrentIndex(dlg.ji.findData(ra))
        dlg.jj.setCurrentIndex(dlg.jj.findData(rb))
        dlg.zi.setText("11")
        dlg.zj.setText("22")
        R1 = 12.7 / (2 * math.sin(math.pi / 11))
        assert dlg.radii.text().startswith(f"{R1:.4f}")
        dlg._ok()
        e = dlg.result_element
        assert e and (e["teeth_i"], e["teeth_j"], e["pitch_mm"]) == (11, 22, 12.7)
        assert panel.add_element(e), panel.status.text()
        assert panel.set_drive(ra, "speed", 60)
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.kind.setCurrentIndex(panel.kind.findData("dynamic"))
        panel.end.setText("1")
        panel.steps.setText("1000")
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        v = np.asarray(panel.data["machinery"][e["id"]]["chain_speed_mm_s"])
        w = 2 * math.pi
        assert v.max() == pytest.approx(w * R1, rel=1e-3) and v.min() == pytest.approx(w * R1 * math.cos(math.pi / 11), rel=1e-3)
        panel.close()
        panel = MbdAssemblyPanel()
        assert panel.load_document(doc) is True
        assert any(x["type"] == "chain" for x in panel.elements)
    finally:
        panel.close()
        App.closeDocument(doc.Name)
