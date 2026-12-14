"""导入装配的质量特性（wenquest-cad 细则-0.7.6 第十三节 2，对标 Adams 1.1）。

STEP 读进来的零件没有材料：面板不再只是报错，“给零件选材料…”逐个或一键选材料（或自填密度），然后按实体精确积分。
标准题（手算）：
- 空心圆柱 R 30、r 20、高 50 mm（钢，Steel-Generic 7900 kg/m³）：m = ρπ(R² − r²)h，绕自身轴 I = m(R² + r²)/2，横向 I = m(3(R² + r²) + h²)/12；
- L 形支架（两块长方体合成一个实体，自填密度 2700 kg/m³）：质心、惯量按平行轴定理手算；
差 < 1e-6 相对。
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from tests.test_fc_mbd_study import _fixed_texts, gui  # noqa: F401

pytestmark = pytest.mark.freecad


def _box_I(m, a, b, c):
    return np.diag([m * (b * b + c * c) / 12, m * (a * a + c * c) / 12, m * (a * a + b * b) / 12])


def _step_doc(tmp_path):
    """两个零件写成 STEP 再读回来（与“导入 STEP”一样：没有材料），装配体：支架接地，圆柱用转动副连上"""
    import FreeCAD as App
    import Import
    import Part

    from freecad_addon.fc import mbd_mates as MMt

    cyl = Part.makeCylinder(30, 50, App.Vector(0, 0, 0)).cut(Part.makeCylinder(20, 50, App.Vector(0, 0, 0)))
    leg1 = Part.makeBox(100, 20, 10, App.Vector(-200, -10, -5))
    leg2 = Part.makeBox(10, 20, 60, App.Vector(-200, -10, 5))
    bracket = leg1.fuse(leg2).removeSplitter()
    src = App.newDocument("src")
    a = src.addObject("Part::Feature", "Tube")
    a.Shape = cyl
    b = src.addObject("Part::Feature", "Bracket")
    b.Shape = bracket
    src.recompute()
    path = str(tmp_path / "two.step")
    Import.export([a, b], path)
    App.closeDocument(src.Name)
    doc = App.newDocument("imp")
    Import.insert(path, doc.Name)
    doc.recompute()
    objs = {o.Label: o for o in doc.Objects if hasattr(o, "Shape") and o.Shape.Solids}
    tube, br = objs["Tube"], objs["Bracket"]
    MMt.build_assembly(doc, [br, tube], br.Name, [
        {"part1": br.Name, "part2": tube.Name, "type": "revolute", "name": "Axle", "axis": [0, 0, 1], "point_mm": [0, 0, 0]}])
    return doc


def test_ui_pick_materials_mass_properties(gui, tmp_path):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _step_doc(tmp_path)
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is False                       # 没材料：不能算
        assert panel.mat_btn.isVisible() or not panel.mat_btn.isHidden()
        dlg = panel.material_dialog()
        assert dlg is not None and len(dlg.objs) == 2
        labels = [o.Label for o in dlg.objs]
        dlg.all.setCurrentIndex(dlg.all.findData("Steel-Generic"))     # 一键全设钢
        k = labels.index("Bracket")
        dlg.combos[k].setCurrentIndex(dlg.combos[k].findData("custom"))   # 支架改成自填 2700
        dlg.dens[k].setText("2700")
        dlg._ok()
        assert dlg.result_element, dlg.err.text()
        assert panel.apply_materials(dlg.result_element) is True, panel.status.text()
        assert panel.material_dialog() is None
        # 圆柱（运动零件）：手算
        tube = next(b for b in panel.model["bodies"] if "Tube" in (b.get("name") or b["id"]))
        rho, R, r, h = 7900.0, 0.030, 0.020, 0.050
        m = rho * math.pi * (R * R - r * r) * h
        assert tube["mass_kg"] == pytest.approx(m, rel=1e-6)
        assert tube["cm_mm"] == pytest.approx([0, 0, 25], abs=1e-6)
        I = tube["inertia_kg_m2"]
        assert I["izz"] == pytest.approx(m * (R * R + r * r) / 2, rel=1e-6)
        assert I["ixx"] == pytest.approx(m * (3 * (R * R + r * r) + h * h) / 12, rel=1e-6)
        # 支架：接地，不在 bodies 里；质量特性按零件属性的同一条路算（mass_properties）
        from analysis.mbd import assembly as A
        from freecad_addon.fc import mbd_assembly as MA

        desc = MA.describe(panel.assembly)
        part = next(p for p in desc["parts"] if p["label"] == "Bracket")
        mb, cm, Ib, probs = A.mass_properties(part)
        assert not probs
        m1, m2 = 2700 * 0.1 * 0.02 * 0.01, 2700 * 0.01 * 0.02 * 0.06
        c1, c2 = np.array([-150.0, 0, 0]), np.array([-195.0, 0, 35])
        c = (m1 * c1 + m2 * c2) / (m1 + m2)
        assert mb == pytest.approx(m1 + m2, rel=1e-6)
        assert cm == pytest.approx(c, abs=1e-6)

        def shift(mi, d):
            d = d / 1000
            return mi * (np.dot(d, d) * np.eye(3) - np.outer(d, d))

        Ih = _box_I(m1, 0.1, 0.02, 0.01) + shift(m1, c1 - c) + _box_I(m2, 0.01, 0.02, 0.06) + shift(m2, c2 - c)
        assert np.asarray(Ib) == pytest.approx(Ih, rel=1e-6, abs=1e-12)
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_material_dialog_english(gui, monkeypatch, tmp_path):  # noqa: F811
    import FreeCAD as App

    from assist.i18n import has_cjk
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    monkeypatch.setenv("FAP_LANG", "en")
    doc = _step_doc(tmp_path)
    panel = MbdAssemblyPanel()
    try:
        from freecad_addon.fc import mbd_assembly as MA

        dlg = ME.MaterialDialog(panel, MA.missing_material(MA.find_assembly(doc)))
        bad = [t for t in _fixed_texts(dlg) if has_cjk(t)]
        assert not bad, bad
        dlg.show()
        assert dlg.width() <= 640, dlg.width()
        dlg.close()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_custom_density_keeps_all_digits(gui):  # noqa: F811
    """自填密度不丢位数（第十三节 4：Adams 教程例 7 的方块 187.224 kg → 2925.375 kg/m³，6 位有效数字会多出 1.7e-6）"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_assembly as MA

    doc = App.newDocument("dens")
    try:
        o = doc.addObject("Part::Feature", "B")
        o.Shape = Part.makeBox(400, 400, 400)
        MA.assign_material([o], density_kg_m3=187.224 / 0.064)
        assert MA._density(o)[1] == pytest.approx(2925.375, rel=1e-12)
    finally:
        App.closeDocument(doc.Name)
