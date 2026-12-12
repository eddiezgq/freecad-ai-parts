"""参数研究窗口（wenquest-cad 细则-0.7.6 第十二节 ①，对标 Adams 4.1 扫描、4.2 试验设计、4.3 优化）。

钢块在沿 x 的移动副上，一根弹簧连到机架；线性化求固有频率。手算 f = √(k/m)/2π（k 换成 N/m）：
扫描 k = 1、2、4 N/mm；拉丁超立方 6 个点每点都对公式；优化“k 最小、频率不低于 10 Hz”→ k = m(2π·10)²。"""

from __future__ import annotations

import math

import pytest

from tests.test_fc_mbd_assembly import STEEL, box, ground, joint
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad


def osc_doc():
    import FreeCAD as App
    import Materials

    from freecad_addon.fc.assembly_modules import load

    JointObject, _ = load()
    doc = App.newDocument("paramstudy")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject, "mat": Materials.MaterialManager().getMaterial(STEEL)}
    fr = box(e, "Frame", (10, 10, 10), (-5, -5, -40))
    ground(e, fr)
    b = box(e, "Block", (20, 20, 20), (40, -10, -10))
    joint(e, "S", 3, fr, b, (50, 0, 0), z=(1, 0, 0))
    doc.recompute()
    return doc


def _freq(k_n_mm, m):
    return math.sqrt(k_n_mm * 1000 / m) / (2 * math.pi)


def test_ui_param_study_scan_doe_optimize(gui, tmp_path):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = osc_doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        bid = next(b["id"] for b in panel.model["bodies"] if "FreeCAD Block" in b.get("source", ""))
        m = next(b["mass_kg"] for b in panel.model["bodies"] if b["id"] == bid)
        assert panel.add_element({"id": "k0", "type": "spring_damper", "body_i": "ground", "point_i_mm": [0, 0, 0], "body_j": bid,
                                  "point_j_mm": [40, 0, 0], "stiffness_n_per_mm": 1.0, "damping_n_s_per_mm": 0.0,
                                  "free_length_mm": 40.0, "preload_n": 0.0}), panel.status.text()
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.kind.setCurrentIndex(panel.kind.findData("linear"))
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        dlg = panel.open_param_study()
        path = next(p for lab, p in dlg._cands if p.endswith("/stiffness_n_per_mm"))
        dlg.add_variable(path, 1.0, 4.0, 3, log=True)
        dlg.add_metric("f", None, "frequency", 1)
        assert dlg.start() is True, dlg.status.text()
        _pump(gui, lambda: not dlg.busy, timeout=300)
        _pump(gui, lambda: dlg.result is not None or dlg.error, timeout=10)
        dlg._poll()
        evs = dlg.result["evaluations"]
        assert [round(e["variables"]["x1"], 9) for e in evs] == [1.0, 2.0, 4.0]                       # 扫描（对数等分）
        for e in evs:
            assert e["metrics"]["f"] == pytest.approx(_freq(e["variables"]["x1"], m), rel=1e-6)
        assert dlg.table.rowCount() == 3
        dlg.method.setCurrentIndex(dlg.method.findData("latin_hypercube"))                          # 试验设计
        dlg.samples.setValue(6)
        assert dlg.start() is True, dlg.status.text()
        _pump(gui, lambda: not dlg.busy, timeout=300)
        dlg._poll()
        evs = dlg.result["evaluations"]
        assert len(evs) == 6 and len({round(e["variables"]["x1"], 9) for e in evs}) == 6
        for e in evs:
            assert 1.0 <= e["variables"]["x1"] <= 4.0
            assert e["metrics"]["f"] == pytest.approx(_freq(e["variables"]["x1"], m), rel=1e-6)
        dlg.vars.item(0, 1).setText("0.05")                                                        # 优化：k 最小、f ≥ 10 Hz
        dlg.vars.item(0, 2).setText("2")
        dlg.vars.item(0, 4).setCheckState(gui_unchecked())
        dlg.add_metric("kk", None, "frequency", 1)
        dlg.method.setCurrentIndex(dlg.method.findData("optimize"))
        dlg.algo.setCurrentIndex(dlg.algo.findData("slsqp"))
        dlg._fill_metric_names()
        # 目标用 kk（也是频率，越小越好 ⇔ k 越小），约束 f ≥ 10 Hz：最优在约束上，k = m(2π·10)²
        dlg.obj_metric.setCurrentIndex(dlg.obj_metric.findData("kk"))
        dlg.add_constraint("f", 10.0, None)
        assert dlg.start() is True, dlg.status.text()
        _pump(gui, lambda: not dlg.busy, timeout=600)
        dlg._poll()
        best = dlg.result["best"][0]
        k_star = m * (2 * math.pi * 10) ** 2 / 1000
        assert best["variables"]["x1"] == pytest.approx(k_star, rel=1e-3)
        assert best["metrics"]["f"] == pytest.approx(10.0, rel=1e-3)
        saved = panel.load_param_study()
        assert saved["spec"]["method"] == "optimize" and saved["result"]["best"][0]["variables"]["x1"] == pytest.approx(k_star, rel=1e-3)
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def gui_unchecked():
    from PySide import QtCore

    return QtCore.Qt.Unchecked
