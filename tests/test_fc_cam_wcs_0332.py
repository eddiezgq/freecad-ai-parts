"""ADR-0332：铣削作业设工件坐标（FreeCAD）——选面朝上、原点放毛坯左前角 / 孔中心；毛坯改了不出程序；工序点选了面时拒绝；还原"""

from __future__ import annotations

import pytest

from tests.test_fc_cam_library import gui  # noqa: F401 —— 同一套界面夹具
from tests.verification import record, record_verdict

pytestmark = pytest.mark.freecad


def _block():
    """100 × 60 × 20 方块，顶面 (30, 20) 处一个 Ø10 通孔；绕 X 转 90°（顶面朝 −Y）再挪到 (300, −200, 50)"""
    import FreeCAD as App
    import Part

    b = Part.makeBox(100, 60, 20).cut(Part.makeCylinder(5, 20, App.Vector(30, 20, 0)))
    b.rotate(App.Vector(0, 0, 0), App.Vector(1, 0, 0), 90)
    b.translate(App.Vector(300, -200, 50))
    return b


def _face(shape, n, area_min=1000.0):
    for i, f in enumerate(shape.Faces):
        if type(f.Surface).__name__ == "Plane" and f.Area > area_min:
            nn = f.Surface.Axis * (1 if f.Orientation == "Forward" else -1)
            if (nn - n).Length < 1e-9:
                return f"Face{i + 1}"
    raise AssertionError("找不到面")


def _hole_edge(shape, face):
    f = shape.getElement(face)
    for e in f.Edges:
        if type(e.Curve).__name__ == "Circle":
            for i, ee in enumerate(shape.Edges):
                if ee.isSame(e):
                    return f"Edge{i + 1}"
    raise AssertionError("找不到孔边")


def test_wcs_face_up_corner_and_hole():
    import FreeCAD as App

    from analysis.cam import progsheet, wcs
    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camwcs")
    try:
        m = doc.addObject("Part::Feature", "Block")
        m.Shape = _block()
        doc.recompute()
        bb0 = m.Shape.BoundBox
        job = CO.new_job(doc, m, "mill")
        top = _face(m.Shape, App.Vector(0, -1, 0))
        spec = CO.set_wcs(job, "face", 0, "lf", [(m, top)])
        cp = job.Model
        b = cp.Shape.BoundBox
        assert cp is not m and cp.Label.endswith("（工件坐标）") and job.WcsSource is m
        assert abs(b.XMin) < 1e-6 and abs(b.YMin) < 1e-6 and abs(b.XLength - 100) < 1e-6 and abs(b.YLength - 60) < 1e-6
        assert abs(b.ZLength - 20) < 1e-6
        _face(cp.Shape, App.Vector(0, 0, 1))                          # 原来的顶面朝上了（面积够大的 +Z 平面）
        assert abs(CO._js(job, "PartData", {})["z_top"] - b.ZMax) < 1e-9
        assert m.Shape.BoundBox.isInside(bb0.Center) and abs(m.Shape.BoundBox.XMin - bb0.XMin) < 1e-9     # 原零件没动
        assert doc.getObject(job.Name + "_WCSAxes") is not None
        text = progsheet.zero_text({"box": [0, 0, 100, 60], "top": 0.0, "wcs_text": wcs.describe(spec)}, "mill")
        assert "X0Y0 在毛坯左前角" in text and "选的面朝上" in text

        job.StockSide = 5.0                                           # 毛坯改了：原点不在左前角，拒绝出程序
        with pytest.raises(CO.CamObjError, match="毛坯改了"):
            CO.calculate(job)
        CO.set_wcs(job, "face", 0, "lf", [(job.Model, _face(job.Model.Shape, App.Vector(0, 0, 1)))])   # 选副本上的面重设
        st = CO.mill_stock(job)
        assert abs(st["box"][0]) < 1e-6 and abs(st["box"][1]) < 1e-6 and abs(st["box"][2] - 110) < 1e-6
        CO.wcs_check(job)
        assert len([o for o in doc.Objects if o.Name.startswith("Block_WCS")]) == 1      # 重设不越建越多

        cpf = _face(job.Model.Shape, App.Vector(0, 0, 1))
        CO.set_wcs(job, "face", 90, "point", [(job.Model, cpf), (job.Model, _hole_edge(job.Model.Shape, cpf))])
        cyl = next(f for f in job.Model.Shape.Faces if type(f.Surface).__name__ == "Cylinder")
        off = (cyl.Surface.Center.x ** 2 + cyl.Surface.Center.y ** 2) ** 0.5
        assert off < 1e-6
        record(("工件坐标原点放孔中心：孔轴线离 X0Y0", "WCS origin at hole centre: hole axis offset from X0Y0"), off, 0.0, tol=1e-6, rel=False,
               unit="mm")

        s = CO.setups(job)[0]
        op = CO.new_op(s, "pocket")
        op.Geometry = [(job.Model, "Face1")]
        before = job.Model
        with pytest.raises(CO.CamObjError, match="点选了面"):
            CO.set_wcs(job, "model", 0, "lf")
        assert job.Model is before
        op.Geometry = []

        CO.set_wcs(job)                                               # 模型坐标、模型原点：还原成原件
        assert job.Model is m and job.WcsSource is None and "wcs" not in CO._js(job, "PartData", {})
        assert not [o for o in doc.Objects if o.Name.startswith("Block_WCS")]
        assert doc.getObject(job.Name + "_WCSAxes") is None
        assert abs(CO._js(job, "PartData", {})["z_top"] - bb0.ZMax) < 1e-6
        record_verdict(("工件坐标：选面朝上、毛坯角点、孔中心、改毛坯拒绝出程序、点选时拒绝、还原", "WCS: face up, stock corner, hole centre, guards, reset"),
                       "pass", "pass")
    finally:
        App.closeDocument(doc.Name)


def test_turn_job_refuses_wcs():
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camwcs2")
    try:
        m = doc.addObject("Part::Feature", "Rod")
        m.Shape = Part.makeCylinder(10, 50)
        doc.recompute()
        job = CO.new_job(doc, m, "turn")
        with pytest.raises(CO.CamObjError, match="只用于铣削"):
            CO.set_wcs(job, "model", 90, "model")
    finally:
        App.closeDocument(doc.Name)


def test_job_panel_wcs(gui):  # noqa: F811
    """铣削作业面板“工件坐标”一组：三维视图里选顶面，选“选的平面朝上”“毛坯中心”后按按钮——零件换成副本、状态栏写设定；车削面板没有这一组"""
    import FreeCAD as App
    import FreeCADGui as Gui

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    doc = App.newDocument("camwcspanel")
    try:
        m = doc.addObject("Part::Feature", "Block")
        m.Shape = _block()
        doc.recompute()
        job = CO.new_job(doc, m, "mill")
        jp = P.JobPanel(job)
        jp.wcs_orient.setCurrentIndex(jp.wcs_orient.findData("face"))
        jp.wcs_origin.setCurrentIndex(jp.wcs_origin.findData("center"))
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(doc.Name, m.Name, _face(m.Shape, App.Vector(0, -1, 0)))
        jp.do_wcs()
        Gui.Selection.clearSelection()
        b = job.Model.Shape.BoundBox
        assert job.Model is not m and abs(b.Center.x) < 1e-6 and abs(b.Center.y) < 1e-6
        assert "X0Y0 在毛坯中心" in jp.status.text() or "stock centre" in jp.status.text()
        jp2 = P.JobPanel(job)                                         # 再打开面板：下拉框显示已设的
        assert jp2.wcs_orient.currentData() == "face" and jp2.wcs_origin.currentData() == "center"
    finally:
        App.closeDocument(doc.Name)
