"""问渠CAM：毛坯模型和零件一样大（车好的盘再打孔）时，不起草“铣外轮廓”。

零件在屏幕上显示过以后 OCC 的包围盒按显示网格算，Ø80 的圆读成 79.94，毛坯被当成比零件宽，多起草一道空走的外轮廓
（关节模组全流程第 8 步，输出法兰钻孔查出来的）。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.freecad


def test_turned_blank_as_wide_as_the_part_needs_no_outline():
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camwider")
    try:
        disc = Part.makeCylinder(40, 12)
        disc.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), 7)
        part = disc.cut(Part.makeCylinder(4.25, 12, App.Vector(21, 0, 0)))
        part.tessellate(1.0)                                         # 屏幕上显示过 = 带了显示网格
        m, b = doc.addObject("Part::Feature", "P"), doc.addObject("Part::Feature", "Blank")
        m.Shape, b.Shape = part, disc
        doc.recompute()
        assert m.Shape.BoundBox.XLength < 79.99                      # 前提：包围盒确实被显示网格带偏
        job = CO.new_job(doc, m, "mill", post="fanuc")
        job.StockModel = b
        doc.recompute()
        b.Shape.tessellate(1.0)
        box = CO.mill_stock(job)["box"]
        assert box == pytest.approx([-40, -40, 40, 40], abs=1e-4), box      # 工艺卡“毛坯”一栏的数
        CO.draft(job)
        kinds = [o.OpKind for s in CO.setups(job) for o in CO.ops(s)]
        assert "profile" not in kinds and "drill" in kinds, kinds
        wide = doc.addObject("Part::Feature", "Wide")
        wide.Shape = Part.makeCylinder(42, 12)
        job.StockModel = wide
        assert CO._stock_wider(job)                                  # 真宽 2 mm：照样要铣
    finally:
        App.closeDocument(doc.Name)
