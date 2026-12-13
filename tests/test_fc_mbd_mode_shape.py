"""模态振型动画（wenquest-cad 细则-0.7.6 第十一节 ③，对标 Adams 2.5）：线性化结果表里点一阶，零件按振型来回摆。

手算：两墙之间两块质量 m、三根弹簧 k 串成一排（滑块沿 x）：ω₁ = √(k/m)、ω₂ = √(3k/m)；
振型 [1, 1]（同向）、[1, −1]（反向）。动画相位 π/2 时，两块离工作点的位移 = 幅值 × 振型。
"""

from __future__ import annotations

import math

import pytest

from tests.test_fc_mbd_assembly import STEEL, box, ground, joint
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad

K = 2.0          # N/mm


def _two_mass_doc():
    import FreeCAD as App
    import Materials

    from freecad_addon.fc.assembly_modules import load

    JointObject, _ = load()
    doc = App.newDocument("twomass")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject,
         "mat": Materials.MaterialManager().getMaterial(STEEL)}
    frame = box(e, "Frame", (10, 10, 10), (-5, -5, -40))
    ground(e, frame)
    b1 = box(e, "M1", (10, 10, 10), (-35, -5, -5))
    b2 = box(e, "M2", (10, 10, 10), (25, -5, -5))
    joint(e, "S1", 3, frame, b1, (-30, 0, 0), z=(1, 0, 0))
    joint(e, "S2", 3, frame, b2, (30, 0, 0), z=(1, 0, 0))
    doc.recompute()
    return doc


def test_ui_mode_shape_animation(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _two_mass_doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        bid = {n: next(b["id"] for b in panel.model["bodies"] if f"FreeCAD {n}" in b.get("source", "")) for n in ("M1", "M2")}
        m = next(b["mass_kg"] for b in panel.model["bodies"] if b["id"] == bid["M1"])
        for k, (a, pa, b, pb) in enumerate((("ground", [-90, 0, 0], bid["M1"], [-35, 0, 0]),
                                             (bid["M1"], [-25, 0, 0], bid["M2"], [25, 0, 0]),
                                             (bid["M2"], [35, 0, 0], "ground", [90, 0, 0]))):
            free = math.dist(pa, pb)
            assert panel.add_element({"id": f"k{k}", "type": "spring_damper", "body_i": a, "point_i_mm": pa, "body_j": b,
                                      "point_j_mm": pb, "stiffness_n_per_mm": K, "damping_n_s_per_mm": 0.0,
                                      "free_length_mm": free, "preload_n": 0.0}), panel.status.text()
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.kind.setCurrentIndex(panel.kind.findData("linear"))
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        lin = panel.data["linear"]
        modes = [x for x in lin["modes"] if not x["rigid_body"]]
        w1, w2 = math.sqrt(K * 1000 / m), math.sqrt(3 * K * 1000 / m)
        assert [x["frequency_hz"] for x in modes[:2]] == pytest.approx([w1 / (2 * math.pi), w2 / (2 * math.pi)], rel=1e-6)
        assert not panel.modes.isHidden() and not panel.mode_box.isHidden()
        x0 = {n: App.Vector(panel.animator.placement(bid[n], 0).Base) for n in bid}
        objs = panel.animator.objs
        for i, sign in ((lin["modes"].index(modes[0]), 1), (lin["modes"].index(modes[1]), -1)):
            assert panel.play_mode(i) is True and panel.mode_timer.isActive()
            panel.mode_amp.setText("4")
            panel.show_mode(i, math.pi / 2)
            d1 = objs[bid["M1"]].Placement.Base.x - x0["M1"].x
            d2 = objs[bid["M2"]].Placement.Base.x - x0["M2"].x
            assert abs(d1) == pytest.approx(4, rel=1e-6) and d2 == pytest.approx(sign * d1, rel=1e-6)
            assert objs[bid["M1"]].Placement.Base.y == pytest.approx(x0["M1"].y, abs=1e-9)
        panel.stop_mode()
        assert not panel.mode_timer.isActive()
        assert objs[bid["M1"]].Placement.Base.x == pytest.approx(x0["M1"].x, abs=1e-9)
        panel.mode_amp.setText("abc")
        assert panel.play_mode(0) is False and ("数字" in panel.status.text() or "number" in panel.status.text())
    finally:
        panel.close()
        App.closeDocument(doc.Name)
