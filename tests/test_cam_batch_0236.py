"""ADR-0236：快捷键、作业 / 装夹右键菜单、批量重算与确认（对标清单 H12）"""

import os
from pathlib import Path

import pytest

ACCELS = {"FAP_CamOpRegen": "W, R", "FAP_CamOpConfirm": "W, C", "FAP_CamOpUp": "W, U", "FAP_CamOpDown": "W, D", "FAP_CamJob": "W, J",
          "FAP_CamOpCopy": "W, P", "FAP_CamOpHide": "W, H", "FAP_CamOp_reverse": "W, V", "FAP_CamOp_reorder": "W, O", "FAP_CamReplay": "W, S"}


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
        assert CO.batch([s], "regen") == [] and doc.UndoCount == n0 + 1
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_shortcuts_unique_and_context_menus():
    """快捷键都登记上了，且整个 FreeCAD 里没有别的命令用同一个；作业、装夹有右键菜单"""
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.gui import cam_brand

    cam_brand.register()
    for cmd, acc in ACCELS.items():
        assert FreeCADGui.Command.get(cmd).getInfo()["shortcut"].replace(" ", "") == acc.replace(" ", ""), cmd
        assert FreeCADGui.Command.listByShortcut(acc) == [cmd], (acc, FreeCADGui.Command.listByShortcut(acc))
    assert cam_brand.JOB_MENU[:3] == ["FAP_CamJob", "FAP_CamOpRegen", "FAP_CamOpConfirm"]
