"""ADR-0333：铣削“建翻面作业”（FreeCAD）——底面朝上、毛坯 = 零件 ∪ 零件底面以下的毛坯；没有底面余量、车削作业拒绝"""

from __future__ import annotations

import pytest

from tests.test_fc_cam_library import gui  # noqa: F401 —— 同一套界面夹具
from tests.verification import record, record_verdict

pytestmark = pytest.mark.freecad


def _block():
    """100 × 60 × 20 方块，顶面 (30, 20) 处 Ø10 盲孔深 8"""
    import FreeCAD as App
    import Part

    return Part.makeBox(100, 60, 20).cut(Part.makeCylinder(5, 8, App.Vector(30, 20, 12)))


def test_flip_job_block():
    import FreeCAD as App

    from analysis import cam
    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camflip")
    try:
        m = doc.addObject("Part::Feature", "Block")
        m.Shape = _block()
        doc.recompute()
        job = CO.new_job(doc, m, "mill")
        job.StockSide, job.StockBottom = 2.0, 3.0
        CO.set_wcs(job, "model", 0, "lf")
        nj, note = CO.flip_job(job)
        assert note == "" and nj is not job and nj.Kind == "mill" and nj.WcsSource is m
        assert nj.Machine == job.Machine and nj.Post == job.Post and not CO.ops(CO.setups(nj)[0])
        pb = nj.Model.Shape.BoundBox
        assert abs(pb.XLength - 100) < 1e-6 and abs(pb.YLength - 60) < 1e-6
        hole = next(f for f in nj.Model.Shape.Faces if type(f.Surface).__name__ == "Cylinder")
        assert hole.BoundBox.ZMax < pb.ZMin + 8 + 1e-6               # 原来顶面的盲孔翻到底下去了
        st = CO.mill_stock(nj)
        assert abs(st["box"][0]) < 1e-6 and abs(st["box"][1]) < 1e-6
        assert abs(st["box"][2] - 104) < 1e-6 and abs(st["box"][3] - 64) < 1e-6
        vol_ref = m.Shape.Volume + 104 * 64 * 3
        vol = nj.StockModel.Shape.Volume
        assert abs(vol - vol_ref) / vol_ref < 1e-6
        assert abs(CO.stock_top(nj) - 3.0) < 1e-6
        record(("翻面毛坯体积 = 零件 + 104 × 64 × 3", "flip stock volume = part + 104 × 64 × 3"), vol, vol_ref, tol=1e-6, unit="mm³")
        CO.draft(nj, None)                                            # 规则起草：毛坯顶面高 3 → 第一道是面铣
        first = CO.ops(CO.setups(nj)[0])[0]
        assert first.OpKind == "face"
        assert CO.build_setup(nj).get("flip_of") == job.Label
        notes = cam.flip_notes({"flip_of": job.Label})
        assert notes and notes[0]["level"] == "unknown" and "翻面装夹" in notes[0]["text"]
        for o in [o for s in CO.setups(nj) for o in CO.ops(s)]:
            o.Status = "已确认"
        r = CO.calculate(nj)
        texts = [c["text"] for p in r["data"]["programs"] for c in p["checks"] if c["level"] == "unknown"]
        assert any("翻面装夹" in t for t in texts)                    # 逐条确认的未知项里有这一条
        from analysis.cam import wcs

        assert wcs.describe(CO._js(nj, "PartData", {})["wcs"]).startswith("工件坐标：翻面装夹")
        record_verdict(("建翻面作业：底面朝上、毛坯取剩下的料、原点在新毛坯左前角", "flip job: bottom up, stock is the remaining material, origin at new stock corner"),
                       "pass", "pass")
    finally:
        App.closeDocument(doc.Name)


def test_flip_job_refusals():
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camflip2")
    try:
        m = doc.addObject("Part::Feature", "Block")
        m.Shape = _block()
        doc.recompute()
        job = CO.new_job(doc, m, "mill")
        n = len(doc.Objects)
        with pytest.raises(CO.CamObjError, match="不用翻面"):
            CO.flip_job(job)
        assert len(doc.Objects) == n
        r = doc.addObject("Part::Feature", "Rod")
        r.Shape = Part.makeCylinder(10, 50)
        doc.recompute()
        tj = CO.new_job(doc, r, "turn")
        with pytest.raises(CO.CamObjError, match="只用于铣削"):
            CO.flip_job(tj)
    finally:
        App.closeDocument(doc.Name)


def test_job_panel_flip_button(gui):  # noqa: F811
    """作业面板“建翻面作业”按钮：建出第二个作业，状态栏写名字"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    doc = App.newDocument("camflip3")
    try:
        m = doc.addObject("Part::Feature", "Block")
        m.Shape = _block()
        doc.recompute()
        job = CO.new_job(doc, m, "mill")
        jp = P.JobPanel(job)
        jp.stock_bottom.setValue(3.0)
        jp.do_flip()
        jobs = [o for o in doc.Objects if CO.is_job(o)]
        assert len(jobs) == 2 and job.StockBottom == 3.0
        assert "翻面" in jp.status.text() or "flip" in jp.status.text().lower()
        assert "毛坯中心" in jp.status.text() or "centre" in jp.status.text()      # 原来是模型原点：翻面后改放毛坯中心
    finally:
        App.closeDocument(doc.Name)
