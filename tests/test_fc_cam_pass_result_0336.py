"""ADR-0336：铣削作业的加工结果传给下一作业当毛坯、翻面毛坯用加工结果、STL 毛坯（FreeCAD）"""

from __future__ import annotations

import numpy as np
import pytest

from tests.test_fc_cam_library import gui  # noqa: F401 —— 同一套界面夹具
from tests.verification import record, record_verdict

pytestmark = pytest.mark.freecad


def _part():
    """100 × 60 × 20 方块，顶面 40 × 20 × 8 型腔，型腔底上 (20, 30) 处 Ø10 通孔"""
    import FreeCAD as App
    import Part

    b = Part.makeBox(100, 60, 20).cut(Part.makeBox(40, 20, 8, App.Vector(30, 20, 12)))
    return b.cut(Part.makeCylinder(5, 20, App.Vector(15, 30, 0)))


def _job(doc, wcs=False):
    from freecad_addon.fc import cam_objects as CO

    m = doc.addObject("Part::Feature", "Block")
    m.Shape = _part()
    doc.recompute()
    job = CO.new_job(doc, m, "mill")
    job.StockSide, job.StockBottom, job.StockTop = 2.0, 3.0, 1.0
    if wcs:
        CO.set_wcs(job, "model", 90, "lf")                         # 带转角 + 原点平移，结果要变回原零件坐标
    CO.draft(job, None)
    return m, job


def test_pass_result_next_and_flip():
    import FreeCAD as App
    import Part

    from analysis import cam
    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("campass")
    try:
        m, job = _job(doc, wcs=True)
        kinds = [o.OpKind for s in CO.setups(job) for o in CO.ops(s)]
        assert "face" in kinds and "profile" in kinds
        sh, h = CO.result_stock(job)
        assert sh.isValid() and sh.ShapeType == "Solid"
        b = sh.BoundBox
        assert abs(b.ZMax - 20.0) < h and abs(b.ZMin + 3.0) < h       # 顶面已面铣到零件顶面；底面余量还在
        assert abs(b.XMin + 2.0) < h + 0.05 and abs(b.XMax - 102.0) < h + 0.05   # 外轮廓只铣到零件底面：底面余量那层四周的余量还在
        part_v = m.Shape.Volume
        slab = 104 * 64 * 3
        vol = sh.Volume
        assert part_v + slab <= vol * 1.002 and vol < (part_v + slab) * 1.01   # 只多清不到的角、孔底（体积 < 1 %）
        record(("加工结果实体体积 ≈ 零件 + 底面余量层（差 < 1 %）", "result-stock volume ≈ part + bottom slab (< 1 %)"),
               vol, part_v + slab, tol=0.01, unit="mm³")
        # 孔壁：竖直 Ø10 通孔——真孔壁上的点到加工结果表面的距离 ≤ h + 0.05（重建尖角圆掉约半格 + 简化误差）
        import FreeCAD

        shell = sh.Shells[0]
        err = max(shell.distToShape(Part.Vertex(FreeCAD.Vector(15 + 5 * np.cos(a), 30 + 5 * np.sin(a), z)))[0]
                  for a in np.linspace(0, 2 * np.pi, 12, endpoint=False) for z in (4.0, 10.0, 16.0))
        assert err <= h + 0.05
        record(("加工结果孔壁到孔轴距离误差 ≤ 格距 h + 0.05", "result-stock hole-wall radius error ≤ grid h + 0.05"),
               err, 0.0, tol=h + 0.05, rel=False, unit="mm")

        nj = CO.next_job(job)
        assert nj is not job and nj.Kind == "mill" and nj.Machine == job.Machine and not CO.ops(CO.setups(nj)[0])
        d0, d1 = CO._js(job, "PartData", {}), CO._js(nj, "PartData", {})
        assert np.allclose(d0["wcs"]["matrix"], d1["wcs"]["matrix"]) and d1["wcs"]["origin"] == "prev"
        assert d1["stock_from"]["job"] == job.Label and abs(d1["stock_from"]["h"] - h) < 1e-9
        src_stock = nj.WcsStockSource or nj.StockModel
        assert abs(src_stock.Shape.Volume - vol) / vol < 1e-6
        assert abs(nj.Model.Shape.BoundBox.ZMax - job.Model.Shape.BoundBox.ZMax) < 1e-6
        CO.wcs_check(nj)                                           # 原点“同上一作业”：毛坯变小了也不报原点不对
        from analysis.cam import wcs

        assert wcs.describe(d1["wcs"]).endswith("X0Y0 同上一作业；Z0 在零件顶面")
        CO.draft(nj, None)                                          # 毛坯已面铣到顶：起草不出面铣
        assert "face" not in [o.OpKind for s in CO.setups(nj) for o in CO.ops(s)]
        notes = cam.flip_notes(CO.build_setup(nj))
        assert notes and notes[0]["level"] == "unknown" and "加工结果" in notes[0]["text"]

        fj, _note = CO.flip_job(job, from_result=True)
        fs = fj.WcsStockSource or fj.StockModel
        assert abs(fs.Shape.Volume - vol) / vol < 1e-6
        fd = CO._js(fj, "PartData", {})
        assert fd["flip_of"] == job.Label and fd["stock_from"]["job"] == job.Label
        CO.draft(fj, None)
        fn = cam.flip_notes(CO.build_setup(fj))
        assert len(fn) == 1 and "加工结果" in fn[0]["text"] and "已把零件底面以上" not in fn[0]["text"]
        record_verdict(("建下一作业 / 翻面作业：毛坯取加工结果，工件坐标照抄", "next / flip job: stock from machining result, WCS kept"),
                       "pass", "pass")
    finally:
        App.closeDocument(doc.Name)


def test_stl_stock_and_refusals():
    import FreeCAD as App
    import Mesh
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("campass2")
    try:
        m = doc.addObject("Part::Feature", "Block")
        m.Shape = _part()
        doc.recompute()
        job = CO.new_job(doc, m, "mill")
        with pytest.raises(CO.CamObjError, match="还没有工序"):
            CO.result_stock(job)
        box = Part.makeBox(104, 64, 24, App.Vector(-2, -2, -3))
        mf = doc.addObject("Mesh::Feature", "StockStl")
        mf.Mesh = Mesh.Mesh(box.tessellate(0.01))
        job.StockModel = mf
        sm = CO.stock_model(job)
        assert sm is not None and abs(sm.Volume - box.Volume) / box.Volume < 1e-3
        assert abs(CO.stock_top(job) - 1.0) < 1e-6
        record(("STL 毛坯转实体体积", "STL stock volume"), sm.Volume, box.Volume, tol=1e-3, unit="mm³")
        open_mesh = Mesh.Mesh(box.tessellate(0.01))
        open_mesh.removeFacets([0, 1])
        mf.Mesh = open_mesh
        with pytest.raises(CO.CamObjError, match="不封闭"):
            CO.stock_model(job)
    finally:
        App.closeDocument(doc.Name)


def test_wcs_after_ops_regenerates_or_refuses():
    """ADR-0336 顺带修 ADR-0332：设工件坐标时已有工序——刀路按新坐标重算；记着孔表的工序拒绝（原来刀路、孔表都还是旧坐标）"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("campass3")
    try:
        _m, job = _job(doc)
        import json

        drill = next(o for s in CO.setups(job) for o in CO.ops(s) if o.OpKind == "drill")
        drill.HoleData = json.dumps({"d": 10.0, "holes": [[15.0, 30.0, -20.0]]})   # 按孔特征出的孔工序记着孔表（程序坐标）
        assert CO._coord_bound(drill)
        with pytest.raises(CO.CamObjError, match="孔表"):
            CO.set_wcs(job, "model", 90, "lf")
        doc.removeObject(drill.Name)
        face = next(o for s in CO.setups(job) for o in CO.ops(s) if o.OpKind == "face")
        before = np.array([(mv["x"], mv.get("y", 0.0)) for mv in CO._js(face, "Moves", []) if mv.get("t") == "feed"], float)
        CO.set_wcs(job, "model", 90, "lf")
        after = np.array([(mv["x"], mv.get("y", 0.0)) for mv in CO._js(face, "Moves", []) if mv.get("t") == "feed"], float)
        assert len(after) and np.ptp(before, 0)[0] > np.ptp(before, 0)[1] and np.ptp(after, 0)[1] > np.ptp(after, 0)[0]   # 转 90°：长边从 X 变到 Y
        assert after.min(0)[0] < 1.0                                # 原点在毛坯左前角：刀路从 X0 附近起
        record_verdict(("设工件坐标后已有工序按新坐标重算刀路", "existing ops regenerated after WCS change"), "pass", "pass")
    finally:
        App.closeDocument(doc.Name)


def test_job_panel_next_button(gui):  # noqa: F811
    """作业面板：有工序时“翻面毛坯用加工结果”默认勾上；“建下一作业”建出第二个作业，毛坯是加工结果"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    doc = App.newDocument("campass4")
    try:
        _m, job = _job(doc)
        jp = P.JobPanel(job)
        assert jp.flip_res.isChecked()
        jp.do_next()
        jobs = [o for o in doc.Objects if CO.is_job(o)]
        assert len(jobs) == 2, jp.status.text()
        nj = next(o for o in jobs if o is not job)
        assert CO._js(nj, "PartData", {})["stock_from"]["job"] == job.Label
        assert "下一作业" in jp.status.text() or "next job" in jp.status.text().lower()
    finally:
        App.closeDocument(doc.Name)
