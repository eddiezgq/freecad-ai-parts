"""出错时在模型上指出（wenquest-cad 细则-0.7.6 第十节 2.6）：界面里的锁死、死点。

- 两根轴各用转动副装在机架上、夹角 30°，再加“方向一致”把它们连死：只剩 0 个自由度，再加驱动——锁死。
  “计算出错”列表里点那一条：模型树选中涉及的运动副；
- 模型文件：滑块驱动的曲柄滑块，结果里死点列表每个死点一条（t = 0.25、0.75 s……）。
"""

from __future__ import annotations

import json

import pytest

from tests import test_mbd_dead_point as DP
from tests.test_fc_mbd_study import _cardan_doc, _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad


def test_ui_locked_mechanism_points_at_joints(gui):  # noqa: F811
    import FreeCAD as App
    import FreeCADGui as Gui

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc, _asm, _s1, _s2, _ax2 = _cardan_doc("locked", 30.0)
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        assert panel.add_element({"id": "O1", "type": "joint", "joint_type": "orientation", "part_i": "ShaftIn",
                                  "part_j": "ShaftOut", "point_mm": [0, 0, 0]}), panel.status.text()
        bodies = {b["id"]: b.get("source", "") for b in panel.model["bodies"]}
        drive = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute" and "ShaftIn" in bodies.get(j["body_j"], ""))
        assert panel.set_drive(drive, "speed", 60)
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is None
        assert getattr(panel, "problems", None) and panel.problems[0]["joints"], panel.status.text()
        dlg = panel.problem_dialog
        assert dlg.isVisible()
        r = panel.point_at(panel._current_model()[0], panel.problems[0])
        names = {o.Name for o in r["objects"]} | {o.Label for o in r["objects"]}
        sel = {o.Name for o in Gui.Selection.getSelection()}
        assert r["objects"] and sel == {o.Name for o in r["objects"]}
        assert set(panel.problems[0]["joints"]) & (names | {getattr(o, "ElementId", "") for o in r["objects"]})
        dlg.close()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_dead_points_listed_for_model_file(gui, tmp_path):  # noqa: F811
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    path = tmp_path / "sc.json"
    path.write_text(json.dumps(DP._slider_crank(), ensure_ascii=False), encoding="utf-8")
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_model_file(str(path)) is True, panel.status.text()
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        assert [round(p["t_s"], 6) for p in panel.problems[:2]] == [0.25, 0.75]
        assert panel.problem_dialog.isVisible()
        r = panel.point_at(panel.model, panel.problems[0])
        assert r["frame"] is None                                  # 模型文件没有动画
        panel.problem_dialog.close()
    finally:
        panel.close()
