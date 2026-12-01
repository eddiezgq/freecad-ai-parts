"""开源整机模板放进 FreeCAD 文档（ADR-0142 第 8 节四、五）：用测试里写的两连杆 MJCF，不联网。"""

from __future__ import annotations

import pytest

from tests.test_templates import TWO_LINK

pytestmark = pytest.mark.freecad


@pytest.fixture
def model(tmp_path):
    pytest.importorskip("FreeCAD")
    pytest.importorskip("mujoco")
    from freecad_addon.core.template_model import TemplateModel

    p = tmp_path / "two.xml"
    p.write_text(TWO_LINK, encoding="utf-8")
    return TemplateModel(p)


def test_template_links_follow_mujoco_when_a_joint_turns(model):
    import FreeCAD

    from freecad_addon.fc import template_doc as D

    doc = FreeCAD.newDocument("TplTest")
    try:
        seen = []
        D.LISTENERS.append(lambda: seen.append(1))
        g = D.place(model, "Two link", doc)
        D.LISTENERS.clear()
        assert seen == [1] and (doc.Name, g) in D.placed()
        objs = D.links(doc, g)
        assert set(objs) == {"base", "link1", "link2"}
        assert doc.getObject(g).Label == "Two link"
        # 初始姿态（关键帧 j1 = 0.5 rad）下的位置 = MuJoCo 算的
        for name, o in objs.items():
            pos, _ = model.poses()[next(b.id for b in model.bodies if b.name == name)]
            assert tuple(o.Placement.Base) == pytest.approx(pos, abs=1e-6)
        D.set_joints(doc, g, {"j1": 0.0, "j2": 0.0})
        bb = objs["link2"].Mesh.BoundBox            # 零位：link2 的圆柱从 x 200 伸到 300 mm，半径 15 mm
        assert (bb.XMin, bb.XMax) == pytest.approx((200.0, 300.0), abs=0.5) and bb.YMax == pytest.approx(15.0, abs=0.5)
        angles = D.set_joints(doc, g, {"j1": 90.0, "j2": 0.0})
        assert angles["j1"] == pytest.approx(90.0)
        assert tuple(objs["link2"].Placement.Base) == pytest.approx((0.0, 200.0, 20.0), abs=1e-6)
        tip = objs["link2"].Placement.multVec(FreeCAD.Vector(100, 0, 0))           # 圆柱末端跟着转到 y 300
        assert tuple(tip) == pytest.approx((0.0, 300.0, 20.0), abs=1e-6)
        D.reset(doc, g)
        assert model.angles()["j1"] == pytest.approx(28.6479, abs=1e-3)
    finally:
        FreeCAD.closeDocument(doc.Name)
    assert all(k[0] != "TplTest" for k in D.placed())                             # 文档关了，登记跟着去掉
