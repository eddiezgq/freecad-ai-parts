"""平缝机实战卡点 ⑤⑨⑩（ADR-0322）：车削件轴线不沿 Z 自动摆正、读不出来不留空作业；作业面板加尾座；作业面板按钮分三行。"""

from __future__ import annotations

import pytest

from analysis import cam
from tests.test_fc_cam_library import gui  # noqa: F401 —— 同一套界面夹具
from tests.verification import record_verdict

pytestmark = pytest.mark.freecad


def _shaft():
    from tests.test_fc_cam_tree import _ex

    return _ex().shaft()


def test_off_axis_shaft_is_aligned():
    """阶梯轴绕 Y 转 90°（轴线沿 X）再挪开：新建车削作业自动建“车削摆正”副本，读出的外圆、槽、内孔与原来摆正的完全一样；
    原零件不动、隐藏不了（不开界面）也不报错"""
    import FreeCAD as App

    from freecad_addon.fc import cam_doc
    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camalign")
    try:
        ref = cam_doc.turn_features(_shaft())
        sh = _shaft()
        sh.rotate(App.Vector(0, 0, 0), App.Vector(0, 1, 0), 90)
        sh.translate(App.Vector(30, -12, 50))
        m = doc.addObject("Part::Feature", "Shaft")
        m.Shape = sh
        doc.recompute()
        with pytest.raises(cam_doc.CamDocError):
            cam_doc.turn_features(sh)
        job = CO.new_job(doc, m, "turn")
        assert job.Model is not m and job.Model.Label.endswith("（车削摆正）") and m.Shape.BoundBox.isInside(sh.BoundBox.Center) and abs(m.Shape.BoundBox.XLength - sh.BoundBox.XLength) < 1e-9
        d = CO._js(job, "PartData", {})
        assert d["segments"] == ref["segments"] and d["grooves"] == ref["grooves"] and d["bore"] == ref["bore"]
        assert cam_doc.turn_alignment(job.Model.Shape) is None                  # 副本已经沿 Z、过原点
        record_verdict(("车削件轴线不沿 Z：自动摆正后读出的轮廓与原来一样", "off-axis turned part: auto-aligned copy gives the same features"), True, True)
    finally:
        App.closeDocument(doc.Name)


def test_failed_turn_job_leaves_nothing():
    """不是回转体（方块）建车削作业：报错，文档里不留作业、装夹"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_doc
    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camnoempty")
    try:
        m = doc.addObject("Part::Feature", "Box")
        m.Shape = Part.makeBox(30, 20, 10)
        doc.recompute()
        n0 = len(doc.Objects)
        with pytest.raises(cam_doc.CamDocError):
            CO.new_job(doc, m, "turn")
        assert len(doc.Objects) == n0 and not any(CO.is_job(o) or CO.is_setup(o) for o in doc.Objects)
    finally:
        App.closeDocument(doc.Name)


def test_tailstock_option():
    """作业勾“尾座”：设置带 tailstock，检查清单不再提示“没有尾座”，多一条要逐条确认的“尾座顶尖没进整机仿真”"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_fc_cam_tree import _turn_job

    doc = App.newDocument("camtail")
    try:
        job = _turn_job(doc)
        CO.draft(job)
        job.Fixture = "15, 80"
        assert "tailstock" not in CO.turn_setup(job)
        job.Tailstock = True
        assert CO.turn_setup(job)["tailstock"] is True
        r = CO.calculate(job)
        txt = [c for p in r["data"]["programs"] for c in p["checks"]]
        assert not any("没有尾座：" in c["text"] for c in txt)
        assert any("尾座顶尖" in c["text"] and c["level"] == "unknown" for c in txt)
    finally:
        App.closeDocument(doc.Name)


def test_grip_checks_guided_vs_tailstock():
    """走心机导套支撑不出尾座那条；真用尾座才出"""
    st = {"min_grip_mm": 8}
    g = cam._grip_checks({**st, "_guided": True}, 200, 20, 30)
    t = cam._grip_checks({**st, "tailstock": True}, 200, 20, 30)
    assert not any("尾座" in c["text"] for c in g) and any("尾座顶尖" in c["text"] for c in t)


def test_job_panel_buttons_three_rows(gui):  # noqa: F811
    """作业面板十个按钮分三行（编程 / 程序 / 质量），每行不超过 4 个；车削面板有“尾座”勾选，应用后写进作业"""
    import FreeCAD as App

    from freecad_addon.gui import cam_tree_panels as P
    from tests.test_fc_cam_tree import _turn_job

    doc = App.newDocument("campanelrows")
    try:
        job = _turn_job(doc)
        jp = P.JobPanel(job)
        g = jp.button_grid
        assert g.rowCount() == 3 and g.columnCount() <= 4 and g.count() == 10
        jp.tailstock.setChecked(True)
        jp.apply()
        assert job.Tailstock is True
        jp.form.resize(1000, 700)
        jp.form.show()
        gui.processEvents()
        assert jp.form.sizeHint().width() <= 1000 or jp.form.minimumSizeHint().width() <= 1000
        jp.form.close()
    finally:
        App.closeDocument(doc.Name)
