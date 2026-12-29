"""ADR-0235：长计算的进度与取消（对标清单 H7）"""

from pathlib import Path

import pytest

from analysis import cam
from analysis.cam import paths as P
from analysis.common import progress as PG
from freecad_addon.gui import cam_progress as CP


@pytest.fixture(autouse=True)
def _no_throttle(monkeypatch):
    monkeypatch.setattr(PG, "MIN_INTERVAL_S", 0.0)


def _setup():
    mv = P.mill_pocket((0, 0, 60, 40), 5, 10, 10, 6, 5, 800, 300)
    prog = {"number": 1, "title": "t", "ops": [{"tool": {"n": 1, "d": 10.0, "kind": "endmill", "flutes": 4},
                                               "spindle": {"rpm": 3000}, "safe": 5.0, "moves": mv, "title": "p"}]}
    return {"mode": "program", "machine": "EX-VMC", "program": prog, "stock": {"box": [-5, -5, 65, 45], "height": 20}}


def test_tick_without_hook_is_noop():
    PG.tick(1, 2, "x")
    assert not PG.active()


def test_stages_map_progress_and_report_text():
    seen = []
    with PG.reporting(lambda f, t: seen.append((f, t))):
        with PG.stage("切削仿真", 0.25, 0.5):
            PG.tick(1, 2)
        PG.tick(3, 4, "收尾")
    assert seen[0] == (0.25, "切削仿真")
    assert seen[1] == (pytest.approx(0.375), "切削仿真")
    assert seen[2] == (0.75, "收尾")
    assert not PG.active()


def test_program_run_reports_and_cancels():
    """program 模式：切削仿真、整机仿真各报进度（单调不减）；钩子抛 Cancelled 一直抛到调用方，不被“计算失败”吞掉"""
    seen = []
    with PG.reporting(lambda f, t: seen.append((f, t))):
        r = cam.run(_setup())
    assert r["status"] == "ok" and any("切削仿真" in t for _f, t in seen)
    fr = [f for f, _t in seen if f is not None]
    assert fr == sorted(fr) and fr[-1] <= 1.0
    n = {"k": 0}

    def stop(_f, _t):
        n["k"] += 1
        if n["k"] > 5:
            raise PG.Cancelled("取消")

    with pytest.raises(PG.Cancelled), PG.reporting(stop):
        cam.run(_setup())


def test_finish3d_drop_cancels_in_thread_pool():
    """三维精加工的分块并行：取消时没开始的块不再算，异常抛到调用线程"""
    import numpy as np

    from analysis.cam import finish3d as F

    xs = np.linspace(-30, 30, 120)
    X, Y = np.meshgrid(xs, xs)
    Z = np.sqrt(np.clip(900 - X ** 2 - Y ** 2, 0, None))
    tri = []
    for i in range(len(xs) - 1):
        for j in range(len(xs) - 1):
            a, b, c, d = ((X[i, j], Y[i, j], Z[i, j]), (X[i, j + 1], Y[i, j + 1], Z[i, j + 1]),
                          (X[i + 1, j + 1], Y[i + 1, j + 1], Z[i + 1, j + 1]), (X[i + 1, j], Y[i + 1, j], Z[i + 1, j]))
            tri += [(a, b, c), (a, c, d)]
    mesh = F.Mesh(np.array(tri, float))
    pts = np.random.default_rng(1).uniform(-30, 30, (200_000, 2))

    def stop(_f, _t):
        raise PG.Cancelled("取消")

    with pytest.raises(PG.Cancelled), PG.reporting(stop):
        F.drop(mesh, F.Cutter(5, 5), pts, chunk=20_000)
    assert F.drop(mesh, F.Cutter(5, 5), pts[:10])["z"].shape == (10,)      # 取消后照常能算


def test_gui_hook_scales_and_cancels():
    vals, labels, pumped = [], [], []
    stop = {"v": False}
    h = CP.make_hook("计算并检查", vals.append, labels.append, lambda: pumped.append(1), lambda: stop["v"])
    h(0.5, "切削仿真")
    h(None, "")
    assert vals == [500, None] and len(pumped) == 2 and labels[0].endswith("切削仿真")
    stop["v"] = True
    with pytest.raises(PG.Cancelled) as ei:
        h(0.6, "")
    assert str(ei.value) == CP.CANCELLED_TEXT


@pytest.mark.freecad
def test_cancel_rolls_back_cam_step():
    """工作台：添加工序中途取消，整步撤回——没有多出工序，撤销栈不多一步"""
    _cancel_case()


@pytest.mark.freecad
def test_cancel_rolls_back_with_gui():
    """带界面时同样整步撤回：重算刀路开的临时文档一关，FreeCAD 会提交当前事务——临时文档要等这一步结束再关（tempdoc）；
    正常添加的工序一次撤销整个撤掉"""
    import os

    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    _cancel_case(undo_whole=True)


def _cancel_case(undo_whole=False):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_cam_finish3d_ui_0173 import _cavity

    lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
    doc = App.newDocument("progress0235g" if undo_whole else "progress0235")
    try:
        doc.UndoMode = 1
        m = doc.addObject("Part::Feature", "Cavity")
        m.Shape = _cavity()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
        s = CO.setups(job)[0]
        names, undo = sorted(o.Name for o in doc.Objects), doc.UndoCount

        def stop(_f, _t):
            raise PG.Cancelled("取消")

        with pytest.raises(PG.Cancelled), PG.reporting(stop):
            CO.add_op(s, "steep_shallow")
        assert sorted(o.Name for o in doc.Objects) == names and doc.UndoCount == undo
        op = CO.add_op(s, "steep_shallow")                 # 取消后照常能加
        assert CO.ops(s) == [op] and doc.UndoCount == undo + 1
        if undo_whole:
            doc.undo()
            assert sorted(o.Name for o in doc.Objects) == names and not [d for d in App.listDocuments() if "WenQuestCamTmp" in d]
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_qt_progress_dialog_runs_and_cancels(monkeypatch):
    """真的 Qt 进度框（无界面平台）：算完返回结果；“取消”按下后抛 Cancelled"""
    import os

    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from PySide import QtWidgets

    def work(n):
        for i in range(n):
            PG.tick(i, n, "第几步")
        return n

    assert CP.run(None, "计算并检查", work, 20) == 20
    monkeypatch.setattr(QtWidgets.QProgressDialog, "wasCanceled", lambda self: True)
    with pytest.raises(PG.Cancelled):
        CP.run(None, "计算并检查", work, 20)


@pytest.mark.freecad
def test_temp_documents_leave_the_user_window_in_front():
    """带界面时算刀路开的临时文档关掉以后，用户原来看的窗口还在最前面——
    原来窗口区会把“下一个”窗口顶上来，文档里有工程图时三维画面自己跳成图纸（关节模组全流程第 8 步）"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from PySide import QtWidgets

    from freecad_addon.fc import tempdoc

    area = FreeCADGui.getMainWindow().findChild(QtWidgets.QMdiArea)
    names = [App.newDocument(n).Name for n in ("winA", "winB", "winC")]
    try:
        for k in range(3):
            App.setActiveDocument(names[k])
            FreeCADGui.activateView("Gui::View3DInventor", True)
            QtWidgets.QApplication.processEvents()
            mine = area.activeSubWindow()
            tempdoc.hold()
            try:
                with tempdoc.opened("winTmp"):
                    QtWidgets.QApplication.processEvents()
            finally:
                tempdoc.release()
            assert area.activeSubWindow() is mine, k
            with tempdoc.opened("winTmp"):
                QtWidgets.QApplication.processEvents()
            assert area.activeSubWindow() is mine, k
    finally:
        for n in names:
            App.closeDocument(n)
