"""模型树里的零件、运动副（wenquest-cad 细则-0.7.6 第十一节 ⑥，对标 Adams 模型树 1.19）。

四连杆（机架、曲柄、连杆、摇杆，4 个转动副）：树里“零件”4 项、“运动副”4 项；点一项，选中它指的对象；
树里停用摇杆—机架那个转动副：检查模型自由度 1 → 3（手算：开链 3 个构件、3 个转动副，6×3 − 5×3 = 3）；
关节改名、删掉，树跟着变；存盘重开还在。"""

from __future__ import annotations

import pytest

from tests.test_fc_mbd_assembly import STEEL, box, ground, joint
from tests.test_fc_mbd_study import _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad


def fourbar_doc():
    import FreeCAD as App
    import Materials

    from freecad_addon.fc.assembly_modules import load

    JointObject, _ = load()
    doc = App.newDocument("fourbar_tree")
    asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
    jg = asm.newObject("Assembly::JointGroup", "Joints")
    e = {"App": App, "doc": doc, "asm": asm, "jg": jg, "JO": JointObject, "mat": Materials.MaterialManager().getMaterial(STEEL)}
    fr = box(e, "Frame", (120, 10, 10), (-10, -5, -30))
    ground(e, fr)
    cr = box(e, "Crank", (40, 6, 6), (0, -3, -3))
    co = box(e, "Coupler", (100, 6, 6), (40, -3, 7))
    ro = box(e, "Rocker", (6, 6, 40), (137, -3, -30))
    joint(e, "RA", 1, fr, cr, (0, 0, 0), z=(0, 1, 0))
    joint(e, "RB", 1, cr, co, (40, 0, 10), z=(0, 1, 0))
    joint(e, "RC", 1, co, ro, (140, 0, 10), z=(0, 1, 0))
    joint(e, "RD", 1, ro, fr, (140, 0, -25), z=(0, 1, 0))
    doc.recompute()
    return doc


def test_ui_model_tree_parts_and_joints(gui, tmp_path):  # noqa: F811
    import FreeCAD as App
    import FreeCADGui as Gui

    from freecad_addon.fc import mbd_tree as MT
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = fourbar_doc()
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        parts, joints = MT.refs(panel.study, "part"), MT.refs(panel.study, "joint")
        assert sorted(o.Label for o in parts) == ["→ Coupler", "→ Crank", "→ Frame", "→ Rocker"]
        assert sorted(o.Label for o in joints) == ["→ RA", "→ RB", "→ RC", "→ RD"]
        assert {o.Label for o in panel.study.Group if MT.is_ref_group(o)} == {"零件", "运动副"} or \
            {o.Label for o in panel.study.Group if MT.is_ref_group(o)} == {"Part", "Joints"}
        rd = next(o for o in joints if o.Label == "→ RD")
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(rd)
        assert rd.Target in Gui.Selection.getSelection()                      # 点树里那一项，选中它指的关节
        assert panel.check_model(show=False)["dof"] == 1
        rd.Active = False                                                     # 树里停用
        assert MT.joint_active(rd.Target) is False
        _pump(gui, lambda: not any(j["id"] == "RD" for j in panel.model["joints"]))
        assert panel.check_model(show=False)["dof"] == 3
        rd.Active = True
        _pump(gui, lambda: any(j["id"] == "RD" for j in panel.model["joints"]))
        assert panel.check_model(show=False)["dof"] == 1
        rc = next(o for o in joints if o.Label == "→ RC")
        rc.Target.Label = "连杆—摇杆"                                          # 关节改名、删掉：重读装配体时树跟着变
        doc.removeObject(next(o for o in joints if o.Label == "→ RB").Target.Name)
        doc.recompute()
        panel.load_document(doc)
        assert sorted(o.Label for o in MT.refs(panel.study, "joint")) == sorted(["→ RA", "→ RD", "→ 连杆—摇杆"])
        path = str(tmp_path / "tree.FCStd")
        doc.saveAs(path)
    finally:
        panel.close()
        App.closeDocument(doc.Name)
    doc = App.openDocument(path)
    try:
        from freecad_addon.fc import mbd_doc as MD

        st = MD.find_study(doc.getObject("Assembly"))
        assert len(MT.refs(st, "part")) == 4 and len(MT.refs(st, "joint")) == 3
        assert all(o.Target is not None for o in MT.refs(st, "joint"))
    finally:
        App.closeDocument(doc.Name)
