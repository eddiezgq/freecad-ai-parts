"""开源整机模板放进 FreeCAD 文档（ADR-0142 第 8 节四、五）：用测试里写的两连杆 MJCF，不联网。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_templates import TWO_LINK

ROOT = Path(__file__).resolve().parents[1]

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


def test_swapped_actuator_sits_on_the_joint_axis_and_follows(tmp_path):
    """ADR-0142 第 9 节一：执行器输出端面在关节位置、输出轴对准关节轴，外壳跟着上一个连杆走；换回原样就删掉"""
    pytest.importorskip("FreeCAD")
    pytest.importorskip("mujoco")
    import FreeCAD

    from freecad_addon.core.template_model import TemplateModel
    from freecad_addon.fc import template_doc as D
    from kb.library import JsonLibrary
    from tests.test_template_load import ARM2

    p = tmp_path / "arm2.xml"
    p.write_text(ARM2, encoding="utf-8")
    model = TemplateModel(p)
    comp = JsonLibrary(ROOT / "data" / "library").get("smart_actuator.robotis.xm540-w270")
    doc = FreeCAD.newDocument("TplSwap")
    try:
        g = D.place(model, "Arm2", doc)
        D.set_joints(doc, g, {"shoulder": 0.0, "elbow": 0.0})
        name = D.swap(doc, g, "elbow", comp, {"payload_kg": 0.0})
        o = doc.getObject(name)
        assert D.swaps(doc, g) == {"elbow": comp["id"]} and o in doc.getObject(g).Group
        assert tuple(o.Placement.Base) == pytest.approx((250.0, 0.0, 20.0), abs=1e-6)        # 肘关节位置
        assert tuple(o.Placement.Rotation.multVec(FreeCAD.Vector(0, 0, 1))) == pytest.approx((0, 1, 0), abs=1e-9)
        assert o.Shape.Volume > 0
        D.set_joints(doc, g, {"shoulder": -90.0})                  # 肩关节转到竖直：肘关节跟着上去，外壳跟着 link1
        anchor, axis, _ = model.joint_frame("elbow")
        assert tuple(o.Placement.Base) == pytest.approx(anchor, abs=1e-6)
        assert tuple(o.Placement.Rotation.multVec(FreeCAD.Vector(0, 0, 1))) == pytest.approx(axis, abs=1e-9)
        assert anchor[2] == pytest.approx(270.0, abs=1e-6)
        D.swap(doc, g, "elbow", comp)                              # 再换一次：先撤掉原来的
        assert len([x for x in doc.Objects if getattr(x, "FapJoint", None)]) == 1 and len(D.swaps(doc, g)) == 1
        assert D.unswap(doc, g, "elbow") and D.swaps(doc, g) == {}
        assert not [x for x in doc.Objects if getattr(x, "FapJoint", None)]
    finally:
        FreeCAD.closeDocument(doc.Name)
    assert all(k[0] != "TplSwap" for k in D.placed()) and all(k[0] != "TplSwap" for k in D.SWAPS)
