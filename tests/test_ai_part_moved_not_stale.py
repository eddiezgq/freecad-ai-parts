"""AI 设计的零件：整个挪动、掉头不算改了形状，不标“校核结论已过期”；真改了尺寸才标
（关节模组全流程第 8 步：车削前把法兰掉个头，程序文件名就带上了“校核结论已过期”）。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.freecad


def test_moving_a_designed_part_keeps_its_verdict():
    import FreeCAD as App

    from freecad_addon.fc import ai_part_doc as D

    doc = App.newDocument("aimoved")
    try:
        o = doc.addObject("Part::Cylinder", "P")
        o.Radius, o.Height = 40, 12
        doc.recompute()
        label = o.Label
        D.track(o, "pass")
        o.Placement = App.Placement(App.Vector(5, 0, 12), App.Rotation(App.Vector(1, 0, 0), 180))
        o.Shape.tessellate(1.0)                       # 屏幕上显示过
        assert D.check_stale(doc) == [] and o.Label == label
        o.Radius = 39.5
        doc.recompute()
        assert len(D.check_stale(doc)) == 1 and o.Label != label
        o.Radius = 40
        doc.recompute()
        assert D.check_stale(doc) == [] and o.Label == label
    finally:
        App.closeDocument(doc.Name)
