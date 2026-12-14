"""齿轮啮合刚度进界面（wenquest-cad 细则-0.7.6 第十四节 1，对标 Adams Machinery 齿轮啮合刚度）：传动表“啮合…”。

标准题（手算）：一对定轴外啮合齿轮，A 节圆半径 50 mm、B 100 mm，模数 2 mm（50 / 100 齿），压力角 20°；A 锁住，
B 上负载 20 N·m，常值啮合刚度 4e5 N/mm：静平衡时 B 转过 Δθ = T / (k·r_b2²)，啮合法向力 = T / r_b2 = 212.84 N。
设置存进文档，重开面板还在；ISO 6336 估算 k₁ = 14 N/(mm·μm) × 齿宽。
"""

from __future__ import annotations

import math

import pytest

from tests.test_fc_mbd_gear_radial import _gear_doc
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad

T_LOAD, K = 20.0, 4.0e5


def _ids(panel):
    bodies = {b["id"]: b.get("source", "") for b in panel.model["bodies"]}
    bid = next(k for k, v in bodies.items() if "FreeCAD B" in v)
    ra = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute" and "FreeCAD A" in bodies.get(j["body_j"], ""))
    rb = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute" and j["body_j"] == bid)
    return bid, ra, rb


def test_ui_gear_mesh_static_deflection_and_persistence(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _gear_doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        assert panel.couplers.cellWidget(0, 6).text() in ("刚性", "Rigid")
        bid, ra, rb = _ids(panel)
        dlg = panel.mesh_dialog("G1")
        assert dlg is not None
        dlg.m.setText("2")
        assert dlg.teeth.text() == "50 / 100"
        dlg.b.setText("20")
        dlg._estimate()
        assert float(dlg.k.text()) == pytest.approx(2.8e5 * (0.75 * float(dlg.src.split("重合度 ")[1]) + 0.25), rel=1e-5)
        dlg.k.setText(f"{K:g}")
        dlg._ok()
        assert dlg.result_element["mesh"]["stiffness_n_per_mm"] == K
        assert panel.set_gear_mesh("G1", dlg.result_element["mesh"])
        assert "4e+05" in panel.couplers.cellWidget(0, 6).text() or "400000" in panel.couplers.cellWidget(0, 6).text()
        assert panel.add_element({"id": "load", "type": "torque", "body": bid, "point_mm": [150, 0, 5], "frame": "ground",
                                  "tx_n_m": 0.0, "ty_n_m": 0.0, "tz_n_m": T_LOAD}), panel.status.text()
        assert panel.set_drive(ra, "function", "0")
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.kind.setCurrentIndex(panel.kind.findData("static"))
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        rb2 = 0.100 * math.cos(math.radians(20))
        ang = panel.data["measures"][f"angle_{rb}"]["values"][-1]
        assert abs(ang) == pytest.approx(math.degrees(T_LOAD / (K * 1000 * rb2 ** 2)), rel=1e-6)
        assert panel.data["contacts"]["G1"]["normal_force_n"][-1] == pytest.approx(T_LOAD / rb2, rel=1e-6)
        items = [panel.curve.itemText(i) for i in range(panel.curve.count())]
        assert any("G1" in t and ("啮合法向力" in t or "mesh normal force" in t) for t in items), items
        panel.close()
        panel = MbdAssemblyPanel()
        assert panel.load_document(doc) is True
        assert panel.gear_meshes["G1"]["stiffness_n_per_mm"] == K                 # 存在文档里
        panel.set_gear_mesh("G1", None)
        assert panel.couplers.cellWidget(0, 6).text() in ("刚性", "Rigid")
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_gear_mesh_bad_module_rejected(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _gear_doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        dlg = panel.mesh_dialog("G1")
        dlg.m.setText("3")
        dlg._ok()
        assert dlg.result_element is None and ("整数倍" in dlg.err.text() or "multiples" in dlg.err.text())
    finally:
        panel.close()
        App.closeDocument(doc.Name)
