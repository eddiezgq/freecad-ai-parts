"""控制器进界面（wenquest-cad 细则-0.7.6 第十三节 7，对标 Adams Controls）。

标准题（手算）：
1. PID 控转盘转角：钢盘绕竖轴（不计重力），设定 30°，kp、kd 按 ωn = 2π·2 Hz、ζ = 0.3 取；
   闭环 θ̈ = (180/π)/J·(kp·e − kd·ω)：超调 = exp(−ζπ/√(1 − ζ²)) = 37.23 %、峰值时刻 π/(ωn√(1 − ζ²))；
2. 状态空间纯增益 D = [[−k]]（转角 → 力矩，相当于扭簧）+ 外加力矩 0.5 N·m，静平衡转角 = 0.5/k；
3. FMU（Modelica Reference-FMUs 的 StateSpace.fmu）当 PD：与连续 PD 解差 < 1 %（要装 fmpy）。
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from tests.test_fc_mbd_study import _fixed_texts, _pump, _steel, gui  # noqa: F401

pytestmark = pytest.mark.freecad
FMU = Path(__file__).parent / "fixtures" / "fmu" / "StateSpace.fmu"


def _disk_doc(name):
    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_mates as MMt

    doc = App.newDocument(name)
    frame = doc.addObject("Part::Feature", "Frame")
    frame.Shape = Part.makeBox(200, 200, 10, App.Vector(-100, -100, -40))
    disk = doc.addObject("Part::Feature", "Disk")
    disk.Shape = Part.makeCylinder(60, 20, App.Vector(0, 0, -10))
    _steel([frame, disk])
    doc.recompute()
    MMt.build_assembly(doc, [frame, disk], "Frame", [
        {"part1": "Frame", "part2": "Disk", "type": "revolute", "name": "Spindle", "axis": [0, 0, 1], "point_mm": [0, 0, 0]}])
    return doc


def _run(panel, gui, kind, end, steps):  # noqa: F811
    panel.kind.setCurrentIndex(panel.kind.findData(kind))
    panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
    panel.end.setText(str(end))
    panel.steps.setText(str(steps))
    assert panel.compute() is True
    _pump(gui, lambda: not panel.busy)
    assert panel.data is not None, panel.status.text()
    return panel.data


def test_ui_pid_step_overshoot(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _disk_doc("pid")
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        jid = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute")
        J = panel.model["bodies"][0]["inertia_kg_m2"]["izz"]
        wn, z = 2 * math.pi * 2, 0.3
        kp, kd = wn * wn * J * math.pi / 180, 2 * z * wn * J * math.pi / 180
        joints, measures = ME.controller_choices()
        assert (jid, "revolute") in joints and f"angle_{jid}" in measures
        dlg = ME.ControllerDialog(panel, "pid1", joints, measures)
        dlg.p_sp.setText("30")
        dlg.p_k["kp"].setText(f"{kp!r}")
        dlg.p_k["kd"].setText(f"{kd!r}")
        dlg._ok()
        e = dlg.result_element
        assert e, dlg.err.text()
        assert e["controller"]["rate_sensor"] == f"speed_{jid}" and e["actuators"][0]["joint"] == jid
        assert panel.add_element(e)
        assert next(o for o in MD.elements(panel.study) if o.ElementId == "pid1").ElementType == "controller"
        d = _run(panel, gui, "dynamic", 1.0, 4000)
        th = np.asarray(d["measures"][f"angle_{jid}"]["values"])
        t = np.asarray(d["times_s"])
        k = int(np.argmax(th))
        wd = wn * math.sqrt(1 - z * z)
        assert th[k] == pytest.approx(30 * (1 + math.exp(-z * math.pi / math.sqrt(1 - z * z))), rel=1e-4)
        assert t[k] == pytest.approx(math.pi / wd, abs=0.5e-3)
        sd = z / math.sqrt(1 - z * z)
        ref = 30 * (1 - np.exp(-z * wn * t) * (np.cos(wd * t) + sd * np.sin(wd * t)))     # 二阶系统阶跃响应
        assert np.max(np.abs(th - ref)) < 1e-4 * 30
        panel.restore()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_state_space_gain_static(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _disk_doc("ss")
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        jid = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute")
        bid = panel.model["bodies"][0]["id"]
        joints, measures = ME.controller_choices()
        dlg = ME.ControllerDialog(panel, "ss1", joints, measures)
        dlg.kind.setCurrentIndex(dlg.kind.findData("state_space"))
        for lw, name in ((dlg.s_in, f"angle_{jid}"), (dlg.s_out, jid)):
            for i in range(lw.count()):
                if lw.item(i).text() == name:
                    lw.item(i).setCheckState(ME.QtCore.Qt.Checked)
        dlg.s_m["D"].setText("-0.01")
        dlg._ok()
        assert dlg.result_element, dlg.err.text()
        assert panel.add_element(dlg.result_element)
        assert panel.add_element({"id": "T1", "type": "torque", "body": bid, "frame": "ground", "tx_n_m": 0.0, "ty_n_m": 0.0,
                                  "tz_n_m": 0.5, "point_mm": [0, 0, 0]})
        d = _run(panel, gui, "static", 1, 1)
        assert d["measures"][f"angle_{jid}"]["values"][-1] == pytest.approx(0.5 / 0.01, rel=1e-6)
        panel.restore()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_fmu_as_pd(gui):  # noqa: F811
    import FreeCAD as App

    pytest.importorskip("fmpy")
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _disk_doc("fmu")
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        jid = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute")
        J = panel.model["bodies"][0]["inertia_kg_m2"]["izz"]
        wn, z = 2 * math.pi * 2, 0.3
        kp, kd = wn * wn * J * math.pi / 180, 2 * z * wn * J * math.pi / 180
        joints, measures = ME.controller_choices()
        dlg = ME.ControllerDialog(panel, "f1", joints, measures)
        dlg.kind.setCurrentIndex(dlg.kind.findData("fmu"))
        dlg.f_path.setText(str(FMU))
        dlg.f_dt.setText("0.0005")
        dlg.f_struct.setText('{"m": 3, "n": 1, "r": 1}')
        dlg.f_par.setText(f'{{"A": [0.0], "B": [0.0, 0.0, 0.0], "C": [0.0], "D": [{kp!r}, {-kp!r}, {-kd!r}], "x0": [0.0]}}')
        dlg._add_io(dlg.f_in, "u[0]", "30")
        dlg._add_io(dlg.f_in, "u[1]", f"angle_{jid}")
        dlg._add_io(dlg.f_in, "u[2]", f"speed_{jid}")
        dlg._add_io(dlg.f_out, "y[0]", jid)
        dlg._ok()
        e = dlg.result_element
        assert e, dlg.err.text()
        assert e["controller"]["inputs"][0] == {"variable": "u", "index": 0, "expression": "30"}
        assert e["controller"]["inputs"][2] == {"variable": "u", "index": 2, "measure": f"speed_{jid}"}
        assert panel.add_element(e)
        d = _run(panel, gui, "dynamic", 0.5, 500)
        th = np.asarray(d["measures"][f"angle_{jid}"]["values"])
        t = np.asarray(d["times_s"])
        wd = wn * math.sqrt(1 - z * z)
        ref = 30 * (1 - np.exp(-z * wn * t) * (np.cos(wd * t) + z / math.sqrt(1 - z * z) * np.sin(wd * t)))
        assert np.max(np.abs(th - ref)) < 0.01 * 30                      # 采样 0.5 ms 零阶保持，约半拍延迟
        panel.restore()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_controller_dialog_english(gui, monkeypatch):  # noqa: F811
    from assist.i18n import has_cjk
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    monkeypatch.setenv("FAP_LANG", "en")
    panel = MbdAssemblyPanel()
    try:
        dlg = ME.ControllerDialog(panel, "c1", [("Spindle", "revolute"), ("Rail", "translational")], ["angle_Spindle"])
        for k in range(3):
            dlg.kind.setCurrentIndex(k)
            bad = [t for t in _fixed_texts(dlg) if has_cjk(t)]
            assert not bad, bad
        dlg.show()
        assert dlg.width() <= 640, dlg.width()
        dlg.close()
    finally:
        panel.close()
