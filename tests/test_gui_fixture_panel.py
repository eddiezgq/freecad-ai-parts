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


@pytest.mark.freecad
def test_panel_records_stock_and_old_fixture(gui, tmp_path):
    """接企业目录 → 校核通过后存为记录 → 装上、拆下（库存跟着变、回到原数）→ 换个相近的零件找旧夹具、复用（ADR-0164 第 11 节）"""
    from assist import fixture_design as D
    from freecad_addon.gui.fixture_panel import FixturePanel
    from tests.test_fixture_plan import HUMAN
    from tests.test_fixture_similar import scaled

    p = FixturePanel()
    p.quiet = True
    p.open_part(str(D.CASES / "box-b.json"))
    assert not p.save_button.isEnabled()
    p.attach_store(str(tmp_path))
    assert "操作人" in p.status.text() and p.model.store is None          # 第一次接要写操作人
    p.operator.setText("张工")
    p.attach_store(str(tmp_path))
    assert p.model.store is not None
    before = p.model.inventory_rows()
    p.model.set_candidates([HUMAN["box-b"]])
    p.refresh()
    p.recheck()
    assert p.save_button.isEnabled()
    p.save_record(ask=False)
    assert "FX-0001" in p.status.text()
    p.mount(pick=0)
    p.show_stock()
    assert p.model.inventory_rows() != before and "在用" in p.stock_text
    p.dismount(pick=0)
    p.show_stock()
    assert p.model.inventory_rows() == before and "已拆" in p.stock_text
    p.model.part = scaled(p.model.part, 0, 1.05)
    p.find_old(pick=0)
    assert "FX-0001" in p.status.text() and p.model.evaluation is not None and p.model.evaluation.passed
    p.close()
