"""ADR-0236：快捷键、作业 / 装夹右键菜单、批量重算与确认（对标清单 H12）"""

import os
from pathlib import Path

import pytest

ACCELS = {"FAP_CamOpRegen": "Y, R", "FAP_CamOpConfirm": "Y, C", "FAP_CamOpUp": "Y, U", "FAP_CamOpDown": "Y, D", "FAP_CamJob": "Y, J",
          "FAP_CamOpCopy": "Y, P", "FAP_CamOpHide": "Y, H", "FAP_CamOp_reverse": "Y, V", "FAP_CamOp_reorder": "Y, O", "FAP_CamReplay": "Y, S"}


def test_batch_unknown_action_and_empty():
    from freecad_addon.fc import cam_objects as CO

    assert CO.batch([], "regen") == []
    with pytest.raises(CO.CamObjError):
        CO.batch([], "frobnicate")


@pytest.mark.freecad
def test_batch_regen_confirm_one_undo_step():
    """选作业：里面所有工序一起重算、确认，各是一个撤销步骤；有一道确认不了不影响其余，失败的列出来"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_cam_finish3d_ui_0173 import _cavity

    lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
    doc = App.newDocument("batch0236")
    try:
        doc.UndoMode = 1
        m = doc.addObject("Part::Feature", "Cavity")
        m.Shape = _cavity()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
        s = CO.setups(job)[0]
        a, b = CO.add_op(s, "pocket"), CO.add_op(s, "profile")
        assert CO.ops_in([job]) == [a, b] and CO.ops_in([s, a]) == [a, b]
        b.Ap = 999.0                                         # 切深超出刀具样本：确认不了
        n0 = doc.UndoCount
        fails = CO.batch([job], "confirm")
        assert doc.UndoCount == n0 + 1
        assert a.Status == "已确认" and b.Status != "已确认" and [f[0] for f in fails] == [b.Label]
        doc.undo()
        assert a.Status != "已确认"
        with CO.undoable(doc, "修改工序"):
            a.Ap = a.Ap / 2                                   # 改了切深：重算会改刀路（刀路没变时 FreeCAD 不记空的撤销步骤）
        moves = a.Moves
        assert CO.batch([s], "regen") == [] and doc.UndoCount == n0 + 2 and a.Moves != moves
        doc.undo()
        assert a.Moves == moves
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_shortcuts_unique_and_context_menus():
    """工作台激活后快捷键都挂上了；FreeCAD 自带与零件、零件设计、草图、CAM、草图绘制、有限元工作台的命令里没有别的用同一个；作业、装夹有右键菜单"""
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.gui import cam_brand

    cam_brand.register()
    for wb in ("PartWorkbench", "PartDesignWorkbench", "SketcherWorkbench", "CAMWorkbench", "DraftWorkbench", "FemWorkbench"):
        if wb in FreeCADGui.listWorkbenches():               # 常用工作台的命令也建出来，一起查重
            FreeCADGui.activateWorkbench(wb)
    FreeCADGui.activateWorkbench(cam_brand.WORKBENCH)          # 快捷键在命令的动作建出来（工作台激活）时才挂上
    for cmd, acc in ACCELS.items():
        assert FreeCADGui.Command.get(cmd).getInfo()["shortcut"].replace(" ", "") == acc.replace(" ", ""), cmd
        assert FreeCADGui.Command.listByShortcut(acc) == [cmd], (acc, FreeCADGui.Command.listByShortcut(acc))
    assert cam_brand.JOB_MENU[:3] == ["FAP_CamJob", "FAP_CamOpRegen", "FAP_CamOpConfirm"]
