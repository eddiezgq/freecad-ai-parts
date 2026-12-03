"""“组合夹具”面板（ADR-0164 第 5a 节）：在 FreeCAD 里打开零件、填候选、重新校核，校核表上红黄绿；改表格里的点后重新校核。
AI 用写定的回答代替真实模型。"""

from __future__ import annotations

import os

import pytest


@pytest.fixture(scope="module")
def gui():
    import FreeCAD  # noqa: F401
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from PySide import QtWidgets

    return QtWidgets.QApplication.instance()


@pytest.mark.freecad
def test_panel_ai_edit_and_recheck(gui):
    from assist import fixture_design as D
    from freecad_addon.gui.fixture_panel import FixturePanel
    from tests.test_fixture_plan import HUMAN, Scripted, as_tool, cand, std_points

    p = FixturePanel()
    p.open_part(str(D.CASES / "box-a.json"))
    assert "箱体 A" in p.part_label.text()
    bad = as_tool(cand(std_points(150, 100, 20), clamp="right"))
    p.run_ai(Scripted([{"candidates": [bad]}, {"candidates": [as_tool(HUMAN["box-a"])]}]))
    assert p.choice.count() == 2 and p.points.rowCount() == 6
    p.recheck()
    assert p.checks.rowCount() >= 4 and p.model.evaluation.passed
    p.points.item(0, 2).setText("1")                                         # A1 挪到离边 1 mm
    assert p.model.evaluation is None
    p.recheck()
    assert not p.model.evaluation.passed
    verdicts = [p.checks.item(r, 1).text() for r in range(p.checks.rowCount())]
    assert any(v in ("不通过", "Fail") for v in verdicts)
    p.close()
