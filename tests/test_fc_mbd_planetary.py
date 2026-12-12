"""行星轮系（wenquest-cad 细则-0.7.6 第十节 ③，ADR-0208，对标 Adams 1.6）：在真 FreeCAD 装配体里画行星轮系，面板计算。

标准题（手算）：太阳轮 r 10 mm 输入、内齿圈 r 30 mm 固定、行星架输出、3 个行星轮 r 10 mm（中心距 20）；
行星架负载 4 N·m：传动比 4，太阳轮驱动力矩 1 N·m；压力角 0° 时每个行星轮轴承受力 2·T_s/(3·r_s) = 66.67 N；
行星轮系不能填效率。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from tests.test_fc_mbd_assembly import STEEL, box, gear_joint, ground, joint
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad


def _planetary_doc():
    import FreeCAD as App
    import Materials

    from freecad_addon.fc.assembly_modules import load

    JointObject, _ = load()
    doc = App.newDocument("planetary")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject,
         "mat": Materials.MaterialManager().getMaterial(STEEL)}
    frame = box(e, "Frame", (10, 10, 10), (-5, -5, -40))
    ground(e, frame)
    ring = box(e, "Ring", (4, 4, 4), (-2, -2, -25))
    ground(e, ring)
    sun = box(e, "Sun", (4, 4, 4), (-2, -2, -2))
    car = box(e, "Carrier", (4, 4, 4), (-2, -2, 10))
    joint(e, "RS", 1, frame, sun, (0, 0, 0))
    joint(e, "RC", 1, frame, car, (0, 0, 10))
    for k in range(3):
        th = 2 * math.pi * k / 3
        c = (20 * math.cos(th), 20 * math.sin(th), 0)
        pl = box(e, f"Planet{k}", (2, 2, 2), (c[0] - 1, c[1] - 1, -1))
        joint(e, f"RP{k}", 1, car, pl, c)
        gear_joint(e, f"GS{k}", "Gears", sun, pl, (0, 0, 0), c, 10, 10)
        gear_joint(e, f"GR{k}", "Belt", ring, pl, (0, 0, 0), c, 30, 10)
    doc.recompute()
    return doc


def test_ui_planetary_gear_train(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _planetary_doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        bodies = {b["id"]: b.get("source", "") for b in panel.model["bodies"]}
        bid = {n: next(k for k, v in bodies.items() if f"FreeCAD {n}" in v) for n in ("Sun", "Carrier", "Planet0")}
        js = {j["id"]: j for j in panel.model["joints"]}
        rs = next(k for k, j in js.items() if j["type"] == "revolute" and j["body_j"] == bid["Sun"])
        rp = next(k for k, j in js.items() if j["type"] == "revolute" and j["body_j"] == bid["Planet0"])
        cps = {c["id"]: c for c in panel.model["couplers"]}
        assert len(cps) == 6 and sum(1 for c in cps.values() if c.get("joint_k")) == 3
        assert panel.add_element({"id": "load", "type": "torque", "body": bid["Carrier"], "point_mm": [0, 0, 10], "frame": "ground",
                                  "tx_n_m": 0.0, "ty_n_m": 0.0, "tz_n_m": -4.0}), panel.status.text()
        assert panel.set_drive(rs, "speed", 60)
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("0.1")
        panel.steps.setText("10")
        for cid in cps:
            panel.set_pressure_angle(cid, 0)
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        d = panel.data
        assert d is not None, panel.status.text()
        w = {n: np.asarray(d["bodies"][b]["w_deg_s"])[5, 2] for n, b in bid.items()}
        assert w["Sun"] / w["Carrier"] == pytest.approx(4, rel=1e-6)
        assert w["Planet0"] == pytest.approx(-2 * w["Carrier"], rel=1e-6)
        mid = next(iter(d["motions"]))
        assert abs(d["motions"][mid]["effort"][5]) == pytest.approx(1.0, rel=1e-6)
        f = np.asarray(d["joints"][rp]["force_n"][5])
        assert np.linalg.norm(f[:2]) == pytest.approx(2 / (3 * 0.010), rel=1e-4)
        gs = next(c for c in cps if cps[c].get("joint_k"))
        panel.set_efficiency(gs, 0.97)
        assert panel.compute() is False
        assert "行星轮系" in panel.status.text() or "planetary" in panel.status.text().lower()
    finally:
        panel.close()
        App.closeDocument(doc.Name)
