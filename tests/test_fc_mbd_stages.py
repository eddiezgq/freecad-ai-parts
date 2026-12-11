"""多段仿真脚本进界面（wenquest-cad 细则-0.7.6 第十二节 ③，ADR-0220，对标 Adams 2.4）。

钢块挂在弹簧下（竖直移动副，重力 −Z）：第一步静平衡（伸长 m·g/k），第二步把刚度改成 4k 做动力学 3 个周期：
绕 −m·g/(4k) 振动，振幅 3m·g/(4k)，周期 2π√(m/4k)。步骤存进文档、重开还在。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from tests.test_fc_mbd_assembly import STEEL, box, ground, joint
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad
K = 2.0


def hang_doc():
    import FreeCAD as App
    import Materials

    from freecad_addon.fc.assembly_modules import load

    JointObject, _ = load()
    doc = App.newDocument("stages")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject, "mat": Materials.MaterialManager().getMaterial(STEEL)}
    fr = box(e, "Frame", (10, 10, 10), (-5, -5, 100))
    ground(e, fr)
    b = box(e, "Block", (20, 20, 20), (-10, -10, -10))
    joint(e, "S", 3, fr, b, (0, 0, 0))
    doc.recompute()
    return doc


def test_ui_stages_static_then_stiffer(gui, tmp_path):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = hang_doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        bid = next(b["id"] for b in panel.model["bodies"] if "FreeCAD Block" in b.get("source", ""))
        m = next(b["mass_kg"] for b in panel.model["bodies"] if b["id"] == bid)
        assert panel.add_element({"id": "k0", "type": "spring_damper", "body_i": "ground", "point_i_mm": [0, 0, 100], "body_j": bid,
                                  "point_j_mm": [0, 0, 10], "stiffness_n_per_mm": K, "damping_n_s_per_mm": 0.0,
                                  "free_length_mm": 90.0, "preload_n": 0.0}), panel.status.text()
        panel.gravity.setCurrentIndex(panel.gravity.findData("-z"))
        panel.kind.setCurrentIndex(panel.kind.findData("stages"))
        assert not panel.stage_box.isHidden()
        g = float(panel.g.text())
        w2 = math.sqrt(4 * K * 1000 / m)
        T2 = 2 * math.pi / w2
        panel.add_stage("static")
        r = panel.add_stage("dynamic", 3 * T2, 600)
        pc = panel.stages.cellWidget(r, 3)
        pc.setCurrentIndex(pc.findData("/forces/0/stiffness_n_per_mm"))
        panel.stages.item(r, 4).setText(f"{4 * K:g}")
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy, timeout=300)
        d = panel.data
        assert d is not None, panel.status.text()
        z = np.asarray(d["bodies"][bid]["cm_mm"])[:, 2]
        t = np.asarray(d["times_s"])
        d1 = m * g / K                                          # mm（g 用 m/s²，k 用 N/mm）
        assert z[0] == pytest.approx(-d1, rel=1e-6)
        want = -d1 / 4 - 3 * d1 / 4 * np.cos(w2 * t)
        assert np.max(np.abs(z - want)) < 1e-5 * d1
        assert [s["type"] for s in d["stages"]] == ["static", "dynamic"]
        path = str(tmp_path / "stages.FCStd")
        doc.saveAs(path)
    finally:
        panel.close()
        App.closeDocument(doc.Name)
    doc = App.openDocument(path)
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        assert panel.kind.currentData() == "stages" and panel.stages.rowCount() == 2
        assert panel.stage_list()[1]["set"][0]["value"] == pytest.approx(4 * K)
    finally:
        panel.close()
        App.closeDocument(doc.Name)
