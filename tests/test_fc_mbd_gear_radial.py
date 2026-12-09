"""齿轮啮合径向力（wenquest-cad 细则-0.7.6 第十节 ②，对标 Adams 1.6）：面板传动表的“压力角”一列。

标准题（手算）：一对定轴外啮合齿轮，A 节圆半径 50 mm、B 100 mm，A 匀速驱动，B 上负载 20 N·m：
切向力 F_t = 20 / 0.100 = 200 N，径向力 F_r = 200·tan 20° = 72.79 N（压力角空着按 20°），
B 的轴承反力（垂直于轴的部分）= √(F_t² + F_r²) = 212.84 N；压力角改 25° 存进文档，重开面板还在。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from tests.test_fc_mbd_assembly import STEEL, box, gear_joint, ground, joint
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad


def _gear_doc():
    import FreeCAD as App
    import Materials

    from freecad_addon.fc.assembly_modules import load

    JointObject, _ = load()
    doc = App.newDocument("gear_radial")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject,
         "mat": Materials.MaterialManager().getMaterial(STEEL)}
    frame = box(e, "Frame", (10, 10, 10), (-5, -60, -5))
    ground(e, frame)
    a = box(e, "A", (10, 10, 10), (-5, -5, 0))
    b = box(e, "B", (10, 10, 10), (145, -5, 0))
    joint(e, "RA", 1, frame, a, (0, 0, 0))
    joint(e, "RB", 1, frame, b, (150, 0, 0))
    gear_joint(e, "G1", "Gears", a, b, (0, 0, 0), (150, 0, 0), 50, 100)
    doc.recompute()
    return doc


def test_ui_gear_mesh_radial_force_and_pressure_angle(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _gear_doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        assert panel.couplers.rowCount() == 1 and panel.couplers.item(0, 5).text() == ""
        bodies = {b["id"]: b.get("source", "") for b in panel.model["bodies"]}
        bid = next(k for k, v in bodies.items() if "FreeCAD B" in v)
        ra = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute" and "FreeCAD A" in bodies.get(j["body_j"], ""))
        rb = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute" and j["body_j"] == bid)
        assert panel.add_element({"id": "load", "type": "torque", "body": bid, "point_mm": [150, 0, 5], "frame": "ground",
                                  "tx_n_m": 0.0, "ty_n_m": 0.0, "tz_n_m": -20.0}), panel.status.text()
        assert panel.set_drive(ra, "speed", 60)
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("0.1")
        panel.steps.setText("10")
        for alpha in (None, 25.0):
            panel.set_pressure_angle("G1", alpha)
            assert panel.compute() is True, panel.status.text()
            _pump(gui, lambda: not panel.busy)
            assert panel.data is not None, panel.status.text()
            a = 20.0 if alpha is None else alpha
            g = panel.data["gear_meshes"]["G1"]
            assert g["tangential_n"][5] == pytest.approx(200.0, rel=1e-6)
            assert g["radial_n"][5] == pytest.approx(200.0 * math.tan(math.radians(a)), rel=1e-6)
            f = np.asarray(panel.data["joints"][rb]["force_n"][5])
            assert np.linalg.norm(f[:2]) == pytest.approx(200.0 / math.cos(math.radians(a)), rel=1e-6)
        items = [panel.curve.itemText(i) for i in range(panel.curve.count())]
        assert any("G1" in t and ("啮合径向力" in t or "mesh radial force" in t) for t in items), items
        panel.close()
        panel = MbdAssemblyPanel()
        assert panel.load_document(doc) is True
        assert panel.couplers.item(0, 5).text() == "25"                  # 压力角存在文档里
        panel.couplers.item(0, 5).setText("50")
        with pytest.raises(ValueError):
            panel.pressure_angles()
    finally:
        panel.close()
        App.closeDocument(doc.Name)
