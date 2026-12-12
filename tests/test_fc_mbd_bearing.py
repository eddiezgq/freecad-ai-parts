"""滚动轴承进界面（ADR-0230，wenquest-cad 细则-0.7.6 第十四节 4，对标 Adams Machinery 轴承）：面板“加轴承…”。

标准题（ISO 281）：飞轮装在机架的转动副上，1000 rpm 匀速，径向载荷 1000 N；轴承选零件库 NSK 6000（C = 5050 N）装在这个转动副上：
L10 = (5050/1000)³ × 10⁶ 转，L10h = L10 / 60000；结果说明里写出寿命；存进文档、重开还在。
"""

from __future__ import annotations

import pytest

from tests.test_fc_mbd_motor import _doc
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad

ITEMS = [{"id": "bearing.nsk-ltd.6000", "label": "NSK Ltd. 6000",
          "values": {"dynamic_load_rating_n": 5050.0, "static_load_rating_n": 1970.0, "bearing_kind": "deep_groove"}}]


def test_ui_bearing_on_joint_life(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        jid = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute")
        fly = next(b for b in panel.model["bodies"] if "FreeCAD Fly" in b.get("source", ""))
        dlg = panel.bearing_dialog(items=ITEMS)
        assert dlg.mode.count() == 1 and dlg.mode.currentData() == "joint"         # 没选点：只能装在转动副上
        dlg.part.setCurrentIndex(dlg.part.findData("bearing.nsk-ltd.6000"))
        assert dlg.C.text() == "5050" and dlg.C0.text() == "1970"
        dlg._ok()
        e = dlg.result_element
        assert e["joint"] == jid and e["part"] == "bearing.nsk-ltd.6000"
        assert panel.add_element(e), panel.status.text()
        assert panel.add_element({"id": "W", "type": "force", "body": fly["id"], "point_mm": [0, 0, 0], "frame": "ground",
                                  "fx_n": 0.0, "fy_n": 1000.0, "fz_n": 0.0}), panel.status.text()
        assert panel.set_drive(jid, "speed", 1000)
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("0.06")
        panel.steps.setText("60")
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        life = panel.data["machinery"][e["id"]]["life"]
        want = (5050 / 1000) ** 3 * 1e6
        assert life["l10_rev"] == pytest.approx(want, rel=1e-9) and life["l10_h"] == pytest.approx(want / 60000, rel=1e-9)
        assert "L10" in panel.status.text(), panel.status.text()
        panel.close()
        panel = MbdAssemblyPanel()
        assert panel.load_document(doc) is True
        assert any(x["type"] == "bearing" and x.get("joint") == jid for x in panel.elements)
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_bearing_elastic_dialog(gui):  # noqa: F811
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        fly = next(b for b in panel.model["bodies"] if "FreeCAD Fly" in b.get("source", ""))
        at = {"name": "Fly", "body": fly["id"], "point_mm": [0.0, 0.0, 10.0]}
        dlg = panel.bearing_dialog(at, items=ITEMS)
        dlg.mode.setCurrentIndex(dlg.mode.findData("elastic"))
        dlg.C.setText("5050")
        dlg.n.setText("3")
        dlg._ok()
        assert dlg.result_element is None and dlg.err.text()
        dlg.n.setText("1.5")
        dlg._ok()
        e = dlg.result_element
        assert (e["body_i"], e["body_j"], e["axis"], e["radial_exponent"]) == ("ground", fly["id"], [0, 0, 1], 1.5)
        assert panel.add_element(e), panel.status.text()
        got = next(x for x in panel.elements if x["type"] == "bearing")
        assert got["point_mm"] == pytest.approx([0, 0, 10]) and got["axis"] == pytest.approx([0, 0, 1])
    finally:
        panel.close()
        App.closeDocument(doc.Name)
