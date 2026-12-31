"""问渠CAM 对象的属性表分组名只用 ASCII（FreeCAD 属性表按 Latin-1 解码分组名，中文分组显示成乱码“é—®æ¸ CAM”）；
旧文档打开时把旧分组“问渠CAM”挪过来。录汇报视频时在属性表里看到乱码，修之前这两条红、修之后绿。"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.freecad

EX = Path(__file__).resolve().parents[1] / "examples" / "wenquest-cam" / "06-mold-cavity" / "mold-cavity.FCStd"


def _cam_groups(doc):
    from freecad_addon.fc import cam_objects as CO

    objs = [o for o in doc.Objects if CO.is_job(o) or CO.is_setup(o) or CO.is_op(o)]
    assert objs
    return {o.getGroupOfProperty(p) for o in objs for p in o.PropertiesList if o.getGroupOfProperty(p) not in ("", "Base")}


def test_new_job_groups_are_ascii():
    """新建作业：作业、装夹、工序的问渠CAM 属性分组都是 ASCII"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("pg_new")
    try:
        m = doc.addObject("Part::Feature", "Blk")
        m.Shape = Part.makeBox(40, 30, 10)
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
        CO.add_op(CO.setups(job)[0], "engrave", engrave={"text": "A", "x": 10, "y": 10, "size": 8})
        gs = _cam_groups(doc)
        assert CO.GROUP in gs
        assert all(g.isascii() for g in gs), gs
    finally:
        App.closeDocument(doc.Name)


def test_old_document_regrouped_on_open():
    """例子文档（旧分组“问渠CAM”存的）打开后：问渠CAM 属性都在 ASCII 分组里，不再有旧分组"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.openDocument(str(EX))
    try:
        gs = _cam_groups(doc)
        assert not (gs & set(CO.OLD_GROUPS)), gs
        assert all(g.isascii() for g in gs), gs
    finally:
        App.closeDocument(doc.Name)
