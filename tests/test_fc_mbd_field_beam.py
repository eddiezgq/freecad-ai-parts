"""ADR-0221 界面：加场力、加梁（对标 Adams 1.12 FIELD、BEAM）。

标准题（手算对照）：
1. 场力：100 mm 钢块（7.8 kg）只靠质心处一个场力挂在机架上，刚度矩阵有耦合项 Fz–θx；重力 −z 静平衡，
   质心位移 = K⁻¹F 的平移部分（F = [0, 0, −m g, 0, 0, 0]），差 < 1e-9 mm；
2. 梁：悬臂梁一端在机架、一端接 20 mm 钢块质心，矩形 10 × 10 mm、长 200 mm；重力 −z 静平衡，
   端部挠度 = P·L³ / (3·E·Iyy)，端部转角 = P·L² / (2·E·Iyy)，P = m g（差 < 1e-6 相对）；
   梁应力（对标 3.6）：根部 σ = P·L·c/I、中点一半、端部 0。
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from tests.test_fc_mbd_study import _fixed_texts, _pump, _steel, gui  # noqa: F401

pytestmark = pytest.mark.freecad


def _doc(name, blk_shape, frame_box):
    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_mates as MMt

    doc = App.newDocument(name)
    frame = doc.addObject("Part::Feature", "Frame")
    frame.Shape = Part.makeBox(*frame_box)
    blk = doc.addObject("Part::Feature", "Block")
    blk.Shape = blk_shape
    _steel([frame, blk])
    doc.recompute()
    MMt.build_assembly(doc, [frame, blk], "Frame", [])
    return doc


def test_beam_section_hand_values(gui):  # noqa: F811
    from freecad_addon.gui import mbd_elements as ME

    r = ME.beam_section("rect", b=10, h=20)
    assert r["area_mm2"] == 200 and r["iyy_mm4"] == pytest.approx(10 * 20 ** 3 / 12) and r["izz_mm4"] == pytest.approx(20 * 10 ** 3 / 12)
    assert r["ixx_mm4"] == pytest.approx(0.229 * 20 * 10 ** 3, rel=5e-3)            # 教材表 b/a = 2：β = 0.229
    sq = ME.beam_section("rect", b=10, h=10)
    assert sq["ixx_mm4"] == pytest.approx(0.1406 * 10 ** 4, rel=5e-3)               # 正方形 β = 0.1406
    c = ME.beam_section("circle", d=10)
    assert c["iyy_mm4"] == pytest.approx(math.pi * 10 ** 4 / 64) and c["ixx_mm4"] == pytest.approx(math.pi * 10 ** 4 / 32)
    t = ME.beam_section("tube", d=10, t=1)
    assert t["iyy_mm4"] == pytest.approx(math.pi * (10 ** 4 - 8 ** 4) / 64)
    with pytest.raises(ValueError):
        ME.beam_section("tube", d=10, t=6)
    y = ME.default_y_axis([0, 0, 0], [100, 0, 0])
    assert y == pytest.approx([0, 0, 1])


def test_ui_field_coupled_static(gui):  # noqa: F811
    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _doc("field", Part.makeBox(100, 100, 100, App.Vector(-50, -50, -50)), (200, 200, 10, App.Vector(-100, -100, -80)))
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        body = panel.model["bodies"][0]
        dlg = ME.FieldDialog(panel, "field1", {"name": "Block", "body": body["id"], "point_mm": [0, 0, 0]},
                             [(body["id"], "Block")])
        K = np.diag([2000.0, 3000.0, 5000.0, 50.0, 60.0, 70.0])
        K[2, 3] = K[3, 2] = 30.0                                      # Fz 随 θx（N/°）、Tx 随 dz（N·m/mm）
        for r in range(6):
            for c in range(6):
                dlg.K.item(r, c).setText(f"{K[r, c]:g}")
        dlg._ok()
        assert dlg.result_element, dlg.err.text()
        assert panel.add_element(dlg.result_element)
        el = next(o for o in MD.elements(panel.study) if o.ElementId == "field1")
        assert el.ElementType == "field" and not el.Shape.isNull()
        panel._sync_elements()
        e = next(x for x in panel.elements if x["id"] == "field1")
        assert e["body_i"] == "ground" and np.allclose(e["stiffness_matrix"], K)
        panel.kind.setCurrentIndex(panel.kind.findData("static"))
        panel.gravity.setCurrentIndex(panel.gravity.findData("-z"))
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        m = body["mass_kg"]
        x = np.linalg.solve(K, [0, 0, -m * 9.80665, 0, 0, 0])
        cm = panel.data["bodies"][body["id"]]["cm_mm"][-1]
        assert np.allclose(cm, x[:3], rtol=0, atol=1e-9), (cm, x)
        assert abs(x[2]) > 0 and abs(x[3]) > 1e-4                      # 耦合起作用：有转角
        assert panel.elem_show is not None and panel.elem_show.bushings
        panel.restore()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_beam_cantilever_tip(gui):  # noqa: F811
    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    L = 200.0
    doc = _doc("beam", Part.makeBox(20, 20, 20, App.Vector(-10, -10, -10)), (20, 40, 40, App.Vector(-L - 20, -20, -20)))
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        body = next(b for b in panel.model["bodies"] if "Block" in b.get("source", b["id"]))
        a = {"name": "Frame", "body": "ground", "point_mm": [-L, 0, 0]}
        b = {"name": "Block", "body": body["id"], "point_mm": list(body["cm_mm"])}
        dlg = ME.BeamDialog(panel, "beam1", a, b)
        assert dlg.y[0].text() == "0" and dlg.y[2].text() == "1"                 # 截面 y 轴缺省竖直
        dlg.sec.setCurrentIndex(dlg.sec.findData("rect"))
        dlg.dims["b"].setText("10")
        dlg.dims["h"].setText("10")
        dlg._ok()
        e0 = dlg.result_element
        assert e0, dlg.err.text()
        assert panel.add_element(e0)
        el = next(o for o in MD.elements(panel.study) if o.ElementId == "beam1")
        assert el.ElementType == "beam" and not el.Shape.isNull()
        panel._sync_elements()
        e = next(x for x in panel.elements if x["id"] == "beam1")
        assert e["section"] == {"kind": "rect", "b": 10, "h": 10} and e["area_mm2"] == 100 and e["y_axis"] == pytest.approx([0, 0, 1])
        panel.kind.setCurrentIndex(panel.kind.findData("static"))
        panel.gravity.setCurrentIndex(panel.gravity.findData("-z"))
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        # 截面 y 轴竖直（地面 z）：z 向弯曲是绕截面 y 轴，用 izz_mm4（求解器 K[1,1] = 12EIz/L³ 是沿截面 y 的位移）
        P = body["mass_kg"] * 9.80665
        EI = 210000.0 * e["izz_mm4"]
        cm0, cm = np.asarray(body["cm_mm"]), np.asarray(panel.data["bodies"][body["id"]]["cm_mm"][-1])
        assert cm0[2] - cm[2] == pytest.approx(P * L ** 3 / (3 * EI), rel=1e-6)
        q = panel.data["bodies"][body["id"]]["euler_parameters"][-1]
        ang = 2 * math.degrees(math.asin(min(1.0, math.sqrt(q[1] ** 2 + q[2] ** 2 + q[3] ** 2))))
        assert ang == pytest.approx(math.degrees(P * L ** 2 / (2 * EI)), rel=1e-6)
        assert panel.elem_show is not None and panel.elem_show.beams
        # 梁应力（对标 Adams 3.6）：根部 σ = P·L·c/I，中点一半，端部 0；三维里按应力上色
        sig = panel.data["beams"]["beam1"]["stress_mpa"][-1]
        assert sig[0] == pytest.approx(P * L * 5 / e["izz_mm4"], rel=1e-6)
        assert sig[5] == pytest.approx(sig[0] / 2, rel=1e-6) and abs(sig[-1]) < 1e-9
        assert panel.elem_show.beams[0][3] is not None
        panel.elem_show.apply(len(panel.data["times_s"]) - 1)
        panel.restore()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_field_and_beam_dialogs_english(gui, monkeypatch):  # noqa: F811
    from assist.i18n import has_cjk
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    monkeypatch.setenv("FAP_LANG", "en")
    panel = MbdAssemblyPanel()
    try:
        at = {"name": "Punch", "body": "b", "point_mm": [0, 0, 0]}
        for dlg in (ME.FieldDialog(panel, "field1", at, [("c", "Crank")]),
                    ME.BeamDialog(panel, "beam1", at, {"name": "Crank", "body": "c", "point_mm": [100, 0, 0]})):
            bad = [t for t in _fixed_texts(dlg) if has_cjk(t)]
            assert not bad, bad
            dlg.show()
            assert dlg.width() <= 640, dlg.width()
            dlg.close()
    finally:
        panel.close()
